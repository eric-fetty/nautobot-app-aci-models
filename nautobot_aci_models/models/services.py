"""T15 Services (L4-L7 clusters, graphs, PBR), storage (FC/FCoE), management, DHCP relay, and fabric policies."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from nautobot_aci_models.choices import (
    AddressFamilyChoices,
    ConnectorSideChoices,
    DomainKindChoices,
    FabricPolicyKindChoices,
    FormFactorChoices,
    GraphNodeModeChoices,
    ManagementKindChoices,
    ServiceFunctionChoices,
    ServiceManagementModeChoices,
    StorageModeChoices,
    StoragePortRoleChoices,
)
from nautobot_aci_models.intent.graph import detect_graph_cycles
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


class ServiceCluster(AciFabricScopedModel):
    """Logical L4-L7 Service Device Cluster (``vnsLDevVip``); never stores appliance credentials."""

    intent_type = "ServiceCluster"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="service_clusters",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="Service Cluster Name")
    function = models.CharField(
        max_length=16,
        choices=ServiceFunctionChoices,
        default=ServiceFunctionChoices.FIREWALL,
        verbose_name="Service Function",
    )
    management_mode = models.CharField(
        max_length=16,
        choices=ServiceManagementModeChoices,
        default=ServiceManagementModeChoices.UNMANAGED,
        verbose_name="Management Mode",
    )
    form_factor = models.CharField(
        max_length=16, choices=FormFactorChoices, default=FormFactorChoices.PHYSICAL, verbose_name="Form Factor"
    )
    service = models.ForeignKey(
        to="ipam.Service",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_service_clusters",
        verbose_name="IPAM Service",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "L4-L7 Service Cluster"
        verbose_name_plural = "L4-L7 Service Clusters"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_sclus_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / {self.name} ({self.function})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ServiceCluster key."""
        return ["ServiceCluster", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class ServiceMember(AciFabricScopedModel):
    """Concrete physical or virtual appliance member inside a ServiceCluster."""

    intent_type = "ServiceMember"

    cluster = models.ForeignKey(
        to="nautobot_aci_models.ServiceCluster",
        on_delete=models.PROTECT,
        related_name="members",
        verbose_name="Service Cluster",
    )
    name = models.CharField(max_length=255, verbose_name="Member Name")
    device = models.ForeignKey(
        to="dcim.Device",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_service_members",
        verbose_name="DCIM Device",
    )
    virtual_machine = models.ForeignKey(
        to="virtualization.VirtualMachine",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_service_members",
        verbose_name="Virtual Machine",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "cluster__name", "name"]
        verbose_name = "L4-L7 Service Member"
        verbose_name_plural = "L4-L7 Service Members"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_smem_key_digest_uniq"),
            models.CheckConstraint(
                check=~(models.Q(device__isnull=False) & models.Q(virtual_machine__isnull=False)),
                name="aci_smem_dev_xor_vm",
            ),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.cluster} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from cluster."""
        if self.cluster_id:
            self.fabric_id = self.cluster.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ServiceMember key."""
        return ["ServiceMember", self.cluster.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Reject binding both Device and VM on one ServiceMember."""
        self.sync_derived_scope()
        if self.device_id and self.virtual_machine_id:
            raise ValidationError("ServiceMember cannot reference both a DCIM Device and a Virtual Machine.")
        super().clean()


class ServiceConnector(AciFabricScopedModel):
    """Logical interface connector on a ServiceCluster (consumer or provider leg)."""

    intent_type = "ServiceConnector"

    cluster = models.ForeignKey(
        to="nautobot_aci_models.ServiceCluster",
        on_delete=models.PROTECT,
        related_name="connectors",
        verbose_name="Service Cluster",
    )
    name = models.CharField(max_length=255, verbose_name="Connector Name")
    side = models.CharField(
        max_length=16,
        choices=ConnectorSideChoices,
        default=ConnectorSideChoices.CONSUMER,
        verbose_name="Connector Side",
    )
    bridge_domain = models.ForeignKey(
        to="nautobot_aci_models.BridgeDomain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="service_connectors",
        verbose_name="Bridge Domain (BD)",
    )
    l3out = models.ForeignKey(
        to="nautobot_aci_models.L3Out",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="service_connectors",
        verbose_name="L3Out",
    )
    path = models.ForeignKey(
        to="nautobot_aci_models.AccessPath",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="service_connectors",
        verbose_name="Access Path",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="service_connectors",
        verbose_name="Domain",
    )
    encap_vid = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(4094)],
        verbose_name="Encapsulation VLAN ID",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "cluster__name", "name"]
        verbose_name = "L4-L7 Service Connector"
        verbose_name_plural = "L4-L7 Service Connectors"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_sconn2_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.cluster} / {self.name} ({self.side})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from cluster."""
        if self.cluster_id:
            self.fabric_id = self.cluster.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ServiceConnector key."""
        return ["ServiceConnector", self.cluster.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate same fabric and BD vs L3Out exclusivity."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.bridge_domain, "bridge_domain")
        ensure_same_fabric(self.fabric_id, self.l3out, "l3out")
        ensure_same_fabric(self.fabric_id, self.path, "path")
        ensure_same_fabric(self.fabric_id, self.domain, "domain")
        if self.bridge_domain_id and self.l3out_id:
            raise ValidationError("ServiceConnector cannot reference both a BridgeDomain and an L3Out.")
        super().clean()


class ServiceGraph(AciFabricScopedModel):
    """L4-L7 Service Graph template (``vnsAbsGraph``)."""

    intent_type = "ServiceGraph"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="service_graphs",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="Service Graph Name")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "L4-L7 Service Graph"
        verbose_name_plural = "L4-L7 Service Graphs"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_sgrp_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / Graph:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ServiceGraph key."""
        return ["ServiceGraph", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class GraphNode(AciFabricScopedModel):
    """Function node inside a ServiceGraph (``vnsAbsNode``)."""

    intent_type = "GraphNode"

    graph = models.ForeignKey(
        to="nautobot_aci_models.ServiceGraph",
        on_delete=models.PROTECT,
        related_name="nodes",
        verbose_name="Service Graph",
    )
    name = models.CharField(max_length=255, verbose_name="Graph Node Name")
    function = models.CharField(
        max_length=16, choices=ServiceFunctionChoices, default=ServiceFunctionChoices.FIREWALL, verbose_name="Function"
    )
    order = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)], verbose_name="Chain Order")
    mode = models.CharField(
        max_length=16,
        choices=GraphNodeModeChoices,
        default=GraphNodeModeChoices.REDIRECT,
        verbose_name="Insertion Mode",
    )
    service_cluster = models.ForeignKey(
        to="nautobot_aci_models.ServiceCluster",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="graph_nodes",
        verbose_name="Service Cluster",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "graph__name", "order", "name"]
        verbose_name = "Service Graph Node"
        verbose_name_plural = "Service Graph Nodes"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_gnode_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.graph} / #{self.order} {self.name} ({self.mode})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from graph."""
        if self.graph_id:
            self.fabric_id = self.graph.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical GraphNode key."""
        return ["GraphNode", self.graph.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate same fabric for service cluster."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.service_cluster, "service_cluster")
        super().clean()


class GraphEdge(AciFabricScopedModel):
    """Directed edge connecting consumer terminal, GraphNodes, and provider terminal; rejects cycles."""

    intent_type = "GraphEdge"

    graph = models.ForeignKey(
        to="nautobot_aci_models.ServiceGraph",
        on_delete=models.PROTECT,
        related_name="edges",
        verbose_name="Service Graph",
    )
    source = models.CharField(max_length=255, verbose_name="Source Node / Terminal")
    destination = models.CharField(max_length=255, verbose_name="Destination Node / Terminal")
    source_connector = models.CharField(max_length=128, default="consumer", verbose_name="Source Connector")
    destination_connector = models.CharField(max_length=128, default="provider", verbose_name="Destination Connector")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "graph__name", "source", "destination"]
        verbose_name = "Service Graph Edge"
        verbose_name_plural = "Service Graph Edges"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_gedge_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.graph}: {self.source} -> {self.destination}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from graph."""
        if self.graph_id:
            self.fabric_id = self.graph.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical GraphEdge key."""
        return ["GraphEdge", self.graph.get_intent_key(), self.source, self.destination]

    def clean(self) -> None:
        """Reject self-edges and cycles inside the ServiceGraph."""
        self.sync_derived_scope()
        if self.source == self.destination:
            raise ValidationError("GraphEdge cannot connect a node to itself.")
        edges = list(
            GraphEdge.objects.filter(graph_id=self.graph_id).exclude(pk=self.pk).values_list("source", "destination")
        )
        edges.append((self.source, self.destination))
        if detect_graph_cycles(edges):
            raise ValidationError("GraphEdge introduces a cycle in the ServiceGraph.")
        super().clean()


class RedirectPolicy(AciFabricScopedModel):
    """Policy-Based Redirect (PBR) policy (``vnsSvcRedirectPol``)."""

    intent_type = "RedirectPolicy"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="redirect_policies",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="PBR Redirect Policy Name")
    track_policy = models.CharField(max_length=255, blank=True, default="", verbose_name="IP SLA Track Policy")
    hashing = models.CharField(max_length=64, blank=True, default="sip-dip-prototype", verbose_name="Hashing Algorithm")
    failure_action = models.CharField(
        max_length=32, blank=True, default="permit", verbose_name="Threshold Failure Action"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "PBR Redirect Policy"
        verbose_name_plural = "PBR Redirect Policies"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_pbr_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / PBR:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RedirectPolicy key."""
        return ["RedirectPolicy", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)


