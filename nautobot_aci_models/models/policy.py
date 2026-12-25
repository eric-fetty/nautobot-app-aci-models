"""T08-T09 Policy, contracts, VMM/container workloads, micro-EPGs, ESGs, and bounded EndpointSample."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from nautobot.apps.models import PrimaryModel

from nautobot_aci_models.choices import (
    ContainerKindChoices,
    ContainerOrchestratorChoices,
    ContractKindChoices,
    ContractRoleChoices,
    ContractScopeChoices,
    DomainKindChoices,
    EpgTypeChoices,
    EsgSelectorKindChoices,
    FilterActionChoices,
    FilterDirectionChoices,
    MicroMatchChoices,
    SubjectDirectionChoices,
    WorkloadOriginChoices,
)
from nautobot_aci_models.intent.graph import detect_graph_cycles
from nautobot_aci_models.models.base import (
    AciAliasModel,
    AciFabricScopedModel,
    clean_aci_name,
    clean_mac_address,
    clean_strict_prefix,
    ensure_exactly_one,
    ensure_same_fabric,
    in_different_contexts,
)


class Filter(AciAliasModel):
    """ACI Security Filter (``vzFilter``) scoped to an AciTenant."""

    intent_type = "Filter"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="filters",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="Filter Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "Security Filter"
        verbose_name_plural = "Security Filters"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_flt_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical Filter key."""
        return ["Filter", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate filter name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class FilterEntry(AciAliasModel):
    """Rule entry inside an ACI Filter (``vzEntry``)."""

    intent_type = "FilterEntry"

    aci_filter = models.ForeignKey(
        to="nautobot_aci_models.Filter",
        on_delete=models.PROTECT,
        related_name="entries",
        verbose_name="Security Filter",
    )
    name = models.CharField(max_length=255, verbose_name="Entry Name")
    ether_type = models.CharField(max_length=32, default="unspecified", verbose_name="EtherType")
    ip_protocol = models.CharField(max_length=32, blank=True, default="", verbose_name="IP Protocol")
    src_port_from = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(65535)],
        verbose_name="Source Port From",
    )
    src_port_to = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(65535)],
        verbose_name="Source Port To",
    )
    dst_port_from = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(65535)],
        verbose_name="Destination Port From",
    )
    dst_port_to = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(65535)],
        verbose_name="Destination Port To",
    )
    arp_opcode = models.CharField(max_length=32, blank=True, default="", verbose_name="ARP Opcode")
    icmp_type = models.CharField(max_length=32, blank=True, default="", verbose_name="ICMPv4 / ICMPv6 Type")
    tcp_flags = models.JSONField(default=list, blank=True, verbose_name="TCP Flags")
    stateful = models.BooleanField(default=False, verbose_name="Stateful")
    apply_to_frag = models.BooleanField(default=False, verbose_name="Apply to Fragments")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "aci_filter__name", "name"]
        verbose_name = "Filter Entry"
        verbose_name_plural = "Filter Entries"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_fent_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.aci_filter} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from filter."""
        if self.aci_filter_id:
            self.fabric_id = self.aci_filter.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical FilterEntry key."""
        return ["FilterEntry", self.aci_filter.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate entry name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce ordered 0-65535 ports only on TCP/UDP protocols and valid ARP/ICMP combinations."""
        self.sync_derived_scope()
        has_ports = any(
            p is not None for p in (self.src_port_from, self.src_port_to, self.dst_port_from, self.dst_port_to)
        )
        proto = (self.ip_protocol or "").lower()
        if has_ports and proto not in ("tcp", "udp"):
            raise ValidationError(
                {"ip_protocol": "Source/destination port intervals require IP protocol 'tcp' or 'udp'."}
            )
        if self.src_port_from is not None and self.src_port_to is not None and self.src_port_from > self.src_port_to:
            raise ValidationError({"src_port_to": "Source Port To must be >= Source Port From."})
        if self.dst_port_from is not None and self.dst_port_to is not None and self.dst_port_from > self.dst_port_to:
            raise ValidationError({"dst_port_to": "Destination Port To must be >= Destination Port From."})
        if self.arp_opcode and self.ether_type.lower() != "arp":
            raise ValidationError({"arp_opcode": "ARP opcode applies only when EtherType is 'arp'."})
        super().clean()


class Contract(AciAliasModel):
    """ACI Contract (standard ``vzBrCP``, taboo ``vzTaboo``, or OOB ``vzOOBBrCP``)."""

    intent_type = "Contract"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="contracts",
        verbose_name="ACI Tenant",
    )
    kind = models.CharField(
        max_length=16,
        choices=ContractKindChoices,
        default=ContractKindChoices.STANDARD,
        verbose_name="Contract Kind",
    )
    name = models.CharField(max_length=255, verbose_name="Contract Name")
    scope = models.CharField(
        max_length=16,
        choices=ContractScopeChoices,
        default=ContractScopeChoices.CONTEXT,
        verbose_name="Contract Scope",
    )
    priority = models.CharField(max_length=32, blank=True, default="", verbose_name="QoS Priority")
    dscp = models.CharField(max_length=32, blank=True, default="", verbose_name="Target DSCP")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "kind", "name"]
        verbose_name = "ACI Contract"
        verbose_name_plural = "ACI Contracts"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_ctr_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / {self.kind} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical Contract key."""
        return ["Contract", self.tenant.get_intent_key(), self.kind, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate contract name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class Subject(AciAliasModel):
    """Contract Subject (``vzSubj``) grouping filters and optional Service Graph bindings."""

    intent_type = "Subject"

    contract = models.ForeignKey(
        to="nautobot_aci_models.Contract",
        on_delete=models.PROTECT,
        related_name="subjects",
        verbose_name="Contract",
    )
    name = models.CharField(max_length=255, verbose_name="Subject Name")
    direction = models.CharField(
        max_length=16,
        choices=SubjectDirectionChoices,
        default=SubjectDirectionChoices.BOTH,
        verbose_name="Direction Mode",
    )
    reverse_ports = models.BooleanField(default=True, verbose_name="Reverse Filter Ports")
    match_criteria = models.CharField(
        max_length=64, blank=True, default="", verbose_name="Provider Label Match Criteria"
    )
    priority = models.CharField(max_length=32, blank=True, default="", verbose_name="QoS Priority")

    consumer_match_criteria = models.CharField(
        max_length=32, blank=True, default="", verbose_name="Consumer Match Criteria"
    )
    dscp = models.CharField(max_length=32, blank=True, default="", verbose_name="Target DSCP")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "contract__name", "name"]
        verbose_name = "Contract Subject"
        verbose_name_plural = "Contract Subjects"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_subj_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.contract} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from contract."""
        if self.contract_id:
            self.fabric_id = self.contract.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical Subject key."""
        return ["Subject", self.contract.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate subject name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class SubjectFilter(AciFabricScopedModel):
    """Directional attachment between a Subject and a Filter (``vzRsSubjFiltAtt`` / ``vzInTerm`` / ``vzOutTerm``)."""

    intent_type = "SubjectFilter"

    subject = models.ForeignKey(
        to="nautobot_aci_models.Subject",
        on_delete=models.PROTECT,
        related_name="subject_filters",
        verbose_name="Subject",
    )
    direction = models.CharField(
        max_length=16,
        choices=FilterDirectionChoices,
        default=FilterDirectionChoices.BOTH,
        verbose_name="Direction",
    )
    aci_filter = models.ForeignKey(
        to="nautobot_aci_models.Filter",
        on_delete=models.PROTECT,
        related_name="subject_attachments",
        verbose_name="Security Filter",
    )
    action = models.CharField(
        max_length=16,
        choices=FilterActionChoices,
        default=FilterActionChoices.PERMIT,
        verbose_name="Action",
    )
    priority = models.CharField(max_length=32, blank=True, default="", verbose_name="Rule Priority")
    log = models.BooleanField(default=False, verbose_name="Log Matches")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "subject__name", "direction"]
        verbose_name = "Subject Filter Attachment"
        verbose_name_plural = "Subject Filter Attachments"
        constraints = [
            models.UniqueConstraint(fields=["subject", "direction", "aci_filter"], name="aci_sflt_subj_dir_flt_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_sflt_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.subject} [{self.direction}] -> {self.aci_filter}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from subject."""
        if self.subject_id:
            self.fabric_id = self.subject.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical SubjectFilter key."""
        return ["SubjectFilter", self.subject.get_intent_key(), self.direction, self.aci_filter.get_intent_key()]

    def clean(self) -> None:
        """Disallow mixing 'both' and directional ('in'/'out') filters on the same Subject."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.aci_filter, "aci_filter")
        if self.subject_id:
            if self.subject.direction == SubjectDirectionChoices.BOTH and self.direction != FilterDirectionChoices.BOTH:
                raise ValidationError(
                    {"direction": "Subject mode 'both' only allows direction='both' filter attachments."}
                )
            if (
                self.subject.direction == SubjectDirectionChoices.DIRECTIONAL
                and self.direction == FilterDirectionChoices.BOTH
            ):
                raise ValidationError({"direction": "Directional subjects require direction='in' or 'out'."})
            existing_dirs = set(
                SubjectFilter.objects.filter(subject_id=self.subject_id)
                .exclude(pk=self.pk)
                .values_list("direction", flat=True)
            )
            if self.direction == FilterDirectionChoices.BOTH and (existing_dirs - {FilterDirectionChoices.BOTH}):
                raise ValidationError("Cannot mix 'both' and directional ('in'/'out') filters on one Subject.")
            if self.direction != FilterDirectionChoices.BOTH and FilterDirectionChoices.BOTH in existing_dirs:
                raise ValidationError("Cannot mix directional ('in'/'out') and 'both' filters on one Subject.")
        super().clean()


class ContractInterface(AciAliasModel):
    """Imported/exported Contract Interface (``vzCPIf``) for cross-tenant contract consumption."""

    intent_type = "ContractInterface"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="contract_interfaces",
        verbose_name="Consuming ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="Contract Interface Name")
    source_contract = models.ForeignKey(
        to="nautobot_aci_models.Contract",
        on_delete=models.PROTECT,
        related_name="exported_interfaces",
        verbose_name="Source Contract",
    )
    consuming_tenants = models.ManyToManyField(
        to="nautobot_aci_models.AciTenant",
        blank=True,
        related_name="consumed_contract_interfaces",
        verbose_name="Consuming ACI Tenants",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "Contract Interface"
        verbose_name_plural = "Contract Interfaces"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_cif_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / {self.name} -> {self.source_contract}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ContractInterface key."""
        return ["ContractInterface", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce same fabric and global scope for cross-tenant export."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.source_contract, "source_contract")
        if (
            self.source_contract_id
            and self.tenant_id
            and self.source_contract.tenant_id != self.tenant_id
            and self.source_contract.scope != ContractScopeChoices.GLOBAL
        ):
            raise ValidationError(
                {"source_contract": "Cross-tenant ContractInterface requires source contract scope='global'."}
            )
        super().clean()


class ContractBinding(AciFabricScopedModel):
    """Directional contract binding attaching one target (EPG/ESG/ExternalEpg/ManagementEpg/Context) to a Contract or ContractInterface."""

    intent_type = "ContractBinding"

    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="contract_bindings",
        verbose_name="Endpoint Group (EPG)",
    )
    esg = models.ForeignKey(
        to="nautobot_aci_models.SecurityGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="contract_bindings",
        verbose_name="Security Group (ESG)",
    )
    external_epg = models.ForeignKey(
        to="nautobot_aci_models.ExternalEpg",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="contract_bindings",
        verbose_name="External EPG",
    )
    management_epg = models.ForeignKey(
        to="nautobot_aci_models.ManagementEpg",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="contract_bindings",
        verbose_name="Management EPG",
    )
    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="vzany_contract_bindings",
        verbose_name="VRF Context (vzAny)",
    )
    role = models.CharField(
        max_length=24,
        choices=ContractRoleChoices,
        verbose_name="Binding Role",
    )
    contract = models.ForeignKey(
        to="nautobot_aci_models.Contract",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bindings",
        verbose_name="Contract",
    )
    contract_interface = models.ForeignKey(
        to="nautobot_aci_models.ContractInterface",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bindings",
        verbose_name="Contract Interface",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "role"]
        verbose_name = "Contract Binding"
        verbose_name_plural = "Contract Bindings"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_cbind_key_digest_uniq"),
            models.CheckConstraint(
                check=(
                    (models.Q(contract__isnull=False) & models.Q(contract_interface__isnull=True))
                    | (models.Q(contract__isnull=True) & models.Q(contract_interface__isnull=False))
                ),
                name="aci_cbind_ctr_xor_iface",
            ),
        ]

    @property
    def target(self) -> Any:
        """Return the single populated target object."""
        return self.epg or self.esg or self.external_epg or self.management_epg or self.context

    @property
    def target_tenant(self) -> Any:
        """Return the AciTenant owning the target object."""
        if self.epg_id:
            return self.epg.application.tenant
        if self.esg_id:
            return self.esg.application.tenant
        if self.external_epg_id:
            return self.external_epg.tenant
        if self.management_epg_id:
            return self.management_epg.tenant
        if self.context_id:
            return self.context.tenant
        return None

    def __str__(self) -> str:
        """Return display representation."""
        ref = self.contract or self.contract_interface
        return f"{self.target} [{self.role}] {ref}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from the target object."""
        tgt = self.target
        if tgt is not None:
            self.fabric_id = tgt.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ContractBinding key."""
        tgt = self.target
        ref = self.contract or self.contract_interface
        return ["ContractBinding", tgt.get_intent_key(), self.role, ref.get_intent_key()]

    def clean(self) -> None:
        """Enforce exactly-one target, exactly-one reference, role compatibility, and cross-tenant rules."""
        ensure_exactly_one(
            {
                "epg": self.epg,
                "esg": self.esg,
                "external_epg": self.external_epg,
                "management_epg": self.management_epg,
                "context": self.context,
            },
            "ContractBinding must specify exactly one target (EPG, ESG, ExternalEpg, ManagementEpg, or Context).",
        )
        ensure_exactly_one(
            {"contract": self.contract, "contract_interface": self.contract_interface},
            "ContractBinding must specify exactly one Contract or ContractInterface.",
        )
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.contract, "contract")
        ensure_same_fabric(self.fabric_id, self.contract_interface, "contract_interface")

        if self.role == ContractRoleChoices.CONSUME_INTERFACE:
            if not self.contract_interface_id:
                raise ValidationError({"contract_interface": "role='consume_interface' requires a ContractInterface."})
        elif self.contract_interface_id:
            raise ValidationError({"role": "ContractInterface bindings must use role='consume_interface'."})

        if self.contract_id:
            if self.contract.kind == ContractKindChoices.TABOO and self.role != ContractRoleChoices.PROTECT:
                raise ValidationError({"role": "Taboo contracts must use role='protect'."})
            if self.role == ContractRoleChoices.PROTECT and self.contract.kind != ContractKindChoices.TABOO:
                raise ValidationError({"role": "role='protect' requires a taboo Contract."})
            tgt_tenant = self.target_tenant
            if (
                tgt_tenant is not None
                and self.contract.tenant_id != tgt_tenant.pk
                and self.contract.tenant.name != "common"
            ):
                raise ValidationError(
                    {
                        "contract": (
                            "Cross-tenant private Contract cannot be bound directly; "
                            "use tenant 'common' or an explicit ContractInterface."
                        )
                    }
                )
        super().clean()


class ContractInheritance(AciFabricScopedModel):
    """EPG contract master inheritance (``fvRsSecInherited``) rejecting self-links, cycles, and cross-VRF."""

    intent_type = "ContractInheritance"

    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="inherited_contracts",
        verbose_name="Endpoint Group (EPG)",
    )
    source_epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="contract_inheritors",
        verbose_name="Contract Master EPG",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "epg__name", "source_epg__name"]
        verbose_name = "Contract Inheritance"
        verbose_name_plural = "Contract Inheritances"
        constraints = [
            models.UniqueConstraint(fields=["epg", "source_epg"], name="aci_cinh_epg_src_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_cinh_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.epg} inherits from {self.source_epg}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from EPG."""
        if self.epg_id:
            self.fabric_id = self.epg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ContractInheritance key."""
        return ["ContractInheritance", self.epg.get_intent_key(), self.source_epg.get_intent_key()]

    def clean(self) -> None:
        """Reject self-inheritance, cross-fabric, incompatible VRF contexts, and cycles."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.source_epg, "source_epg")
        if self.epg_id == self.source_epg_id:
            raise ValidationError("An EPG cannot inherit contracts from itself.")
        if in_different_contexts(self.epg.bridge_domain.context_id, self.source_epg.bridge_domain.context_id):
            raise ValidationError(
                {"source_epg": "Contract inheritance requires both EPGs to share the same VRF Context."}
            )
        edges = list(
            ContractInheritance.objects.filter(fabric_id=self.fabric_id)
            .exclude(pk=self.pk)
            .values_list("epg_id", "source_epg_id")
        )
        str_edges = [(str(a), str(b)) for a, b in edges] + [(str(self.epg_id), str(self.source_epg_id))]
        if detect_graph_cycles(str_edges):
            raise ValidationError("ContractInheritance would create a cycle.")
        super().clean()


class VmmController(AciFabricScopedModel):
    """VMM Controller association inside a VMM Domain (no hypervisor credentials)."""

    intent_type = "VmmController"

    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        related_name="vmm_controllers",
        verbose_name="VMM Domain",
    )
    name = models.CharField(max_length=255, verbose_name="VMM Controller Name")
    vendor = models.CharField(max_length=64, verbose_name="VMM Vendor")
    controller = models.ForeignKey(
        to="dcim.Controller",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_vmm_controllers",
        verbose_name="Nautobot Controller",
    )
    clusters = models.ManyToManyField(
        to="virtualization.Cluster",
        blank=True,
        related_name="aci_vmm_controllers",
        verbose_name="Virtualization Clusters",
    )
    switch_type = models.CharField(max_length=64, blank=True, default="", verbose_name="Virtual Switch Type")
    datacenter = models.CharField(max_length=255, blank=True, default="", verbose_name="Datacenter Identifier")
    integration = models.ForeignKey(
        to="extras.ExternalIntegration",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_vmm_controllers",
        verbose_name="External Integration",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "domain__name", "name"]
        verbose_name = "VMM Controller"
        verbose_name_plural = "VMM Controllers"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_vmmctrl_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.domain} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from domain."""
        if self.domain_id:
            self.fabric_id = self.domain.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical VmmController key."""
        return ["VmmController", self.domain.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name and vendor."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        if self.vendor is not None:
            self.vendor = clean_aci_name(self.vendor, "vendor")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Ensure target domain is a VMM domain."""
        self.sync_derived_scope()
        if self.domain_id and self.domain.kind != DomainKindChoices.VMM:
            raise ValidationError({"domain": "VmmController must attach to a VMM Domain."})
        super().clean()


class WorkloadBinding(AciFabricScopedModel):
    """Association between an EPG and a virtualization VMInterface."""

    intent_type = "WorkloadBinding"

    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="workload_bindings",
        verbose_name="Endpoint Group (EPG)",
    )
    vm_interface = models.ForeignKey(
        to="virtualization.VMInterface",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_workload_bindings",
        verbose_name="VM Interface",
    )
    interface_key = models.CharField(max_length=255, verbose_name="Workload Interface Identifier")
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        related_name="workload_bindings",
        verbose_name="VMM Domain",
    )
    port_group_id = models.CharField(max_length=255, blank=True, default="", verbose_name="Port Group ID")
    origin = models.CharField(
        max_length=16,
        choices=WorkloadOriginChoices,
        default=WorkloadOriginChoices.DYNAMIC,
        verbose_name="Binding Origin",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "epg__name", "interface_key"]
        verbose_name = "Workload Binding"
        verbose_name_plural = "Workload Bindings"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_wbind_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.epg} <-> {self.interface_key}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from EPG."""
        if self.epg_id:
            self.fabric_id = self.epg.fabric_id
        if self.vm_interface_id and not self.interface_key:
            self.interface_key = f"{self.vm_interface.virtual_machine.name}:{self.vm_interface.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical WorkloadBinding key."""
        return ["WorkloadBinding", self.epg.get_intent_key(), self.interface_key]

    def clean(self) -> None:
        """Validate same fabric across EPG and Domain."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        super().clean()


class ContainerMapping(AciFabricScopedModel):
    """Kubernetes / OpenShift CNI & VMM-Lite mapping to an ACI EPG (inventory only for K8s resources)."""

    intent_type = "ContainerMapping"

    cluster_key = models.CharField(max_length=255, verbose_name="Cluster Key")
    kind = models.CharField(max_length=24, choices=ContainerKindChoices, verbose_name="Resource Kind")
    namespace = models.CharField(max_length=255, blank=True, default="", verbose_name="Workload Namespace")
    resource = models.CharField(max_length=255, blank=True, default="", verbose_name="Workload Resource Name")
    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="container_mappings",
        verbose_name="Endpoint Group (EPG)",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="container_mappings",
        verbose_name="VMM Domain",
    )
    aaep = models.ForeignKey(
        to="nautobot_aci_models.AttachableEntityProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="container_mappings",
        verbose_name="AAEP",
    )
    orchestrator = models.CharField(
        max_length=20,
        choices=ContainerOrchestratorChoices,
        default=ContainerOrchestratorChoices.KUBERNETES,
        verbose_name="Container Orchestrator",
    )
    vlan_id = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="VLAN ID",
    )
    active_use = models.BooleanField(default=False, verbose_name="Active Workload In Use")
    port_group_ref = models.CharField(max_length=255, blank=True, default="", verbose_name="Port Group / NAD Reference")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "cluster_key", "kind", "namespace", "resource"]
        verbose_name = "Container / VMM-Lite Mapping"
        verbose_name_plural = "Container / VMM-Lite Mappings"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_cmap_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.cluster_key} [{self.kind}] {self.namespace}/{self.resource}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from EPG."""
        if self.epg_id:
            self.fabric_id = self.epg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ContainerMapping key."""
        return [
            "ContainerMapping",
            ["Fabric", self.fabric.key],
            self.cluster_key,
            self.kind,
            self.namespace,
            self.resource,
        ]

    def clean(self) -> None:
        """Validate fabric alignment and non-wildcard keys."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        ensure_same_fabric(self.fabric_id, self.aaep, "aaep")
        if "*" in self.namespace or "*" in self.resource:
            raise ValidationError("Use empty strings for inapplicable ContainerMapping key parts, not wildcards.")
        super().clean()


class MicroCriterion(AciFabricScopedModel):
    """Micro-EPG classification criterion (``fvCrtrn`` / attribute match)."""

    intent_type = "MicroCriterion"

    micro_epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="micro_criteria",
        verbose_name="Micro-EPG",
    )
    group = models.CharField(max_length=128, default="default", verbose_name="Criterion Group")
    sequence = models.PositiveIntegerField(validators=[MinValueValidator(1)], verbose_name="Sequence")
    attribute_type = models.CharField(max_length=64, verbose_name="Attribute Type")
    comparison = models.CharField(max_length=32, default="equals", verbose_name="Comparison Operator")
    value = models.CharField(max_length=255, verbose_name="Match Value")
    group_match = models.CharField(
        max_length=16,
        choices=MicroMatchChoices,
        default=MicroMatchChoices.ALL,
        verbose_name="Group Match Mode",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "micro_epg__name", "group", "sequence"]
        verbose_name = "Micro-EPG Criterion"
        verbose_name_plural = "Micro-EPG Criteria"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_mcrit_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.micro_epg} / {self.group} #{self.sequence}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from micro-EPG."""
        if self.micro_epg_id:
            self.fabric_id = self.micro_epg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical MicroCriterion key."""
        return ["MicroCriterion", self.micro_epg.get_intent_key(), self.group, self.sequence]

    def clean(self) -> None:
        """Require a micro-EPG with a valid base EPG."""
        self.sync_derived_scope()
        if self.micro_epg_id and (self.micro_epg.epg_type != EpgTypeChoices.MICRO or not self.micro_epg.base_epg_id):
            raise ValidationError(
                {"micro_epg": "MicroCriterion requires an EndpointGroup with epg_type='micro' and base_epg set."}
            )
        super().clean()


class SecurityGroup(AciAliasModel):
    """ACI Endpoint Security Group (ESG, ``fvESg``) scoped to an ApplicationProfile and one VRF Context."""

    intent_type = "SecurityGroup"

    application = models.ForeignKey(
        to="nautobot_aci_models.ApplicationProfile",
        on_delete=models.PROTECT,
        related_name="esgs",
        verbose_name="Application Profile",
    )
    name = models.CharField(max_length=255, verbose_name="ESG Name")
    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        related_name="esgs",
        verbose_name="VRF (Context)",
    )
    preferred_group_member = models.BooleanField(default=False, verbose_name="Preferred Group Member")
    intra_esg_isolation = models.BooleanField(default=False, verbose_name="Intra-ESG Isolation")

    # Generated by the controller, for troubleshooting. Never part of a design.
    pc_tag = models.PositiveIntegerField(null=True, blank=True, editable=False, verbose_name="Policy Tag (pcTag)")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "application__name", "name"]
        verbose_name = "Endpoint Security Group (ESG)"
        verbose_name_plural = "Endpoint Security Groups (ESGs)"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_esg_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.application} / ESG:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from application profile."""
        if self.application_id:
            self.fabric_id = self.application.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical SecurityGroup key."""
        return ["SecurityGroup", self.application.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate context fabric and tenant/common scope."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.context, "context")
        if self.context_id and self.application_id:
            if self.context.tenant_id != self.application.tenant_id and self.context.tenant.name != "common":
                raise ValidationError({"context": "ESG Context must belong to the same ACI Tenant or tenant 'common'."})
        super().clean()


class SecuritySelector(AciFabricScopedModel):
    """ESG membership selector (EPG, IP prefix, tag, external EPG, or external prefix)."""

    intent_type = "SecuritySelector"

    esg = models.ForeignKey(
        to="nautobot_aci_models.SecurityGroup",
        on_delete=models.PROTECT,
        related_name="selectors",
        verbose_name="Security Group (ESG)",
    )
    kind = models.CharField(max_length=24, choices=EsgSelectorKindChoices, verbose_name="Selector Kind")
    selector_key = models.CharField(max_length=255, verbose_name="Selector Key")
    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="esg_selectors",
        verbose_name="Matched EPG",
    )
    external_epg = models.ForeignKey(
        to="nautobot_aci_models.ExternalEpg",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="esg_selectors",
        verbose_name="Matched External EPG",
    )
    comparison = models.CharField(max_length=32, default="equals", verbose_name="Comparison")
    match_value = models.CharField(max_length=255, blank=True, default="", verbose_name="Match Value")
    priority = models.PositiveIntegerField(null=True, blank=True, verbose_name="Priority")
    inherit_contracts = models.BooleanField(default=False, verbose_name="Inherit EPG Contracts")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "esg__name", "kind", "selector_key"]
        verbose_name = "ESG Selector"
        verbose_name_plural = "ESG Selectors"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_esgsel_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.esg} [{self.kind}] {self.selector_key}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from ESG."""
        if self.esg_id:
            self.fabric_id = self.esg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical SecuritySelector key."""
        return ["SecuritySelector", self.esg.get_intent_key(), self.kind, self.selector_key]

    def clean(self) -> None:
        """Enforce typed target match and strictly same VRF Context (reject cross-VRF subscription)."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.epg, "epg")
        ensure_same_fabric(self.fabric_id, self.external_epg, "external_epg")

        if self.kind == EsgSelectorKindChoices.EPG:
            if not self.epg_id or self.external_epg_id is not None:
                raise ValidationError({"epg": "EPG selector requires 'epg' and must not set 'external_epg'."})
            if in_different_contexts(self.epg.bridge_domain.context_id, self.esg.context_id):
                raise ValidationError(
                    {"epg": "Cross-VRF ESG EPG selector is prohibited; EPG must share the ESG's VRF Context."}
                )
        elif self.kind == EsgSelectorKindChoices.EXTERNAL_EPG:
            if not self.external_epg_id or self.epg_id is not None:
                raise ValidationError({"external_epg": "External EPG selector requires 'external_epg'."})
            if self.external_epg.l3out_id and in_different_contexts(
                self.external_epg.l3out.context_id, self.esg.context_id
            ):
                raise ValidationError({"external_epg": "External EPG must belong to the same VRF Context as the ESG."})
        elif self.kind in (EsgSelectorKindChoices.IP_PREFIX, EsgSelectorKindChoices.EXTERNAL_PREFIX):
            if self.epg_id is not None or self.external_epg_id is not None:
                raise ValidationError("Prefix selectors must not set EPG or External EPG references.")
            self.selector_key = clean_strict_prefix(self.selector_key, "selector_key")
        elif self.kind == EsgSelectorKindChoices.TAG:
            if self.epg_id is not None or self.external_epg_id is not None:
                raise ValidationError("Tag selectors must not set EPG or External EPG references.")
        super().clean()


