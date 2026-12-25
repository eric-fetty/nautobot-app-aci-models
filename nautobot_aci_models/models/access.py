"""T05 Access policy models: VLAN pools/blocks, domains, AAEPs, policies, policy groups, selectors, direct ports."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from nautobot_aci_models.choices import (
    AllocationModeChoices,
    BlockAllocationChoices,
    BlockRoleChoices,
    DirectPortSourceChoices,
    DomainKindChoices,
    EncapTypeChoices,
    InterfacePolicyKindChoices,
    PolicyGroupKindChoices,
    VlanScopeChoices,
    VmmProviderChoices,
)
from nautobot_aci_models.models.base import AciAliasModel, AciFabricScopedModel, clean_aci_name, ensure_same_fabric


class VlanPool(AciAliasModel):
    """VLAN encapsulation pool scoped to a Fabric."""

    intent_type = "VlanPool"

    name = models.CharField(max_length=255, verbose_name="VLAN Pool Name")
    allocation = models.CharField(
        max_length=16,
        choices=AllocationModeChoices,
        default=AllocationModeChoices.STATIC,
        verbose_name="Allocation Mode",
    )
    vlan_group = models.ForeignKey(
        to="ipam.VLANGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_vlan_pools",
        verbose_name="IPAM VLAN Group",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "name", "allocation"]
        verbose_name = "VLAN Pool"
        verbose_name_plural = "VLAN Pools"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_vpool_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.name} [{self.allocation}]"

    def get_intent_key(self) -> list[Any]:
        """Return canonical VlanPool key."""
        return ["VlanPool", ["Fabric", self.fabric.key], self.name, self.allocation]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate pool name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class VlanBlock(AciAliasModel):
    """Inclusive VLAN ID range (1-4094) inside a VlanPool with no overlap within the pool."""

    intent_type = "VlanBlock"

    pool = models.ForeignKey(
        to="nautobot_aci_models.VlanPool",
        on_delete=models.PROTECT,
        related_name="blocks",
        verbose_name="VLAN Pool",
    )
    first = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="First VLAN ID",
    )
    last = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Last VLAN ID",
    )
    allocation = models.CharField(
        max_length=16,
        choices=BlockAllocationChoices,
        default=BlockAllocationChoices.INHERIT,
        verbose_name="Block Allocation Mode",
    )
    role = models.CharField(
        max_length=16,
        choices=BlockRoleChoices,
        default=BlockRoleChoices.EXTERNAL,
        verbose_name="Block Role",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "pool__name", "first", "last"]
        verbose_name = "VLAN Block"
        verbose_name_plural = "VLAN Blocks"
        constraints = [
            models.UniqueConstraint(fields=["pool", "first", "last"], name="aci_vblk_pool_range_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_vblk_key_digest_uniq"),
            models.CheckConstraint(check=models.Q(first__lte=models.F("last")), name="aci_vblk_first_lte_last"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.pool} ({self.first}-{self.last})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from pool."""
        if self.pool_id:
            self.fabric_id = self.pool.fabric_id

    @property
    def effective_allocation(self) -> str:
        """Return resolved static/dynamic mode inheriting from pool when ``inherit``."""
        if self.allocation == BlockAllocationChoices.INHERIT:
            return self.pool.allocation
        return self.allocation

    def get_intent_key(self) -> list[Any]:
        """Return canonical VlanBlock key."""
        return ["VlanBlock", self.pool.get_intent_key(), self.first, self.last]

    def clean(self) -> None:
        """Enforce first <= last and non-overlapping ranges within the same VlanPool."""
        self.sync_derived_scope()
        if self.first > self.last:
            raise ValidationError({"last": "Last VLAN ID must be greater than or equal to First VLAN ID."})
        if self.pool_id:
            overlap = VlanBlock.objects.filter(
                pool_id=self.pool_id, first__lte=self.last, last__gte=self.first
            ).exclude(pk=self.pk)
            if overlap.exists():
                raise ValidationError("VLAN Block overlaps an existing block in the same VLAN Pool.")
        super().clean()


