"""T06 Tenant networking models: AciTenant, Context, BD, ApplicationProfile, EPG, Subnets, Bindings."""

from __future__ import annotations

import ipaddress
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from nautobot_aci_models.choices import (
    AuthorityChoices,
    BindingModeChoices,
    DomainKindChoices,
    EnforcementChoices,
    EnforcementDirectionChoices,
    EpgTypeChoices,
    FloodModeChoices,
    ImmediacyChoices,
    ResolutionImmediacyChoices,
    TenantKindChoices,
    UnknownUnicastChoices,
)
from nautobot_aci_models.models.base import (
    AciFabricScopedModel,
    clean_aci_name,
    clean_ip_interface,
    clean_mac_address,
    ensure_exactly_one,
    ensure_same_fabric,
)


class AciTenant(AciFabricScopedModel):
    """ACI Tenant policy boundary scoped to one Fabric; optionally linked to a Nautobot business Tenant."""

    intent_type = "AciTenant"

    name = models.CharField(max_length=255, verbose_name="ACI Tenant Name")
    business_tenant = models.ForeignKey(
        to="tenancy.Tenant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_tenants",
        verbose_name="Business Tenant",
    )
    alias = models.CharField(max_length=255, blank=True, default="", verbose_name="Alias")
    kind = models.CharField(
        max_length=16,
        choices=TenantKindChoices,
        default=TenantKindChoices.USER,
        editable=False,
        verbose_name="Tenant Kind",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "name"]
        verbose_name = "ACI Tenant"
        verbose_name_plural = "ACI Tenants"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_tenant_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive tenant kind from exact reserved names ``common``, ``infra``, ``mgmt``."""
        if self.name == "common":
            self.kind = TenantKindChoices.COMMON
        elif self.name == "infra":
            self.kind = TenantKindChoices.INFRA
        elif self.name == "mgmt":
            self.kind = TenantKindChoices.MGMT
        else:
            self.kind = TenantKindChoices.USER

    def get_intent_key(self) -> list[Any]:
        """Return canonical AciTenant key."""
        return ["AciTenant", ["Fabric", self.fabric.key], self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate tenant name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class Context(AciFabricScopedModel):
    """ACI VRF / Private Network (``fvCtx``) scoped to an AciTenant."""

    intent_type = "Context"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="contexts",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="VRF (Context) Name")
    vrf = models.ForeignKey(
        to="ipam.VRF",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_contexts",
        verbose_name="IPAM VRF",
    )
    enforcement = models.CharField(
        max_length=16,
        choices=EnforcementChoices,
        default=EnforcementChoices.ENFORCED,
        verbose_name="Policy Enforcement",
    )
    enforcement_direction = models.CharField(
        max_length=16,
        choices=EnforcementDirectionChoices,
        default=EnforcementDirectionChoices.INGRESS,
        verbose_name="Enforcement Direction",
    )
    preferred_group_enabled = models.BooleanField(default=False, verbose_name="Preferred Group Enabled")
    bd_enforcement = models.BooleanField(default=False, verbose_name="BD Enforcement Enabled")
    route_targets = models.JSONField(default=list, blank=True, verbose_name="Route Targets")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "ACI VRF (Context)"
        verbose_name_plural = "ACI VRFs (Contexts)"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_ctx_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    @property
    def ipam_namespace(self) -> Any:
        """Derive IPAM Namespace from the mapped core VRF when present."""
        return self.vrf.namespace if self.vrf_id else None

    def get_intent_key(self) -> list[Any]:
        """Return canonical Context key."""
        return ["Context", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class BridgeDomain(AciFabricScopedModel):
    """ACI Bridge Domain (``fvBD``) linked to a same-tenant or explicit ``common`` Context."""

    intent_type = "BridgeDomain"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="bridge_domains",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="BD Name")
    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        related_name="bridge_domains",
        verbose_name="VRF (Context)",
    )
    unicast_routing = models.BooleanField(default=True, verbose_name="Unicast Routing")
    arp_flooding = models.BooleanField(default=False, verbose_name="ARP Flooding")
    unknown_unicast = models.CharField(
        max_length=16,
        choices=UnknownUnicastChoices,
        default=UnknownUnicastChoices.PROXY,
        verbose_name="L2 Unknown Unicast",
    )
    l2_multicast_flood = models.CharField(
        max_length=16,
        choices=FloodModeChoices,
        default=FloodModeChoices.BD_FLOOD,
        verbose_name="L2 Multicast Flood",
    )
    multi_dest_flood = models.CharField(
        max_length=16,
        choices=FloodModeChoices,
        default=FloodModeChoices.BD_FLOOD,
        verbose_name="Multi-Destination Flood",
    )
    ip_learning = models.BooleanField(default=True, verbose_name="IP Data-Plane Learning")
    ep_move_detect = models.BooleanField(default=False, verbose_name="Endpoint Move Detection")
    mac = models.CharField(max_length=17, blank=True, default="", verbose_name="BD MAC Address")
    multicast_enabled = models.BooleanField(default=False, verbose_name="L3 Multicast Enabled")
    l2_stretch = models.BooleanField(default=False, verbose_name="Multi-Site L2 Stretch")
    intersite_bum = models.BooleanField(default=False, verbose_name="Intersite BUM Traffic")
    relay_policies = models.ManyToManyField(
        to="nautobot_aci_models.RelayPolicy",
        blank=True,
        related_name="bridge_domains",
        verbose_name="DHCP Relay Policies",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "Bridge Domain (BD)"
        verbose_name_plural = "Bridge Domains (BDs)"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_bd_key_digest_uniq"),
            models.CheckConstraint(
                check=~(models.Q(intersite_bum=True) & models.Q(l2_stretch=False)),
                name="aci_bd_bum_requires_stretch",
            ),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical BridgeDomain key."""
        return ["BridgeDomain", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name and normalize MAC address."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        if self.mac:
            self.mac = clean_mac_address(self.mac, "mac")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce same-fabric and same-tenant-or-common Context, and L2 stretch prerequisite for BUM."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.context, "context")
        if self.context_id and self.tenant_id:
            if self.context.tenant_id != self.tenant_id and self.context.tenant.name != "common":
                raise ValidationError(
                    {"context": "BridgeDomain Context must belong to the same ACI Tenant or tenant 'common'."}
                )
        if self.intersite_bum and not self.l2_stretch:
            raise ValidationError({"intersite_bum": "Intersite BUM traffic requires Multi-Site L2 Stretch."})
        super().clean()


class ApplicationProfile(AciFabricScopedModel):
    """ACI Application Profile (``fvAp``) scoped to an AciTenant."""

    intent_type = "ApplicationProfile"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="application_profiles",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="Application Profile Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "Application Profile"
        verbose_name_plural = "Application Profiles"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_ap_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ApplicationProfile key."""
        return ["ApplicationProfile", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class EndpointGroup(AciFabricScopedModel):
    """ACI Endpoint Group (``fvAEPg``) or Micro-EPG inside an ApplicationProfile."""

    intent_type = "EndpointGroup"

    application = models.ForeignKey(
        to="nautobot_aci_models.ApplicationProfile",
        on_delete=models.PROTECT,
        related_name="epgs",
        verbose_name="Application Profile",
    )
    name = models.CharField(max_length=255, verbose_name="EPG Name")
    bridge_domain = models.ForeignKey(
        to="nautobot_aci_models.BridgeDomain",
        on_delete=models.PROTECT,
        related_name="epgs",
        verbose_name="Bridge Domain (BD)",
    )
    preferred_group_member = models.BooleanField(default=False, verbose_name="Preferred Group Member")
    intra_epg_isolation = models.BooleanField(default=False, verbose_name="Intra-EPG Isolation")
    qos_class = models.CharField(max_length=32, blank=True, default="", verbose_name="QoS Class")
    epg_type = models.CharField(
        max_length=16,
        choices=EpgTypeChoices,
        default=EpgTypeChoices.STANDARD,
        verbose_name="EPG Type",
    )
    base_epg = models.ForeignKey(
        to="self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="micro_epgs",
        verbose_name="Base EPG",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "application__tenant__name", "application__name", "name"]
        verbose_name = "Endpoint Group (EPG)"
        verbose_name_plural = "Endpoint Groups (EPGs)"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_epg_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.application} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from application profile."""
        if self.application_id:
            self.fabric_id = self.application.fabric_id

    @property
    def tenant(self) -> AciTenant:
        """Return owning AciTenant."""
        return self.application.tenant

    def get_intent_key(self) -> list[Any]:
        """Return canonical EndpointGroup key."""
        return ["EndpointGroup", self.application.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate BD tenant/fabric compatibility and micro-EPG base_epg rules."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.bridge_domain, "bridge_domain")
        ensure_same_fabric(self.fabric_id, self.base_epg, "base_epg")
        if self.bridge_domain_id and self.application_id:
            app_tenant_id = self.application.tenant_id
            if self.bridge_domain.tenant_id != app_tenant_id and self.bridge_domain.tenant.name != "common":
                raise ValidationError(
                    {"bridge_domain": "EPG BridgeDomain must belong to the same ACI Tenant or tenant 'common'."}
                )
        if self.epg_type == EpgTypeChoices.MICRO:
            if not self.base_epg_id:
                raise ValidationError({"base_epg": "Micro-EPGs require a standard Base EPG."})
            if self.base_epg_id == self.pk:
                raise ValidationError({"base_epg": "An EPG cannot reference itself as Base EPG."})
            if self.base_epg.epg_type != EpgTypeChoices.STANDARD:
                raise ValidationError({"base_epg": "Base EPG must be a standard EPG."})
        elif self.base_epg_id is not None:
            raise ValidationError({"base_epg": "Base EPG applies only to Micro-EPGs."})
        super().clean()


class GatewaySubnet(AciFabricScopedModel):
    """ACI Gateway Subnet (``fvSubnet``) owned by exactly one BridgeDomain or EndpointGroup."""

    intent_type = "GatewaySubnet"

    bridge_domain = models.ForeignKey(
        to="nautobot_aci_models.BridgeDomain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="subnets",
        verbose_name="Bridge Domain (BD)",
    )
    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="subnets",
        verbose_name="Endpoint Group (EPG)",
    )
    address_with_mask = models.CharField(max_length=64, verbose_name="Gateway IP / Prefix")
    prefix = models.ForeignKey(
        to="ipam.Prefix",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_gateway_subnets",
        verbose_name="IPAM Prefix",
    )
    ip_address = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_gateway_subnets",
        verbose_name="IPAM IP Address",
    )
    scope_public = models.BooleanField(default=False, verbose_name="Advertised Externally (Public)")
    scope_shared = models.BooleanField(default=False, verbose_name="Shared Between VRFs")
    ctrl_nd = models.BooleanField(default=False, verbose_name="Neighbor Discovery (ND) RA")
    ctrl_querier = models.BooleanField(default=False, verbose_name="IGMP Querier")
    ctrl_no_default_gw = models.BooleanField(default=False, verbose_name="No Default SVI Gateway")
    is_virtual = models.BooleanField(default=False, verbose_name="Virtual Gateway")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "address_with_mask"]
        verbose_name = "Gateway Subnet"
        verbose_name_plural = "Gateway Subnets"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_subnet_key_digest_uniq"),
            models.CheckConstraint(
                check=(
                    (models.Q(bridge_domain__isnull=False) & models.Q(epg__isnull=True))
                    | (models.Q(bridge_domain__isnull=True) & models.Q(epg__isnull=False))
                ),
                name="aci_subnet_bd_xor_epg",
            ),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        owner = self.bridge_domain or self.epg
        return f"{owner} / {self.address_with_mask}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from owner BD or EPG."""
        if self.bridge_domain_id:
            self.fabric_id = self.bridge_domain.fabric_id
        elif self.epg_id:
            self.fabric_id = self.epg.fabric_id

    @property
    def resolved_context(self) -> Context | None:
        """Return the owning VRF Context via BD or EPG->BD."""
        if self.bridge_domain_id:
            return self.bridge_domain.context
        if self.epg_id:
            return self.epg.bridge_domain.context
        return None

    def get_intent_key(self) -> list[Any]:
        """Return canonical GatewaySubnet key preserving host bits."""
        owner_key = self.bridge_domain.get_intent_key() if self.bridge_domain_id else self.epg.get_intent_key()
        return ["GatewaySubnet", owner_key, self.address_with_mask]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize IP interface preserving host bits before validation."""
        if self.address_with_mask:
            self.address_with_mask = clean_ip_interface(self.address_with_mask, "address_with_mask")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce BD XOR EPG, core IPAM namespace/prefix/IP compatibility, and host-bit preservation."""
        ensure_exactly_one(
            {"bridge_domain": self.bridge_domain, "epg": self.epg},
            "GatewaySubnet must belong to exactly one BridgeDomain or EndpointGroup.",
        )
        self.sync_derived_scope()
        iface = ipaddress.ip_interface(self.address_with_mask)
        ctx = self.resolved_context

        if self.prefix is not None:
            core_net = ipaddress.ip_network(str(self.prefix.prefix), strict=False)
            if iface.network != core_net:
                raise ValidationError(
                    {"prefix": f"CORE_MISMATCH: IPAM Prefix '{core_net}' does not match subnet '{iface.network}'."}
                )
            if ctx is not None and ctx.vrf_id and self.prefix.namespace_id != ctx.vrf.namespace_id:
                raise ValidationError(
                    {"prefix": "CORE_MISMATCH: IPAM Prefix namespace does not match the mapped VRF namespace."}
                )

        if self.ip_address is not None:
            core_ip = ipaddress.ip_interface(str(self.ip_address.address))
            if core_ip != iface:
                raise ValidationError(
                    {"ip_address": f"CORE_MISMATCH: IPAM IPAddress '{core_ip}' does not match '{iface}'."}
                )
            if (
                ctx is not None
                and ctx.vrf_id
                and self.ip_address.parent_id
                and self.ip_address.parent.namespace_id != ctx.vrf.namespace_id
            ):
                raise ValidationError(
                    {"ip_address": "CORE_MISMATCH: IPAM IPAddress namespace does not match the mapped VRF namespace."}
                )

        super().clean()


