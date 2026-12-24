"""Signal handlers that protect mirrored records and keep jobs, approvals and changes in step."""

from __future__ import annotations

from typing import Any

from constance.signals import config_updated
from django.db.models import ProtectedError
from django.db.models.signals import post_delete, post_save, pre_delete
from nautobot.extras.choices import ApprovalWorkflowStateChoices
from nautobot.extras.models import ApprovalWorkflow, ApprovalWorkflowStageDefinition, ScheduledJob

from nautobot_aci_models.choices import AuthorityChoices, ChangeStatusChoices
from nautobot_aci_models.models import INTENT_MODEL_REGISTRY, Change, Source
from nautobot_aci_models.services.approvals import (
    DEFINITION_NAME,
    enable_deploy_job,
    grant_approver_access,
    sync_approval_definition,
)
from nautobot_aci_models.services.schedules import source_schedules


def protect_managed_record(sender: type, instance: Any, **kwargs: Any) -> None:
    """Refuse to delete records owned by discovery, an orchestrator or the system.

    A signal covers every path, including Nautobot's bulk delete job, which never calls ``Model.delete()``.
    """
    del sender, kwargs
    if instance.authority != AuthorityChoices.LOCAL and not instance.allow_managed_write:
        # Nautobot fills both placeholders when it shows this message in the UI.
        raise ProtectedError(  # pylint: disable=raising-format-tuple
            "Unable to delete <strong>{}</strong>. {} record(s) are read-only until adopted: ", {instance}
        )


def remove_source_schedule(sender: type, instance: Source, **kwargs: Any) -> None:
    """Delete the collection schedule of a deleted source."""
    del sender, kwargs
    source_schedules(instance).delete()


def apply_deploy_settings(sender: Any, key: str, new_value: Any = None, **kwargs: Any) -> None:
    """Set up the deployment job and its approval definition when an administrator changes a setting.

    A signal covers both this app's settings page and Nautobot's own configuration page.
    """
    del sender, kwargs
    # The database backend puts its own prefix in front of the key.
    if key.endswith("nautobot_aci_models__deploy_enabled") and new_value:
        enable_deploy_job()
    elif key.endswith("nautobot_aci_models__require_approval"):
        sync_approval_definition(bool(new_value))


def welcome_approvers(sender: type, instance: ApprovalWorkflowStageDefinition, **kwargs: Any) -> None:
    """Give a newly chosen approver group the access it needs to approve deployments."""
    del sender, kwargs
    if instance.approval_workflow_definition.name == DEFINITION_NAME:
        grant_approver_access(instance.approver_group)


def follow_approval(sender: type, instance: ApprovalWorkflow, **kwargs: Any) -> None:
    """Show on a change what happened to its approval."""
    del sender, kwargs
    if instance.object_under_review_content_type.model_class() is not ScheduledJob:
        return
    status = {
        ApprovalWorkflowStateChoices.APPROVED: ChangeStatusChoices.SCHEDULED,
        ApprovalWorkflowStateChoices.DENIED: ChangeStatusChoices.DENIED,
        ApprovalWorkflowStateChoices.CANCELED: ChangeStatusChoices.CANCELED,
    }.get(instance.current_state)
    if status:
        Change.objects.filter(
            scheduled_job_id=instance.object_under_review_object_id, status=ChangeStatusChoices.AWAITING_APPROVAL
        ).update(status=status)


def release_change(sender: type, instance: ScheduledJob, **kwargs: Any) -> None:
    """Return a change to its author when its scheduled deployment is deleted."""
    del sender, kwargs
    Change.objects.filter(
        scheduled_job_id=instance.pk,
        status__in=(ChangeStatusChoices.AWAITING_APPROVAL, ChangeStatusChoices.SCHEDULED),
    ).update(status=ChangeStatusChoices.CANCELED)


def connect_signals() -> None:
    """Register the handlers once the app registry is ready."""
    for model_cls in INTENT_MODEL_REGISTRY.values():
        pre_delete.connect(protect_managed_record, sender=model_cls, dispatch_uid=f"aci_protect_{model_cls.__name__}")
    post_delete.connect(remove_source_schedule, sender=Source, dispatch_uid="aci_remove_source_schedule")
    config_updated.connect(apply_deploy_settings, dispatch_uid="aci_apply_deploy_settings")
    post_save.connect(welcome_approvers, sender=ApprovalWorkflowStageDefinition, dispatch_uid="aci_welcome_approvers")
    post_save.connect(follow_approval, sender=ApprovalWorkflow, dispatch_uid="aci_follow_approval")
    pre_delete.connect(release_change, sender=ScheduledJob, dispatch_uid="aci_release_change")