class Domain(AciAliasModel):
    """ACI Access Domain (physical, VMM, L2 external, L3 external, or FC)."""

    intent_type = "Domain"

    kind = models.CharField(
        max_length=16,
        choices=DomainKindChoices,
        default=DomainKindChoices.PHYSICAL,
        verbose_name="Domain Kind",
    )
    provider = models.CharField(
        max_length=20,
        choices=VmmProviderChoices,
        blank=True,
        default="",
        verbose_name="VMM Provider",
    )
    name = models.CharField(max_length=255, verbose_name="Domain Name")
    vlan_pool = models.ForeignKey(
        to="nautobot_aci_models.VlanPool",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="domains",
        verbose_name="VLAN Pool",
    )
    encap_type = models.CharField(
        max_length=16,
        choices=EncapTypeChoices,
        default=EncapTypeChoices.VLAN,
        verbose_name="Encapsulation Type",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "kind", "provider", "name"]
        verbose_name = "ACI Domain"
        verbose_name_plural = "ACI Domains"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_dom_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        prov = f"/{self.provider}" if self.provider else ""
        return f"{self.fabric.key} / {self.kind}{prov} / {self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical Domain key."""
        return ["Domain", ["Fabric", self.fabric.key], self.kind, self.provider, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate domain name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Require provider only for VMM domains and validate pool fabric scope."""
        if self.kind == DomainKindChoices.VMM and not self.provider:
            raise ValidationError({"provider": "VMM domains must specify a provider."})
        if self.kind != DomainKindChoices.VMM and self.provider:
            raise ValidationError({"provider": "Provider applies only to VMM domains."})
        ensure_same_fabric(self.fabric_id, self.vlan_pool, "vlan_pool")
        super().clean()


class AttachableEntityProfile(AciAliasModel):
    """Attachable Access Entity Profile (AAEP) linking Policy Groups to Domains."""

    intent_type = "AttachableEntityProfile"

    name = models.CharField(max_length=255, verbose_name="AAEP Name")
    domains = models.ManyToManyField(
        to="nautobot_aci_models.Domain",
        blank=True,
        related_name="aaeps",
        verbose_name="Domains",
    )
    infra_vlan_enabled = models.BooleanField(default=False, verbose_name="Infrastructure VLAN Enabled")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "name"]
        verbose_name = "Attachable Access Entity Profile (AAEP)"
        verbose_name_plural = "Attachable Access Entity Profiles (AAEPs)"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_aaep_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical AAEP key."""
        return ["AttachableEntityProfile", ["Fabric", self.fabric.key], self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate AAEP name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


_POLICY_KIND_FIELDS: dict[str, set[str]] = {
    InterfacePolicyKindChoices.LINK: {"speed", "auto_neg", "fec"},
    InterfacePolicyKindChoices.CDP: {"cdp_enabled"},
    InterfacePolicyKindChoices.LLDP: {"lldp_receive", "lldp_transmit"},
    InterfacePolicyKindChoices.LACP: {"lacp_mode", "min_links", "max_links"},
    InterfacePolicyKindChoices.STP: {"stp_bpdu_guard", "stp_bpdu_filter"},
    InterfacePolicyKindChoices.MCP: {"mcp_enabled"},
    InterfacePolicyKindChoices.L2: {"vlan_scope"},
    InterfacePolicyKindChoices.STORM_CONTROL: {"storm_unit", "storm_rate"},
}


class InterfacePolicy(AciAliasModel):
    """Typed discriminated Interface Policy (link, CDP, LLDP, LACP, STP, MCP, L2, storm control)."""

    intent_type = "InterfacePolicy"

    kind = models.CharField(
        max_length=20,
        choices=InterfacePolicyKindChoices,
        verbose_name="Policy Kind",
    )
    name = models.CharField(max_length=255, verbose_name="Policy Name")
    # Link level
    speed = models.CharField(max_length=32, blank=True, default="", verbose_name="Link Speed")
    auto_neg = models.BooleanField(null=True, blank=True, verbose_name="Auto-Negotiation")
    fec = models.CharField(max_length=32, blank=True, default="", verbose_name="FEC Mode")
    # CDP
    cdp_enabled = models.BooleanField(null=True, blank=True, verbose_name="CDP Enabled")
    # LLDP
    lldp_receive = models.BooleanField(null=True, blank=True, verbose_name="LLDP Receive")
    lldp_transmit = models.BooleanField(null=True, blank=True, verbose_name="LLDP Transmit")
    # LACP
    lacp_mode = models.CharField(max_length=32, blank=True, default="", verbose_name="LACP Mode")
    min_links = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Minimum Links")
    max_links = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Maximum Links")
    # STP
    stp_bpdu_guard = models.BooleanField(null=True, blank=True, verbose_name="STP BPDU Guard")
    stp_bpdu_filter = models.BooleanField(null=True, blank=True, verbose_name="STP BPDU Filter")
    # MCP
    mcp_enabled = models.BooleanField(null=True, blank=True, verbose_name="MCP Enabled")
    # L2 interface
    vlan_scope = models.CharField(
        max_length=16,
        choices=VlanScopeChoices,
        blank=True,
        default="",
        verbose_name="L2 VLAN Scope",
    )
    # Storm control
    storm_unit = models.CharField(max_length=16, blank=True, default="", verbose_name="Storm Control Unit")
    storm_rate = models.PositiveIntegerField(null=True, blank=True, verbose_name="Storm Control Rate")

    storm_broadcast_rate = models.PositiveIntegerField(null=True, blank=True, verbose_name="Broadcast Storm Rate")
    storm_multicast_rate = models.PositiveIntegerField(null=True, blank=True, verbose_name="Multicast Storm Rate")
    storm_unicast_rate = models.PositiveIntegerField(null=True, blank=True, verbose_name="Unknown Unicast Storm Rate")
    storm_action = models.CharField(max_length=16, blank=True, default="", verbose_name="Storm Control Action")
    lacp_controls = models.JSONField(default=list, blank=True, verbose_name="LACP Controls")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "kind", "name"]
        verbose_name = "Interface Policy"
        verbose_name_plural = "Interface Policies"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_ipol_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.kind} / {self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical InterfacePolicy key."""
        return ["InterfacePolicy", ["Fabric", self.fabric.key], self.kind, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Reject properties belonging to a different InterfacePolicy kind."""
        allowed = _POLICY_KIND_FIELDS.get(self.kind, set())
        all_discriminated = set().union(*_POLICY_KIND_FIELDS.values())
        for fname in sorted(all_discriminated - allowed):
            val = getattr(self, fname)
            if val not in (None, ""):
                raise ValidationError({fname: f"Field '{fname}' is not valid for InterfacePolicy kind '{self.kind}'."})
        if self.min_links is not None and self.max_links is not None and self.min_links > self.max_links:
            raise ValidationError({"max_links": "Maximum Links must be >= Minimum Links."})
        super().clean()


class PolicyGroup(AciAliasModel):
    """Interface Policy Group (access, PC, vPC, breakout, spine)."""

    intent_type = "PolicyGroup"

    kind = models.CharField(
        max_length=16,
        choices=PolicyGroupKindChoices,
        default=PolicyGroupKindChoices.ACCESS,
        verbose_name="Policy Group Kind",
    )
    name = models.CharField(max_length=255, verbose_name="Policy Group Name")
    aaep = models.ForeignKey(
        to="nautobot_aci_models.AttachableEntityProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="policy_groups",
        verbose_name="AAEP",
    )
    breakout_map = models.CharField(max_length=32, blank=True, default="", verbose_name="Breakout Map")
    policies = models.ManyToManyField(
        to="nautobot_aci_models.InterfacePolicy",
        blank=True,
        related_name="policy_groups",
        verbose_name="Interface Policies",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "kind", "name"]
        verbose_name = "Interface Policy Group"
        verbose_name_plural = "Interface Policy Groups"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_pgrp_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.kind} / {self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical PolicyGroup key."""
        return ["PolicyGroup", ["Fabric", self.fabric.key], self.kind, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce AAEP fabric scope, APIC bundle namespace uniqueness across PC/vPC, and breakout rules."""
        ensure_same_fabric(self.fabric_id, self.aaep, "aaep")
        if self.kind in (PolicyGroupKindChoices.PC, PolicyGroupKindChoices.VPC):
            # APIC shares the infraAccBndlGrp namespace across PC and vPC bundles.
            conflict = PolicyGroup.objects.filter(
                fabric_id=self.fabric_id,
                kind__in=[PolicyGroupKindChoices.PC, PolicyGroupKindChoices.VPC],
                name=self.name,
            ).exclude(pk=self.pk)
            if conflict.exists():
                raise ValidationError(
                    {"name": f"Bundle PolicyGroup name '{self.name}' already exists across PC/vPC in this Fabric."}
                )
        if self.breakout_map and self.kind != PolicyGroupKindChoices.BREAKOUT:
            raise ValidationError({"breakout_map": "Breakout Map applies only to breakout policy groups."})
        super().clean()


class InterfaceProfile(AciAliasModel):
    """Leaf Interface Profile grouping Port Selectors."""

    intent_type = "InterfaceProfile"

    name = models.CharField(max_length=255, verbose_name="Interface Profile Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "name"]
        verbose_name = "Interface Profile"
        verbose_name_plural = "Interface Profiles"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_iprof_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical InterfaceProfile key."""
        return ["InterfaceProfile", ["Fabric", self.fabric.key], self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class SwitchProfile(AciAliasModel):
    """Leaf Switch Profile linking Switch Selectors to Interface Profiles."""

    intent_type = "SwitchProfile"

    name = models.CharField(max_length=255, verbose_name="Switch Profile Name")
    interface_profiles = models.ManyToManyField(
        to="nautobot_aci_models.InterfaceProfile",
        blank=True,
        related_name="switch_profiles",
        verbose_name="Interface Profiles",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "name"]
        verbose_name = "Switch Profile"
        verbose_name_plural = "Switch Profiles"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_sprof_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical SwitchProfile key."""
        return ["SwitchProfile", ["Fabric", self.fabric.key], self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class SwitchSelector(AciAliasModel):
    """Switch Selector within a SwitchProfile."""

    intent_type = "SwitchSelector"

    profile = models.ForeignKey(
        to="nautobot_aci_models.SwitchProfile",
        on_delete=models.PROTECT,
        related_name="selectors",
        verbose_name="Switch Profile",
    )
    name = models.CharField(max_length=255, verbose_name="Selector Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "profile__name", "name"]
        verbose_name = "Switch Selector"
        verbose_name_plural = "Switch Selectors"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_ssel_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.profile} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from profile."""
        if self.profile_id:
            self.fabric_id = self.profile.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical SwitchSelector key."""
        return ["SwitchSelector", self.profile.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class NodeBlock(AciAliasModel):
    """Inclusive FabricNode ID range inside a SwitchSelector."""

    intent_type = "NodeBlock"

    selector = models.ForeignKey(
        to="nautobot_aci_models.SwitchSelector",
        on_delete=models.PROTECT,
        related_name="node_blocks",
        verbose_name="Switch Selector",
    )
    first = models.PositiveIntegerField(validators=[MinValueValidator(1)], verbose_name="From Node ID")
    last = models.PositiveIntegerField(validators=[MinValueValidator(1)], verbose_name="To Node ID")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "selector__name", "first", "last"]
        verbose_name = "Node Block"
        verbose_name_plural = "Node Blocks"
        constraints = [
            models.UniqueConstraint(fields=["selector", "first", "last"], name="aci_nblk_sel_range_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_nblk_key_digest_uniq"),
            models.CheckConstraint(check=models.Q(first__lte=models.F("last")), name="aci_nblk_first_lte_last"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.selector} ({self.first}-{self.last})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from selector."""
        if self.selector_id:
            self.fabric_id = self.selector.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical NodeBlock key."""
        return ["NodeBlock", self.selector.get_intent_key(), self.first, self.last]

    def clean(self) -> None:
        """Reject reversed node ranges."""
        self.sync_derived_scope()
        if self.first > self.last:
            raise ValidationError({"last": "To Node ID must be >= From Node ID."})
        super().clean()


class PortSelector(AciAliasModel):
    """Access Port Selector within an InterfaceProfile binding PortBlocks to a PolicyGroup."""

    intent_type = "PortSelector"

    interface_profile = models.ForeignKey(
        to="nautobot_aci_models.InterfaceProfile",
        on_delete=models.PROTECT,
        related_name="port_selectors",
        verbose_name="Interface Profile",
    )
    name = models.CharField(max_length=255, verbose_name="Port Selector Name")
    policy_group = models.ForeignKey(
        to="nautobot_aci_models.PolicyGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="port_selectors",
        verbose_name="Policy Group",
    )
    fex = models.ForeignKey(
        to="nautobot_aci_models.FabricExtender",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="port_selectors",
        verbose_name="FEX",
    )
    is_generated = models.BooleanField(default=False, verbose_name="Generated by Direct Port")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "interface_profile__name", "name"]
        verbose_name = "Port Selector"
        verbose_name_plural = "Port Selectors"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_psel_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.interface_profile} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from interface profile."""
        if self.interface_profile_id:
            self.fabric_id = self.interface_profile.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical PortSelector key."""
        return ["PortSelector", self.interface_profile.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate same-fabric references."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.policy_group, "policy_group")
        ensure_same_fabric(self.fabric_id, self.fex, "fex")
        super().clean()


class PortBlock(AciAliasModel):
    """Port coordinate interval inside a PortSelector."""

    intent_type = "PortBlock"

    selector = models.ForeignKey(
        to="nautobot_aci_models.PortSelector",
        on_delete=models.PROTECT,
        related_name="port_blocks",
        verbose_name="Port Selector",
    )
    name = models.CharField(max_length=255, verbose_name="Port Block Name")
    from_module = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)], verbose_name="From Module")
    from_port = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)], verbose_name="From Port")
    to_module = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)], verbose_name="To Module")
    to_port = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)], verbose_name="To Port")
    from_subport = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="From Subport")
    to_subport = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="To Subport")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "selector__name", "name"]
        verbose_name = "Port Block"
        verbose_name_plural = "Port Blocks"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_pblk_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.selector} / {self.name} ({self.from_module}/{self.from_port}-{self.to_module}/{self.to_port})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from selector."""
        if self.selector_id:
            self.fabric_id = self.selector.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical PortBlock key."""
        return ["PortBlock", self.selector.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Reject inverted module, port, or subport ranges."""
        self.sync_derived_scope()
        if (self.from_module, self.from_port) > (self.to_module, self.to_port):
            raise ValidationError("PortBlock coordinate range cannot be inverted.")
        if self.from_subport is not None or self.to_subport is not None:
            if self.from_subport is None or self.to_subport is None:
                raise ValidationError("Both from_subport and to_subport must be set together.")
            if self.from_subport > self.to_subport:
                raise ValidationError({"to_subport": "To Subport must be >= From Subport."})
        super().clean()


class DirectPort(AciFabricScopedModel):
    """APIC 6.x Direct Interface Configuration (``infraPortConfig``) targeting a node and port coordinates."""

    intent_type = "DirectPort"

    node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="direct_ports",
        verbose_name="Fabric Node",
    )
    coordinates = models.CharField(max_length=64, verbose_name="Port Coordinates")
    policy_group = models.ForeignKey(
        to="nautobot_aci_models.PolicyGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="direct_ports",
        verbose_name="Policy Group",
    )
    admin_state = models.BooleanField(default=True, verbose_name="Admin Up")
    breakout_map = models.CharField(max_length=32, blank=True, default="", verbose_name="Breakout Map")
    source = models.CharField(
        max_length=16,
        choices=DirectPortSourceChoices,
        default=DirectPortSourceChoices.EXPLICIT,
        verbose_name="Configuration Source",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "node__node_id", "coordinates"]
        verbose_name = "Direct Port Configuration"
        verbose_name_plural = "Direct Port Configurations"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_dport_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / Node {self.node.node_id} / {self.coordinates}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from node."""
        if self.node_id:
            self.fabric_id = self.node.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical DirectPort key."""
        return ["DirectPort", self.node.get_intent_key(), self.coordinates]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate coordinates."""
        if self.coordinates is not None:
            self.coordinates = clean_aci_name(self.coordinates, "coordinates")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate policy group fabric scope."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.policy_group, "policy_group")
        super().clean()
