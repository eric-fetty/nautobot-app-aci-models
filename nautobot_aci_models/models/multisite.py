"""T11-T14 Distributed fabrics (Multi-Pod, Remote Leaf, IPN/ISN), Multi-Site Orchestrator, Cloud, and External Domains."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from nautobot_aci_models.choices import (
    AddressFamilyChoices,
    CloudProviderChoices,
    ExternalDomainKindChoices,
    OrchestratorKindChoices,
    PlacementStatusChoices,
    RealizationRoleChoices,
    RemoteForwardingChoices,
    SiteKindChoices,
    SiteRoutingChoices,
    TemplateFamilyChoices,
    TemplateModeChoices,
    TepAddressKindChoices,
    TepPoolKindChoices,
    TransportKindChoices,
)
from nautobot_aci_models.intent.graph import detect_graph_cycles
from nautobot_aci_models.models.base import (
    AciFabricScopedModel,
    AciIntentModel,
    AciOrchestratorScopedModel,
    AciRootModel,
    clean_aci_name,
    clean_ip_address,
    clean_ip_interface,
    clean_slug_key,
    clean_strict_prefix,
    ensure_exactly_one,
    ensure_same_fabric,
    ensure_same_orchestrator,
)


class RemoteLocation(AciFabricScopedModel):
    """Remote Leaf physical location paired with a logical parent Pod (never creates an artificial Pod)."""

    intent_type = "RemoteLocation"

    key = models.CharField(max_length=63, verbose_name="Remote Location Key")
    name = models.CharField(max_length=255, verbose_name="Remote Location Name")
    parent_pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        related_name="remote_locations",
        verbose_name="Logical Parent Pod",
    )
    location = models.ForeignKey(
        to="dcim.Location",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_remote_locations",
        verbose_name="DCIM Location",
    )
    forwarding_mode = models.CharField(
        max_length=16,
        choices=RemoteForwardingChoices,
        default=RemoteForwardingChoices.DIRECT,
        verbose_name="Forwarding Mode",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "key"]
        verbose_name = "Remote Leaf Location"
        verbose_name_plural = "Remote Leaf Locations"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "key"], name="aci_rloc_fab_key_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_rloc_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / Remote:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from parent pod."""
        if self.parent_pod_id:
            self.fabric_id = self.parent_pod.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RemoteLocation key."""
        return ["RemoteLocation", ["Fabric", self.fabric.key], self.key]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate slug key and name."""
        if self.key is not None:
            self.key = clean_slug_key(self.key, "key")
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class ResiliencyGroup(AciFabricScopedModel):
    """Remote Leaf resiliency group (separate from vPC ProtectionGroup)."""

    intent_type = "ResiliencyGroup"

    name = models.CharField(max_length=255, verbose_name="Resiliency Group Name")
    remote_location = models.ForeignKey(
        to="nautobot_aci_models.RemoteLocation",
        on_delete=models.PROTECT,
        related_name="resiliency_groups",
        verbose_name="Remote Location",
    )
    members = models.ManyToManyField(
        to="nautobot_aci_models.FabricNode",
        blank=True,
        related_name="resiliency_groups",
        verbose_name="Remote Leaf Members",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "name"]
        verbose_name = "Remote Leaf Resiliency Group"
        verbose_name_plural = "Remote Leaf Resiliency Groups"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_rgrp_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / Resiliency:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from remote location."""
        if self.remote_location_id:
            self.fabric_id = self.remote_location.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ResiliencyGroup key."""
        return ["ResiliencyGroup", ["Fabric", self.fabric.key], self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class Orchestrator(AciRootModel):
    """Multi-Site orchestrator root (Cisco NDO or Unified Nexus Dashboard)."""

    intent_type = "Orchestrator"

    key = models.CharField(max_length=63, unique=True, verbose_name="Orchestrator Key")
    display_name = models.CharField(max_length=255, verbose_name="Display Name")
    manager = models.CharField(
        max_length=16,
        choices=OrchestratorKindChoices,
        default=OrchestratorKindChoices.NDO,
        verbose_name="Manager Product",
    )
    version = models.CharField(max_length=64, blank=True, default="", verbose_name="Orchestrator Version")
    controller = models.ForeignKey(
        to="dcim.Controller",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_orchestrators",
        verbose_name="Nautobot Controller",
    )
    integration = models.ForeignKey(
        to="extras.ExternalIntegration",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_orchestrators",
        verbose_name="External Integration",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["key"]
        verbose_name = "Multi-Site Orchestrator (NDO / ND)"
        verbose_name_plural = "Multi-Site Orchestrators (NDO / ND)"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_orch_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.display_name} ({self.manager.upper()}:{self.key})"

    def get_intent_key(self) -> list[Any]:
        """Return canonical Orchestrator key."""
        return ["Orchestrator", self.key]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate slug key and display name."""
        if self.key is not None:
            self.key = clean_slug_key(self.key, "key")
        if self.display_name is not None:
            self.display_name = clean_aci_name(self.display_name, "display_name")
        super().clean_fields(exclude=exclude)


class CloudSite(AciOrchestratorScopedModel):
    """Cloud Network Controller / public cloud site without fabricated physical pods or switches."""

    intent_type = "CloudSite"

    key = models.CharField(max_length=63, verbose_name="Cloud Site Key")
    provider = models.CharField(
        max_length=16, choices=CloudProviderChoices, default=CloudProviderChoices.AWS, verbose_name="Cloud Provider"
    )
    account_ref = models.CharField(max_length=255, blank=True, default="", verbose_name="Cloud Account Identifier")
    cloud_account = models.ForeignKey(
        to="cloud.CloudAccount",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_cloud_sites",
        verbose_name="Nautobot Cloud Account",
    )
    controller = models.ForeignKey(
        to="dcim.Controller",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_cloud_sites",
        verbose_name="Cloud Network Controller",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "key"]
        verbose_name = "Cloud Site"
        verbose_name_plural = "Cloud Sites"
        constraints = [
            models.UniqueConstraint(fields=["orchestrator", "key"], name="aci_csite_orch_key_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_csite_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.orchestrator.key} / Cloud:{self.key} ({self.provider})"

    def get_intent_key(self) -> list[Any]:
        """Return canonical CloudSite key."""
        return ["CloudSite", ["Orchestrator", self.orchestrator.key], self.key]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate slug key."""
        if self.key is not None:
            self.key = clean_slug_key(self.key, "key")
        super().clean_fields(exclude=exclude)


class CloudMapping(AciOrchestratorScopedModel):
    """Region/network/policy association inside a CloudSite (provider translation is inventory-only)."""

    intent_type = "CloudMapping"

    cloud_site = models.ForeignKey(
        to="nautobot_aci_models.CloudSite",
        on_delete=models.PROTECT,
        related_name="mappings",
        verbose_name="Cloud Site",
    )
    region = models.CharField(max_length=128, verbose_name="Cloud Region")
    network_key = models.CharField(max_length=255, verbose_name="Cloud Network Key")
    cloud_network = models.ForeignKey(
        to="cloud.CloudNetwork",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_cloud_mappings",
        verbose_name="Nautobot Cloud Network",
    )
    context_ref = models.CharField(max_length=255, blank=True, default="", verbose_name="Context Reference")
    policy_refs = models.JSONField(default=list, blank=True, verbose_name="Policy References")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "cloud_site__key", "region", "network_key"]
        verbose_name = "Cloud Network Mapping"
        verbose_name_plural = "Cloud Network Mappings"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_cmap2_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.cloud_site} / {self.region} / {self.network_key}"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator from cloud_site."""
        if self.cloud_site_id:
            self.orchestrator_id = self.cloud_site.orchestrator_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical CloudMapping key."""
        return ["CloudMapping", self.cloud_site.get_intent_key(), self.region, self.network_key]


class ExternalDomain(AciFabricScopedModel):
    """Explicit external domain handoff (EVPN BGW, GOLF, SD-Access, SR-MPLS, legacy DCI); inventory-only outside ACI."""

    intent_type = "ExternalDomain"

    key = models.CharField(max_length=63, verbose_name="External Domain Key")
    kind = models.CharField(
        max_length=20,
        choices=ExternalDomainKindChoices,
        default=ExternalDomainKindChoices.VXLAN_EVPN,
        verbose_name="External Domain Kind",
    )
    controller = models.ForeignKey(
        to="dcim.Controller",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_external_domains",
        verbose_name="External Controller",
    )
    external_identifier = models.CharField(max_length=255, verbose_name="External Domain Identifier")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "key"]
        verbose_name = "External Handoff Domain"
        verbose_name_plural = "External Handoff Domains"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "key"], name="aci_edom_fab_key_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_edom_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / ExtDomain:{self.key} ({self.kind})"

    def get_intent_key(self) -> list[Any]:
        """Return canonical ExternalDomain key."""
        return ["ExternalDomain", ["Fabric", self.fabric.key], self.key]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate slug key and external identifier."""
        if self.key is not None:
            self.key = clean_slug_key(self.key, "key")
        if self.external_identifier is not None:
            self.external_identifier = clean_aci_name(self.external_identifier, "external_identifier")
        super().clean_fields(exclude=exclude)