class EndpointSample(PrimaryModel):
    """Optional bounded operational endpoint cache (off by default, excluded from intent exports & change logs)."""

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        related_name="endpoint_samples",
        verbose_name="Fabric",
    )
    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="endpoint_samples",
        verbose_name="Endpoint Group (EPG)",
    )
    mac = models.CharField(max_length=17, verbose_name="MAC Address")
    path_key = models.CharField(max_length=255, verbose_name="Observed Path DN")
    ips = models.JSONField(default=list, blank=True, verbose_name="Observed IP Addresses")
    learned_source = models.CharField(max_length=64, blank=True, default="", verbose_name="Learned Source")
    last_seen = models.DateTimeField(verbose_name="Last Seen (UTC)")
    expires_at = models.DateTimeField(db_index=True, verbose_name="Expires At (UTC)")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "mac"]
        verbose_name = "Endpoint Sample (Operational Cache)"
        verbose_name_plural = "Endpoint Samples (Operational Cache)"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "epg", "mac", "path_key"], name="aci_epsamp_key_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.mac} @ {self.path_key}"

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize MAC address."""
        if self.mac:
            self.mac = clean_mac_address(self.mac, "mac")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Ensure EPG belongs to same Fabric."""
        if self.epg_id:
            self.fabric_id = self.epg.fabric_id
        super().clean()
