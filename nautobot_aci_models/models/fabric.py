"""T03-T04 Fabric topology, controller members, nodes, links, protection groups, FEX, and access paths."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from nautobot.apps.models import extras_features

from nautobot_aci_models.choices import (
    AuthorityChoices,
    ClusterKindChoices,
    ControllerRoleChoices,
    DeploymentKindChoices,
    FormFactorChoices,
    LinkRoleChoices,
    MeshChoices,
    NodeFunctionChoices,
    NodeRoleChoices,
    PathKindChoices,
    PodKindChoices,
    ProtectionModeChoices,
)
from nautobot_aci_models.intent.canonical import CanonicalCodecError
from nautobot_aci_models.intent.paths import (
    ParsedAccessPath,
    build_access_path_dn,
    describe_access_path,
    parse_access_path_dn,
)
from nautobot_aci_models.models.base import (
    AciAliasModel,
    AciFabricScopedModel,
    AciRootModel,
    clean_aci_name,
    clean_ip_address,
    ensure_same_fabric,
)


@extras_features("statuses")
class Fabric(AciRootModel):
    """One APIC policy domain root (standalone or Multi-Pod)."""

    intent_type = "Fabric"
    key_source = ("display_name",)

    key = models.CharField(max_length=63, blank=True, unique=True, verbose_name="Fabric Key")
    display_name = models.CharField(max_length=255, verbose_name="Display Name")
    controller = models.OneToOneField(
        to="dcim.Controller",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_fabric",
        verbose_name="Controller",
    )
    managed_group = models.ForeignKey(
        to="dcim.ControllerManagedDeviceGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_fabrics",
        verbose_name="Managed Device Group",
    )
    software_version = models.ForeignKey(
        to="dcim.SoftwareVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_fabrics",
        verbose_name="APIC Software Version",
    )
    raw_release = models.CharField(max_length=64, blank=True, default="", verbose_name="APIC Release String")
    fabric_id = models.PositiveIntegerField(null=True, blank=True, verbose_name="Fabric ID")
    infra_vlan = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Infrastructure VLAN",
    )
    fabric_asn = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4294967295)],
        verbose_name="Fabric BGP ASN",
    )
    cluster_kind = models.CharField(
        max_length=20,
        choices=ClusterKindChoices,
        default=ClusterKindChoices.UNKNOWN,
        verbose_name="APIC Cluster Kind",
    )
    deployment = models.CharField(
        max_length=20,
        choices=DeploymentKindChoices,
        default=DeploymentKindChoices.STANDARD,
        verbose_name="Deployment Architecture",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["key"]
        verbose_name = "ACI Fabric"
        verbose_name_plural = "ACI Fabrics"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_fabric_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.display_name} ({self.key})"

    def get_intent_key(self) -> list[Any]:
        """Return canonical Fabric key."""
        return ["Fabric", self.key]

    @property
    def is_multipod(self) -> bool:
        """Derive Multi-Pod status strictly from Pod count."""
        return self.pods.count() > 1

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate the display name, which the key is made from."""
        if self.display_name is not None:
            self.display_name = clean_aci_name(self.display_name, "display_name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce controller/managed-group compatibility and key immutability."""
        if self.managed_group is not None and self.controller is not None:
            if self.managed_group.controller_id != self.controller_id:
                raise ValidationError({"managed_group": "Managed Device Group must belong to the linked Controller."})
        super().clean()


class Pod(AciFabricScopedModel):
    """Logical Pod within an ACI Fabric."""

    intent_type = "Pod"

    number = models.PositiveIntegerField(validators=[MinValueValidator(1)], verbose_name="Pod ID")
    name = models.CharField(max_length=255, verbose_name="Pod Name")
    locations = models.ManyToManyField(
        to="dcim.Location",
        blank=True,
        related_name="aci_pods",
        verbose_name="Locations",
    )
    kind = models.CharField(
        max_length=20,
        choices=PodKindChoices,
        default=PodKindChoices.PHYSICAL,
        verbose_name="Pod Kind",
    )
    managed_group = models.ForeignKey(
        to="dcim.ControllerManagedDeviceGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_pods",
        verbose_name="Managed Device Group",
    )
    mesh = models.CharField(
        max_length=20,
        choices=MeshChoices,
        default=MeshChoices.FULL,
        verbose_name="Spine/Leaf Mesh",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "number"]
        verbose_name = "ACI Pod"
        verbose_name_plural = "ACI Pods"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "number"], name="aci_pod_fabric_num_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_pod_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / Pod {self.number} ({self.name})"

    def get_intent_key(self) -> list[Any]:
        """Return canonical Pod key."""
        return ["Pod", ["Fabric", self.fabric.key], self.number]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate pod name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate managed group controller alignment."""
        if self.managed_group is not None and self.fabric_id and self.fabric.controller_id:
            if self.managed_group.controller_id != self.fabric.controller_id:
                raise ValidationError(
                    {"managed_group": "Pod Managed Device Group must belong to the Fabric's Controller."}
                )
        super().clean()


class ControllerMember(AciAliasModel):
    """Individual APIC cluster member (physical or virtual, active or standby)."""

    intent_type = "ControllerMember"

    member_id = models.PositiveIntegerField(validators=[MinValueValidator(1)], verbose_name="APIC Member ID")
    pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="controller_members",
        verbose_name="Pod",
    )
    role = models.CharField(
        max_length=20,
        choices=ControllerRoleChoices,
        default=ControllerRoleChoices.ACTIVE,
        verbose_name="HA Role",
    )
    form_factor = models.CharField(
        max_length=20,
        choices=FormFactorChoices,
        default=FormFactorChoices.PHYSICAL,
        verbose_name="Form Factor",
    )
    device = models.ForeignKey(
        to="dcim.Device",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_controller_members",
        verbose_name="DCIM Device",
    )
    virtual_machine = models.ForeignKey(
        to="virtualization.VirtualMachine",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_controller_members",
        verbose_name="Virtual Machine",
    )
    inband_ip = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_inband_controllers",
        verbose_name="In-Band IP Address",
    )
    oob_ip = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_oob_controllers",
        verbose_name="OOB IP Address",
    )

    # Facts from the controller. They describe the running system, so they are never part of a design.
    node_name = models.CharField(max_length=255, blank=True, default="", editable=False, verbose_name="APIC Name")
    serial = models.CharField(max_length=64, blank=True, default="", editable=False, verbose_name="Serial Number")
    hardware_model = models.CharField(max_length=64, blank=True, default="", editable=False, verbose_name="Model")
    running_release = models.CharField(
        max_length=64, blank=True, default="", editable=False, verbose_name="Running Release"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "member_id"]
        verbose_name = "APIC Controller Member"
        verbose_name_plural = "APIC Controller Members"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "member_id"], name="aci_ctrl_mem_fab_id_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_ctrl_mem_key_uniq"),
            models.CheckConstraint(
                check=~(models.Q(device__isnull=False) & models.Q(virtual_machine__isnull=False)),
                name="aci_ctrl_mem_dev_xor_vm",
            ),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / APIC-{self.member_id}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical ControllerMember key."""
        return ["ControllerMember", ["Fabric", self.fabric.key], self.member_id]

    def clean(self) -> None:
        """Validate device/VM exclusivity, form factor match, pod scope, and HA group membership."""
        if self.device is not None and self.virtual_machine is not None:
            raise ValidationError("A ControllerMember cannot reference both a DCIM Device and a Virtual Machine.")
        if self.device is not None and self.form_factor != FormFactorChoices.PHYSICAL:
            raise ValidationError({"device": "Physical DCIM Device requires form_factor='physical'."})
        if self.virtual_machine is not None and self.form_factor != FormFactorChoices.VIRTUAL:
            raise ValidationError({"virtual_machine": "Virtual Machine requires form_factor='virtual'."})
        ensure_same_fabric(self.fabric_id, self.pod, "pod")
        if (
            self.device is not None
            and self.fabric_id
            and self.fabric.controller_id
            and self.fabric.controller.controller_device_redundancy_group_id
        ):
            rg = self.fabric.controller.controller_device_redundancy_group
            if self.device.device_redundancy_group_id and self.device.device_redundancy_group_id != rg.pk:
                raise ValidationError(
                    {"device": "Controller member Device belongs to a different Device Redundancy Group."}
                )
        super().clean()