class RedirectDestination(AciFabricScopedModel):
    """PBR redirect next-hop destination (``vnsRedirectDest``)."""

    intent_type = "RedirectDestination"

    policy = models.ForeignKey(
        to="nautobot_aci_models.RedirectPolicy",
        on_delete=models.PROTECT,
        related_name="destinations",
        verbose_name="PBR Redirect Policy",
    )
    address = models.CharField(max_length=64, verbose_name="Next-Hop IP Address")
    mac = models.CharField(max_length=17, blank=True, default="", verbose_name="Next-Hop MAC Address")
    health_group = models.CharField(max_length=255, blank=True, default="", verbose_name="Health Group")
    pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="redirect_destinations",
        verbose_name="Pod",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "policy__name", "address"]
        verbose_name = "PBR Redirect Destination"
        verbose_name_plural = "PBR Redirect Destinations"
        constraints = [
            models.UniqueConstraint(fields=["policy", "address"], name="aci_pbrdest_pol_addr_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_pbrdest_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.policy} -> {self.address}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from policy."""
        if self.policy_id:
            self.fabric_id = self.policy.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RedirectDestination key."""
        return ["RedirectDestination", self.policy.get_intent_key(), self.address]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize IP and optional MAC."""
        if self.address:
            self.address = clean_ip_address(self.address, "address")
        if self.mac:
            self.mac = clean_mac_address(self.mac, "mac")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Validate pod fabric alignment."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.pod, "pod")
        super().clean()


class GraphBinding(AciFabricScopedModel):
    """Binds a Contract Subject to a ServiceGraph node leg, ServiceConnector, and optional PBR RedirectPolicy."""

    intent_type = "GraphBinding"

    subject = models.ForeignKey(
        to="nautobot_aci_models.Subject",
        on_delete=models.PROTECT,
        related_name="graph_bindings",
        verbose_name="Contract Subject",
    )
    graph = models.ForeignKey(
        to="nautobot_aci_models.ServiceGraph",
        on_delete=models.PROTECT,
        related_name="subject_bindings",
        verbose_name="Service Graph",
    )
    node = models.ForeignKey(
        to="nautobot_aci_models.GraphNode",
        on_delete=models.PROTECT,
        related_name="subject_bindings",
        verbose_name="Graph Node",
    )
    side = models.CharField(max_length=16, choices=ConnectorSideChoices, verbose_name="Leg Side")
    connector = models.ForeignKey(
        to="nautobot_aci_models.ServiceConnector",
        on_delete=models.PROTECT,
        related_name="graph_bindings",
        verbose_name="Service Connector",
    )
    redirect_policy = models.ForeignKey(
        to="nautobot_aci_models.RedirectPolicy",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="graph_bindings",
        verbose_name="PBR Redirect Policy",
    )
    context = models.ForeignKey(
        to="nautobot_aci_models.Context",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="graph_bindings",
        verbose_name="Expected VRF (Context)",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "subject__name", "side"]
        verbose_name = "Service Graph Binding"
        verbose_name_plural = "Service Graph Bindings"
        constraints = [
            models.UniqueConstraint(fields=["subject", "graph", "node", "side"], name="aci_gbind_quad_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_gbind_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.subject} -> {self.graph}/{self.node.name} [{self.side}]"

    def sync_derived_scope(self) -> None:
        """Derive fabric from subject."""
        if self.subject_id:
            self.fabric_id = self.subject.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical GraphBinding key."""
        return [
            "GraphBinding",
            self.subject.get_intent_key(),
            self.graph.get_intent_key(),
            self.node.get_intent_key(),
            self.side,
        ]

    def clean(self) -> None:
        """Validate graph/node match, connector cluster alignment, PBR requirement, and no cross-VRF redirection."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.graph, "graph")
        ensure_same_fabric(self.fabric_id, self.node, "node")
        ensure_same_fabric(self.fabric_id, self.connector, "connector")
        ensure_same_fabric(self.fabric_id, self.redirect_policy, "redirect_policy")
        ensure_same_fabric(self.fabric_id, self.context, "context")

        if self.node_id and self.graph_id and self.node.graph_id != self.graph_id:
            raise ValidationError({"node": "GraphNode must belong to the selected ServiceGraph."})
        if self.node_id and self.node.mode == GraphNodeModeChoices.REDIRECT and not self.redirect_policy_id:
            raise ValidationError({"redirect_policy": "GraphNode in 'redirect' (PBR) mode requires a RedirectPolicy."})
        if self.context_id and self.connector_id and self.connector.bridge_domain_id:
            if in_different_contexts(self.connector.bridge_domain.context_id, self.context_id):
                raise ValidationError(
                    {
                        "connector": "Cross-context service redirection is prohibited; connector BD must match VRF Context."
                    }
                )
        super().clean()


class VsanBlock(AciFabricScopedModel):
    """Inclusive VSAN range (1-4094) attached to a Fibre Channel Domain."""

    intent_type = "VsanBlock"

    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        related_name="vsan_blocks",
        verbose_name="FC Domain",
    )
    first = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)], verbose_name="First VSAN ID"
    )
    last = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)], verbose_name="Last VSAN ID"
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "domain__name", "first", "last"]
        verbose_name = "VSAN Block"
        verbose_name_plural = "VSAN Blocks"
        constraints = [
            models.UniqueConstraint(fields=["domain", "first", "last"], name="aci_vsan_dom_range_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_vsan_key_digest_uniq"),
            models.CheckConstraint(check=models.Q(first__lte=models.F("last")), name="aci_vsan_first_lte_last"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.domain} VSAN {self.first}-{self.last}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from domain."""
        if self.domain_id:
            self.fabric_id = self.domain.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical VsanBlock key."""
        return ["VsanBlock", self.domain.get_intent_key(), self.first, self.last]

    def clean(self) -> None:
        """Require FC domain and valid range."""
        self.sync_derived_scope()
        if self.domain_id and self.domain.kind != DomainKindChoices.FC:
            raise ValidationError({"domain": "VsanBlock requires a Domain with kind='fc'."})
        if self.first > self.last:
            raise ValidationError({"last": "Last VSAN ID must be >= First VSAN ID."})
        super().clean()


class StorageAttachment(AciFabricScopedModel):
    """FC / FCoE storage attachment on an EPG and local leaf AccessPath (never traverses spines)."""

    intent_type = "StorageAttachment"

    epg = models.ForeignKey(
        to="nautobot_aci_models.EndpointGroup",
        on_delete=models.PROTECT,
        related_name="storage_attachments",
        verbose_name="Endpoint Group (EPG)",
    )
    path = models.ForeignKey(
        to="nautobot_aci_models.AccessPath",
        on_delete=models.PROTECT,
        related_name="storage_attachments",
        verbose_name="Leaf Access Path",
    )
    domain = models.ForeignKey(
        to="nautobot_aci_models.Domain",
        on_delete=models.PROTECT,
        related_name="storage_attachments",
        verbose_name="FC Domain",
    )
    vsan = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(4094)], verbose_name="VSAN ID"
    )
    mode = models.CharField(
        max_length=16, choices=StorageModeChoices, default=StorageModeChoices.FCOE, verbose_name="Storage Mode"
    )
    fcoe_vlan = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(4094)], verbose_name="FCoE VLAN ID"
    )
    port_role = models.CharField(
        max_length=8, choices=StoragePortRoleChoices, default=StoragePortRoleChoices.F_PORT, verbose_name="FC Port Role"
    )
    interface_policy_name = models.CharField(
        max_length=255, blank=True, default="", verbose_name="FC Interface Policy Name"
    )
    upstream_san_ref = models.CharField(max_length=255, blank=True, default="", verbose_name="Upstream SAN Reference")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "epg__name", "vsan"]
        verbose_name = "FC / FCoE Storage Attachment"
        verbose_name_plural = "FC / FCoE Storage Attachments"
        constraints = [
            models.UniqueConstraint(fields=["epg", "path", "vsan"], name="aci_stor_epg_path_vsan_uniq"),
            models.UniqueConstraint(fields=["key_digest"], name="aci_stor_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.epg} @ {self.path.path_key} VSAN {self.vsan} ({self.mode})"

    def sync_derived_scope(self) -> None:
        """Derive fabric from EPG."""
        if self.epg_id:
            self.fabric_id = self.epg.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical StorageAttachment key."""
        return ["StorageAttachment", self.epg.get_intent_key(), self.path.get_intent_key(), self.vsan]

    def clean(self) -> None:
        """Validate FC domain, VSAN pool membership, FCoE VLAN, single-leaf locality (no cross-spine), and no competing VSAN on same BD."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.path, "path")
        ensure_same_fabric(self.fabric_id, self.domain, "domain")

        if self.domain_id:
            if self.domain.kind != DomainKindChoices.FC:
                raise ValidationError({"domain": "StorageAttachment requires an FC Domain."})
            if not VsanBlock.objects.filter(
                domain_id=self.domain_id, first__lte=self.vsan, last__gte=self.vsan
            ).exists():
                raise ValidationError(
                    {"vsan": f"VSAN {self.vsan} is outside the configured VSAN blocks of Domain '{self.domain.name}'."}
                )

        if self.mode == StorageModeChoices.FCOE and self.fcoe_vlan is None:
            raise ValidationError({"fcoe_vlan": "FCoE StorageAttachment requires an FCoE VLAN ID."})

        if self.path_id and len(self.path.leaf_ids) > 1:
            raise ValidationError(
                {"path": "FC / FCoE storage path must remain local to a single leaf (no vPC/spine traversal)."}
            )

        if self.epg_id:
            # Reject competing VSAN on the same BD in the FCoE profile and cross-leaf FCoE on the same EPG.
            bd_id = self.epg.bridge_domain_id
            competing_vsan = (
                StorageAttachment.objects.filter(epg__bridge_domain_id=bd_id)
                .exclude(vsan=self.vsan)
                .exclude(pk=self.pk)
            )
            if competing_vsan.exists():
                raise ValidationError(
                    {"vsan": "Competing VSAN on the same BridgeDomain is prohibited in the FCoE profile."}
                )
            if self.path_id and self.path.node_id:
                other_leaf = (
                    StorageAttachment.objects.filter(epg_id=self.epg_id, vsan=self.vsan)
                    .exclude(path__node_id=self.path.node_id)
                    .exclude(pk=self.pk)
                )
                if other_leaf.exists():
                    raise ValidationError(
                        {
                            "path": "FCoE host and upstream ports for one EPG/VSAN must stay on the same leaf (never across spines)."
                        }
                    )
        super().clean()


class ManagementEpg(AciAliasModel):
    """In-band or Out-of-Band (OOB) management EPG scoped to the fabric's ``mgmt`` tenant."""

    intent_type = "ManagementEpg"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="management_epgs",
        verbose_name="ACI Tenant (mgmt)",
    )
    kind = models.CharField(
        max_length=16, choices=ManagementKindChoices, default=ManagementKindChoices.OOB, verbose_name="Management Kind"
    )
    name = models.CharField(max_length=255, verbose_name="Management EPG Name")
    bridge_domain = models.ForeignKey(
        to="nautobot_aci_models.BridgeDomain",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="management_epgs",
        verbose_name="In-Band Bridge Domain (BD)",
    )
    external_prefixes = models.JSONField(default=list, blank=True, verbose_name="External Management Prefixes")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "kind", "name"]
        verbose_name = "Management EPG"
        verbose_name_plural = "Management EPGs"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_mepg_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / mgmt:{self.kind} / {self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ManagementEpg key."""
        return ["ManagementEpg", self.tenant.get_intent_key(), self.kind, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Require mgmt tenant, validate BD scope, and normalize external prefixes."""
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.bridge_domain, "bridge_domain")
        if self.tenant_id and self.tenant.name != "mgmt":
            raise ValidationError({"tenant": "ManagementEpg must belong to the fabric-local 'mgmt' tenant."})
        self.external_prefixes = sorted(
            {clean_strict_prefix(p, "external_prefixes") for p in (self.external_prefixes or [])}
        )
        super().clean()


