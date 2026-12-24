"""Registered Nautobot Jobs for ACI intent planning, export, read-only collection, and retention cleanup."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from nautobot.apps.jobs import BooleanVar, ChoiceVar, Job, ObjectVar, StringVar, register_jobs

from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import ExportFormatChoices, SyncRunStatusChoices
from nautobot_aci_models.intent.canonical import parse_strict_json
from nautobot_aci_models.models import Fabric, Orchestrator, ReviewPlan, Source
from nautobot_aci_models.permissions import can_manage_source, user_can_access_object
from nautobot_aci_models.services.exporter import create_export_artifact
from nautobot_aci_models.services.planner import commit_plan, preview_plan
from nautobot_aci_models.services.reconciliation import (
    collect_source_snapshot,
    purge_expired_data,
    test_source_connection,
)
from nautobot_aci_models.services.transport import build_source_transport


class AciPreviewPlanJob(Job):
    """Validate and preview an ``intent-v1`` JSON document without writing inventory."""

    document_json = StringVar(description="Canonical nautobot-aci/intent/v1 JSON document.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Preview Intent Plan"
        description = "Validate and diff a nautobot-aci/intent/v1 document without modifying Nautobot inventory."
        has_sensitive_variables = False

    def run(self, *args: Any, document_json: str = "", **kwargs: Any) -> dict[str, Any]:
        """Execute preview_plan with current user's permissions."""
        del args, kwargs
        doc = parse_strict_json(document_json)
        plan, findings = preview_plan(self.user, document=doc)
        if plan is None:
            for finding in findings:
                self.logger.error("%s: %s", finding.code, finding.message)
            self.fail("Preview blocked with %d finding(s); no plan was created.", len(findings))
            return {"plan_id": None, "findings": [f.to_dict() for f in findings]}
        self.logger.info("Preview created plan %s (digest=%s, counts=%s).", plan.pk, plan.digest[:12], plan.counts)
        return {"plan_id": str(plan.pk), "digest": plan.digest, "counts": plan.counts}