class FabricNode(AciAliasModel):
    """Switch node (leaf or spine) registered in a Fabric; node_id is unique fabric-wide across pods."""

    intent_type = "FabricNode"

    pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        related_name="nodes",
        verbose_name="Pod",
    )
    node_id = models.PositiveIntegerField(validators=[MinValueValidator(1)], verbose_name="Node ID")
    name = models.CharField(max_length=255, verbose_name="Node Name")
    role = models.CharField(
        max_length=16,
        choices=NodeRoleChoices,
        default=NodeRoleChoices.LEAF,
        verbose_name="Node Role",
    )
    tier = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(2)],
        verbose_name="Leaf Tier",
    )
    functions = models.JSONField(default=list, blank=True, verbose_name="Node Functions")
    device = models.OneToOneField(
        to="dcim.Device",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_fabric_node",
        verbose_name="DCIM Device",
    )
    planned_serial = models.CharField(max_length=128, blank=True, default="", verbose_name="Planned Serial Number")
    software_version = models.ForeignKey(
        to="dcim.SoftwareVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_fabric_nodes",
        verbose_name="Switch Software Version",
    )
    tep = models.CharField(max_length=64, blank=True, default="", verbose_name="TEP Address")
    remote_location = models.ForeignKey(
        to="nautobot_aci_models.RemoteLocation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="nodes",
        verbose_name="Remote Location",
    )

    # Facts from the controller. They describe the running system, so they are never part of a design.
    hardware_model = models.CharField(max_length=64, blank=True, default="", editable=False, verbose_name="Model")
    running_release = models.CharField(
        max_length=64, blank=True, default="", editable=False, verbose_name="Running Release"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "node_id"]
        verbose_name = "ACI Fabric Node"
        verbose_name_plural = "ACI Fabric Nodes"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "node_id"], name="aci_node_fabric_id_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_node_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / Node {self.node_id} ({self.name})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from pod."""
        if self.pod_id:
            self.fabric_id = self.pod.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical FabricNode key."""
        return ["FabricNode", ["Fabric", self.fabric.key], self.node_id]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name and normalize TEP address."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        if self.tep:
            self.tep = clean_ip_address(self.tep, "tep")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce pod fabric match, leaf-only tier, valid functions set, and remote location scope."""
        if self.pod_id:
            if self.fabric_id and self.fabric_id != self.pod.fabric_id:
                raise ValidationError({"pod": "Pod must belong to the same Fabric."})
            self.fabric_id = self.pod.fabric_id
        if self.role == NodeRoleChoices.SPINE and self.tier is not None:
            raise ValidationError({"tier": "Tier (1 or 2) applies only to leaf nodes."})
        if self.role == NodeRoleChoices.LEAF and self.tier is None:
            self.tier = 1
        valid_funcs = set(NodeFunctionChoices.values())
        if not isinstance(self.functions, list):
            raise ValidationError({"functions": "Functions must be a list of function choices."})
        invalid = [f for f in self.functions if f not in valid_funcs]
        if invalid:
            raise ValidationError({"functions": f"Invalid node functions: {invalid}."})
        self.functions = sorted(set(self.functions))
        ensure_same_fabric(self.fabric_id, self.remote_location, "remote_location")
        super().clean()


