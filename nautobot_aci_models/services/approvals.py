"""Run deployments as Nautobot jobs, with Nautobot's own job approval when it is turned on."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from nautobot.extras.choices import ApprovalWorkflowStateChoices, JobExecutionType
from nautobot.extras.models import (
    ApprovalWorkflow,
    ApprovalWorkflowDefinition,
    ApprovalWorkflowStage,
    ApprovalWorkflowStageDefinition,
    Job,
    JobResult,
    ScheduledJob,
)
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import ChangeStatusChoices
from nautobot_aci_models.models import Change, Fabric
from nautobot_aci_models.services.deployer import compute_deploy_digest, deploy_obstacle
from nautobot_aci_models.services.planner import ChangeConflictError, ChangePermissionError
from nautobot_aci_models.services.schedules import job_arguments

JOB_MODULE = "nautobot_aci_models.jobs"
DEPLOY_JOB = "AciDeployChangeJob"
DEFINITION_NAME = "ACI: Approve Fabric Changes"
APPROVER_GROUP = "ACI Change Approvers"
_ACTIVE_CONSTRAINTS = {"job_model__module_name": JOB_MODULE, "job_model__job_class_name": DEPLOY_JOB}
# Matches no job, so the administrator's approvers and stages survive while approval is turned off.
_PARKED_CONSTRAINTS = {"job_model__module_name": JOB_MODULE, "job_model__job_class_name": f"{DEPLOY_JOB} (turned off)"}

# What Nautobot asks of an approver, limited to the approvals of this app: name, model, actions, constraints.
_APPROVER_PERMISSIONS = (
    ("ACI Models - Approver (Fabrics)", Fabric, ["view"], {}),
    ("ACI Models - Approver (Changes)", Change, ["view"], {"scheduled_job__isnull": False}),
    (
        "ACI Models - Approver (Requests)",
        ApprovalWorkflow,
        ["view"],
        {"approval_workflow_definition__name": DEFINITION_NAME},
    ),
    (
        "ACI Models - Approver (Request Stages)",
        ApprovalWorkflowStage,
        ["view", "change"],
        {"approval_workflow__approval_workflow_definition__name": DEFINITION_NAME},
    ),
    ("ACI Models - Approver (Scheduled Deployments)", ScheduledJob, ["view", "change"], _ACTIVE_CONSTRAINTS),
)


def deploy_job() -> Job | None:
    """Return the installed deployment job.

    Returns:
        Job record, or ``None`` before Nautobot has registered it.
    """
    return Job.objects.filter(module_name=JOB_MODULE, job_class_name=DEPLOY_JOB, installed=True).first()


def enable_deploy_job() -> None:
    """Enable the deployment job, so turning deployments on in Settings is all an administrator has to do."""
    job = deploy_job()
    if job is not None and not job.enabled:
        job.enabled = True
        job.validated_save()


def approval_definition() -> ApprovalWorkflowDefinition | None:
    """Return the approval definition this app created.

    Returns:
        Definition, or ``None`` when approval was never turned on.
    """
    return ApprovalWorkflowDefinition.objects.filter(name=DEFINITION_NAME).first()


def grant_approver_access(group: Group) -> None:
    """Let a group open and answer the approval requests of this app, and nothing else.

    Args:
        group: Approver group of a stage.
    """
    for name, model, actions, constraints in _APPROVER_PERMISSIONS:
        permission, is_new = ObjectPermission.objects.get_or_create(
            name=name,
            defaults={
                "description": "Given to the approver groups of ACI change deployments.",
                "actions": actions,
                "constraints": constraints or None,
            },
        )
        if is_new:
            permission.object_types.set([ContentType.objects.get_for_model(model)])
        permission.groups.add(group)


def approval_summary() -> dict[str, Any] | None:
    """Describe who approves deployments.

    Returns:
        The definition and its approver groups without members, or ``None`` when there is no definition.
    """
    definition = approval_definition()
    if definition is None:
        return None
    groups = Group.objects.filter(
        pk__in=definition.approval_workflow_stage_definitions.values("approver_group"), user__isnull=True
    )
    return {"definition": definition, "empty_groups": list(groups.values_list("name", flat=True))}


@transaction.atomic
def sync_approval_definition(is_required: bool) -> ApprovalWorkflowDefinition | None:
    """Create, resume or park the approval definition for deployments.

    The administrator owns it after it is created: its group, number of approvers and extra stages are never
    overwritten.

    Args:
        is_required: Whether deployments need approval.

    Returns:
        The definition, or ``None`` when approval is off and was never on.
    """
    definition = approval_definition()
    if definition is None:
        if not is_required:
            return None
        content_type = ContentType.objects.get_for_model(ScheduledJob)
        highest = ApprovalWorkflowDefinition.objects.filter(model_content_type=content_type).aggregate(Max("weight"))
        definition = ApprovalWorkflowDefinition(
            name=DEFINITION_NAME,
            model_content_type=content_type,
            model_constraints=_ACTIVE_CONSTRAINTS,
            weight=(highest["weight__max"] or 0) + 100,
        )
        definition.validated_save()
        group, _created = Group.objects.get_or_create(name=APPROVER_GROUP)
        ApprovalWorkflowStageDefinition(
            approval_workflow_definition=definition,
            name="Review the change",
            sequence=100,
            min_approvers=1,
            approver_group=group,
            denial_message="The change was not approved. Nothing was sent to the fabric.",
        ).validated_save()
        return definition
    wanted = _ACTIVE_CONSTRAINTS if is_required else _PARKED_CONSTRAINTS
    if definition.model_constraints != wanted and definition.model_constraints in (
        _ACTIVE_CONSTRAINTS,
        _PARKED_CONSTRAINTS,
    ):
        definition.model_constraints = wanted
        definition.validated_save()
    return definition


def request_deployment(user: Any, change: Change, *, digest: str, start_time: datetime | None = None) -> Change:
    """Queue a deployment, wait for approval, or schedule it, depending on settings and the requested time.

    Args:
        user: User asking for the deployment. The job runs with this user's permissions.
        change: Prepared draft.
        digest: Deployment digest shown to the user.
        start_time: When to deploy; blank means as soon as possible.

    Returns:
        The updated change.
    """
    obstacle = deploy_obstacle(user, change)
    if obstacle:
        raise ChangePermissionError(obstacle)
    job = deploy_job()
    if job is None or not job.enabled:
        raise ChangeConflictError("JOB_DISABLED", "Enable the job 'ACI: Deploy Change' first.")
    with transaction.atomic():
        change = Change.objects.select_for_update().get(pk=change.pk)
        _check_ready(change, digest)
        if start_time is not None and start_time <= timezone.now():
            raise ChangeConflictError("INVALID_TIME", "Choose a time in the future.")
        arguments = {"change": str(change.pk), "digest": digest}
        schedule = ScheduledJob.create_schedule(
            job,
            user,
            name=f"Deploy: {str(change)[:150]} ({str(change.pk)[:8]}, {timezone.now():%Y-%m-%d %H:%M:%S})",
            start_time=start_time or timezone.now(),
            interval=JobExecutionType.TYPE_FUTURE if start_time else JobExecutionType.TYPE_IMMEDIATELY,
            **job_arguments(ScheduledJob.create_schedule, arguments),
        )
        needs_approval = schedule.has_approval_workflow_definition()
        if get_setting("require_approval") and not needs_approval:
            raise ChangeConflictError(
                "APPROVAL_NOT_CONFIGURED",
                f"Approval is required, but no approval definition covers this job. Restore '{DEFINITION_NAME}', or "
                "turn approval off and on again in ACI Settings.",
            )
        change.purge_at = None
        if needs_approval or start_time is not None:
            change.scheduled_job = schedule
            change.status = ChangeStatusChoices.AWAITING_APPROVAL if needs_approval else ChangeStatusChoices.SCHEDULED
            change.save()
            return change
        schedule.delete()
        change.status = ChangeStatusChoices.SCHEDULED
        change.save()
    change.job_result = JobResult.enqueue_job(job, user, **job_arguments(JobResult.enqueue_job, arguments))
    # The job may already have finished, so only its own field is written.
    Change.objects.filter(pk=change.pk).update(job_result=change.job_result)
    return change


def _check_ready(change: Change, digest: str) -> None:
    """Refuse to queue anything that could not be deployed."""
    if not change.is_editable:
        raise ChangeConflictError("ALREADY_USED", f"This change is already {change.get_status_display().lower()}.")
    if not change.deploy_digest or change.deploy_digest != digest or compute_deploy_digest(change) != digest:
        raise ChangeConflictError("DIGEST_MISMATCH", "This is not the version that was reviewed. Review it again.")
    if change.deploy_notes.get("blockers"):
        raise ChangeConflictError("CHANGE_BLOCKED", change.deploy_notes["blockers"][0])
    if not change.device_operations:
        raise ChangeConflictError("NOTHING_TO_DO", "The fabric already matches this change.")


def withdraw_request(user: Any, change: Change) -> Change:
    """Cancel a deployment that is waiting for approval or for its start time.

    Args:
        user: The author, or somebody allowed to deploy the change.
        change: Waiting change.

    Returns:
        The updated change.
    """
    if change.created_by_id != user.pk and deploy_obstacle(user, change):
        raise ChangePermissionError("Only the author or somebody who can deploy this change can cancel it.")
    if change.status not in (ChangeStatusChoices.AWAITING_APPROVAL, ChangeStatusChoices.SCHEDULED):
        raise ChangeConflictError("NOT_WAITING", "This change isn't waiting to be deployed.")
    schedule = change.scheduled_job
    if schedule is None:
        # The job checks the status before it does anything, so a queued job finds out that it was canceled.
        canceled = Change.objects.filter(pk=change.pk, status=ChangeStatusChoices.SCHEDULED).update(
            status=ChangeStatusChoices.CANCELED, last_updated=timezone.now()
        )
        if not canceled:
            raise ChangeConflictError("ALREADY_USED", "This deployment has already started.")
        change.refresh_from_db()
        return change
    pending = schedule.associated_approval_workflows.filter(current_state=ApprovalWorkflowStateChoices.PENDING).first()
    if pending is not None:
        pending.cancel(user, "Withdrawn in Nautobot ACI Models.")
    schedule.delete()
    change.refresh_from_db()
    return change


def approval_obstacle(change: Change, job_result: Any) -> str:
    """Explain why a deployment that is about to run is not approved, or return an empty string.

    This repeats what Nautobot enforces when a job is requested, because a job can also be queued from code.
    Nautobot lets people approve their own requests; deployments don't.

    Args:
        change: Change to deploy.
        job_result: Job that is running.

    Returns:
        Reason in plain language.
    """
    if not get_setting("require_approval"):
        return ""
    schedule = getattr(job_result, "scheduled_job", None)
    if schedule is None or change.scheduled_job_id != schedule.pk:
        return "This deployment was not approved. Request it from the change's page."
    workflow = schedule.associated_approval_workflows.filter(
        current_state=ApprovalWorkflowStateChoices.APPROVED
    ).first()
    if workflow is None:
        return "This deployment was not approved."
    for stage in workflow.approval_workflow_stages.all():
        others = stage.approval_workflow_stage_responses.filter(state=ApprovalWorkflowStateChoices.APPROVED).exclude(
            user_id__in=[schedule.user_id, change.created_by_id]
        )
        needed = max(stage.approval_workflow_stage_definition.min_approvers, 1)
        if others.values("user_id").distinct().count() < needed:
            if needed == 1:
                return "Somebody other than the person who created and requested this change must approve it."
            return f"This needs {needed} approvals from people who didn't create or request the change."
    return ""
