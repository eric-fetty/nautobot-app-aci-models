"""Central route, plural slug, read-only flag, and UI section metadata for all nautobot_aci_models models."""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Field, JSONField, Model, UUIDField

from nautobot_aci_models.models import (
    ALL_MODELS,
    AaepBinding,
    AccessPath,
    AciTenant,
    ApplicationProfile,
    AttachableEntityProfile,
    BdOutside,
    BgpPeer,
    BridgeDomain,
    Change,
    CloudMapping,
    CloudSite,
    ContainerMapping,
    Context,
    Contract,
    ContractBinding,
    ContractInheritance,
    ContractInterface,
    ControllerMember,
    CoreAlias,
    DirectPort,
    Domain,
    EndpointGroup,
    EndpointSample,
    EpgDomain,
    ExternalDomain,
    ExternalEpg,
    ExternalSubnet,
    Fabric,
    FabricEvent,
    FabricExtender,
    FabricNode,
    FabricPolicy,
    Filter,
    FilterEntry,
    Finding,
    GatewaySubnet,
    GraphBinding,
    GraphEdge,
    GraphNode,
    Handoff,
    InterfacePolicy,
    InterfaceProfile,
    L2Attachment,
    L2Out,
    L3Out,
    LogicalInterfaceProfile,
    LogicalNodeProfile,
    ManagementAddress,
    ManagementEpg,
    MicroCriterion,
    MulticastPolicy,
    NextHop,
    NodeBlock,
    NodeLink,
    Observation,
    OrchestratedTenant,
    Orchestrator,
    OverlayPeer,
    Ownership,
    PathMember,
    Placement,
    Pod,
    PolicyAssignment,
    PolicyGroup,
    PortBlock,
    PortSelector,
    ProtectionGroup,
    Realization,
    RedirectDestination,
    RedirectPolicy,
    RelayPolicy,
    RemoteLocation,
    ResiliencyGroup,
    RouteAssignment,
    RoutedAddress,
    RoutedAttachment,
    RoutedNode,
    RouteProfile,
    RouteTerm,
    Schema,
    SecurityGroup,
    SecuritySelector,
    ServiceCluster,
    ServiceConnector,
    ServiceGraph,
    ServiceMember,
    SharedService,
    Site,
    SiteConnection,
    SiteOverride,
    Source,
    StaticBinding,
    StaticRoute,
    StorageAttachment,
    Subject,
    SubjectFilter,
    SwitchProfile,
    SwitchSelector,
    SyncRun,
    Template,
    TemplateDependency,
    TemplateObject,
    TenantPlacement,
    TepAddress,
    TepPool,
    Transport,
    TransportEnd,
    VlanBlock,
    VlanPool,
    VmmController,
    VsanBlock,
    WorkloadBinding,
)


@dataclass(frozen=True)
class ModelRouteSpec:
    """Routing and UI categorization metadata for one model."""

    model: type[Model]
    slug: str  # lowercase kebab-case plural noun
    section: str  # nav section
    read_only_api: bool = False
    search_fields: tuple[str, ...] = ("description",)


def is_internal_field(field: Field) -> bool:
    """Return whether a field only serves the app itself, so list columns and filter forms leave it out.

    Args:
        field: Model field.

    Returns:
        ``True`` for raw JSON, UUIDs, digests and canonical keys.
    """
    return isinstance(field, (JSONField, UUIDField)) or field.name.endswith("digest") or field.name == "canonical_key"