class EpgDomain(AciFabricScopedModel):
    """Association between an EndpointGroup and a Domain (``fvRsDomAtt``)."""

    intent_type = "EpgDomain"

    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="domain_bindings",
        verbose_name="Endpoint Group (EPG)",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        related_name="epg_bindings",
        verbose_name="Domain",
    )
    deployment_immediacy = models.CharField(
        max_length=16,
        choices=ImmediacyChoices,
        default=ImmediacyChoices.LAZY,
        verbose_name="Deployment Immediacy",
    )
    resolution_immediacy = models.CharField(
        max_length=16,
        choices=ResolutionImmediacyChoices,
        default=ResolutionImmediacyChoices.IMMEDIATE,
        verbose_name="Resolution Immediacy",
    )
    primary_encap = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Primary VLAN ID",
    )
    secondary_encap = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Secondary VLAN ID",
    )
    switching_mode = models.CharField(max_length=32, blank=True, default="", verbose_name="VMM Switching Mode")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "epg__name", "domain__name"]
        verbose_name = "EPG Domain Binding"
        verbose_name_plural = "EPG Domain Bindings"
        constraints = [
            models.UniqueConstraint(fields=["epg", "domain"], name="aci_epgdom_epg_dom_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_epgdom_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.epg} -> {self.domain}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from EPG."""
        if self.epg_id:
            self.fabric_id = self.epg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical EpgDomain key."""
        return ["EpgDomain", self.epg.get_intent_key(), self.domain.get_intent_key()]

    def clean(self) -> None:
        """Validate same fabric and VMM-only attributes."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        if self.switching_mode and self.domain_id and self.domain.kind != DomainKindChoices.VMM:
            raise ValidationError({"switching_mode": "Switching mode applies only to VMM domains."})
        super().clean()


class StaticBinding(AciFabricScopedModel):
    """Static path binding (``fvRsPathAtt``) attaching an EPG to an AccessPath with a wire VLAN."""

    intent_type = "StaticBinding"

    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="static_bindings",
        verbose_name="Endpoint Group (EPG)",
    )
    path = models.ForeignKey(
        to="nautobot_aci_models.AccessPath",
        on_delete=models.PROTECT,
        related_name="static_bindings",
        verbose_name="Access Path",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="static_bindings",
        verbose_name="Resolving Domain",
        help_text="Required for designs. Discovered bindings can lack one, because APIC accepts an EPG without a domain.",
    )
    encap_vid = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Encapsulation VLAN ID",
    )
    primary_vid = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Primary VLAN ID",
    )
    vlan = models.ForeignKey(
        to="ipam.VLAN",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_static_bindings",
        verbose_name="IPAM VLAN",
    )
    mode = models.CharField(
        max_length=16,
        choices=BindingModeChoices,
        default=BindingModeChoices.REGULAR,
        verbose_name="Encapsulation Mode",
    )
    deployment_immediacy = models.CharField(
        max_length=16,
        choices=ImmediacyChoices,
        default=ImmediacyChoices.IMMEDIATE,
        verbose_name="Deployment Immediacy",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "epg__name", "path__path_key"]
        verbose_name = "Static Path Binding"
        verbose_name_plural = "Static Path Bindings"
        constraints = [
            models.UniqueConstraint(fields=["epg", "path"], name="aci_sbind_epg_path_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_sbind_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.epg} @ {self.path.path_key} (vlan-{self.encap_vid})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from EPG."""
        if self.epg_id:
            self.fabric_id = self.epg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical StaticBinding key (domain is resolution evidence, not APIC key)."""
        return ["StaticBinding", self.epg.get_intent_key(), self.path.get_intent_key()]

    def clean(self) -> None:
        """Validate same fabric, core IPAM VLAN tag/group match, and conflicting native/untagged or duplicate VID on same path."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.path, "path")
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        if self.domain_id is None and self.authority != AuthorityChoices.DISCOVERED:
            raise ValidationError({"domain": "A static binding requires the Domain that supplies its VLAN."})

        if self.vlan is not None:
            if self.vlan.vid != self.encap_vid:
                raise ValidationError(
                    {"vlan": f"CORE_MISMATCH: IPAM VLAN VID {self.vlan.vid} does not match encap_vid {self.encap_vid}."}
                )
            if (
                self.domain_id
                and self.domain.vlan_pool_id
                and self.domain.vlan_pool.vlan_group_id
                and self.vlan.vlan_group_id != self.domain.vlan_pool.vlan_group_id
            ):
                raise ValidationError(
                    {"vlan": "CORE_MISMATCH: IPAM VLAN does not belong to the resolving Domain's VLAN Group."}
                )

        if self.path_id:
            # Same path + same VID cannot bind to two competing EPGs.
            same_tag = StaticBinding.objects.filter(path_id=self.path_id, encap_vid=self.encap_vid).exclude(pk=self.pk)
            if same_tag.exists():
                raise ValidationError(
                    {"encap_vid": f"VLAN {self.encap_vid} is already bound to another EPG on this AccessPath."}
                )
            # Only one native or untagged mapping per path.
            if self.mode in (BindingModeChoices.NATIVE, BindingModeChoices.UNTAGGED):
                native_conflict = StaticBinding.objects.filter(
                    path_id=self.path_id,
                    mode__in=[BindingModeChoices.NATIVE, BindingModeChoices.UNTAGGED],
                ).exclude(pk=self.pk)
                if native_conflict.exists():
                    raise ValidationError(
                        {"mode": "An AccessPath cannot have multiple native or untagged EPG bindings."}
                    )

        super().clean()


class AaepBinding(AciFabricScopedModel):
    """AAEP-level EPG deployment binding (``infraRsFuncToEpg``)."""

    intent_type = "AaepBinding"

    aaep = models.ForeignKey(
        to="nautobot_aci_models.AttachableEntityProfile",
        on_delete=models.PROTECT,
        related_name="epg_bindings",
        verbose_name="AAEP",
    )
    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="aaep_bindings",
        verbose_name="Endpoint Group (EPG)",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        related_name="aaep_bindings",
        verbose_name="Resolving Domain",
    )
    encap_vid = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Encapsulation VLAN ID",
    )
    mode = models.CharField(
        max_length=16,
        choices=BindingModeChoices,
        default=BindingModeChoices.REGULAR,
        verbose_name="Encapsulation Mode",
    )
    deployment_immediacy = models.CharField(
        max_length=16,
        choices=ImmediacyChoices,
        default=ImmediacyChoices.IMMEDIATE,
        verbose_name="Deployment Immediacy",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "aaep__name", "epg__name"]
        verbose_name = "AAEP EPG Binding"
        verbose_name_plural = "AAEP EPG Bindings"
        constraints = [
            models.UniqueConstraint(fields=["aaep", "epg"], name="aci_aaepb_aaep_epg_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_aaepb_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.aaep} -> {self.epg} (vlan-{self.encap_vid})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from AAEP."""
        if self.aaep_id:
            self.fabric_id = self.aaep.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical AaepBinding key."""
        return ["AaepBinding", self.aaep.get_intent_key(), self.epg.get_intent_key()]

    def clean(self) -> None:
        """Validate same fabric across AAEP, EPG, and Domain."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.epg, "epg")
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        super().clean()