class NodeLink(AciFabricScopedModel):
    """Logical inter-switch link between two FabricNodes (sorted endpoints)."""

    intent_type = "NodeLink"

    node_a = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="links_a",
        verbose_name="Node A",
    )
    port_a = models.CharField(max_length=64, verbose_name="Port A")
    node_b = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="links_b",
        verbose_name="Node B",
    )
    port_b = models.CharField(max_length=64, verbose_name="Port B")
    endpoint_a = models.CharField(max_length=128, editable=False, verbose_name="Canonical Endpoint A")
    endpoint_b = models.CharField(max_length=128, editable=False, verbose_name="Canonical Endpoint B")
    role = models.CharField(
        max_length=20,
        choices=LinkRoleChoices,
        default=LinkRoleChoices.FABRIC,
        verbose_name="Link Role",
    )
    # pylint-nautobot only knows this rule when the locked Nautobot is 3.2 or newer.
    cable = models.ForeignKey(  # pylint: disable=unknown-option-value,nb-deprecated-cable-lookup
        to="dcim.Cable",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_node_links",
        verbose_name="DCIM Cable",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "endpoint_a", "endpoint_b"]
        verbose_name = "ACI Node Link"
        verbose_name_plural = "ACI Node Links"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "endpoint_a", "endpoint_b"], name="aci_link_endpoints_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_link_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key}: {self.endpoint_a} <-> {self.endpoint_b}"

    def sync_derived_scope(self) -> None:
        """Derive fabric and canonical sorted endpoints."""
        if self.node_a_id:
            self.fabric_id = self.node_a.fabric_id
        if self.node_a_id and self.node_b_id and self.port_a and self.port_b:
            ep_a = f"{self.node_a.node_id}:{self.port_a}"
            ep_b = f"{self.node_b.node_id}:{self.port_b}"
            if ep_a > ep_b:
                self.node_a, self.node_b = self.node_b, self.node_a
                self.port_a, self.port_b = self.port_b, self.port_a
                ep_a, ep_b = ep_b, ep_a
            self.endpoint_a = ep_a
            self.endpoint_b = ep_b

    def get_intent_key(self) -> list[Any]:
        """Return canonical NodeLink key."""
        return ["NodeLink", ["Fabric", self.fabric.key], self.endpoint_a, self.endpoint_b]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate port coordinate labels."""
        if self.port_a is not None:
            self.port_a = clean_aci_name(self.port_a, "port_a")
        if self.port_b is not None:
            self.port_b = clean_aci_name(self.port_b, "port_b")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Reject self-loops, cross-fabric links, reused physical terminations, and invalid tier/B2B roles."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.node_b, "node_b")
        if self.node_a_id == self.node_b_id:
            raise ValidationError("NodeLink cannot connect a node to itself.")
        if self.role == LinkRoleChoices.TIER:
            tiers = sorted((self.node_a.tier or 0, self.node_b.tier or 0))
            if self.node_a.role != NodeRoleChoices.LEAF or self.node_b.role != NodeRoleChoices.LEAF or tiers != [1, 2]:
                raise ValidationError({"role": "Tier links must connect a tier-1 leaf to a tier-2 leaf."})
        if self.role == LinkRoleChoices.BACK_TO_BACK:
            if self.node_a.role != NodeRoleChoices.SPINE or self.node_b.role != NodeRoleChoices.SPINE:
                raise ValidationError({"role": "Back-to-back links must connect two spine nodes."})
            if self.node_a.pod_id == self.node_b.pod_id:
                raise ValidationError({"role": "Back-to-back spine links must span two distinct pods."})
        # Check no physical termination reuse on either endpoint within the same fabric
        reused = (
            NodeLink.objects.filter(fabric_id=self.fabric_id)
            .filter(
                models.Q(endpoint_a__in=[self.endpoint_a, self.endpoint_b])
                | models.Q(endpoint_b__in=[self.endpoint_a, self.endpoint_b])
            )
            .exclude(pk=self.pk)
        )
        if reused.exists():
            raise ValidationError("One of the physical link endpoints is already terminated by another NodeLink.")
        super().clean()


class ProtectionGroup(AciFabricScopedModel):
    """Explicit or automatic vPC protection pair of two leaves in the same Pod."""

    intent_type = "ProtectionGroup"

    group_id = models.PositiveIntegerField(validators=[MinValueValidator(1)], verbose_name="vPC Group ID")
    name = models.CharField(max_length=255, verbose_name="Protection Group Name")
    node_a = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="protection_groups_a",
        verbose_name="Leaf Node A",
    )
    node_b = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="protection_groups_b",
        verbose_name="Leaf Node B",
    )
    virtual_tep = models.CharField(max_length=64, blank=True, default="", verbose_name="Virtual TEP")
    mode = models.CharField(
        max_length=20,
        choices=ProtectionModeChoices,
        default=ProtectionModeChoices.EXPLICIT,
        verbose_name="Protection Mode",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "group_id"]
        verbose_name = "vPC Protection Group"
        verbose_name_plural = "vPC Protection Groups"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "group_id"], name="aci_pg_fabric_gid_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_pg_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / vPC-{self.group_id} ({self.name})"

    def sync_derived_scope(self) -> None:
        """Derive fabric and canonical ascending leaf ordering."""
        if self.node_a_id:
            self.fabric_id = self.node_a.fabric_id
        if self.node_a_id and self.node_b_id and self.node_a.node_id > self.node_b.node_id:
            self.node_a, self.node_b = self.node_b, self.node_a

    def get_intent_key(self) -> list[Any]:
        """Return canonical ProtectionGroup key."""
        return ["ProtectionGroup", ["Fabric", self.fabric.key], self.group_id]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name and normalize virtual TEP."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        if self.virtual_tep:
            self.virtual_tep = clean_ip_address(self.virtual_tep, "virtual_tep")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Reject cross-pod vPC, non-leaf peers, identical peers, mismatched remote locations, and duplicate membership."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.node_b, "node_b")
        if self.node_a_id == self.node_b_id:
            raise ValidationError("A vPC ProtectionGroup requires two distinct leaf nodes.")
        if self.node_a.role != NodeRoleChoices.LEAF or self.node_b.role != NodeRoleChoices.LEAF:
            raise ValidationError("vPC ProtectionGroup members must both be leaf nodes.")
        if self.node_a.pod_id != self.node_b.pod_id:
            raise ValidationError("vPC ProtectionGroup peers must belong to the same Pod (cross-pod vPC is invalid).")
        if self.node_a.remote_location_id != self.node_b.remote_location_id:
            raise ValidationError("Remote leaf vPC peers must belong to the same Remote Location.")
        dup = (
            ProtectionGroup.objects.filter(fabric_id=self.fabric_id)
            .filter(
                models.Q(node_a_id__in=[self.node_a_id, self.node_b_id])
                | models.Q(node_b_id__in=[self.node_a_id, self.node_b_id])
            )
            .exclude(pk=self.pk)
        )
        if dup.exists():
            raise ValidationError("A leaf node cannot belong to more than one active vPC ProtectionGroup.")
        super().clean()


class FabricExtender(AciFabricScopedModel):
    """FEX attached to a single parent leaf; FEX ID is leaf-local and may repeat on another leaf."""

    intent_type = "FabricExtender"

    leaf = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="fexes",
        verbose_name="Parent Leaf Node",
    )
    fex_id = models.PositiveIntegerField(
        validators=[MinValueValidator(101), MaxValueValidator(199)],
        verbose_name="FEX ID",
    )
    name = models.CharField(max_length=255, verbose_name="FEX Name")
    device = models.ForeignKey(
        to="dcim.Device",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_fexes",
        verbose_name="DCIM Device",
    )
    upstream_ports = models.JSONField(default=list, blank=True, verbose_name="Upstream Leaf Ports")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "leaf__node_id", "fex_id"]
        verbose_name = "Fabric Extender (FEX)"
        verbose_name_plural = "Fabric Extenders (FEX)"
        constraints = [
            models.UniqueConstraint(fields=["leaf", "fex_id"], name="aci_fex_leaf_id_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_fex_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / Leaf {self.leaf.node_id} / FEX {self.fex_id} ({self.name})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from parent leaf."""
        if self.leaf_id:
            self.fabric_id = self.leaf.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical FabricExtender key."""
        return ["FabricExtender", self.leaf.get_intent_key(), self.fex_id]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Ensure parent node is a leaf."""
        self.sync_derived_scope()
        if self.leaf_id and self.leaf.role != NodeRoleChoices.LEAF:
            raise ValidationError({"leaf": "FabricExtender must attach to a leaf node."})
        super().clean()


