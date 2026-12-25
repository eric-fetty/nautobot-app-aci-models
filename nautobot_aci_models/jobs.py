"""Nautobot Jobs that draft and deploy changes, read controllers, populate records, and clean up."""

from __future__ import annotations

from typing import Any

from django.db import transaction
from nautobot.apps.jobs import BooleanVar, DryRunVar, Job, MultiChoiceVar, ObjectVar, StringVar, register_jobs
from nautobot.dcim.models import Location
from nautobot.extras.models import Role
from nautobot.ipam.models import Namespace

from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import ChangeStatusChoices, SyncRunStatusChoices
from nautobot_aci_models.intent.canonical import parse_strict_json
from nautobot_aci_models.models import Change, Fabric, Source, SyncRun
from nautobot_aci_models.permissions import can_manage_source
from nautobot_aci_models.services.approvals import approval_obstacle
from nautobot_aci_models.services.core_mapping import AREA_SPECS, map_fabric, mapping_options
from nautobot_aci_models.services.deployer import deploy_change, is_current_request
from nautobot_aci_models.services.planner import draft_change
from nautobot_aci_models.services.population import (
    OUTCOMES,
    PopulationResult,
    populate_from_run,
    preview_first_run,
)
from nautobot_aci_models.services.reconciliation import (
    collect_source_snapshot,
    purge_expired_data,
    test_source_connection,
)
from nautobot_aci_models.services.source_fabric import SourceFabricError
from nautobot_aci_models.services.transport import TransportError, build_source_transport

WAITING_STATUSES = (ChangeStatusChoices.AWAITING_APPROVAL, ChangeStatusChoices.SCHEDULED)
# Large fabrics hold tens of thousands of objects; Nautobot's default limit is 5 minutes.
COLLECTION_SOFT_TIME_LIMIT = 2 * 60 * 60
COLLECTION_TIME_LIMIT = COLLECTION_SOFT_TIME_LIMIT + 5 * 60
# Names of new objects to log for each kind.
_NAMES = 50
_DEVICE_ROLES = {"content_types": "dcim.device"}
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

    def collect(self, source: Source, scope_key: str = "all", *, connect: bool = True) -> SyncRun:
        """Read the controller and store the snapshot."""
        self.logger.info("Reading %s. Nothing on the controller is changed.", source.name)
        try:
            run = collect_source_snapshot(
                source,
                build_source_transport(source),
                user=self.user,
                scope_key=scope_key,
                connect=connect,
                log=self.logger.info,
            )
        except SourceFabricError as exc:
            self.logger.error("%s", exc.message)
            raise
        SyncRun.objects.filter(pk=run.pk).update(job_result=self.job_result)
        if run.status == SyncRunStatusChoices.FAILED:
            self.fail("Collection failed (%s): %s", run.error_code, run.summary.get("error", ""))
        else:
            self.report_history(run.summary.get("history", {}))
            self.logger.info(
                "Read %d objects in %d pages (status: %s).",
                run.object_count,
                run.page_count,
                run.status,
                extra={"object": run},
            )
        return run

    def report_history(self, history: dict[str, Any]) -> None:
        """Log what changed on the fabric since the last read, and keep the history small."""
        if history.get("audit_error"):
            self.logger.warning(
                "The APIC audit log could not be read, so What Changed can't name people: %s", history["audit_error"]
            )
        total = history.get("audit_events", 0) + history.get("snapshot_events", 0)
        if total:
            self.logger.info("Recorded %d fabric events. See What Changed.", total)
        purge_expired_data()

    def populate(self, run: SyncRun, *, dry_run: bool, tenants: list[str] | None = None) -> dict[str, Any]:
        """Create and refresh discovered records, log the detail, and return the totals."""
        return self.report(
            populate_from_run(self.user, run, dry_run=dry_run, tenants=tenants, progress=self.logger.info)
        )

    def preview_first(self, source: Source, tenants: list[str]) -> dict[str, Any]:
        """Log what the first run of a source without a fabric would create, without saving a fabric or a run."""
        self.logger.info("Reading %s. Nothing on the controller is changed.", source.name)
        try:
            result = preview_first_run(
                self.user, source, build_source_transport(source), tenants=tenants, progress=self.logger.info
            )
        except TransportError as exc:
            self.fail("Preview failed (%s): %s", exc.code, exc.message)
            return {"run_id": None, "status": SyncRunStatusChoices.FAILED}
        return {"run_id": None, "status": SyncRunStatusChoices.COMPLETE, "population": self.report(result)}

    def report(self, result: PopulationResult) -> dict[str, Any]:
        """Log the outcome of a population or preview, and return the totals."""
        for outcome in OUTCOMES:
            counts = getattr(result, outcome)
            if counts:
                detail = ", ".join(f"{rtype} {count}" for rtype, count in sorted(counts.items()))
                self.logger.info("%s: %d (%s)", _OUTCOME_LABELS[outcome], sum(counts.values()), detail)
        if result.inventory:
            detail = ", ".join(f"{count} {name}" for name, count in sorted(result.inventory.items()))
            self.logger.info("Nautobot inventory: %s", detail)
        for finding in result.findings:
            self.logger.warning("%s", finding.message, extra={"grouping": finding.code})
        if result.dry_run:
            self.logger.info("Preview only: nothing was saved. Run again without Dry Run to save.")
        return {"dry_run": result.dry_run, **result.totals(), "findings": len(result.findings)}


