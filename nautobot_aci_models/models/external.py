"""T10 External network models: L2Out, L3Out, routed nodes/interfaces/addresses, BGP/static, route profiles, shared services, multicast."""

from __future__ import annotations

import ipaddress
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from nautobot_aci_models.choices import (
    AddressFamilyChoices,
    AddressKindChoices,
    AddressSideChoices,
    AuthorityChoices,
    BindingModeChoices,
    DomainKindChoices,
    FilterActionChoices,
    L3OutPurposeChoices,
    MulticastModeChoices,
    NextHopTypeChoices,
    RoutedAttachmentTypeChoices,
    RouteDirectionChoices,
    RouteMatchModeChoices,
)
from nautobot_aci_models.models.base import (
    AciAliasModel,
    AciFabricScopedModel,
    clean_aci_name,
    clean_ip_address,
    clean_ip_interface,
    clean_mac_address,
    clean_strict_prefix,
    ensure_exactly_one,
    ensure_same_fabric,
    in_different_contexts,
)


class L2Out(AciAliasModel):
    """External Layer 2 network (``l2extOut``)."""

    intent_type = "L2Out"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="l2outs",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="L2Out Name")
    bridge_domain = models.ForeignKey(
        to="nautobot_aci_models.BridgeDomain",
        on_delete=models.PROTECT,
        related_name="l2outs",
        verbose_name="Bridge Domain (BD)",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        related_name="l2outs",
        verbose_name="L2 External Domain",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "L2Out"
        verbose_name_plural = "L2Outs"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_l2out_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / L2Out:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical L2Out key."""
        return ["L2Out", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce same fabric and L2 external domain kind."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.bridge_domain, "bridge_domain")
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        if self.domain_id and self.domain.kind != DomainKindChoices.L2_EXTERNAL:
            raise ValidationError({"domain": "L2Out requires a Domain with kind='l2_external'."})
        super().clean()


class L2Attachment(AciFabricScopedModel):
    """L2Out path attachment retaining explicit logical node and interface profile names."""

    intent_type = "L2Attachment"

    l2out = models.ForeignKey(
        to="nautobot_aci_models.L2Out",
        on_delete=models.PROTECT,
        related_name="attachments",
        verbose_name="L2Out",
    )
    node_profile = models.CharField(max_length=255, verbose_name="Logical Node Profile Name")
    interface_profile = models.CharField(max_length=255, verbose_name="Logical Interface Profile Name")
    path = models.ForeignKey(
        to="nautobot_aci_models.AccessPath",
        on_delete=models.PROTECT,
        related_name="l2_attachments",
        verbose_name="Access Path",
    )
    encap_vid = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)], verbose_name="Encapsulation VLAN ID"
    )
    mode = models.CharField(
        max_length=16, choices=BindingModeChoices, default=BindingModeChoices.REGULAR, verbose_name="Encapsulation Mode"
    )
    mtu = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(576), MaxValueValidator(9216)], verbose_name="MTU"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "l2out__name", "node_profile", "interface_profile"]
        verbose_name = "L2Out Attachment"
        verbose_name_plural = "L2Out Attachments"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_l2att_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.l2out} / {self.node_profile}/{self.interface_profile} @ {self.path.path_key}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from L2Out."""
        if self.l2out_id:
            self.fabric_id = self.l2out.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical L2Attachment key."""
        return [
            "L2Attachment",
            self.l2out.get_intent_key(),
            self.node_profile,
            self.interface_profile,
            self.path.get_intent_key(),
        ]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate profile names."""
        if self.node_profile is not None:
            self.node_profile = clean_aci_name(self.node_profile, "node_profile")
        if self.interface_profile is not None:
            self.interface_profile = clean_aci_name(self.interface_profile, "interface_profile")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate path belongs to same fabric."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.path, "path")
        super().clean()


class L3Out(AciAliasModel):
    """External Layer 3 Routed Network (``l3extOut``)."""

    intent_type = "L3Out"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="l3outs",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="L3Out Name")
    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="l3outs",
        verbose_name="VRF (Context)",
        help_text="Required for designs. A discovered L3Out can name a VRF that no longer exists.",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="l3outs",
        verbose_name="L3 External Domain",
    )
    purpose = models.CharField(
        max_length=16,
        choices=L3OutPurposeChoices,
        default=L3OutPurposeChoices.TENANT,
        verbose_name="L3Out Purpose",
    )
    enforce_import = models.BooleanField(default=False, verbose_name="Enforce Route Control Import")
    enforce_export = models.BooleanField(default=True, verbose_name="Enforce Route Control Export")
    protocols = models.JSONField(default=list, blank=True, verbose_name="Routing Protocols")
    ospf_area = models.CharField(max_length=64, blank=True, default="", verbose_name="OSPF Area")
    ospf_area_type = models.CharField(max_length=32, blank=True, default="", verbose_name="OSPF Area Type")
    eigrp_asn = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(65535)], verbose_name="EIGRP ASN"
    )
    bgp_policy = models.CharField(max_length=255, blank=True, default="", verbose_name="BGP Policy Reference")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "L3Out"
        verbose_name_plural = "L3Outs"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_l3out_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / L3Out:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical L3Out key."""
        return ["L3Out", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate fabric alignment, tenant-handoff domain requirement, and protocol set normalization."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.context, "context")
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        if self.domain_id and self.domain.kind != DomainKindChoices.L3_EXTERNAL:
            raise ValidationError({"domain": "L3Out domain must have kind='l3_external'."})
        is_design = self.authority != AuthorityChoices.DISCOVERED
        if self.context_id is None and is_design:
            raise ValidationError({"context": "An L3Out requires a VRF."})
        if self.purpose == L3OutPurposeChoices.TENANT and not self.domain_id and is_design:
            raise ValidationError({"domain": "Tenant L3Out requires an L3 External Domain."})
        if self.context_id and self.tenant_id:
            if self.context.tenant_id != self.tenant_id and self.context.tenant.name != "common":
                raise ValidationError({"context": "L3Out Context must belong to the same Tenant or 'common'."})
        if not isinstance(self.protocols, list):
            raise ValidationError({"protocols": "Protocols must be a list."})
        self.protocols = sorted({str(p).lower() for p in self.protocols})
        super().clean()


class RouteProfile(AciAliasModel):
    """Route-control profile (``rtctrlProfile``) scoped to an AciTenant."""

    intent_type = "RouteProfile"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="route_profiles",
        verbose_name="ACI Tenant",
    )
    l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="route_profiles",
        verbose_name="L3Out",
        help_text="Only for a profile that belongs to one L3Out, such as default-export.",
    )
    name = models.CharField(max_length=255, verbose_name="Route Profile Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "Route Control Profile"
        verbose_name_plural = "Route Control Profiles"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_rprof_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.l3out or self.tenant} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive tenant from the L3Out, and fabric from the tenant."""
        if self.l3out_id:
            self.tenant_id = self.l3out.tenant_id
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RouteProfile key."""
        return ["RouteProfile", (self.l3out or self.tenant).get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class BdOutside(AciFabricScopedModel):
    """Explicit BridgeDomain-to-L3Out advertisement association (``fvRsBDToOut``)."""

    intent_type = "BdOutside"

    bridge_domain = models.ForeignKey(
        to="nautobot_aci_models.BridgeDomain",
        on_delete=models.PROTECT,
        related_name="l3out_links",
        verbose_name="Bridge Domain (BD)",
    )
    l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        related_name="bd_links",
        verbose_name="L3Out",
    )
    route_profile = models.ForeignKey(
        to="nautobot_aci_models.RouteProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bd_outside_links",
        verbose_name="Route Profile",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "bridge_domain__name", "l3out__name"]
        verbose_name = "BD-to-L3Out Association"
        verbose_name_plural = "BD-to-L3Out Associations"
        constraints = [
            models.UniqueConstraint(fields=["bridge_domain", "l3out"], name="aci_bdout_bd_l3_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_bdout_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.bridge_domain} -> {self.l3out}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from BD."""
        if self.bridge_domain_id:
            self.fabric_id = self.bridge_domain.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical BdOutside key."""
        return ["BdOutside", self.bridge_domain.get_intent_key(), self.l3out.get_intent_key()]

    def clean(self) -> None:
        """Validate same fabric and compatible context."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.l3out, "l3out")
        ensure_same_fabric(self.fabric_id, self.route_profile, "route_profile")
        if self.bridge_domain_id and self.l3out_id:
            if (
                in_different_contexts(self.bridge_domain.context_id, self.l3out.context_id)
                and self.l3out.tenant.name != "common"
                and self.bridge_domain.tenant.name != "common"
            ):
                raise ValidationError(
                    {"l3out": "BdOutside requires matching VRF Contexts (or explicit shared-service common context)."}
                )
        super().clean()