class ManagementAddress(AciFabricScopedModel):
    """Static in-band or OOB management IP assignment for a FabricNode or ControllerMember."""

    intent_type = "ManagementAddress"

    node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="management_addresses",
        verbose_name="Fabric Node",
    )
    controller_member = models.ForeignKey(
        to="nautobot_aci_models.ControllerMember",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="management_addresses",
        verbose_name="APIC Controller Member",
    )
    kind = models.CharField(
        max_length=16, choices=ManagementKindChoices, default=ManagementKindChoices.OOB, verbose_name="Management Kind"
    )
    family = models.CharField(
        max_length=8, choices=AddressFamilyChoices, default=AddressFamilyChoices.IPV4, verbose_name="Address Family"
    )
    address = models.CharField(max_length=64, verbose_name="Management IP / Prefix")
    gateway = models.CharField(max_length=64, blank=True, default="", verbose_name="Default Gateway IP")
    management_epg = models.ForeignKey(
        to="nautobot_aci_models.ManagementEpg",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="addresses",
        verbose_name="Management EPG",
    )
    ip_address = models.ForeignKey(
        to="ipam.IPAddress",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_management_addresses",
        verbose_name="IPAM IP Address",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "kind", "family", "address"]
        verbose_name = "Management Address"
        verbose_name_plural = "Management Addresses"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_maddr_key_digest_uniq"),
            models.CheckConstraint(
                check=(
                    (models.Q(node__isnull=False) & models.Q(controller_member__isnull=True))
                    | (models.Q(node__isnull=True) & models.Q(controller_member__isnull=False))
                ),
                name="aci_maddr_node_xor_ctrl",
            ),
        ]

    @property
    def target(self) -> Any:
        """Return target FabricNode or ControllerMember."""
        return self.node or self.controller_member

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.target} [{self.kind}/{self.family}] {self.address}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from target."""
        if self.node_id:
            self.fabric_id = self.node.fabric_id
        elif self.controller_member_id:
            self.fabric_id = self.controller_member.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical ManagementAddress key."""
        return ["ManagementAddress", self.target.get_intent_key(), self.kind, self.family]

    def clean_fields(self, exclude: Any = None) -> None:
        """Normalize address and gateway."""
        if self.address:
            self.address = clean_ip_interface(self.address, "address")
        if self.gateway:
            self.gateway = clean_ip_address(self.gateway, "gateway")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Enforce node XOR controller_member and same-fabric management EPG."""
        ensure_exactly_one(
            {"node": self.node, "controller_member": self.controller_member},
            "ManagementAddress must target exactly one FabricNode or ControllerMember.",
        )
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.management_epg, "management_epg")
        super().clean()


_FORBIDDEN_SECRET_KEYS = frozenset(
    {"password", "secret", "token", "private_key", "community", "psk", "passphrase", "auth_key"}
)


class FabricPolicy(AciAliasModel):
    """Typed fabric operational policy (DNS, NTP, Syslog, Monitoring, Maintenance, Firmware); never stores secrets."""

    intent_type = "FabricPolicy"

    kind = models.CharField(max_length=20, choices=FabricPolicyKindChoices, verbose_name="Policy Kind")
    name = models.CharField(max_length=255, verbose_name="Policy Name")
    parameters = models.JSONField(default=dict, blank=True, verbose_name="Typed Policy Parameters")

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "kind", "name"]
        verbose_name = "Fabric Operational Policy"
        verbose_name_plural = "Fabric Operational Policies"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_fpol_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.fabric.key} / {self.kind}:{self.name}"

    def get_intent_key(self) -> list[Any]:
        """Return canonical FabricPolicy key."""
        return ["FabricPolicy", ["Fabric", self.fabric.key], self.kind, self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Reject secret/credential keys inside parameters (store references only)."""
        if not isinstance(self.parameters, dict):
            raise ValidationError({"parameters": "Parameters must be a JSON object."})
        for key in self.parameters:
            if any(bad in str(key).lower() for bad in _FORBIDDEN_SECRET_KEYS):
                raise ValidationError(
                    {"parameters": f"REDACTED_SECRET: Secret field '{key}' is prohibited in FabricPolicy parameters."}
                )
        super().clean()