class Handoff(AciFabricScopedModel):
    """Explicit routing/VNI/SGT handoff link between an ACI Fabric and an ExternalDomain."""

    intent_type = "Handoff"

    external_domain = models.ForeignKey(
        to="nautobot_aci_models.ExternalDomain",
        on_delete=models.PROTECT,
        related_name="handoffs",
        verbose_name="External Domain",
    )
    name = models.CharField(max_length=255, verbose_name="Handoff Name")
    border_nodes = models.ManyToManyField(
        to="nautobot_aci_models.FabricNode",
        blank=True,
        related_name="external_handoffs",
        verbose_name="Border Nodes",
    )
    l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="external_handoffs",
        verbose_name="L3Out",
    )
    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="external_handoffs",
        verbose_name="VRF (Context)",
    )
    bridge_domain = models.ForeignKey(
        to="nautobot_aci_models.BridgeDomain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="external_handoffs",
        verbose_name="Bridge Domain (BD)",
    )
    vni = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(16777215)], verbose_name="VNI"
    )
    route_targets = models.JSONField(default=list, blank=True, verbose_name="Route Targets")
    external_mappings = models.JSONField(default=dict, blank=True, verbose_name="External VN / SGT Mappings")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "external_domain__key", "name"]
        verbose_name = "External Domain Handoff"
        verbose_name_plural = "External Domain Handoffs"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_hndf_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.external_domain} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from external_domain."""
        if self.external_domain_id:
            self.fabric_id = self.external_domain.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical Handoff key."""
        return ["Handoff", ["Fabric", self.fabric.key], self.external_domain.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate same fabric for optional L3Out, Context, and BD references."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.l3out, "l3out")
        ensure_same_fabric(self.fabric_id, self.context, "context")
        ensure_same_fabric(self.fabric_id, self.bridge_domain, "bridge_domain")
        super().clean()


class Site(AciOrchestratorScopedModel):
    """Site registered under an Orchestrator (backing exactly one ACI Fabric, CloudSite, or ExternalDomain)."""

    intent_type = "Site"

    key = models.CharField(max_length=63, verbose_name="Site Key")
    display_name = models.CharField(max_length=255, verbose_name="Site Display Name")
    external_id = models.CharField(max_length=128, blank=True, default="", verbose_name="Orchestrator External Site ID")
    site_number = models.PositiveIntegerField(null=True, blank=True, verbose_name="Numeric Site ID")
    connectivity_enabled = models.BooleanField(default=False, verbose_name="Multi-Site Connectivity Enabled")
    kind = models.CharField(
        max_length=16, choices=SiteKindChoices, default=SiteKindChoices.ACI, verbose_name="Site Kind"
    )
    fabric = models.OneToOneField(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="orchestrator_site",
        verbose_name="ACI Fabric",
    )
    cloud_site = models.OneToOneField(
        to="nautobot_aci_models.CloudSite",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="orchestrator_site",
        verbose_name="Cloud Site",
    )
    external_domain = models.OneToOneField(
        to="nautobot_aci_models.ExternalDomain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="orchestrator_site",
        verbose_name="External Domain",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "key"]
        verbose_name = "Orchestrator Site"
        verbose_name_plural = "Orchestrator Sites"
        constraints = [
            models.UniqueConstraint(fields=["orchestrator", "key"], name="aci_site_orch_key_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_site_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.orchestrator.key} / Site:{self.display_name} ({self.key})"

    def get_intent_key(self) -> list[Any]:
        """Return canonical Site key."""
        return ["Site", ["Orchestrator", self.orchestrator.key], self.key]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate slug key and display name."""
        if self.key is not None:
            self.key = clean_slug_key(self.key, "key")
        if self.display_name is not None:
            self.display_name = clean_aci_name(self.display_name, "display_name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce exactly one target matching kind; OneToOne prevents a second active orchestrator writer for a fabric."""
        chosen = ensure_exactly_one(
            {"fabric": self.fabric, "cloud_site": self.cloud_site, "external_domain": self.external_domain},
            "Site must reference exactly one Fabric, CloudSite, or ExternalDomain.",
        )
        expected = {
            SiteKindChoices.ACI: "fabric",
            SiteKindChoices.CLOUD: "cloud_site",
            SiteKindChoices.EXTERNAL: "external_domain",
        }[self.kind]
        if chosen != expected:
            raise ValidationError({"kind": f"Site kind '{self.kind}' requires '{expected}' to be set."})
        if self.cloud_site_id:
            ensure_same_orchestrator(self.orchestrator_id, self.cloud_site, "cloud_site")
        super().clean()


class TepPool(AciIntentModel):
    """TEP pool owned by exactly one Pod, RemoteLocation, or Site."""

    intent_type = "TepPool"

    pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_pools",
        verbose_name="Pod",
    )
    remote_location = models.ForeignKey(
        to="nautobot_aci_models.RemoteLocation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_pools",
        verbose_name="Remote Location",
    )
    site = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_pools",
        verbose_name="Orchestrator Site",
    )
    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_pools",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_pools",
        verbose_name="Orchestrator",
    )
    kind = models.CharField(
        max_length=24, choices=TepPoolKindChoices, default=TepPoolKindChoices.INTERNAL, verbose_name="TEP Pool Kind"
    )
    cidr = models.CharField(max_length=64, verbose_name="TEP Pool CIDR")
    prefix_obj = models.ForeignKey(
        to="ipam.Prefix",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_tep_pools",
        verbose_name="IPAM Prefix",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["kind", "cidr"]
        verbose_name = "TEP Pool"
        verbose_name_plural = "TEP Pools"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_tpool_key_digest_uniq"),
        ]

    @property
    def owner(self) -> Any:
        """Return owning Pod, RemoteLocation, or Site."""
        return self.pod or self.remote_location or self.site

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.owner} [{self.kind}] {self.cidr}"

    def sync_derived_scope(self) -> None:
        """Derive fabric or orchestrator from owner."""
        if self.pod_id:
            self.fabric_id = self.pod.fabric_id
            self.orchestrator_id = None
        elif self.remote_location_id:
            self.fabric_id = self.remote_location.fabric_id
            self.orchestrator_id = None
        elif self.site_id:
            self.orchestrator_id = self.site.orchestrator_id
            self.fabric_id = self.site.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical TepPool key."""
        return ["TepPool", self.owner.get_intent_key(), self.kind, self.cidr]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize strict CIDR."""
        if self.cidr:
            self.cidr = clean_strict_prefix(self.cidr, "cidr")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce exactly one owner."""
        ensure_exactly_one(
            {"pod": self.pod, "remote_location": self.remote_location, "site": self.site},
            "TepPool must belong to exactly one Pod, RemoteLocation, or Site.",
        )
        self.sync_derived_scope()
        super().clean()


class TepAddress(AciIntentModel):
    """Specific TEP or EVPN router address owned by exactly one Pod, RemoteLocation, or Site."""

    intent_type = "TepAddress"

    pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_addresses",
        verbose_name="Pod",
    )
    remote_location = models.ForeignKey(
        to="nautobot_aci_models.RemoteLocation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_addresses",
        verbose_name="Remote Location",
    )
    site = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_addresses",
        verbose_name="Orchestrator Site",
    )
    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_addresses",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tep_addresses",
        verbose_name="Orchestrator",
    )
    kind = models.CharField(
        max_length=24,
        choices=TepAddressKindChoices,
        default=TepAddressKindChoices.POD_UNICAST,
        verbose_name="TEP Address Kind",
    )
    address = models.CharField(max_length=64, verbose_name="TEP IP Address")
    ip_address = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_tep_addresses",
        verbose_name="IPAM IP Address",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["kind", "address"]
        verbose_name = "TEP Address"
        verbose_name_plural = "TEP Addresses"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_taddr_key_digest_uniq"),
        ]

    @property
    def owner(self) -> Any:
        """Return owning Pod, RemoteLocation, or Site."""
        return self.pod or self.remote_location or self.site

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.owner} [{self.kind}] {self.address}"

    def sync_derived_scope(self) -> None:
        """Derive fabric or orchestrator from owner."""
        if self.pod_id:
            self.fabric_id = self.pod.fabric_id
            self.orchestrator_id = None
        elif self.remote_location_id:
            self.fabric_id = self.remote_location.fabric_id
            self.orchestrator_id = None
        elif self.site_id:
            self.orchestrator_id = self.site.orchestrator_id
            self.fabric_id = self.site.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical TepAddress key."""
        return ["TepAddress", self.owner.get_intent_key(), self.kind, self.address]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize IP address."""
        if self.address:
            self.address = clean_ip_address(self.address, "address")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce exactly one owner."""
        ensure_exactly_one(
            {"pod": self.pod, "remote_location": self.remote_location, "site": self.site},
            "TepAddress must belong to exactly one Pod, RemoteLocation, or Site.",
        )
        self.sync_derived_scope()
        super().clean()