class AciCommitPlanJob(Job):
    """Commit an approved ReviewPlan by UUID and exact reviewed SHA-256 digest."""

    plan_id = StringVar(description="ReviewPlan UUID.")
    digest = StringVar(description="Exact reviewed SHA-256 digest.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Commit Reviewed Plan"
        description = "Apply an approved ReviewPlan transactionally to Nautobot (never writes to APIC/NDO)."
        has_sensitive_variables = False

    def run(self, *args: Any, plan_id: str = "", digest: str = "", **kwargs: Any) -> dict[str, Any]:
        """Commit the plan after rechecking user authorization and base revision."""
        del args, kwargs
        try:
            plan = ReviewPlan.objects.filter(pk=plan_id.strip()).first()
        except ValidationError as exc:
            raise ValueError(f"'{plan_id}' is not a valid ReviewPlan UUID.") from exc
        if plan is None:
            raise ValueError(f"ReviewPlan '{plan_id}' was not found. It may have expired; run a new preview.")
        committed = commit_plan(self.user, plan, digest=digest)
        self.logger.info("Committed ReviewPlan %s (%s).", committed.pk, committed.commit_result)
        return {"plan_id": str(committed.pk), "status": committed.status, "result": committed.commit_result}


class AciExportArtifactJob(Job):
    """Generate a protected export artifact for a Fabric or Orchestrator."""

    fabric = ObjectVar(model=Fabric, required=False, description="Target ACI Fabric.")
    orchestrator = ObjectVar(model=Orchestrator, required=False, description="Target Multi-Site Orchestrator.")
    export_format = ChoiceVar(
        choices=ExportFormatChoices.CHOICES,
        default=ExportFormatChoices.INTENT_V1,
        description="Output artifact format.",
    )

    class Meta:
        """Meta attributes."""

        name = "ACI: Export Intent or Vendor Plan"
        description = "Resolve dependency closure and export a canonical native or allowlisted vendor plan artifact."
        has_sensitive_variables = False

    def run(
        self,
        *args: Any,
        fabric: Fabric | None = None,
        orchestrator: Orchestrator | None = None,
        export_format: str = ExportFormatChoices.INTENT_V1,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Export artifact strictly scoped to the requesting user's permissions."""
        del args, kwargs
        root = fabric or orchestrator
        if root is None:
            raise ValueError("Specify either a Fabric or an Orchestrator to export.")
        if not user_can_access_object(self.user, root, "view"):
            raise PermissionError("User lacks view permission on the selected root.")
        artifact, findings = create_export_artifact(self.user, root, export_format=export_format)
        if artifact is None:
            for finding in findings:
                if finding.is_blocking:
                    self.logger.error("%s: %s", finding.code, finding.message)
            self.fail("Export blocked with %d finding(s); no artifact was created.", len(findings))
            return {"artifact_id": None, "findings": [f.to_dict() for f in findings]}
        self.logger.info(
            "Exported artifact %s (%d bytes, sha256=%s).",
            artifact.pk,
            artifact.byte_length,
            artifact.content_digest[:12],
        )
        return {
            "artifact_id": str(artifact.pk),
            "content_digest": artifact.content_digest,
            "byte_length": artifact.byte_length,
        }


class AciTestSourceJob(Job):
    """Verify read-only connectivity and cluster identity for a configured Source."""

    source = ObjectVar(model=Source, description="Configured Discovery Source.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Test Read-Only Discovery Source"
        description = (
            "Authenticate read-only against a configured Source and verify cluster identity without importing."
        )
        has_sensitive_variables = False

    def run(self, *args: Any, source: Source | None = None, **kwargs: Any) -> dict[str, Any]:
        """Test source connection with RBAC enforcement."""
        del args, kwargs
        if source is None:
            raise ValueError("Source is required.")
        if not can_manage_source(self.user, source):
            raise PermissionError("User lacks change permission on Source or view permission on its root.")
        result = test_source_connection(source, build_source_transport(source))
        self.logger.info("Verified source %s (version=%s).", source.name, result.get("version", ""))
        return result


class AciCollectSourceJob(Job):
    """Singleton read-only collection job for a configured Discovery Source."""

    source = ObjectVar(model=Source, description="Configured Discovery Source.")
    scope_key = StringVar(default="all", description="Logical collection scope key.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Collect Read-Only Controller Snapshot"
        description = "Stage controller observations and compute drift without altering local ACI intent."
        is_singleton = True
        has_sensitive_variables = False

    def run(self, *args: Any, source: Source | None = None, scope_key: str = "all", **kwargs: Any) -> dict[str, Any]:
        """Execute bounded read-only collection."""
        del args, kwargs
        if source is None:
            raise ValueError("Source is required.")
        if not can_manage_source(self.user, source):
            raise PermissionError("User lacks change permission on Source or view permission on its root.")
        if not get_setting("collection_enabled"):
            raise PermissionError("Collection is disabled in Constance settings (collection_enabled=False).")
        run = collect_source_snapshot(source, build_source_transport(source), user=self.user, scope_key=scope_key)
        if run.status == SyncRunStatusChoices.FAILED:
            self.fail("Collection run %s failed (%s): %s", run.pk, run.error_code, run.summary.get("error", ""))
        else:
            self.logger.info(
                "Collection run %s completed with status=%s (%d objects).", run.pk, run.status, run.object_count
            )
        return {"run_id": str(run.pk), "status": run.status, "object_count": run.object_count}


class AciRetentionCleanupJob(Job):
    """Purge superseded snapshots, closed findings, expired plans/artifacts, and expired endpoint samples."""

    dry_run = BooleanVar(default=False, description="Log retention configuration without deleting rows.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Retention Cleanup"
        description = "Purge expired ACI snapshots, closed findings, review plans, artifacts, and endpoint samples."
        is_singleton = True
        has_sensitive_variables = False

    def run(self, *args: Any, dry_run: bool = False, **kwargs: Any) -> dict[str, int]:
        """Run retention cleanup without touching intent or core inventory."""
        del args, kwargs
        if dry_run:
            self.logger.info(
                "Dry run: snapshot_retention_days=%s, sample_retention_hours=%s.",
                get_setting("snapshot_retention_days"),
                get_setting("sample_retention_hours"),
            )
            return {}
        counts = purge_expired_data()
        self.logger.info("Retention cleanup completed: %s", counts)
        return counts


register_jobs(
    AciPreviewPlanJob,
    AciCommitPlanJob,
    AciExportArtifactJob,
    AciTestSourceJob,
    AciCollectSourceJob,
    AciRetentionCleanupJob,
)