class PolicyAssignment(AciFabricScopedModel):
    """Assigns a FabricPolicy to a Fabric, Pod, or FabricNode."""

    intent_type = "PolicyAssignment"

    policy = models.ForeignKey(
        to="nautobot_aci_models.FabricPolicy",
        on_delete=models.PROTECT,
        related_name="assignments",
        verbose_name="Fabric Policy",
    )
    target_fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="policy_assignments",
        verbose_name="Target Fabric",
    )
    target_pod = models.ForeignKey(
        to="nautobot_aci_models.Pod",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="policy_assignments",
        verbose_name="Target Pod",
    )
    target_node = models.ForeignKey(
        to="nautobot_aci_models.FabricNode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="policy_assignments",
        verbose_name="Target Node",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "policy__name"]
        verbose_name = "Fabric Policy Assignment"
        verbose_name_plural = "Fabric Policy Assignments"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_passgn_key_digest_uniq"),
        ]

    @property
    def target(self) -> Any:
        """Return target Fabric, Pod, or FabricNode."""
        return self.target_fabric or self.target_pod or self.target_node

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.policy} -> {self.target}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from policy."""
        if self.policy_id:
            self.fabric_id = self.policy.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical PolicyAssignment key."""
        return ["PolicyAssignment", self.policy.get_intent_key(), self.target.get_intent_key()]

    def clean(self) -> None:
        """Enforce exactly-one target belonging to the policy's Fabric."""
        ensure_exactly_one(
            {"target_fabric": self.target_fabric, "target_pod": self.target_pod, "target_node": self.target_node},
            "PolicyAssignment must target exactly one Fabric, Pod, or FabricNode.",
        )
        self.sync_derived_scope()
        ensure_same_fabric(self.fabric_id, self.target, "policy")
        super().clean()


