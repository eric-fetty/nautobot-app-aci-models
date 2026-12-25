"""Discovery, observation, ownership, alias, and finding models."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from nautobot.apps.models import PrimaryModel

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.choices import (
    AdapterProfileChoices,
    CoreInventoryModeChoices,
    DriftStatusChoices,
    FindingSeverityChoices,
    RootKindChoices,
    SchedulePresetChoices,
    SyncRunStatusChoices,
)
from nautobot_aci_models.intent.canonical import canonical_json_bytes
from nautobot_aci_models.intent.codes import FindingCode
from nautobot_aci_models.models.base import ensure_exactly_one


class CoreAlias(PrimaryModel):
    """Portable alias mapping ``(root, core_model, alias) -> local Nautobot UUID``, or the decision to have none.

    Documents use aliases to refer to Nautobot objects. Discovery and the Mapping Checklist use them to remember which
    object somebody chose. An alias that starts with ``tenant:`` holds for a whole ACI tenant.
    """

    natural_key_field_names = ["pk"]

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="core_aliases",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="core_aliases",
        verbose_name="Orchestrator",
    )
    core_model = models.CharField(max_length=128, verbose_name="Core Model Label (app.model)")
    alias = models.CharField(max_length=255, verbose_name="Portable Alias")
    target_uuid = models.UUIDField(null=True, blank=True, verbose_name="Local Core Object UUID")
    not_needed = models.BooleanField(
        default=False,
        verbose_name="Not Needed",
        help_text="Nautobot should have no object for this, so the Mapping Checklist stops asking.",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["core_model", "alias"]
        verbose_name = "Core Object Alias"
        verbose_name_plural = "Core Object Aliases"
        constraints = [
            models.CheckConstraint(
                check=(
                    (models.Q(fabric__isnull=False) & models.Q(orchestrator__isnull=True))
                    | (models.Q(fabric__isnull=True) & models.Q(orchestrator__isnull=False))
                ),
                name="aci_alias_fab_xor_orch",
            ),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        root = self.fabric.key if self.fabric_id else (self.orchestrator.key if self.orchestrator_id else "?")
        return f"{root} / {self.core_model}:{self.alias}"

    def clean(self) -> None:
        """Enforce fabric XOR orchestrator and uniqueness within root."""
        ensure_exactly_one(
            {"fabric": self.fabric, "orchestrator": self.orchestrator},
            "CoreAlias must belong to exactly one Fabric or Orchestrator.",
        )
        qs = CoreAlias.objects.filter(
            fabric_id=self.fabric_id,
            orchestrator_id=self.orchestrator_id,
            core_model=self.core_model,
            alias=self.alias,
        ).exclude(pk=self.pk)
        if qs.exists():
            raise ValidationError("CoreAlias already exists for this root, core_model, and alias.")
        if self.not_needed and self.target_uuid:
            raise ValidationError({"not_needed": "Leave the object blank when none is needed."})
        super().clean()


class Source(PrimaryModel):
    """Administrator-configured read-only controller discovery source bound to one root and dataset set."""

    name = models.CharField(max_length=255, unique=True, verbose_name="Source Name")
    root_kind = models.CharField(
        max_length=20, choices=RootKindChoices, default=RootKindChoices.FABRIC, verbose_name="Root Kind"
    )
    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="sources",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="sources",
        verbose_name="Orchestrator",
    )
    adapter_profile = models.CharField(
        max_length=32,
        choices=AdapterProfileChoices,
        default=AdapterProfileChoices.APIC_6_1,
        verbose_name="Adapter Profile",
    )
    primary_integration = models.ForeignKey(
        to="extras.ExternalIntegration",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_primary_sources",
        verbose_name="Primary External Integration",
    )
    peer_integrations = models.ManyToManyField(
        to="extras.ExternalIntegration",
        blank=True,
        related_name="aci_peer_sources",
        verbose_name="HA Peer Integrations",
    )
    deploy_integration = models.ForeignKey(
        to="extras.ExternalIntegration",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_deploy_sources",
        verbose_name="Deployment Integration",
        help_text="Separate account that may change this fabric. Leave blank to keep the fabric read-only.",
    )
    expected_remote_identity = models.CharField(
        max_length=255, blank=True, default="", verbose_name="Expected Cluster / Controller Identity"
    )
    enabled_datasets = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Enabled Datasets",
        help_text='Leave as [] to read all configuration, or list datasets, such as ["inventory", "access", "ports"].',
    )
    active = models.BooleanField(default=True, verbose_name="Active")
    schedule_preset = models.CharField(
        max_length=16,
        choices=SchedulePresetChoices,
        default=SchedulePresetChoices.DISABLED,
        verbose_name="Collection Schedule",
    )
    auto_populate = models.BooleanField(
        default=False,
        verbose_name="Populate After Collection",
        help_text="Create and refresh discovered records after every complete collection. APIC sources only.",
    )
    core_inventory = models.CharField(
        max_length=16,
        choices=CoreInventoryModeChoices,
        default=CoreInventoryModeChoices.LINK,
        verbose_name="Nautobot Inventory",
        help_text=(
            "What population may do with Nautobot's own devices, interfaces, addresses, VRFs and VLANs. Existing "
            "values are never overwritten, and nothing is deleted. APIC sources only."
        ),
    )
    core_namespace = models.ForeignKey(
        to="ipam.Namespace",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_sources",
        verbose_name="IPAM Namespace",
        help_text="Where addresses belong when their VRF has no IPAM VRF. Without one, such addresses are skipped.",
    )
    leaf_role = models.ForeignKey(
        to="extras.Role",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_leaf_sources",
        verbose_name="Leaf Device Role",
        help_text="Role for leaf switches that population creates. Without one, leaves are only linked.",
    )
    spine_role = models.ForeignKey(
        to="extras.Role",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_spine_sources",
        verbose_name="Spine Device Role",
        help_text="Role for spine switches that population creates. Without one, spines are only linked.",
    )
    controller_role = models.ForeignKey(
        to="extras.Role",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_controller_sources",
        verbose_name="APIC Device Role",
        help_text="Role for APICs that population creates. Without one, APICs are only linked.",
    )
    device_location = models.ForeignKey(
        to="dcim.Location",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_sources",
        verbose_name="Device Location",
        help_text="Where population puts devices that it creates. A pod with exactly one location uses that instead.",
    )
    core_components = models.BooleanField(
        default=False,
        verbose_name="Include Hardware Components",
        help_text="Also record line cards, supervisors, power supplies, fans and optics as inventory items.",
    )
    last_success_at = models.DateTimeField(null=True, blank=True, verbose_name="Last Successful Collection (UTC)")
    last_tested_at = models.DateTimeField(null=True, blank=True, verbose_name="Last Connection Test (UTC)")
    last_verified_version = models.CharField(
        max_length=64, blank=True, default="", verbose_name="Last Verified Release"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["name"]
        verbose_name = "Discovery Source"
        verbose_name_plural = "Discovery Sources"

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.name} ({self.adapter_profile})"

    def get_root_object(self) -> Any:
        """Return the bound Fabric or Orchestrator instance, or ``None`` before the first connection."""
        return self.fabric or self.orchestrator

    @property
    def awaits_fabric(self) -> bool:
        """Return whether the first connection still has to find or create this source's fabric."""
        return (
            self.fabric_id is None
            and self.orchestrator_id is None
            and self.root_kind == RootKindChoices.FABRIC
            and self.adapter_profile in AdapterProfileChoices.APIC_PROFILES
        )

    def _clean_root(self) -> None:
        """Require a matching root, except from an APIC, which states its own fabric."""
        if self.awaits_fabric:
            if Ownership.objects.filter(source_id=self.pk).exists():
                raise ValidationError(
                    {"fabric": "This source already manages records of its fabric, so the fabric cannot be blank."}
                )
            return
        if self.root_kind == RootKindChoices.FABRIC and self.fabric is None and self.orchestrator is None:
            raise ValidationError({"fabric": "Choose a fabric. Only an APIC source can find or create its own."})
        chosen = ensure_exactly_one(
            {"fabric": self.fabric, "orchestrator": self.orchestrator},
            "Source must target exactly one Fabric or Orchestrator.",
        )
        if self.root_kind == RootKindChoices.FABRIC and chosen != "fabric":
            raise ValidationError({"fabric": "root_kind='Fabric' requires a Fabric reference."})
        if self.root_kind == RootKindChoices.ORCHESTRATOR and chosen != "orchestrator":
            raise ValidationError({"orchestrator": "root_kind='Orchestrator' requires an Orchestrator reference."})

    def _competitors(self) -> models.QuerySet:
        """Return the other active sources that read the same root, or the same controller when there is no root yet."""
        others = Source.objects.filter(active=True).exclude(pk=self.pk)
        if self.awaits_fabric:
            if self.primary_integration_id is None:
                return others.none()
            return others.filter(primary_integration_id=self.primary_integration_id)
        return others.filter(fabric_id=self.fabric_id, orchestrator_id=self.orchestrator_id)

    def clean(self) -> None:
        """Enforce root match and prohibit overlapping active sources for the same root and datasets."""
        self._clean_root()
        if self.deploy_integration_id and self.adapter_profile not in AdapterProfileChoices.APIC_PROFILES:
            raise ValidationError({"deploy_integration": "Changes can be deployed to APIC sources only."})
        if self.auto_populate and self.adapter_profile not in AdapterProfileChoices.APIC_PROFILES:
            raise ValidationError({"auto_populate": "Population is available for APIC sources only."})
        if self.adapter_profile not in AdapterProfileChoices.APIC_PROFILES:
            if self.core_inventory == CoreInventoryModeChoices.LINK:
                # The default for new sources, which means nothing for other products.
                self.core_inventory = CoreInventoryModeChoices.OFF
        if (
            self.core_inventory != CoreInventoryModeChoices.OFF
            and self.adapter_profile not in AdapterProfileChoices.APIC_PROFILES
        ):
            raise ValidationError({"core_inventory": "Nautobot inventory can be filled from APIC sources only."})
        # An unknown profile is reported against its own field by clean_fields().
        known_profile = self.adapter_profile in AdapterProfileChoices.values()
        supported = get_adapter(self.adapter_profile).datasets if known_profile else ()
        unknown = sorted({str(name) for name in self.enabled_datasets or []} - {"all", *supported})
        if unknown and known_profile:
            raise ValidationError(
                {"enabled_datasets": f"Unsupported dataset(s) {unknown}; choose from {sorted(supported)} or 'all'."}
            )
        if self.active:
            my_datasets = set(self.enabled_datasets or ["all"])
            for other in self._competitors():
                other_datasets = set(other.enabled_datasets or ["all"])
                if my_datasets & other_datasets or "all" in my_datasets or "all" in other_datasets:
                    raise ValidationError(
                        f"Active source '{other.name}' already covers overlapping datasets on this root (no competing discoverers)."
                    )
        super().clean()