class LogicalNodeProfile(AciAliasModel):
    """L3Out Logical Node Profile (``l3extLNodeP``)."""

    intent_type = "LogicalNodeProfile"

    l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        related_name="node_profiles",
        verbose_name="L3Out",
    )
    name = models.CharField(max_length=255, verbose_name="Logical Node Profile Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "l3out__name", "name"]
        verbose_name = "L3Out Logical Node Profile"
        verbose_name_plural = "L3Out Logical Node Profiles"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_lnp_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.l3out} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from L3Out."""
        if self.l3out_id:
            self.fabric_id = self.l3out.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical LogicalNodeProfile key."""
        return ["LogicalNodeProfile", self.l3out.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class RoutedNode(AciFabricScopedModel):
    """Switch node attached to an L3Out LogicalNodeProfile (``l3extRsNodeL3OutAtt``)."""

    intent_type = "RoutedNode"

    profile = models.ForeignKey(
        to="nautobot_aci_models.LogicalNodeProfile",
        on_delete=models.PROTECT,
        related_name="routed_nodes",
        verbose_name="Logical Node Profile",
    )
    node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="routed_l3out_nodes",
        verbose_name="Fabric Node",
    )
    router_id = models.CharField(max_length=64, verbose_name="Router ID")
    use_router_id_as_loopback = models.BooleanField(default=True, verbose_name="Use Router ID as Loopback")
    loopbacks = models.JSONField(default=list, blank=True, verbose_name="Loopback IP Addresses")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "profile__name", "node__node_id"]
        verbose_name = "L3Out Routed Node"
        verbose_name_plural = "L3Out Routed Nodes"
        constraints = [
            models.UniqueConstraint(fields=["profile", "node"], name="aci_rnode_prof_node_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_rnode_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.profile} / Node {self.node.node_id} ({self.router_id})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from profile."""
        if self.profile_id:
            self.fabric_id = self.profile.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RoutedNode key."""
        return ["RoutedNode", self.profile.get_intent_key(), self.node.get_intent_key()]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize router_id and loopback addresses."""
        if self.router_id:
            self.router_id = clean_ip_address(self.router_id, "router_id")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate router_id is IPv4, same fabric, and no conflicting router_id across peer nodes in same context."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.node, "node")
        rid_ip = ipaddress.ip_address(self.router_id)
        if rid_ip.version != 4:
            raise ValidationError({"router_id": "Router ID must be a valid IPv4 address."})
        if self.profile_id:
            ctx_id = self.profile.l3out.context_id
            conflict = (
                RoutedNode.objects.filter(
                    fabric_id=self.fabric_id,
                    profile__l3out__context_id=ctx_id,
                    router_id=self.router_id,
                )
                .exclude(node_id=self.node_id)
                .exclude(pk=self.pk)
            )
            if conflict.exists():
                raise ValidationError(
                    {"router_id": f"Router ID {self.router_id} conflicts with another node in the same VRF Context."}
                )
        super().clean()


class LogicalInterfaceProfile(AciAliasModel):
    """L3Out Logical Interface Profile (``l3extLIfP``)."""

    intent_type = "LogicalInterfaceProfile"

    node_profile = models.ForeignKey(
        to="nautobot_aci_models.LogicalNodeProfile",
        on_delete=models.PROTECT,
        related_name="interface_profiles",
        verbose_name="Logical Node Profile",
    )
    name = models.CharField(max_length=255, verbose_name="Logical Interface Profile Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "node_profile__name", "name"]
        verbose_name = "L3Out Logical Interface Profile"
        verbose_name_plural = "L3Out Logical Interface Profiles"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_lifp_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.node_profile} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from node profile."""
        if self.node_profile_id:
            self.fabric_id = self.node_profile.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical LogicalInterfaceProfile key."""
        return ["LogicalInterfaceProfile", self.node_profile.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class RoutedAttachment(AciFabricScopedModel):
    """L3Out interface attachment (routed port, subinterface, SVI, or floating SVI)."""

    intent_type = "RoutedAttachment"

    profile = models.ForeignKey(
        to="nautobot_aci_models.LogicalInterfaceProfile",
        on_delete=models.PROTECT,
        related_name="attachments",
        verbose_name="Logical Interface Profile",
    )
    path = models.ForeignKey(
        to="nautobot_aci_models.AccessPath",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="routed_attachments",
        verbose_name="Access Path",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="floating_svi_attachments",
        verbose_name="Floating SVI Domain",
    )
    virtual_target = models.CharField(max_length=255, blank=True, default="", verbose_name="Floating Virtual Target")
    target_key = models.CharField(max_length=255, editable=False, default="", verbose_name="Attachment Target Key")
    attachment_type = models.CharField(
        max_length=20,
        choices=RoutedAttachmentTypeChoices,
        default=RoutedAttachmentTypeChoices.SVI,
        verbose_name="Attachment Type",
    )
    encap_vid = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(4094)], verbose_name="VLAN Tag"
    )
    encap_scope = models.CharField(max_length=16, blank=True, default="local", verbose_name="Encap Scope")
    mtu = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(576), MaxValueValidator(9216)], verbose_name="MTU"
    )
    mode = models.CharField(max_length=16, choices=BindingModeChoices, blank=True, default="", verbose_name="VLAN Mode")
    mac = models.CharField(max_length=17, blank=True, default="", verbose_name="Custom MAC Address")
    bfd_policy = models.CharField(max_length=255, blank=True, default="", verbose_name="BFD Policy")
    ospf_if_type = models.CharField(max_length=32, blank=True, default="", verbose_name="OSPF Interface Type")
    ospf_cost = models.PositiveIntegerField(null=True, blank=True, verbose_name="OSPF Cost")
    eigrp_policy = models.CharField(max_length=255, blank=True, default="", verbose_name="EIGRP Interface Policy")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "profile__name", "target_key"]
        verbose_name = "L3Out Routed Attachment"
        verbose_name_plural = "L3Out Routed Attachments"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_ratt_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.profile} / {self.attachment_type} ({self.target_key})"

    def sync_derived_scope(self) -> None:
        """Derive fabric and canonical target_key."""
        if self.profile_id:
            self.fabric_id = self.profile.fabric_id
        if self.attachment_type == RoutedAttachmentTypeChoices.FLOATING_SVI:
            self.target_key = f"floating:{self.virtual_target or (self.domain.name if self.domain_id else '')}"
        elif self.path_id:
            self.target_key = self.path.path_key

    def get_intent_key(self) -> list[Any]:
        """Return canonical RoutedAttachment key."""
        return ["RoutedAttachment", self.profile.get_intent_key(), self.target_key]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize custom MAC."""
        if self.mac:
            self.mac = clean_mac_address(self.mac, "mac")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate path vs floating target, VLAN tag rules by attachment_type, and selected RoutedNode membership."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.path, "path")
        ensure_same_fabric(self.fabric_id, self.domain, "domain")

        if self.attachment_type == RoutedAttachmentTypeChoices.FLOATING_SVI:
            if self.path_id is not None:
                raise ValidationError({"path": "Floating SVI uses virtual_target/domain, not a physical AccessPath."})
            if not self.virtual_target and not self.domain_id:
                raise ValidationError("Floating SVI requires virtual_target or domain.")
            if self.encap_vid is None:
                raise ValidationError({"encap_vid": "Floating SVI requires an encapsulation VLAN tag."})
        else:
            if not self.path_id:
                raise ValidationError({"path": f"Attachment type '{self.attachment_type}' requires an AccessPath."})
            if self.attachment_type == RoutedAttachmentTypeChoices.ROUTED_PORT and self.encap_vid is not None:
                raise ValidationError({"encap_vid": "Routed Port cannot specify a VLAN tag."})
            if (
                self.attachment_type in (RoutedAttachmentTypeChoices.SUBINTERFACE, RoutedAttachmentTypeChoices.SVI)
                and self.encap_vid is None
            ):
                raise ValidationError({"encap_vid": f"{self.attachment_type} requires an encapsulation VLAN tag."})
            # Ensure all path member nodes are selected in the parent LogicalNodeProfile.
            if self.profile_id:
                selected_nodes = set(
                    RoutedNode.objects.filter(profile_id=self.profile.node_profile_id).values_list("node_id", flat=True)
                )
                required_nodes = set(self.path.leaf_ids)
                if required_nodes and not required_nodes.issubset(selected_nodes):
                    raise ValidationError(
                        {
                            "path": "All nodes referenced by this AccessPath must be configured as RoutedNodes in the LogicalNodeProfile."
                        }
                    )

        super().clean()


class RoutedAddress(AciAliasModel):
    """IPv4/IPv6 address assigned to a RoutedAttachment (single, vPC side A/B, or virtual secondary)."""

    intent_type = "RoutedAddress"

    attachment = models.ForeignKey(
        to="nautobot_aci_models.RoutedAttachment",
        on_delete=models.PROTECT,
        related_name="addresses",
        verbose_name="Routed Attachment",
    )
    side = models.CharField(
        max_length=16, choices=AddressSideChoices, default=AddressSideChoices.SINGLE, verbose_name="Side"
    )
    address_with_mask = models.CharField(max_length=64, verbose_name="IP Address / Prefix")
    address_kind = models.CharField(
        max_length=16, choices=AddressKindChoices, default=AddressKindChoices.PRIMARY, verbose_name="Address Kind"
    )
    ip_address = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_routed_addresses",
        verbose_name="IPAM IP Address",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "side", "address_with_mask"]
        verbose_name = "L3Out Routed Address"
        verbose_name_plural = "L3Out Routed Addresses"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_raddr_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.attachment} [{self.side}] {self.address_with_mask}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from attachment."""
        if self.attachment_id:
            self.fabric_id = self.attachment.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RoutedAddress key."""
        return ["RoutedAddress", self.attachment.get_intent_key(), self.side, self.address_with_mask]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize IP interface preserving host bits."""
        if self.address_with_mask:
            self.address_with_mask = clean_ip_interface(self.address_with_mask, "address_with_mask")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce single primary per address family per side and optional core IP match."""
        self.sync_derived_scope()
        iface = ipaddress.ip_interface(self.address_with_mask)
        if self.address_kind == AddressKindChoices.PRIMARY and self.attachment_id:
            for other in RoutedAddress.objects.filter(
                attachment_id=self.attachment_id, side=self.side, address_kind=AddressKindChoices.PRIMARY
            ).exclude(pk=self.pk):
                if ipaddress.ip_interface(other.address_with_mask).version == iface.version:
                    raise ValidationError(
                        {
                            "address_kind": f"Only one primary IPv{iface.version} address is allowed per side '{self.side}'."
                        }
                    )
        if self.ip_address is not None and ipaddress.ip_interface(str(self.ip_address.address)) != iface:
            raise ValidationError({"ip_address": "CORE_MISMATCH: Linked IPAM IPAddress does not match RoutedAddress."})
        super().clean()


class BgpPeer(AciAliasModel):
    """BGP peer connectivity profile on exactly one RoutedNode or RoutedAttachment (no auth secrets)."""

    intent_type = "BgpPeer"

    routed_node = models.ForeignKey(
        to="nautobot_aci_models.RoutedNode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bgp_peers",
        verbose_name="Routed Node",
    )
    routed_attachment = models.ForeignKey(
        to="nautobot_aci_models.RoutedAttachment",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bgp_peers",
        verbose_name="Routed Attachment",
    )
    neighbor_prefix = models.CharField(max_length=64, verbose_name="Neighbor IP / Prefix")
    remote_asn = models.PositiveBigIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4294967295)], verbose_name="Remote BGP ASN"
    )
    local_asn_override = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4294967295)],
        verbose_name="Local BGP ASN Override",
    )
    ttl = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(255)], verbose_name="eBGP Multihop TTL"
    )
    address_families = models.JSONField(default=list, blank=True, verbose_name="Address Families")
    bfd_enabled = models.BooleanField(default=False, verbose_name="BFD Enabled")
    route_control_directions = models.JSONField(default=list, blank=True, verbose_name="Route Control Directions")
    max_prefixes = models.PositiveIntegerField(null=True, blank=True, verbose_name="Maximum Prefixes")
    auth_required = models.BooleanField(default=False, verbose_name="Authentication Required (No Secret Stored)")

    admin_enabled = models.BooleanField(default=True, verbose_name="Enabled")
    peer_controls = models.JSONField(default=list, blank=True, verbose_name="BGP Controls")
    allowed_self_as_count = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Allowed Own-AS Count")
    weight = models.PositiveIntegerField(null=True, blank=True, verbose_name="Route Weight")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "neighbor_prefix"]
        verbose_name = "BGP Peer"
        verbose_name_plural = "BGP Peers"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_bgpp_key_digest_uniq"),
            models.CheckConstraint(
                check=(
                    (models.Q(routed_node__isnull=False) & models.Q(routed_attachment__isnull=True))
                    | (models.Q(routed_node__isnull=True) & models.Q(routed_attachment__isnull=False))
                ),
                name="aci_bgpp_node_xor_att",
            ),
        ]

    @property
    def parent(self) -> Any:
        """Return the owning RoutedNode or RoutedAttachment."""
        return self.routed_node or self.routed_attachment

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.parent} -> BGP {self.neighbor_prefix} (AS {self.remote_asn})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from parent."""
        if self.routed_node_id:
            self.fabric_id = self.routed_node.fabric_id
        elif self.routed_attachment_id:
            self.fabric_id = self.routed_attachment.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical BgpPeer key."""
        return ["BgpPeer", self.parent.get_intent_key(), self.neighbor_prefix]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize neighbor prefix."""
        if self.neighbor_prefix:
            self.neighbor_prefix = clean_strict_prefix(self.neighbor_prefix, "neighbor_prefix")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate parent exclusivity and address family alignment."""
        ensure_exactly_one(
            {"routed_node": self.routed_node, "routed_attachment": self.routed_attachment},
            "BgpPeer must belong to exactly one RoutedNode or RoutedAttachment.",
        )
        self.sync_derived_scope()
        net = ipaddress.ip_network(self.neighbor_prefix, strict=True)
        valid_afs = set(AddressFamilyChoices.values())
        afs = [str(a).lower() for a in (self.address_families or [])]
        if any(a not in valid_afs for a in afs):
            raise ValidationError({"address_families": f"Address families must be within {sorted(valid_afs)}."})
        expected_af = "ipv4" if net.version == 4 else "ipv6"
        if afs and expected_af not in afs:
            raise ValidationError(
                {"address_families": f"Neighbor {self.neighbor_prefix} (IPv{net.version}) is incompatible with {afs}."}
            )
        self.address_families = sorted(set(afs))
        super().clean()


class StaticRoute(AciAliasModel):
    """Static route configured on a RoutedNode (``ipRouteP``)."""

    intent_type = "StaticRoute"

    routed_node = models.ForeignKey(
        to="nautobot_aci_models.RoutedNode",
        on_delete=models.PROTECT,
        related_name="static_routes",
        verbose_name="Routed Node",
    )
    prefix = models.CharField(max_length=64, verbose_name="Destination Prefix")
    preference = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(255)], verbose_name="Administrative Preference"
    )
    track_policy = models.CharField(max_length=255, blank=True, default="", verbose_name="IP SLA Track Policy")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "prefix"]
        verbose_name = "L3Out Static Route"
        verbose_name_plural = "L3Out Static Routes"
        constraints = [
            models.UniqueConstraint(fields=["routed_node", "prefix"], name="aci_sroute_node_pfx_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_sroute_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.routed_node} -> {self.prefix}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from routed node."""
        if self.routed_node_id:
            self.fabric_id = self.routed_node.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical StaticRoute key."""
        return ["StaticRoute", self.routed_node.get_intent_key(), self.prefix]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize strict destination prefix."""
        if self.prefix:
            self.prefix = clean_strict_prefix(self.prefix, "prefix")
        super().clean_fields(exclude=exclude)