class Transport(AciIntentModel):
    """Inter-Pod (IPN / Back-to-Back / Remote) or Inter-Site (ISN) transport network."""

    intent_type = "Transport"

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transports",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transports",
        verbose_name="Orchestrator",
    )
    name = models.CharField(max_length=255, verbose_name="Transport Name")
    kind = models.CharField(max_length=20, choices=TransportKindChoices, verbose_name="Transport Kind")
    mtu = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1500), MaxValueValidator(9216)],
        verbose_name="Transport MTU",
    )
    routing_protocol = models.CharField(max_length=32, blank=True, default="", verbose_name="Underlay Routing Protocol")
    multicast_mode = models.CharField(max_length=32, blank=True, default="", verbose_name="Transport Multicast Mode")
    rp_addresses = models.JSONField(default=list, blank=True, verbose_name="Transport RP Addresses")
    relay_destinations = models.JSONField(default=list, blank=True, verbose_name="DHCP Relay Destinations")
    circuit = models.ForeignKey(
        to="circuits.Circuit",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_transports",
        verbose_name="Circuit",
    )
    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transports",
        verbose_name="Routing Context",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["kind", "name"]
        verbose_name = "Inter-Pod / Inter-Site Transport"
        verbose_name_plural = "Inter-Pod / Inter-Site Transports"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_trns_key_digest_uniq"),
            models.CheckConstraint(
                check=(
                    (models.Q(fabric__isnull=False) & models.Q(orchestrator__isnull=True))
                    | (models.Q(fabric__isnull=True) & models.Q(orchestrator__isnull=False))
                ),
                name="aci_trns_fab_xor_orch",
            ),
        ]

    @property
    def scope_root(self) -> Any:
        """Return owning Fabric or Orchestrator."""
        return self.fabric or self.orchestrator

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.scope_root} / {self.kind}:{self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical Transport key."""
        return ["Transport", self.scope_root.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce Fabric scope for IPN/B2B/Remote and Orchestrator scope for ISN."""
        chosen = ensure_exactly_one(
            {"fabric": self.fabric, "orchestrator": self.orchestrator},
            "Transport must belong to exactly one Fabric or Orchestrator.",
        )
        if self.kind == TransportKindChoices.ISN and chosen != "orchestrator":
            raise ValidationError({"orchestrator": "ISN Transport must be scoped to an Orchestrator."})
        if self.kind != TransportKindChoices.ISN and chosen != "fabric":
            raise ValidationError({"fabric": f"Transport kind '{self.kind}' must be scoped to a Fabric."})
        super().clean()


class TransportEnd(AciIntentModel):
    """Spine/node physical termination into an IPN, Back-to-Back, Remote, or ISN Transport."""

    intent_type = "TransportEnd"

    transport = models.ForeignKey(
        to="nautobot_aci_models.Transport",
        on_delete=models.PROTECT,
        related_name="endpoints",
        verbose_name="Transport",
    )
    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        related_name="transport_ends",
        verbose_name="Fabric",
    )
    node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="transport_ends",
        verbose_name="Fabric Node",
    )
    port = models.CharField(max_length=64, verbose_name="Port Coordinates")
    encap_vid = models.PositiveSmallIntegerField(
        default=4, validators=[MinValueValidator(0), MaxValueValidator(4094)], verbose_name="Encapsulation VLAN ID"
    )
    local_ip = models.CharField(max_length=64, blank=True, default="", verbose_name="Local IP / Prefix")
    peer_ip = models.CharField(max_length=64, blank=True, default="", verbose_name="Peer IP Address")
    interface = models.ForeignKey(
        to="dcim.Interface",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_transport_ends",
        verbose_name="DCIM Interface",
    )
    infra_l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transport_ends",
        verbose_name="Infrastructure L3Out",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["transport__name", "node__node_id", "port"]
        verbose_name = "Transport Endpoint"
        verbose_name_plural = "Transport Endpoints"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_tend_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.transport} / Node {self.node.node_id} {self.port}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from node."""
        if self.node_id:
            self.fabric_id = self.node.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical TransportEnd key."""
        return ["TransportEnd", self.transport.get_intent_key(), self.node.get_intent_key(), self.port, self.encap_vid]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize IP fields."""
        if self.local_ip:
            self.local_ip = clean_ip_interface(self.local_ip, "local_ip")
        if self.peer_ip:
            self.peer_ip = clean_ip_address(self.peer_ip, "peer_ip")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate endpoint fabric membership (fabric transport matches node; ISN matches participating site)."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.infra_l3out, "infra_l3out")
        if self.transport_id:
            if self.transport.fabric_id and self.transport.fabric_id != self.fabric_id:
                raise ValidationError({"node": "Endpoint node must belong to the Transport's Fabric."})
            if self.transport.orchestrator_id:
                if not Site.objects.filter(
                    orchestrator_id=self.transport.orchestrator_id, fabric_id=self.fabric_id
                ).exists():
                    raise ValidationError(
                        {"node": "ISN TransportEnd node must belong to a Site registered in the Orchestrator."}
                    )
        super().clean()


class OverlayPeer(AciIntentModel):
    """Underlay/EVPN/Route-Reflector peering over a Transport."""

    intent_type = "OverlayPeer"

    transport = models.ForeignKey(
        to="nautobot_aci_models.Transport",
        on_delete=models.PROTECT,
        related_name="overlay_peers",
        verbose_name="Transport",
    )
    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        related_name="overlay_peers",
        verbose_name="Fabric",
    )
    local_node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="overlay_peers",
        verbose_name="Local Fabric Node",
    )
    remote_address = models.CharField(max_length=64, verbose_name="Remote Peer IP")
    af = models.CharField(
        max_length=16, choices=AddressFamilyChoices, default=AddressFamilyChoices.IPV4, verbose_name="Address Family"
    )
    remote_asn = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4294967295)],
        verbose_name="Remote ASN",
    )
    ospf_area = models.CharField(max_length=64, blank=True, default="", verbose_name="OSPF Area")
    is_route_reflector = models.BooleanField(default=False, verbose_name="Route Reflector")
    is_evpn_speaker = models.BooleanField(default=False, verbose_name="EVPN Speaker")

    class Meta:
        """Meta attributes."""

        ordering = ["transport__name", "local_node__node_id", "remote_address"]
        verbose_name = "Overlay / Underlay Peer"
        verbose_name_plural = "Overlay / Underlay Peers"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_opeer_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.transport} / Node {self.local_node.node_id} -> {self.remote_address}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from local_node."""
        if self.local_node_id:
            self.fabric_id = self.local_node.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical OverlayPeer key."""
        return [
            "OverlayPeer",
            self.transport.get_intent_key(),
            self.local_node.get_intent_key(),
            self.remote_address,
            self.af,
        ]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize remote address."""
        if self.remote_address:
            self.remote_address = clean_ip_address(self.remote_address, "remote_address")
        super().clean_fields(exclude=exclude)