class SyncRun(PrimaryModel):
    """Immutable audit and staging run record for a read-only controller collection."""

    natural_key_field_names = ["pk"]

    source = models.ForeignKey(
        to="nautobot_aci_models.Source",
        on_delete=models.PROTECT,
        related_name="runs",
        verbose_name="Discovery Source",
    )
    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="sync_runs",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="sync_runs",
        verbose_name="Orchestrator",
    )
    initiating_user = models.ForeignKey(
        to=settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_sync_runs",
        verbose_name="Initiating User",
    )
    job_result = models.ForeignKey(
        to="extras.JobResult",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="aci_sync_runs",
        verbose_name="Job Result",
    )
    request_id = models.UUIDField(null=True, blank=True, db_index=True, verbose_name="Client Request ID")
    scope_key = models.CharField(max_length=255, default="all", db_index=True, verbose_name="Collection Scope")
    datasets = models.JSONField(default=list, blank=True, verbose_name="Requested Datasets")
    collected_classes = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Classes Read",
        help_text="Object classes that the controller supports and this run read completely.",
    )
    status = models.CharField(
        max_length=16,
        choices=SyncRunStatusChoices,
        default=SyncRunStatusChoices.QUEUED,
        db_index=True,
        verbose_name="Run Status",
    )
    adapter_version = models.CharField(max_length=64, blank=True, default="", verbose_name="Adapter Profile Version")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="Started At (UTC)")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="Completed At (UTC)")
    page_count = models.PositiveIntegerField(default=0, verbose_name="Pages Read")
    object_count = models.PositiveIntegerField(default=0, verbose_name="Objects Observed")
    is_complete_baseline = models.BooleanField(default=False, db_index=True, verbose_name="Complete Baseline")
    error_code = models.CharField(max_length=64, blank=True, default="", verbose_name="Sanitized Error Code")
    summary = models.JSONField(default=dict, blank=True, verbose_name="Run Summary Counts")

    class Meta:
        """Meta attributes."""

        ordering = ["-created"]
        verbose_name = "Collection Sync Run"
        verbose_name_plural = "Collection Sync Runs"

    def __str__(self) -> str:
        """Return display representation."""
        started = self.started_at or self.created
        when = f"{timezone.localtime(started):%Y-%m-%d %H:%M}" if started else "not started"
        return f"{self.source.name}, {when}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Copy root FKs from Source."""
        if self.source_id:
            self.fabric_id = self.source.fabric_id
            self.orchestrator_id = self.source.orchestrator_id
        super().save(*args, **kwargs)


