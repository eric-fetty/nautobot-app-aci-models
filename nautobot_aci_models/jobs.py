"""Registered Nautobot Jobs for ACI intent planning, export, read-only collection, population, and retention cleanup."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from nautobot.apps.jobs import BooleanVar, ChoiceVar, DryRunVar, Job, ObjectVar, StringVar, register_jobs

from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import ExportFormatChoices, SyncRunStatusChoices
from nautobot_aci_models.intent.canonical import parse_strict_json
from nautobot_aci_models.models import Fabric, Orchestrator, ReviewPlan, Source, SyncRun
from nautobot_aci_models.permissions import can_manage_source, user_can_access_object
from nautobot_aci_models.services.exporter import create_export_artifact
from nautobot_aci_models.services.planner import commit_plan, preview_plan
from nautobot_aci_models.services.population import OUTCOMES, populate_from_run
from nautobot_aci_models.services.reconciliation import (
    collect_source_snapshot,
    purge_expired_data,
    test_source_connection,
)
from nautobot_aci_models.services.transport import build_source_transport

# Large fabrics hold tens of thousands of objects; Nautobot's default limit is 5 minutes.
COLLECTION_SOFT_TIME_LIMIT = 2 * 60 * 60
COLLECTION_TIME_LIMIT = COLLECTION_SOFT_TIME_LIMIT + 5 * 60
_OUTCOME_LABELS = {
    "created": "Created",
    "updated": "Updated",
    "unchanged": "Already matched",
    "kept": "Kept, because somebody else owns them",
    "skipped": "Not imported",
}


class _CollectionJob(Job):  # pylint: disable=abstract-method
    """Shared steps for jobs that read a controller."""

    class Meta:
        """Meta attributes."""

        abstract = True

    def check_access(self, source: Source | None) -> Source:
        """Return the source when this user may read it now."""
        if source is None:
            raise ValueError("Source is required.")
        if not can_manage_source(self.user, source):
            raise PermissionError("User lacks change permission on Source or view permission on its root.")
        if not get_setting("collection_enabled"):
            raise PermissionError(
                "Collection is turned off. An administrator can turn it on under ACI > Settings "
                "(Enable Read-Only Controller Collection)."
            )
        return source

    def collect(self, source: Source, scope_key: str = "all") -> SyncRun:
        """Read the controller and store the snapshot."""
        self.logger.info("Reading %s. Nothing on the controller is changed.", source.name)
        run = collect_source_snapshot(source, build_source_transport(source), user=self.user, scope_key=scope_key)
        SyncRun.objects.filter(pk=run.pk).update(job_result=self.job_result)
        if run.status == SyncRunStatusChoices.FAILED:
            self.fail("Collection failed (%s): %s", run.error_code, run.summary.get("error", ""))
        else:
            self.logger.info(
                "Read %d objects in %d pages (status: %s).",
                run.object_count,
                run.page_count,
                run.status,
                extra={"object": run},
            )
        return run

    def populate(self, run: SyncRun, *, dry_run: bool, tenants: list[str] | None = None) -> dict[str, Any]:
        """Create and refresh discovered records, log the detail, and return the totals."""
        result = populate_from_run(self.user, run, dry_run=dry_run, tenants=tenants, progress=self.logger.info)
        for outcome in OUTCOMES:
            counts = getattr(result, outcome)
            if counts:
                detail = ", ".join(f"{rtype} {count}" for rtype, count in sorted(counts.items()))
                self.logger.info("%s: %d (%s)", _OUTCOME_LABELS[outcome], sum(counts.values()), detail)
        for finding in result.findings:
            self.logger.warning("%s", finding.message, extra={"grouping": finding.code})
        if dry_run:
            self.logger.info("Preview only: nothing was saved. Run again without Dry Run to save.")
        return {"dry_run": dry_run, **result.totals(), "findings": len(result.findings)}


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


class AciCollectSourceJob(_CollectionJob):
    """Singleton read-only collection job for a configured Discovery Source."""

    source = ObjectVar(model=Source, description="Configured Discovery Source.")
    scope_key = StringVar(
        default="all", label="Scope", description="Use 'all' for everything, or 'tenant:<name>' for one tenant."
    )

    class Meta:
        """Meta attributes."""

        name = "ACI: Collect Read-Only Controller Snapshot"
        description = (
            "Read a controller and compare it with Nautobot. Existing records change only when the source has "
            "Populate After Collection turned on."
        )
        is_singleton = True
        has_sensitive_variables = False
        soft_time_limit = COLLECTION_SOFT_TIME_LIMIT
        time_limit = COLLECTION_TIME_LIMIT

    def run(self, *args: Any, source: Source | None = None, scope_key: str = "all", **kwargs: Any) -> dict[str, Any]:
        """Collect a snapshot, and populate from it when the source asks for that."""
        del args, kwargs
        source = self.check_access(source)
        run = self.collect(source, scope_key)
        output = {"run_id": str(run.pk), "status": run.status, "object_count": run.object_count}
        if source.auto_populate and run.is_complete_baseline:
            output["population"] = self.populate(run, dry_run=False)
        return output


class AciPopulateFabricJob(_CollectionJob):
    """Read an APIC and create or refresh the matching records in Nautobot."""

    source = ObjectVar(
        model=Source,
        query_params={"root_kind": "Fabric"},
        description="APIC discovery source to read.",
    )
    tenants = StringVar(
        required=False,
        default="",
        description="Import only these tenants, separated by commas. Leave empty for all. Tenant 'common' is always included.",
    )
    dryrun = DryRunVar(default=True, label="Dry Run", description="Report what would change without saving anything.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Populate Fabric From Controller"
        description = (
            "Read an APIC and create the matching fabric, access, tenant, policy and L3Out records in Nautobot. "
            "Never writes to the controller, changes local designs or deletes records."
        )
        is_singleton = True
        has_sensitive_variables = False
        dryrun_default = True
        soft_time_limit = COLLECTION_SOFT_TIME_LIMIT
        time_limit = COLLECTION_TIME_LIMIT

    def run(
        self, *args: Any, source: Source | None = None, tenants: str = "", dryrun: bool = True, **kwargs: Any
    ) -> dict[str, Any]:
        """Collect a fresh snapshot and populate from it."""
        del args, kwargs
        source = self.check_access(source)
        run = self.collect(source)
        output = {"run_id": str(run.pk), "status": run.status, "object_count": run.object_count}
        if run.status == SyncRunStatusChoices.FAILED:
            return output
        names = [name.strip() for name in (tenants or "").split(",") if name.strip()]
        output["population"] = self.populate(run, dry_run=dryrun, tenants=names)
        return output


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
    AciPopulateFabricJob,
    AciRetentionCleanupJob,
)