class SiteConnection(AciOrchestratorScopedModel):
    """Explicit inter-site connectivity edge between two Sites (ordered pair, never implicit full mesh)."""

    intent_type = "SiteConnection"

    site_a = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        related_name="connections_a",
        verbose_name="Site A",
    )
    site_b = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        related_name="connections_b",
        verbose_name="Site B",
    )
    transport = models.ForeignKey(
        to="nautobot_aci_models.Transport",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="site_connections",
        verbose_name="ISN Transport",
    )
    routing = models.CharField(
        max_length=16, choices=SiteRoutingChoices, default=SiteRoutingChoices.EVPN, verbose_name="Inter-Site Routing"
    )
    readiness = models.CharField(max_length=32, default="planned", verbose_name="Readiness")
    source_evidence = models.CharField(max_length=255, blank=True, default="", verbose_name="Evidence Reference")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "site_a__key", "site_b__key"]
        verbose_name = "Site Connection"
        verbose_name_plural = "Site Connections"
        constraints = [
            models.UniqueConstraint(fields=["orchestrator", "site_a", "site_b"], name="aci_sconn_pair_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_sconn_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.orchestrator.key}: {self.site_a.key} <-> {self.site_b.key} ({self.routing})"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator and order site pair canonically."""
        if self.site_a_id:
            self.orchestrator_id = self.site_a.orchestrator_id
        if self.site_a_id and self.site_b_id and self.site_a.key > self.site_b.key:
            self.site_a, self.site_b = self.site_b, self.site_a

    def get_intent_key(self) -> list[Any]:
        """Return canonical SiteConnection key."""
        return [
            "SiteConnection",
            ["Orchestrator", self.orchestrator.key],
            self.site_a.get_intent_key(),
            self.site_b.get_intent_key(),
        ]

    def clean(self) -> None:
        """Reject self-connections and cross-orchestrator sites."""
        self.sync_derived_scope()
        ensure_same_orchestrator(self.orchestrator_id, self.site_b, "site_b")
        ensure_same_orchestrator(self.orchestrator_id, self.transport, "transport")
        if self.site_a_id == self.site_b_id:
            raise ValidationError("SiteConnection requires two distinct Sites.")
        super().clean()


class OrchestratedTenant(AciOrchestratorScopedModel):
    """Multi-Site tenant identity mapped explicitly onto participating Sites."""

    intent_type = "OrchestratedTenant"

    key = models.CharField(max_length=63, verbose_name="Orchestrated Tenant Key")
    policy_name = models.CharField(max_length=255, verbose_name="Policy Tenant Name")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "key"]
        verbose_name = "Orchestrated Tenant"
        verbose_name_plural = "Orchestrated Tenants"
        constraints = [
            models.UniqueConstraint(fields=["orchestrator", "key"], name="aci_oten_orch_key_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_oten_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.orchestrator.key} / Tenant:{self.policy_name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical OrchestratedTenant key."""
        return ["OrchestratedTenant", ["Orchestrator", self.orchestrator.key], self.key]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate slug key and policy name."""
        if self.key is not None:
            self.key = clean_slug_key(self.key, "key")
        if self.policy_name is not None:
            self.policy_name = clean_aci_name(self.policy_name, "policy_name")
        super().clean_fields(exclude=exclude)


class TenantPlacement(AciOrchestratorScopedModel):
    """Explicit placement of an OrchestratedTenant onto a Site (prerequisite for application template placement)."""

    intent_type = "TenantPlacement"

    orchestrated_tenant = models.ForeignKey(
        to="nautobot_aci_models.OrchestratedTenant",
        on_delete=models.PROTECT,
        related_name="placements",
        verbose_name="Orchestrated Tenant",
    )
    site = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        related_name="tenant_placements",
        verbose_name="Site",
    )
    local_tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="orchestrated_placements",
        verbose_name="Site-Local ACI Tenant",
    )
    cloud_mapping = models.ForeignKey(
        to="nautobot_aci_models.CloudMapping",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tenant_placements",
        verbose_name="Cloud Mapping",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "orchestrated_tenant__key", "site__key"]
        verbose_name = "Tenant Site Placement"
        verbose_name_plural = "Tenant Site Placements"
        constraints = [
            models.UniqueConstraint(fields=["orchestrated_tenant", "site"], name="aci_tplc_oten_site_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_tplc_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.orchestrated_tenant} -> {self.site.key}"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator from orchestrated_tenant."""
        if self.orchestrated_tenant_id:
            self.orchestrator_id = self.orchestrated_tenant.orchestrator_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical TenantPlacement key."""
        return ["TenantPlacement", self.orchestrated_tenant.get_intent_key(), self.site.get_intent_key()]

    def clean(self) -> None:
        """Validate same orchestrator and site fabric match for local_tenant."""
        self.sync_derived_scope()
        ensure_same_orchestrator(self.orchestrator_id, self.site, "site")
        if self.local_tenant_id and self.site_id and self.site.fabric_id:
            if self.local_tenant.fabric_id != self.site.fabric_id:
                raise ValidationError({"local_tenant": "Site-local AciTenant must belong to the Site's Fabric."})
        super().clean()


class Schema(AciOrchestratorScopedModel):
    """NDO / ND Application Schema grouping application templates."""

    intent_type = "Schema"

    name = models.CharField(max_length=255, verbose_name="Schema Name")
    external_id = models.CharField(max_length=128, blank=True, default="", verbose_name="External Schema ID")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "name"]
        verbose_name = "Orchestrator Schema"
        verbose_name_plural = "Orchestrator Schemas"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_schm_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.orchestrator.key} / Schema:{self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical Schema key."""
        return ["Schema", ["Orchestrator", self.orchestrator.key], self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class Template(AciOrchestratorScopedModel):
    """NDO / ND Template (application templates require Schema + OrchestratedTenant; other families do not)."""

    intent_type = "Template"

    family = models.CharField(
        max_length=24,
        choices=TemplateFamilyChoices,
        default=TemplateFamilyChoices.APPLICATION,
        verbose_name="Template Family",
    )
    schema = models.ForeignKey(
        to="nautobot_aci_models.Schema",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="templates",
        verbose_name="Schema",
    )
    orchestrated_tenant = models.ForeignKey(
        to="nautobot_aci_models.OrchestratedTenant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="templates",
        verbose_name="Orchestrated Tenant",
    )
    scope_key = models.CharField(max_length=255, editable=False, default="", verbose_name="Template Scope Key")
    name = models.CharField(max_length=255, verbose_name="Template Name")
    mode = models.CharField(
        max_length=20,
        choices=TemplateModeChoices,
        default=TemplateModeChoices.MULTI_FABRIC,
        verbose_name="Distribution Mode",
    )
    revision = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)], verbose_name="Revision")
    external_id = models.CharField(max_length=128, blank=True, default="", verbose_name="External Template ID")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "scope_key", "name"]
        verbose_name = "Orchestrator Template"
        verbose_name_plural = "Orchestrator Templates"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_tmpl_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.orchestrator.key} / {self.scope_key} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Compute scope_key: schema name for application templates, family otherwise."""
        if self.family == TemplateFamilyChoices.APPLICATION and self.schema_id:
            self.scope_key = self.schema.name
        else:
            self.scope_key = self.family

    def get_intent_key(self) -> list[Any]:
        """Return canonical Template key."""
        return ["Template", ["Orchestrator", self.orchestrator.key], self.scope_key, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Require Schema and OrchestratedTenant for application templates only."""
        ensure_same_orchestrator(self.orchestrator_id, self.schema, "schema")
        ensure_same_orchestrator(self.orchestrator_id, self.orchestrated_tenant, "orchestrated_tenant")
        if self.family == TemplateFamilyChoices.APPLICATION:
            if not self.schema_id:
                raise ValidationError({"schema": "Application templates require a Schema."})
            if not self.orchestrated_tenant_id:
                raise ValidationError({"orchestrated_tenant": "Application templates require an OrchestratedTenant."})
        elif self.schema_id is not None:
            raise ValidationError({"schema": "Non-application templates must not specify an Application Schema."})
        self.sync_derived_scope()
        super().clean()