class NextHop(AciAliasModel):
    """Next hop on a StaticRoute (IP address or explicit discard without fabricated next-hop IP)."""

    intent_type = "NextHop"

    route = models.ForeignKey(
        to="nautobot_aci_models.StaticRoute",
        on_delete=models.PROTECT,
        related_name="next_hops",
        verbose_name="Static Route",
    )
    hop_type = models.CharField(
        max_length=16, choices=NextHopTypeChoices, default=NextHopTypeChoices.PREFIX, verbose_name="Next-Hop Type"
    )
    address = models.CharField(max_length=64, verbose_name="Next-Hop Address / Discard")
    preference = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(255)], verbose_name="Next-Hop Preference"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "address"]
        verbose_name = "Static Route Next Hop"
        verbose_name_plural = "Static Route Next Hops"
        constraints = [
            models.UniqueConstraint(fields=["route", "address"], name="aci_nhop_route_addr_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_nhop_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.route} via {self.address}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from route."""
        if self.route_id:
            self.fabric_id = self.route.fabric_id
        if self.hop_type == NextHopTypeChoices.DISCARD:
            self.address = "discard"

    def get_intent_key(self) -> list[Any]:
        """Return canonical NextHop key."""
        return ["NextHop", self.route.get_intent_key(), self.address]

    def clean(self) -> None:
        """Validate IP address matches parent route address family or explicit discard."""
        self.sync_derived_scope()
        if self.hop_type == NextHopTypeChoices.PREFIX:
            self.address = clean_ip_address(self.address, "address")
            if self.route_id:
                route_ver = ipaddress.ip_network(self.route.prefix, strict=True).version
                hop_ver = ipaddress.ip_address(self.address).version
                if route_ver != hop_ver:
                    raise ValidationError(
                        {"address": f"Next-hop IPv{hop_ver} address does not match IPv{route_ver} static route."}
                    )
        super().clean()


class ExternalEpg(AciAliasModel):
    """External EPG / Network Instance Profile (``l2extInstP`` or ``l3extInstP``)."""

    intent_type = "ExternalEpg"

    l2out = models.ForeignKey(
        to="nautobot_aci_models.L2Out",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="external_epgs",
        verbose_name="L2Out",
    )
    l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="external_epgs",
        verbose_name="L3Out",
    )
    name = models.CharField(max_length=255, verbose_name="External EPG Name")

    qos_class = models.CharField(max_length=32, blank=True, default="", verbose_name="QoS Class")
    preferred_group_member = models.BooleanField(default=False, verbose_name="Preferred Group Member")
    dscp = models.CharField(max_length=32, blank=True, default="", verbose_name="Target DSCP")
    # Generated by the controller, for troubleshooting. Never part of a design.
    pc_tag = models.PositiveIntegerField(null=True, blank=True, editable=False, verbose_name="Policy Tag (pcTag)")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "name"]
        verbose_name = "External EPG"
        verbose_name_plural = "External EPGs"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_extepg_key_digest_uniq"),
            models.CheckConstraint(
                check=(
                    (models.Q(l2out__isnull=False) & models.Q(l3out__isnull=True))
                    | (models.Q(l2out__isnull=True) & models.Q(l3out__isnull=False))
                ),
                name="aci_extepg_l2_xor_l3",
            ),
        ]

    @property
    def parent(self) -> Any:
        """Return parent L2Out or L3Out."""
        return self.l2out or self.l3out

    @property
    def tenant(self) -> Any:
        """Return owning AciTenant."""
        return self.parent.tenant if self.parent else None

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.parent} / ExtEPG:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from L2Out or L3Out."""
        if self.l2out_id:
            self.fabric_id = self.l2out.fabric_id
        elif self.l3out_id:
            self.fabric_id = self.l3out.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ExternalEpg key."""
        return ["ExternalEpg", self.parent.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce exactly one L2Out or L3Out parent."""
        ensure_exactly_one(
            {"l2out": self.l2out, "l3out": self.l3out},
            "ExternalEpg must belong to exactly one L2Out or L3Out.",
        )
        self.sync_derived_scope()
        super().clean()


class ExternalSubnet(AciAliasModel):
    """L3Out External EPG subnet (``l3extSubnet``) with independent classification and route-control flags."""

    intent_type = "ExternalSubnet"

    external_epg = models.ForeignKey(
        to="nautobot_aci_models.ExternalEpg",
        on_delete=models.PROTECT,
        related_name="subnets",
        verbose_name="External EPG",
    )
    prefix = models.CharField(max_length=64, verbose_name="External Prefix")
    prefix_obj = models.ForeignKey(
        to="ipam.Prefix",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_external_subnets",
        verbose_name="IPAM Prefix",
    )
    classify = models.BooleanField(default=False, verbose_name="External Subnets for External EPG (Classification)")
    import_control = models.BooleanField(default=False, verbose_name="Import Route Control Subnet")
    export_control = models.BooleanField(default=False, verbose_name="Export Route Control Subnet")
    shared_route_control = models.BooleanField(default=False, verbose_name="Shared Route Control Subnet")
    shared_security = models.BooleanField(default=False, verbose_name="Shared Security Import Subnet")
    aggregate_import = models.BooleanField(default=False, verbose_name="Aggregate Import")
    aggregate_export = models.BooleanField(default=False, verbose_name="Aggregate Export")
    aggregate_shared = models.BooleanField(default=False, verbose_name="Aggregate Shared Routes")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "prefix"]
        verbose_name = "External EPG Subnet"
        verbose_name_plural = "External EPG Subnets"
        constraints = [
            models.UniqueConstraint(fields=["external_epg", "prefix"], name="aci_extsub_epg_pfx_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_extsub_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.external_epg} / {self.prefix}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from ExternalEpg."""
        if self.external_epg_id:
            self.fabric_id = self.external_epg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ExternalSubnet key (preserving 0.0.0.0/0 and ::/0)."""
        return ["ExternalSubnet", self.external_epg.get_intent_key(), self.prefix]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize strict prefix."""
        if self.prefix:
            self.prefix = clean_strict_prefix(self.prefix, "prefix")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce L3Out-only parent and optional core IPAM Prefix match."""
        self.sync_derived_scope()
        if self.external_epg_id and not self.external_epg.l3out_id:
            raise ValidationError({"external_epg": "ExternalSubnet applies only to L3Out External EPGs."})
        if self.prefix_obj is not None:
            core_net = ipaddress.ip_network(str(self.prefix_obj.prefix), strict=False)
            if ipaddress.ip_network(self.prefix, strict=True) != core_net:
                raise ValidationError(
                    {"prefix_obj": "CORE_MISMATCH: IPAM Prefix does not match ExternalSubnet prefix."}
                )
        super().clean()


class RouteTerm(AciAliasModel):
    """Ordered route-control context/term inside a RouteProfile (``rtctrlCtxP``)."""

    intent_type = "RouteTerm"

    profile = models.ForeignKey(
        to="nautobot_aci_models.RouteProfile",
        on_delete=models.PROTECT,
        related_name="terms",
        verbose_name="Route Profile",
    )
    sequence = models.PositiveIntegerField(verbose_name="Sequence", help_text="APIC numbers terms from 0.")
    match_mode = models.CharField(
        max_length=16, choices=RouteMatchModeChoices, default=RouteMatchModeChoices.ALL, verbose_name="Match Mode"
    )
    action = models.CharField(
        max_length=16, choices=FilterActionChoices, default=FilterActionChoices.PERMIT, verbose_name="Action"
    )
    prefix_matches = models.JSONField(default=list, blank=True, verbose_name="Prefix Match Rules (CIDR/ge/le)")
    community_matches = models.JSONField(default=list, blank=True, verbose_name="Community Matches")
    set_metric = models.PositiveBigIntegerField(null=True, blank=True, verbose_name="Set Metric")
    set_preference = models.PositiveIntegerField(null=True, blank=True, verbose_name="Set Local Preference")
    set_tag = models.PositiveBigIntegerField(null=True, blank=True, verbose_name="Set Route Tag")
    set_communities = models.JSONField(default=list, blank=True, verbose_name="Set Communities")
    as_prepends = models.JSONField(default=list, blank=True, verbose_name="AS Path Prepends")

    name = models.CharField(max_length=255, blank=True, default="", verbose_name="Term Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "profile__name", "sequence"]
        verbose_name = "Route Control Term"
        verbose_name_plural = "Route Control Terms"
        constraints = [
            models.UniqueConstraint(fields=["profile", "sequence"], name="aci_rterm_prof_seq_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_rterm_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.profile} #{self.sequence} ({self.action})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from profile."""
        if self.profile_id:
            self.fabric_id = self.profile.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RouteTerm key."""
        return ["RouteTerm", self.profile.get_intent_key(), self.sequence]


class RouteAssignment(AciFabricScopedModel):
    """Assignment of a RouteProfile to one L3Out, ExternalEpg, ExternalSubnet, or BgpPeer."""

    intent_type = "RouteAssignment"

    l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="route_assignments",
        verbose_name="L3Out",
    )
    external_epg = models.ForeignKey(
        to="nautobot_aci_models.ExternalEpg",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="route_assignments",
        verbose_name="External EPG",
    )
    external_subnet = models.ForeignKey(
        to="nautobot_aci_models.ExternalSubnet",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="route_assignments",
        verbose_name="External Subnet",
    )
    bgp_peer = models.ForeignKey(
        to="nautobot_aci_models.BgpPeer",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="route_assignments",
        verbose_name="BGP Peer",
    )
    direction = models.CharField(max_length=16, choices=RouteDirectionChoices, verbose_name="Direction")
    profile = models.ForeignKey(
        to="nautobot_aci_models.RouteProfile",
        on_delete=models.PROTECT,
        related_name="assignments",
        verbose_name="Route Profile",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "direction"]
        verbose_name = "Route Profile Assignment"
        verbose_name_plural = "Route Profile Assignments"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_rassgn_key_digest_uniq"),
        ]

    @property
    def target(self) -> Any:
        """Return single populated assignment target."""
        return self.l3out or self.external_epg or self.external_subnet or self.bgp_peer

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.target} [{self.direction}] -> {self.profile}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from profile."""
        if self.profile_id:
            self.fabric_id = self.profile.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RouteAssignment key."""
        return ["RouteAssignment", self.target.get_intent_key(), self.direction, self.profile.get_intent_key()]

    def clean(self) -> None:
        """Enforce exactly-one target and same-fabric alignment."""
        ensure_exactly_one(
            {
                "l3out": self.l3out,
                "external_epg": self.external_epg,
                "external_subnet": self.external_subnet,
                "bgp_peer": self.bgp_peer,
            },
            "RouteAssignment must target exactly one L3Out, ExternalEpg, ExternalSubnet, or BgpPeer.",
        )
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.target, "profile")
        super().clean()


class SharedService(AciFabricScopedModel):
    """Explicit cross-VRF shared-service route leaking and contract intent."""

    intent_type = "SharedService"

    provider_context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        related_name="provided_shared_services",
        verbose_name="Provider VRF (Context)",
    )
    consumer_context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        related_name="consumed_shared_services",
        verbose_name="Consumer VRF (Context)",
    )
    contract = models.ForeignKey(
        to="nautobot_aci_models.Contract",
        on_delete=models.PROTECT,
        related_name="shared_services",
        verbose_name="Shared Service Contract",
    )
    provider_subnets = models.ManyToManyField(
        to="nautobot_aci_models.GatewaySubnet",
        blank=True,
        related_name="shared_services",
        verbose_name="Provider Shared Subnets",
    )
    external_epgs = models.ManyToManyField(
        to="nautobot_aci_models.ExternalEpg",
        blank=True,
        related_name="shared_services",
        verbose_name="Shared External EPGs",
    )
    direction = models.CharField(max_length=32, default="bidirectional", verbose_name="Leak Direction")
    leak_policy = models.CharField(max_length=255, blank=True, default="", verbose_name="Route Leak Policy")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key"]
        verbose_name = "Shared Service"
        verbose_name_plural = "Shared Services"
        constraints = [
            models.UniqueConstraint(
                fields=["provider_context", "consumer_context", "contract"], name="aci_shsvc_ctx_ctr_uniq"
            ),
            models.UniqueConstraint(fields=["key_digest"], name="aci_shsvc_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.provider_context} -> {self.consumer_context} via {self.contract}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from provider context."""
        if self.provider_context_id:
            self.fabric_id = self.provider_context.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical SharedService key."""
        return [
            "SharedService",
            self.provider_context.get_intent_key(),
            self.consumer_context.get_intent_key(),
            self.contract.get_intent_key(),
        ]

    def clean(self) -> None:
        """Validate same fabric and distinct VRFs."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.consumer_context, "consumer_context")
        ensure_same_fabric(self.fabric_id, self.contract, "contract")
        if self.provider_context_id == self.consumer_context_id:
            raise ValidationError("SharedService requires two distinct VRF Contexts.")
        super().clean()


class MulticastPolicy(AciFabricScopedModel):
    """Tenant L3 Multicast policy independent of IPN transport multicast."""

    intent_type = "MulticastPolicy"

    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        related_name="multicast_policies",
        verbose_name="VRF (Context)",
    )
    family = models.CharField(
        max_length=8, choices=AddressFamilyChoices, default=AddressFamilyChoices.IPV4, verbose_name="Address Family"
    )
    name = models.CharField(max_length=255, verbose_name="Multicast Policy Name")
    mode = models.CharField(
        max_length=16, choices=MulticastModeChoices, default=MulticastModeChoices.ASM, verbose_name="Multicast Mode"
    )
    group_ranges = models.JSONField(default=list, blank=True, verbose_name="Multicast Group Ranges")
    rp_addresses = models.JSONField(default=list, blank=True, verbose_name="Rendezvous Point (RP) Addresses")
    source_filters = models.JSONField(default=list, blank=True, verbose_name="Source Filter Prefixes")
    pim_l3outs = models.ManyToManyField(
        to="nautobot_aci_models.L3Out",
        blank=True,
        related_name="multicast_policies",
        verbose_name="PIM-Enabled L3Outs",
    )
    snooping_enabled = models.BooleanField(default=True, verbose_name="IGMP / MLD Snooping")
    querier_enabled = models.BooleanField(default=False, verbose_name="IGMP / MLD Querier")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "context__name", "family", "name"]
        verbose_name = "Tenant Multicast Policy"
        verbose_name_plural = "Tenant Multicast Policies"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_mcast_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.context} [{self.family}] / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from context."""
        if self.context_id:
            self.fabric_id = self.context.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical MulticastPolicy key."""
        return ["MulticastPolicy", self.context.get_intent_key(), self.family, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate multicast group ranges match family and are actually multicast CIDRs."""
        self.sync_derived_scope()
        expected_ver = 4 if self.family == AddressFamilyChoices.IPV4 else 6
        normalized_groups = []
        for grp in self.group_ranges or []:
            norm = clean_strict_prefix(grp, "group_ranges")
            net = ipaddress.ip_network(norm, strict=True)
            if net.version != expected_ver or not net.is_multicast:
                raise ValidationError(
                    {"group_ranges": f"'{grp}' is not a valid IPv{expected_ver} multicast group range."}
                )
            normalized_groups.append(norm)
        self.group_ranges = sorted(set(normalized_groups))
        normalized_rps = []
        for rp in self.rp_addresses or []:
            norm_rp = clean_ip_address(rp, "rp_addresses")
            if ipaddress.ip_address(norm_rp).version != expected_ver:
                raise ValidationError({"rp_addresses": f"RP '{rp}' does not match family IPv{expected_ver}."})
            normalized_rps.append(norm_rp)
        self.rp_addresses = sorted(set(normalized_rps))
        super().clean()