class RelayPolicy(AciAliasModel):
    """Tenant DHCP Relay policy referencing DHCP server IPs and optional provider EPGs."""

    intent_type = "RelayPolicy"

    tenant = models.ForeignKey(
        to="nautobot_aci_models.AciTenant",
        on_delete=models.PROTECT,
        related_name="relay_policies",
        verbose_name="ACI Tenant",
    )
    name = models.CharField(max_length=255, verbose_name="DHCP Relay Policy Name")
    dhcp_servers = models.JSONField(default=list, blank=True, verbose_name="DHCP Server IP Addresses")
    provider_epgs = models.ManyToManyField(
        to="nautobot_aci_models.EndpointGroup",
        blank=True,
        related_name="dhcp_relay_policies",
        verbose_name="DHCP Provider EPGs",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["fabric__key", "tenant__name", "name"]
        verbose_name = "DHCP Relay Policy"
        verbose_name_plural = "DHCP Relay Policies"
        constraints = [
            models.UniqueConstraint(fields=["key_digest"], name="aci_relay_key_digest_uniq"),
        ]

    def __str__(self) -> str:
        """Return display representation."""
        return f"{self.tenant} / DHCP-Relay:{self.name}"

    def sync_derived_scope(self) -> None:
        """Derive fabric from tenant."""
        if self.tenant_id:
            self.fabric_id = self.tenant.fabric_id

    def get_intent_key(self) -> list[Any]:
        """Return canonical RelayPolicy key."""
        return ["RelayPolicy", self.tenant.get_intent_key(), self.name]

    def clean_fields(self, exclude: Any = None) -> None:
        """Validate name."""
        if self.name is not None:
            self.name = clean_aci_name(self.name, "name")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        """Normalize DHCP server IP addresses."""
        self.sync_derived_scope()
        self.dhcp_servers = sorted({clean_ip_address(ip, "dhcp_servers") for ip in (self.dhcp_servers or [])})
        super().clean()