class Observation(PrimaryModel):
    """Sanitized normalized observation captured from a controller during a SyncRun."""

    run = models.ForeignKey(
        to="nautobot_aci_models.SyncRun",
        on_delete=models.CASCADE,
        related_name="observations",
        verbose_name="Sync Run",
    )
    source = models.ForeignKey(
        to="nautobot_aci_models.Source",
        on_delete=models.PROTECT,
        related_name="observations",
        verbose_name="Discovery Source",
    )
    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="observations",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="observations",
        verbose_name="Orchestrator",
    )
    vendor_class = models.CharField(max_length=128, db_index=True, verbose_name="Vendor Class / Resource")
    external_key = models.CharField(max_length=512, verbose_name="External DN / Immutable ID")
    external_key_digest = models.CharField(max_length=64, db_index=True, verbose_name="External Key Digest")
    parent_key = models.CharField(max_length=512, blank=True, default="", verbose_name="Parent External Key")
    resolved_intent_key = models.JSONField(null=True, blank=True, verbose_name="Resolved Intent Key")
    normalized_fields = models.JSONField(default=dict, blank=True, verbose_name="Allowlisted Normalized Fields")
    content_digest = models.CharField(max_length=64, db_index=True, verbose_name="Content Digest")
    drift_status = models.CharField(
        max_length=24,
        choices=DriftStatusChoices,
        default=DriftStatusChoices.UNKNOWN,
        db_index=True,
        verbose_name="Drift Status",
    )
    is_unknown_class = models.BooleanField(default=False, verbose_name="Unrecognized Vendor Class")

    class Meta:
        """Meta attributes."""

        ordering = ["vendor_class", "external_key"]
        verbose_name = "Controller Observation"
        verbose_name_plural = "Controller Observations"
        constraints = [
            models.UniqueConstraint(
                fields=["run", "source", "vendor_class", "external_key_digest"],
                name="aci_obs_run_src_cls_key_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.vendor_class}: {self.external_key}"


class Ownership(PrimaryModel):
    """Per-field reconciliation ownership and miss counter for a tracked/adopted intent object."""

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ownerships",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ownerships",
        verbose_name="Orchestrator",
    )
    model_label = models.CharField(max_length=128, db_index=True, verbose_name="Model Label")
    object_uuid = models.UUIDField(db_index=True, verbose_name="Object UUID")
    source = models.ForeignKey(
        to="nautobot_aci_models.Source",
        on_delete=models.PROTECT,
        related_name="ownerships",
        verbose_name="Owning Discovery Source",
    )
    external_key = models.CharField(max_length=512, verbose_name="External DN / ID")
    managed_fields = models.JSONField(default=list, blank=True, verbose_name="Managed Field Mask")
    baseline_digest = models.CharField(
        max_length=64, blank=True, default="", verbose_name="Last Approved Baseline Digest"
    )
    scope_key = models.CharField(max_length=255, default="all", verbose_name="Last Baseline Scope")
    consecutive_misses = models.PositiveSmallIntegerField(default=0, verbose_name="Consecutive Complete Misses")
    is_stale = models.BooleanField(default=False, db_index=True, verbose_name="Marked Stale")
    last_seen_at = models.DateTimeField(null=True, blank=True, verbose_name="Last Seen (UTC)")

    class Meta:
        """Meta attributes."""

        ordering = ["model_label", "external_key"]
        verbose_name = "Discovery Field Ownership"
        verbose_name_plural = "Discovery Field Ownerships"
        constraints = [
            models.UniqueConstraint(fields=["model_label", "object_uuid", "source"], name="aci_own_obj_src_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.model_label}({self.object_uuid}) <- {self.source.name}"


class Finding(PrimaryModel):
    """Persisted validation, capability, or drift diagnostic linked to a root and optional change or sync run."""

    natural_key_field_names = ["pk"]

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="findings",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="findings",
        verbose_name="Orchestrator",
    )
    change = models.ForeignKey(
        to="nautobot_aci_models.Change",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="findings",
        verbose_name="Change",
    )
    sync_run = models.ForeignKey(
        to="nautobot_aci_models.SyncRun",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="findings",
        verbose_name="Sync Run",
    )
    record_key = models.JSONField(null=True, blank=True, verbose_name="Typed Record Key")
    field_name = models.CharField(max_length=128, blank=True, default="", verbose_name="Field")
    code = models.CharField(max_length=64, db_index=True, verbose_name="Finding Code")
    severity = models.CharField(
        max_length=16,
        choices=FindingSeverityChoices,
        default=FindingSeverityChoices.WARNING,
        db_index=True,
        verbose_name="Severity",
    )
    message = models.TextField(verbose_name="Message")
    remediation = models.TextField(blank=True, default="", verbose_name="Remediation")
    desired_value = models.JSONField(null=True, blank=True, verbose_name="Sanitized Desired Value")
    observed_value = models.JSONField(null=True, blank=True, verbose_name="Sanitized Observed Value")
    resolved = models.BooleanField(default=False, db_index=True, verbose_name="Resolved")
    resolved_at = models.DateTimeField(null=True, blank=True, verbose_name="Resolved At (UTC)")

    class Meta:
        """Meta attributes."""

        ordering = ["-created"]
        verbose_name = "Validation / Drift Finding"
        verbose_name_plural = "Validation / Drift Findings"
        indexes = [
            models.Index(fields=["fabric", "severity", "resolved"], name="aci_fnd_fab_sev_res_idx"),
            models.Index(fields=["orchestrator", "severity", "resolved"], name="aci_fnd_orch_sev_res_idx"),
            models.Index(fields=["code", "resolved"], name="aci_fnd_code_res_idx"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"[{self.severity.upper()}] {self.code}: {self.message[:80]}"

    @classmethod
    def open_drift(cls, fabric_id: Any, record_keys: list[list[Any]]) -> list[Finding]:
        """Return the open drift on these records.

        Keys are compared here because MySQL never matches a JSON column with ``__in``.
        """
        wanted = {canonical_json_bytes(key) for key in record_keys}
        if not wanted:
            return []
        findings = cls.objects.filter(fabric_id=fabric_id, code=FindingCode.CONFIG_DRIFT, resolved=False)
        return [finding for finding in findings if canonical_json_bytes(finding.record_key) in wanted]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Record when the finding was resolved, which starts its retention period."""
        if not self.resolved:
            self.resolved_at = None
        elif self.resolved_at is None:
            self.resolved_at = timezone.now()
        super().save(*args, **kwargs)