class AccessPath(AciFabricScopedModel):
    """Canonical APIC access path target (physical port, FEX port, PC, or vPC)."""

    intent_type = "AccessPath"

    pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        related_name="access_paths",
        verbose_name="Pod",
    )
    kind = models.CharField(
        max_length=16,
        choices=PathKindChoices,
        default=PathKindChoices.PORT,
        verbose_name="Path Kind",
    )
    node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="access_paths",
        verbose_name="Leaf Node",
    )
    peer_node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="peer_access_paths",
        verbose_name="vPC Peer Leaf",
        help_text="Only for a discovered vPC whose leaves have no protection group on the controller.",
    )
    protection_group = models.ForeignKey(
        to="nautobot_aci_models.ProtectionGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="access_paths",
        verbose_name="vPC Protection Group",
    )
    fex = models.ForeignKey(
        to="nautobot_aci_models.FabricExtender",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="access_paths",
        verbose_name="FEX",
    )
    policy_group = models.ForeignKey(
        to="nautobot_aci_models.PolicyGroup",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="access_paths",
        verbose_name="Bundle Policy Group",
    )
    module = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Module")
    port = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Port")
    subport = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Subport")
    bundle_name = models.CharField(max_length=255, blank=True, default="", verbose_name="Bundle Policy Group Name")
    path_key = models.CharField(
        max_length=255, editable=False, db_index=True, default="", verbose_name="Target Path DN"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "path_key"]
        verbose_name = "Access Path"
        verbose_name_plural = "Access Paths"
        constraints = [
            models.UniqueConstraint(fields=["fabric", "path_key"], name="aci_path_fabric_key_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_path_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key}: {self.path_key}"

    @property
    def port_label(self) -> str:
        """Return a readable port name such as ``Leaf 101 · eth1/7 (Pod 1)``."""
        return describe_access_path(self.path_key)

    @property
    def leaves(self) -> list[FabricNode]:
        """Return the leaf the path lands on, or both leaves of a vPC."""
        if self.protection_group_id:
            return [self.protection_group.node_a, self.protection_group.node_b]
        return [node for node in (self.node, self.peer_node) if node is not None]

    @property
    def leaf_ids(self) -> list[Any]:
        """Return the primary keys of :attr:`leaves`."""
        if self.protection_group_id:
            return [self.protection_group.node_a_id, self.protection_group.node_b_id]
        return [pk for pk in (self.node_id, self.peer_node_id) if pk]

    def sync_derived_scope(self) -> None:
        """Derive fabric and canonical APIC path_key from structured path fields."""
        if self.pod_id:
            self.fabric_id = self.pod.fabric_id
        if self.policy_group_id and not self.bundle_name:
            self.bundle_name = self.policy_group.name
        if self.pod_id:
            leaves = self.leaves
            parsed = ParsedAccessPath(
                pod_number=self.pod.number,
                kind=self.kind,
                node_id=leaves[0].node_id if leaves else None,
                peer_node_id=leaves[1].node_id if self.kind == PathKindChoices.VPC and len(leaves) == 2 else None,
                fex_id=self.fex.fex_id if self.fex_id else None,
                module=self.module,
                port=self.port,
                subport=self.subport,
                bundle_name=self.bundle_name,
            )
            try:
                self.path_key = build_access_path_dn(parsed)
            except CanonicalCodecError:
                pass

    def get_intent_key(self) -> list[Any]:
        """Return canonical AccessPath key."""
        return ["AccessPath", ["Fabric", self.fabric.key], self.path_key]

    def clean(self) -> None:
        """Validate path coordinates, pod/fabric alignment, and canonical DN round-trip."""
        if self.pod_id:
            self.fabric_id = self.pod.fabric_id
        ensure_same_fabric(self.fabric_id, self.node, "node")
        ensure_same_fabric(self.fabric_id, self.peer_node, "peer_node")
        ensure_same_fabric(self.fabric_id, self.protection_group, "protection_group")
        ensure_same_fabric(self.fabric_id, self.fex, "fex")
        ensure_same_fabric(self.fabric_id, self.policy_group, "policy_group")

        if self.kind == PathKindChoices.VPC:
            has_leaves = self.node_id is not None or self.peer_node_id is not None
            if self.protection_group_id is None and self.authority == AuthorityChoices.DISCOVERED:
                # APIC accepts vPC paths on leaves that were never paired, although they don't work.
                if not self.node_id or not self.peer_node_id or self.node_id == self.peer_node_id:
                    raise ValidationError("A vPC AccessPath without a protection_group requires two leaves.")
            elif not self.protection_group_id or has_leaves:
                raise ValidationError("vPC AccessPath requires protection_group and must not set node.")
            if any(leaf.pod_id != self.pod_id for leaf in self.leaves):
                raise ValidationError({"protection_group": "ProtectionGroup must belong to the same Pod."})
        else:
            if not self.node_id or self.protection_group_id is not None or self.peer_node_id is not None:
                raise ValidationError(f"{self.kind} AccessPath requires node and must not set protection_group.")
            if self.node.pod_id != self.pod_id:
                raise ValidationError({"node": "Node must belong to the same Pod."})

        if self.kind == PathKindChoices.FEX:
            if not self.fex_id or self.fex.leaf_id != self.node_id:
                raise ValidationError({"fex": "FEX AccessPath requires a FEX belonging to the selected leaf node."})
        elif self.fex_id is not None:
            raise ValidationError({"fex": "FEX can only be set when kind='fex'."})

        if self.policy_group_id and self.bundle_name and self.policy_group.name != self.bundle_name:
            raise ValidationError({"bundle_name": "Bundle name must match linked PolicyGroup name."})
        if self.policy_group_id:
            self.bundle_name = self.policy_group.name

        try:
            parsed = ParsedAccessPath(
                pod_number=self.pod.number,
                kind=self.kind,
                node_id=self.leaves[0].node_id,
                peer_node_id=self.leaves[1].node_id if self.kind == PathKindChoices.VPC else None,
                fex_id=self.fex.fex_id if self.fex_id else None,
                module=self.module,
                port=self.port,
                subport=self.subport,
                bundle_name=self.bundle_name,
            )
            self.path_key = build_access_path_dn(parsed)
            parse_access_path_dn(self.path_key)
        except CanonicalCodecError as exc:
            raise ValidationError(str(exc)) from exc

        super().clean()


class PathMember(AciFabricScopedModel):
    """Physical member port participating in an AccessPath, optionally mapped to DCIM Interface / LAG."""

    intent_type = "PathMember"

    path = models.ForeignKey(
        to="nautobot_aci_models.AccessPath",
        on_delete=models.PROTECT,
        related_name="members",
        verbose_name="Access Path",
    )
    node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        related_name="path_members",
        verbose_name="Leaf Node",
    )
    fex_id = models.PositiveIntegerField(default=0, verbose_name="FEX ID (0 if none)")
    module = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)], verbose_name="Module")
    port = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)], verbose_name="Port")
    subport = models.PositiveSmallIntegerField(default=0, verbose_name="Subport (0 if none)")
    interface = models.ForeignKey(
        to="dcim.Interface",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_path_members",
        verbose_name="DCIM Interface",
    )
    lag = models.ForeignKey(
        to="dcim.Interface",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_path_lags",
        verbose_name="DCIM LAG Interface",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "path__path_key", "node__node_id", "module", "port", "subport"]
        verbose_name = "Access Path Member"
        verbose_name_plural = "Access Path Members"
        constraints = [
            models.UniqueConstraint(
                fields=["path", "node", "fex_id", "module", "port", "subport"],
                name="aci_pmem_coords_uniq",
            ),
            models.UniqueConstraint(fields=["key_digest"], name="aci_pmem_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        coord = f"eth{self.module}/{self.port}" + (f"/{self.subport}" if self.subport else "")
        return f"{self.path.path_key} -> Node {self.node.node_id} {coord}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from AccessPath."""
        if self.path_id:
            self.fabric_id = self.path.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical PathMember key."""
        return [
            "PathMember",
            self.path.get_intent_key(),
            self.node.get_intent_key(),
            self.fex_id,
            self.module,
            self.port,
            self.subport,
        ]

    def clean(self) -> None:
        """Validate member ownership, single-port cardinality, vPC peer membership, and DCIM device/LAG match."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.node, "node")

        if self.path_id:
            if self.path.kind == PathKindChoices.VPC:
                if self.node_id not in self.path.leaf_ids:
                    raise ValidationError({"node": "vPC PathMember node must be one of the ProtectionGroup peers."})
            else:
                if self.node_id != self.path.node_id:
                    raise ValidationError({"node": "PathMember node must match the AccessPath leaf node."})
                if self.path.kind in (PathKindChoices.PORT, PathKindChoices.FEX):
                    others = PathMember.objects.filter(path_id=self.path_id).exclude(pk=self.pk)
                    if others.exists():
                        raise ValidationError("A physical port or FEX AccessPath may have at most one PathMember.")

        if self.interface is not None:
            if self.node.device_id and self.interface.device_id != self.node.device_id:
                raise ValidationError({"interface": "DCIM Interface must belong to the mapped Leaf Node Device."})
            if self.lag is not None and self.interface.lag_id and self.interface.lag_id != self.lag_id:
                raise ValidationError({"lag": "DCIM Interface is already a member of a different LAG."})

        if self.lag is not None and self.node.device_id and self.lag.device_id != self.node.device_id:
            raise ValidationError({"lag": "DCIM LAG Interface must belong to the mapped Leaf Node Device."})

        super().clean()