MODEL_ROUTE_SPECS: tuple[ModelRouteSpec, ...] = (
    # Fabrics & Paths
    ModelRouteSpec(Fabric, "fabrics", "Fabrics & Paths", False, ("key", "display_name", "raw_release", "description")),
    ModelRouteSpec(Pod, "pods", "Fabrics & Paths", False, ("name", "fabric__key", "description")),
    ModelRouteSpec(
        ControllerMember, "controller-members", "Fabrics & Paths", False, ("fabric__key", "role", "description")
    ),
    ModelRouteSpec(
        FabricNode,
        "fabric-nodes",
        "Fabrics & Paths",
        False,
        ("name", "node_id", "fabric__key", "planned_serial", "tep"),
    ),
    ModelRouteSpec(NodeLink, "node-links", "Fabrics & Paths", False, ("endpoint_a", "endpoint_b", "role")),
    ModelRouteSpec(
        ProtectionGroup, "protection-groups", "Fabrics & Paths", False, ("name", "fabric__key", "virtual_tep")
    ),
    ModelRouteSpec(FabricExtender, "fabric-extenders", "Fabrics & Paths", False, ("name", "fabric__key")),
    ModelRouteSpec(AccessPath, "access-paths", "Fabrics & Paths", False, ("path_key", "bundle_name", "fabric__key")),
    ModelRouteSpec(PathMember, "path-members", "Fabrics & Paths", False, ("path__path_key", "fabric__key")),
    # Access
    ModelRouteSpec(VlanPool, "vlan-pools", "Access", False, ("name", "allocation", "fabric__key")),
    ModelRouteSpec(VlanBlock, "vlan-blocks", "Access", False, ("pool__name", "role", "fabric__key")),
    ModelRouteSpec(Domain, "domains", "Access", False, ("name", "kind", "provider", "fabric__key")),
    ModelRouteSpec(AttachableEntityProfile, "aaeps", "Access", False, ("name", "fabric__key")),
    ModelRouteSpec(InterfacePolicy, "interface-policies", "Access", False, ("name", "kind", "fabric__key")),
    ModelRouteSpec(PolicyGroup, "policy-groups", "Access", False, ("name", "kind", "fabric__key")),
    ModelRouteSpec(InterfaceProfile, "interface-profiles", "Access", False, ("name", "fabric__key")),
    ModelRouteSpec(SwitchProfile, "switch-profiles", "Access", False, ("name", "fabric__key")),
    ModelRouteSpec(SwitchSelector, "switch-selectors", "Access", False, ("name", "profile__name")),
    ModelRouteSpec(NodeBlock, "node-blocks", "Access", False, ("selector__name", "fabric__key")),
    ModelRouteSpec(PortSelector, "port-selectors", "Access", False, ("name", "interface_profile__name")),
    ModelRouteSpec(PortBlock, "port-blocks", "Access", False, ("name", "selector__name")),
    ModelRouteSpec(DirectPort, "direct-ports", "Access", False, ("coordinates", "node__name")),
    # Tenants & Policy
    ModelRouteSpec(AciTenant, "tenants", "Tenants & Policy", False, ("name", "alias", "fabric__key")),
    ModelRouteSpec(Context, "contexts", "Tenants & Policy", False, ("name", "tenant__name", "fabric__key")),
    ModelRouteSpec(BridgeDomain, "bridge-domains", "Tenants & Policy", False, ("name", "tenant__name", "fabric__key")),
    ModelRouteSpec(ApplicationProfile, "application-profiles", "Tenants & Policy", False, ("name", "tenant__name")),
    ModelRouteSpec(
        EndpointGroup, "endpoint-groups", "Tenants & Policy", False, ("name", "application__name", "fabric__key")
    ),
    ModelRouteSpec(GatewaySubnet, "gateway-subnets", "Tenants & Policy", False, ("address_with_mask", "fabric__key")),
    ModelRouteSpec(EpgDomain, "epg-domains", "Tenants & Policy", False, ("epg__name", "domain__name")),
    ModelRouteSpec(StaticBinding, "static-bindings", "Tenants & Policy", False, ("epg__name", "path__path_key")),
    ModelRouteSpec(AaepBinding, "aaep-bindings", "Tenants & Policy", False, ("aaep__name", "epg__name")),
    ModelRouteSpec(Filter, "filters", "Tenants & Policy", False, ("name", "tenant__name")),
    ModelRouteSpec(
        FilterEntry, "filter-entries", "Tenants & Policy", False, ("name", "aci_filter__name", "ip_protocol")
    ),
    ModelRouteSpec(Contract, "contracts", "Tenants & Policy", False, ("name", "kind", "scope", "tenant__name")),
    ModelRouteSpec(Subject, "subjects", "Tenants & Policy", False, ("name", "contract__name")),
    ModelRouteSpec(SubjectFilter, "subject-filters", "Tenants & Policy", False, ("subject__name", "aci_filter__name")),
    ModelRouteSpec(ContractInterface, "contract-interfaces", "Tenants & Policy", False, ("name", "tenant__name")),
    ModelRouteSpec(ContractBinding, "contract-bindings", "Tenants & Policy", False, ("role", "fabric__key")),
    ModelRouteSpec(
        ContractInheritance, "contract-inheritances", "Tenants & Policy", False, ("epg__name", "source_epg__name")
    ),
    ModelRouteSpec(VmmController, "vmm-controllers", "Tenants & Policy", False, ("name", "vendor", "domain__name")),
    ModelRouteSpec(WorkloadBinding, "workload-bindings", "Tenants & Policy", False, ("interface_key", "port_group_id")),
    ModelRouteSpec(
        ContainerMapping, "container-mappings", "Tenants & Policy", False, ("cluster_key", "namespace", "resource")
    ),
    ModelRouteSpec(MicroCriterion, "micro-criteria", "Tenants & Policy", False, ("group", "attribute_type", "value")),
    ModelRouteSpec(SecurityGroup, "security-groups", "Tenants & Policy", False, ("name", "application__name")),
    ModelRouteSpec(SecuritySelector, "security-selectors", "Tenants & Policy", False, ("kind", "selector_key")),
    ModelRouteSpec(EndpointSample, "endpoint-samples", "Tenants & Policy", True, ("mac", "path_key")),
    # External Networks
    ModelRouteSpec(L2Out, "l2outs", "External Networks", False, ("name", "tenant__name")),
    ModelRouteSpec(L2Attachment, "l2-attachments", "External Networks", False, ("node_profile", "interface_profile")),
    ModelRouteSpec(L3Out, "l3outs", "External Networks", False, ("name", "purpose", "tenant__name")),
    ModelRouteSpec(BdOutside, "bd-outsides", "External Networks", False, ("bridge_domain__name", "l3out__name")),
    ModelRouteSpec(LogicalNodeProfile, "logical-node-profiles", "External Networks", False, ("name", "l3out__name")),
    ModelRouteSpec(RoutedNode, "routed-nodes", "External Networks", False, ("router_id", "profile__name")),
    ModelRouteSpec(
        LogicalInterfaceProfile,
        "logical-interface-profiles",
        "External Networks",
        False,
        ("name", "node_profile__name"),
    ),
    ModelRouteSpec(
        RoutedAttachment, "routed-attachments", "External Networks", False, ("target_key", "attachment_type")
    ),
    ModelRouteSpec(RoutedAddress, "routed-addresses", "External Networks", False, ("address_with_mask", "side")),
    ModelRouteSpec(BgpPeer, "bgp-peers", "External Networks", False, ("neighbor_prefix",)),
    ModelRouteSpec(StaticRoute, "static-routes", "External Networks", False, ("prefix",)),
    ModelRouteSpec(NextHop, "next-hops", "External Networks", False, ("address", "hop_type")),
    ModelRouteSpec(ExternalEpg, "external-epgs", "External Networks", False, ("name",)),
    ModelRouteSpec(ExternalSubnet, "external-subnets", "External Networks", False, ("prefix",)),
    ModelRouteSpec(RouteProfile, "route-profiles", "External Networks", False, ("name", "tenant__name")),
    ModelRouteSpec(RouteTerm, "route-terms", "External Networks", False, ("profile__name", "action")),
    ModelRouteSpec(RouteAssignment, "route-assignments", "External Networks", False, ("direction", "profile__name")),
    ModelRouteSpec(SharedService, "shared-services", "External Networks", False, ("direction", "contract__name")),
    ModelRouteSpec(MulticastPolicy, "multicast-policies", "External Networks", False, ("name", "family", "mode")),
    # Multi-Site & Distributed
    ModelRouteSpec(RemoteLocation, "remote-locations", "Multi-Site", False, ("key", "name")),
    ModelRouteSpec(ResiliencyGroup, "resiliency-groups", "Multi-Site", False, ("name",)),
    ModelRouteSpec(TepPool, "tep-pools", "Multi-Site", False, ("kind", "cidr")),
    ModelRouteSpec(TepAddress, "tep-addresses", "Multi-Site", False, ("kind", "address")),
    ModelRouteSpec(Transport, "transports", "Multi-Site", False, ("name", "kind", "routing_protocol")),
    ModelRouteSpec(TransportEnd, "transport-ends", "Multi-Site", False, ("port", "local_ip", "peer_ip")),
    ModelRouteSpec(OverlayPeer, "overlay-peers", "Multi-Site", False, ("remote_address", "af")),
    ModelRouteSpec(Orchestrator, "orchestrators", "Multi-Site", False, ("key", "display_name", "manager", "version")),
    ModelRouteSpec(Site, "sites", "Multi-Site", False, ("key", "display_name", "external_id", "kind")),
    ModelRouteSpec(SiteConnection, "site-connections", "Multi-Site", False, ("routing", "readiness")),
    ModelRouteSpec(OrchestratedTenant, "orchestrated-tenants", "Multi-Site", False, ("key", "policy_name")),
    ModelRouteSpec(
        TenantPlacement, "tenant-placements", "Multi-Site", False, ("orchestrated_tenant__key", "site__key")
    ),
    ModelRouteSpec(Schema, "schemas", "Multi-Site", False, ("name", "external_id")),
    ModelRouteSpec(Template, "templates", "Multi-Site", False, ("name", "family", "mode", "scope_key")),
    ModelRouteSpec(
        TemplateDependency, "template-dependencies", "Multi-Site", False, ("template__name", "requires__name")
    ),
    ModelRouteSpec(Placement, "placements", "Multi-Site", False, ("template__name", "site__key", "status")),
    ModelRouteSpec(TemplateObject, "template-objects", "Multi-Site", False, ("kind", "relative_key")),
    ModelRouteSpec(SiteOverride, "site-overrides", "Multi-Site", False, ("field", "site__key")),
    ModelRouteSpec(Realization, "realizations", "Multi-Site", False, ("local_key", "role", "external_dn")),
    ModelRouteSpec(CloudSite, "cloud-sites", "Multi-Site", False, ("key", "provider", "account_ref")),
    ModelRouteSpec(CloudMapping, "cloud-mappings", "Multi-Site", False, ("region", "network_key")),
    ModelRouteSpec(ExternalDomain, "external-domains", "Multi-Site", False, ("key", "kind", "external_identifier")),
    ModelRouteSpec(Handoff, "handoffs", "Multi-Site", False, ("name", "external_domain__key")),
    # Services
    ModelRouteSpec(ServiceCluster, "service-clusters", "Services", False, ("name", "function")),
    ModelRouteSpec(ServiceMember, "service-members", "Services", False, ("name", "cluster__name")),
    ModelRouteSpec(ServiceConnector, "service-connectors", "Services", False, ("name", "side")),
    ModelRouteSpec(ServiceGraph, "service-graphs", "Services", False, ("name", "tenant__name")),
    ModelRouteSpec(GraphNode, "graph-nodes", "Services", False, ("name", "function", "mode")),
    ModelRouteSpec(GraphEdge, "graph-edges", "Services", False, ("source", "destination")),
    ModelRouteSpec(RedirectPolicy, "redirect-policies", "Services", False, ("name", "track_policy")),
    ModelRouteSpec(RedirectDestination, "redirect-destinations", "Services", False, ("address", "mac")),
    ModelRouteSpec(GraphBinding, "graph-bindings", "Services", False, ("side", "graph__name")),
    ModelRouteSpec(VsanBlock, "vsan-blocks", "Services", False, ("domain__name",)),
    ModelRouteSpec(StorageAttachment, "storage-attachments", "Services", False, ("mode", "upstream_san_ref")),
    ModelRouteSpec(ManagementEpg, "management-epgs", "Services", False, ("name", "kind")),
    ModelRouteSpec(ManagementAddress, "management-addresses", "Services", False, ("address", "kind", "family")),
    ModelRouteSpec(FabricPolicy, "fabric-policies", "Services", False, ("name", "kind")),
    ModelRouteSpec(PolicyAssignment, "policy-assignments", "Services", False, ("policy__name",)),
    ModelRouteSpec(RelayPolicy, "relay-policies", "Services", False, ("name", "tenant__name")),
    # Discovery
    ModelRouteSpec(CoreAlias, "core-aliases", "Discovery", False, ("core_model", "alias")),
    ModelRouteSpec(Source, "sources", "Discovery", False, ("name", "adapter_profile")),
    ModelRouteSpec(SyncRun, "sync-runs", "Discovery", True, ("scope_key", "status", "error_code")),
    ModelRouteSpec(Observation, "observations", "Discovery", True, ("vendor_class", "external_key", "drift_status")),
    ModelRouteSpec(Ownership, "ownerships", "Discovery", True, ("model_label", "external_key")),
    ModelRouteSpec(Change, "changes", "Overview", True, ("title", "reason", "ticket_number")),
    ModelRouteSpec(FabricEvent, "fabric-events", "Overview", True, ("summary", "person", "external_key")),
    ModelRouteSpec(Finding, "findings", "Discovery", True, ("code", "severity", "message")),
)

SPECS_BY_MODEL: dict[type[Model], ModelRouteSpec] = {spec.model: spec for spec in MODEL_ROUTE_SPECS}

# Guarantee 100% route coverage for all concrete models at import time.
if set(SPECS_BY_MODEL.keys()) != set(ALL_MODELS):
    raise RuntimeError("MODEL_ROUTE_SPECS must cover every model in ALL_MODELS.")