class AciDraftChangeJob(Job):
    """Create a draft change from an ``intent-v1`` JSON document."""

    document_json = StringVar(label="Document", description="Design in nautobot-aci/intent/v1 JSON format.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Draft Change From Document"
        description = "Check a JSON design against Nautobot and create a draft change. No records are changed."
        has_sensitive_variables = False

    def run(self, *args: Any, document_json: str = "", **kwargs: Any) -> dict[str, Any]:
        """Create the draft with the current user's permissions."""
        del args, kwargs
        change, findings = draft_change(self.user, document=parse_strict_json(document_json))
        if change is None:
            for finding in findings:
                self.logger.error("%s: %s", finding.code, finding.message)
            self.fail("No draft was created, because the document has %d problem(s).", len(findings))
            return {"change_id": None, "findings": [f.to_dict() for f in findings]}
        self.logger.info("Created a draft: %s.", change.counts, extra={"object": change})
        return {"change_id": str(change.pk), "digest": change.digest, "counts": change.counts}


class AciDeployChangeJob(Job):
    """Send one reviewed change to its fabric, check the result, and update Nautobot."""

    change = ObjectVar(model=Change, description="Change to deploy. Compare it with the fabric on its page first.")
    digest = StringVar(
        label="Deployment digest", description="Shown under Technical Details. It proves which version was reviewed."
    )

    class Meta:
        """Meta attributes."""

        name = "ACI: Deploy Change"
        description = "Send a reviewed change to the APIC, read it back, and record the result."
        has_sensitive_variables = False
        soft_time_limit = 15 * 60
        time_limit = 20 * 60

    def _give_up(self, change: Change, status: str, reason: str) -> None:
        """Close the request this job belongs to, but never a later one for the same change."""
        with transaction.atomic():
            locked = Change.objects.select_for_update().get(pk=change.pk)
            if locked.status in WAITING_STATUSES and is_current_request(locked, self.job_result):
                locked.status, locked.result = status, {"error": redact_text(reason)}
                locked.save(update_fields=["status", "result", "last_updated"])

    def run(self, *args: Any, change: Change | None = None, digest: str = "", **kwargs: Any) -> dict[str, Any]:
        """Deploy the change with the permissions of the person who requested it."""
        del args, kwargs
        if change is None:
            raise ValueError("Change is required.")
        if not is_current_request(change, self.job_result):
            raise ValueError("This change was canceled or requested again since this job was queued.")
        obstacle = approval_obstacle(change, self.job_result)
        if obstacle:
            self._give_up(change, ChangeStatusChoices.DENIED, obstacle)
            raise PermissionError(obstacle)
        if change.status != ChangeStatusChoices.SCHEDULED:
            raise ValueError(f"This change is {change.get_status_display().lower()}. Deploy it from its own page.")
        try:
            change = deploy_change(
                self.user, change, digest=digest.strip(), job_result=self.job_result, log=self.logger.info
            )
        except Exception as exc:
            # Refused before anything was sent. Say so on the change instead of leaving it waiting.
            self._give_up(change, ChangeStatusChoices.FAILED, str(exc))
            raise
        output = {"change_id": str(change.pk), "status": change.status}
        for fault in change.result.get("faults", []):
            self.logger.warning("The APIC raised fault %s: %s", fault["code"], fault["message"])
        if change.status == ChangeStatusChoices.DEPLOYED:
            self.logger.info("Deployed and confirmed.", extra={"object": change})
        else:
            self.fail("%s: %s", change.get_status_display(), change.result.get("error", ""))
        return output


class AciTestSourceJob(Job):
    """Verify read-only connectivity and cluster identity for a configured Source."""

    source = ObjectVar(model=Source, description="Configured Discovery Source.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Test Read-Only Discovery Source"
        description = (
            "Authenticate read-only against a configured Source and verify cluster identity without importing. "
            "The first test of an APIC source also finds or creates its fabric."
        )
        has_sensitive_variables = False

    def run(self, *args: Any, source: Source | None = None, **kwargs: Any) -> dict[str, Any]:
        """Test source connection with RBAC enforcement."""
        del args, kwargs
        if source is None:
            raise ValueError("Source is required.")
        if not can_manage_source(self.user, source):
            raise PermissionError("User lacks change permission on Source or view permission on its root.")
        try:
            result = test_source_connection(
                source, build_source_transport(source), user=self.user, log=self.logger.info
            )
        except SourceFabricError as exc:
            self.logger.error("%s", exc.message)
            raise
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
            "Populate After Collection turned on. The first run of an APIC source also finds or creates its fabric."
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
        names = [name.strip() for name in (tenants or "").split(",") if name.strip()]
        if dryrun and source.awaits_fabric:
            return self.preview_first(source, names)
        run = self.collect(source, connect=not dryrun)
        output = {"run_id": str(run.pk), "status": run.status, "object_count": run.object_count}
        if run.status == SyncRunStatusChoices.FAILED:
            return output
        output["population"] = self.populate(run, dry_run=dryrun, tenants=names)
        return output


class AciMapFabricJob(Job):
    """Link a fabric to Nautobot's own objects, as the Mapping Checklist does."""

    fabric = ObjectVar(model=Fabric, description="Fabric to link.")
    areas = MultiChoiceVar(
        choices=[(spec.key, spec.title) for spec in AREA_SPECS],
        required=False,
        description="What to work on. Leave empty for everything.",
    )
    create = BooleanVar(
        default=False,
        label="Create Missing Objects",
        description="Also create Nautobot objects that don't exist yet. Without this, existing ones are only linked.",
    )
    vrf_namespace = ObjectVar(
        model=Namespace,
        required=False,
        label="Namespace For New VRFs",
        description="Not used for ACI tenants that have a namespace already. Without one, no VRF is created.",
    )
    namespace = ObjectVar(
        model=Namespace,
        required=False,
        label="Namespace For Other Addresses",
        description="For addresses whose VRF is not linked. The default is that of the discovery source.",
    )
    vlan_group_location = ObjectVar(
        model=Location,
        required=False,
        label="Location Of New VLAN Groups",
        query_params={"content_type": "ipam.vlangroup"},
    )
    device_location = ObjectVar(
        model=Location,
        required=False,
        label="Location Of New Devices",
        query_params={"content_type": "dcim.device"},
    )
    leaf_role = ObjectVar(model=Role, required=False, label="Role Of New Leaf Switches", query_params=_DEVICE_ROLES)
    spine_role = ObjectVar(model=Role, required=False, label="Role Of New Spine Switches", query_params=_DEVICE_ROLES)
    controller_role = ObjectVar(model=Role, required=False, label="Role Of New APICs", query_params=_DEVICE_ROLES)
    dryrun = DryRunVar(default=True, label="Dry Run", description="Report what would change without saving anything.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Link Fabric To Nautobot Objects"
        description = (
            "Link the switches, VRFs, VLANs, addresses and ports of a fabric to the Nautobot objects that match "
            "exactly, and create missing ones on request. Never overwrites or deletes anything."
        )
        has_sensitive_variables = False
        dryrun_default = True
        soft_time_limit = COLLECTION_SOFT_TIME_LIMIT
        time_limit = COLLECTION_TIME_LIMIT

    def run(  # pylint: disable=arguments-differ
        self,
        *,
        fabric: Fabric,
        areas: list[str] | None = None,
        create: bool = False,
        dryrun: bool = True,
        **choices: Any,
    ) -> dict[str, Any]:
        """Link the fabric with the current user's permissions."""
        chosen = {"areas": areas} if areas else {}
        options = mapping_options(fabric, create=create, **chosen, **choices)
        self.logger.info("Comparing %s with Nautobot.", fabric, extra={"object": fabric})
        result = map_fabric(self.user, fabric, options, dry_run=dryrun)
        for name, count in sorted(result.counts.items()):
            self.logger.info("%s: %d", name[:1].upper() + name[1:], count)
        for kind, names in result.created.items():
            self.logger.info("New %s: %s", kind, ", ".join(names[:_NAMES]) + (" ..." if len(names) > _NAMES else ""))
        for note in result.notes:
            self.logger.warning("%s", note)
        if not result.counts:
            self.logger.info("Nothing to change.")
        if dryrun:
            self.logger.info("Preview only: nothing was saved. Run again without Dry Run to save.")
        return {"dry_run": dryrun, "counts": dict(sorted(result.counts.items())), "left_out": len(result.notes)}


class AciRetentionCleanupJob(Job):
    """Purge superseded snapshots, closed findings, unused drafts, and expired endpoint samples."""

    dry_run = BooleanVar(default=False, description="Log retention configuration without deleting rows.")

    class Meta:
        """Meta attributes."""

        name = "ACI: Retention Cleanup"
        description = "Purge expired ACI snapshots, closed findings, unused drafts, and endpoint samples."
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
    AciDraftChangeJob,
    AciDeployChangeJob,
    AciTestSourceJob,
    AciCollectSourceJob,
    AciPopulateFabricJob,
    AciMapFabricJob,
    AciRetentionCleanupJob,
)