class TemplateDependency(AciOrchestratorScopedModel):
    """Acyclic prerequisite dependency edge between two Templates."""

    intent_type = "TemplateDependency"

    template = models.ForeignKey(
        to="nautobot_aci_models.Template",
        on_delete=models.PROTECT,
        related_name="dependencies",
        verbose_name="Dependent Template",
    )
    requires = models.ForeignKey(
        to="nautobot_aci_models.Template",
        on_delete=models.PROTECT,
        related_name="required_by",
        verbose_name="Prerequisite Template",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key"]
        verbose_name = "Template Dependency"
        verbose_name_plural = "Template Dependencies"
        constraints = [
            models.UniqueConstraint(fields=["template", "requires"], name="aci_tdep_pair_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_tdep_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.template.name} requires {self.requires.name}"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator from template."""
        if self.template_id:
            self.orchestrator_id = self.template.orchestrator_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical TemplateDependency key."""
        return ["TemplateDependency", self.template.get_intent_key(), self.requires.get_intent_key()]

    def clean(self) -> None:
        """Reject self-dependency, cross-orchestrator links, and dependency cycles."""
        self.sync_derived_scope()
        ensure_same_orchestrator(self.orchestrator_id, self.requires, "requires")
        if self.template_id == self.requires_id:
            raise ValidationError("A Template cannot depend on itself.")
        edges = list(
            TemplateDependency.objects.filter(orchestrator_id=self.orchestrator_id)
            .exclude(pk=self.pk)
            .values_list("template_id", "requires_id")
        )
        str_edges = [(str(a), str(b)) for a, b in edges] + [(str(self.template_id), str(self.requires_id))]
        if detect_graph_cycles(str_edges):
            raise ValidationError("TemplateDependency would introduce a dependency cycle.")
        super().clean()


class Placement(AciOrchestratorScopedModel):
    """Placement of a Template onto a target Site with desired vs observed revision and status."""

    intent_type = "Placement"

    template = models.ForeignKey(
        to="nautobot_aci_models.Template",
        on_delete=models.PROTECT,
        related_name="placements",
        verbose_name="Template",
    )
    site = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        related_name="template_placements",
        verbose_name="Target Site",
    )
    desired_revision = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)], verbose_name="Desired Revision"
    )
    observed_revision = models.PositiveIntegerField(null=True, blank=True, verbose_name="Observed Revision")
    status = models.CharField(
        max_length=16,
        choices=PlacementStatusChoices,
        default=PlacementStatusChoices.PLANNED,
        verbose_name="Deployment Status",
    )
    last_result = models.CharField(max_length=255, blank=True, default="", verbose_name="Last Deployment Result")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "template__name", "site__key"]
        verbose_name = "Template Site Placement"
        verbose_name_plural = "Template Site Placements"
        constraints = [
            models.UniqueConstraint(fields=["template", "site"], name="aci_plc_tmpl_site_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_plc_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.template.name} @ {self.site.key} [{self.status}]"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator from template."""
        if self.template_id:
            self.orchestrator_id = self.template.orchestrator_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical Placement key."""
        return ["Placement", self.template.get_intent_key(), self.site.get_intent_key()]

    def clean(self) -> None:
        """Validate same orchestrator and tenant placement prerequisite for application templates."""
        self.sync_derived_scope()
        ensure_same_orchestrator(self.orchestrator_id, self.site, "site")
        if self.template_id and self.site_id and self.template.family == TemplateFamilyChoices.APPLICATION:
            if not TenantPlacement.objects.filter(
                orchestrated_tenant_id=self.template.orchestrated_tenant_id, site_id=self.site_id
            ).exists():
                raise ValidationError(
                    {"site": "TenantPlacement must exist on this Site before placing an Application Template."}
                )
        super().clean()


class TemplateObject(AciOrchestratorScopedModel):
    """Canonical vendor-neutral object definition inside an Orchestrator Template."""

    intent_type = "TemplateObject"

    template = models.ForeignKey(
        to="nautobot_aci_models.Template",
        on_delete=models.PROTECT,
        related_name="template_objects",
        verbose_name="Template",
    )
    kind = models.CharField(max_length=64, verbose_name="Canonical Record Kind")
    relative_key = models.CharField(max_length=255, verbose_name="Template-Relative Key")
    definition = models.JSONField(default=dict, blank=True, verbose_name="Typed Definition")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "template__name", "kind", "relative_key"]
        verbose_name = "Template Object"
        verbose_name_plural = "Template Objects"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_tobj_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.template.name} / {self.kind}:{self.relative_key}"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator from template."""
        if self.template_id:
            self.orchestrator_id = self.template.orchestrator_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical TemplateObject key."""
        return ["TemplateObject", self.template.get_intent_key(), self.kind, self.relative_key]

    def clean(self) -> None:
        """Validate canonical kind exists in RECORD_SCHEMAS and definition is a dict."""
        from nautobot_aci_models.intent.registry import RECORD_SCHEMAS  # pylint: disable=import-outside-toplevel

        self.sync_derived_scope()
        if self.kind not in RECORD_SCHEMAS:
            raise ValidationError({"kind": f"Unknown canonical intent kind '{self.kind}'."})
        if not isinstance(self.definition, dict):
            raise ValidationError({"definition": "TemplateObject definition must be a JSON object."})
        super().clean()


ALLOWED_SITE_OVERRIDE_FIELDS: frozenset[str] = frozenset(
    {
        "path",
        "domain",
        "encap_vid",
        "mode",
        "deployment_immediacy",
        "subnets",
        "external_attachment",
        "l3out",
        "vlan_pool",
    }
)


class SiteOverride(AciOrchestratorScopedModel):
    """Typed site-scoped value override on a TemplateObject (forbids overriding global identity or shared policy)."""

    intent_type = "SiteOverride"

    template_object = models.ForeignKey(
        to="nautobot_aci_models.TemplateObject",
        on_delete=models.PROTECT,
        related_name="site_overrides",
        verbose_name="Template Object",
    )
    site = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        related_name="site_overrides",
        verbose_name="Site",
    )
    field = models.CharField(max_length=64, verbose_name="Overridden Field")
    override_value = models.JSONField(default=dict, verbose_name="Site Override Value")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "site__key", "field"]
        verbose_name = "Template Site Override"
        verbose_name_plural = "Template Site Overrides"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_sov_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.template_object} @ {self.site.key} [{self.field}]"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator from template_object."""
        if self.template_object_id:
            self.orchestrator_id = self.template_object.orchestrator_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical SiteOverride key."""
        return ["SiteOverride", self.template_object.get_intent_key(), self.site.get_intent_key(), self.field]

    def clean(self) -> None:
        """Allow overrides only on site-scoped fields; reject global identity or shared policy overrides."""
        self.sync_derived_scope()
        ensure_same_orchestrator(self.orchestrator_id, self.site, "site")
        if self.field not in ALLOWED_SITE_OVERRIDE_FIELDS:
            raise ValidationError(
                {
                    "field": (
                        f"Field '{self.field}' cannot be overridden per site; "
                        f"allowed site-scoped override fields are {sorted(ALLOWED_SITE_OVERRIDE_FIELDS)}."
                    )
                }
            )
        super().clean()


class Realization(AciOrchestratorScopedModel):
    """Per-site realization mapping a TemplateObject to a site-local canonical key (one active owner per local key)."""

    intent_type = "Realization"

    template_object = models.ForeignKey(
        to="nautobot_aci_models.TemplateObject",
        on_delete=models.PROTECT,
        related_name="realizations",
        verbose_name="Template Object",
    )
    site = models.ForeignKey(
        to="nautobot_aci_models.Site",
        on_delete=models.PROTECT,
        related_name="realizations",
        verbose_name="Site",
    )
    local_key = models.CharField(max_length=512, verbose_name="Site-Local Canonical Key")
    role = models.CharField(
        max_length=16,
        choices=RealizationRoleChoices,
        default=RealizationRoleChoices.OWNED,
        verbose_name="Realization Role",
    )
    external_dn = models.CharField(max_length=512, blank=True, default="", verbose_name="Observed External DN")
    deployment_revision = models.PositiveIntegerField(null=True, blank=True, verbose_name="Deployment Revision")

    class Meta:
        """Meta attributes."""

        ordering = ["orchestrator__key", "site__key", "local_key"]
        verbose_name = "Template Site Realization"
        verbose_name_plural = "Template Site Realizations"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_real_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.template_object} -> {self.site.key} [{self.role}]"

    def sync_derived_scope(self) -> None:
        """Derive orchestrator from template_object."""
        if self.template_object_id:
            self.orchestrator_id = self.template_object.orchestrator_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical Realization key."""
        return ["Realization", self.template_object.get_intent_key(), self.site.get_intent_key(), self.local_key]

    def clean(self) -> None:
        """Enforce single active 'owned' writer per (site, local_key)."""
        self.sync_derived_scope()
        ensure_same_orchestrator(self.orchestrator_id, self.site, "site")
        if self.role == RealizationRoleChoices.OWNED:
            conflict = Realization.objects.filter(
                site_id=self.site_id,
                local_key=self.local_key,
                role=RealizationRoleChoices.OWNED,
            ).exclude(pk=self.pk)
            if conflict.exists():
                raise ValidationError(
                    {"local_key": "Another active TemplateObject already owns this site-local object."}
                )
        super().clean()
