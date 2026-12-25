"""Nautobot FilterSets for all nautobot_aci_models models with explicit acronym labels."""

from __future__ import annotations

from collections.abc import Iterable
from functools import reduce
from operator import and_, or_
from typing import Any

import django_filters
from django.db.models import Field, JSONField, Model, Q, QuerySet
from nautobot.apps.filters import (
    ModelMultipleChoiceFilter,
    NaturalKeyOrPKMultipleChoiceFilter,
    NautobotFilterSet,
    PrefixFilter,
    RelatedMembershipBooleanFilter,
    SearchFilter,
    StatusFilter,
    TagFilter,
    TreeNodeMultipleChoiceFilter,
)
from nautobot.dcim.models import Controller, Device, Interface, Location, SoftwareVersion
from nautobot.extras.models import Status
from nautobot.ipam.models import VLAN, VRF, IPAddress, Prefix

from nautobot_aci_models.models import (
    AaepBinding,
    BdOutside,
    BgpPeer,
    BridgeDomain,
    ContainerMapping,
    Context,
    Contract,
    ContractBinding,
    ContractInheritance,
    EndpointGroup,
    EndpointSample,
    EpgDomain,
    ExternalEpg,
    ExternalSubnet,
    Fabric,
    FabricNode,
    FilterEntry,
    Finding,
    GatewaySubnet,
    GraphBinding,
    GraphEdge,
    GraphNode,
    Handoff,
    L2Attachment,
    L3Out,
    LogicalInterfaceProfile,
    LogicalNodeProfile,
    ManagementAddress,
    MicroCriterion,
    MulticastPolicy,
    NextHop,
    NodeBlock,
    Orchestrator,
    PathMember,
    Pod,
    PortBlock,
    Realization,
    RedirectDestination,
    RouteAssignment,
    RoutedAddress,
    RoutedAttachment,
    RoutedNode,
    RouteTerm,
    SecurityGroup,
    SecuritySelector,
    ServiceConnector,
    ServiceMember,
    SharedService,
    SiteOverride,
    StaticBinding,
    StaticRoute,
    StorageAttachment,
    Subject,
    SubjectFilter,
    Template,
    WorkloadBinding,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec

# The field that names a record, for filters that accept a name as well as an ID. The first one present is used.
_NATURAL_KEYS = (
    "key",
    "name",
    "path_key",
    "title",
    "username",
    "cid",
    "version",
    "host",
    "label",
    "node_name",
    "router_id",
    "relative_key",
    "target_key",
    "neighbor_prefix",
    "address_with_mask",
    "prefix",
)

# Names of the yes/no filters for links to core records. Other pages of this app link to lists with these.
_CORE_LINKS: dict[type[Model], str] = {
    Device: "device",
    VRF: "vrf",
    VLAN: "vlan",
    Controller: "controller",
    SoftwareVersion: "software_version",
    Interface: "interface",
    Prefix: "prefix",
    IPAddress: "ip_address",
}
_CORE_LINK_LABELS = {"vrf": "VRF", "vlan": "VLAN", "ip_address": "IP Address"}

_IN_EPG = ("tenant", "application", "context", "bridge_domain")
_IN_L3OUT = ("tenant", "context", "l3out")

# Scope that a record gets from its parents, as {model: {parent field: scopes}}. An EPG's tenant is never taken from
# its bridge domain, because that can belong to tenant "common".
_PARENT_SCOPES: dict[type[Model], dict[str, tuple[str, ...]]] = {
    PathMember: {"path": ("pod",)},
    NodeBlock: {"selector": ("profile",)},
    PortBlock: {"selector": ("interface_profile",)},
    EndpointGroup: {"application": ("tenant",), "bridge_domain": ("context",)},
    GatewaySubnet: {"bridge_domain": ("tenant", "context"), "epg": ("tenant", "context")},
    EpgDomain: {"epg": _IN_EPG},
    StaticBinding: {"epg": _IN_EPG, "path": ("pod",)},
    AaepBinding: {"epg": _IN_EPG},
    FilterEntry: {"aci_filter": ("tenant",)},
    Subject: {"contract": ("tenant",)},
    SubjectFilter: {"subject": ("tenant", "contract")},
    ContractBinding: {
        "epg": ("tenant",),
        "esg": ("tenant",),
        "external_epg": ("tenant",),
        "management_epg": ("tenant",),
        "context": ("tenant",),
    },
    ContractInheritance: {"epg": _IN_EPG},
    WorkloadBinding: {"epg": _IN_EPG},
    ContainerMapping: {"epg": _IN_EPG},
    MicroCriterion: {"micro_epg": _IN_EPG},
    SecurityGroup: {"application": ("tenant",)},
    SecuritySelector: {"esg": ("tenant", "application", "context")},
    EndpointSample: {"epg": _IN_EPG},
    L2Attachment: {"l2out": ("tenant",)},
    BdOutside: {"bridge_domain": ("tenant", "context")},
    LogicalNodeProfile: {"l3out": ("tenant", "context")},
    RoutedNode: {"profile": _IN_L3OUT},
    LogicalInterfaceProfile: {"node_profile": _IN_L3OUT},
    RoutedAttachment: {"profile": _IN_L3OUT},
    RoutedAddress: {"attachment": _IN_L3OUT},
    BgpPeer: {"routed_node": _IN_L3OUT, "routed_attachment": _IN_L3OUT},
    StaticRoute: {"routed_node": _IN_L3OUT},
    NextHop: {"route": _IN_L3OUT},
    ExternalEpg: {"l2out": ("tenant",), "l3out": ("tenant", "context")},
    ExternalSubnet: {"external_epg": _IN_L3OUT},
    RouteTerm: {"profile": ("tenant", "l3out")},
    RouteAssignment: {"profile": ("tenant",)},
    SharedService: {"contract": ("tenant",)},
    MulticastPolicy: {"context": ("tenant",)},
    Handoff: {"l3out": ("tenant",), "context": ("tenant",), "bridge_domain": ("tenant",)},
    ServiceMember: {"cluster": ("tenant",)},
    ServiceConnector: {"cluster": ("tenant",)},
    GraphNode: {"graph": ("tenant",)},
    GraphEdge: {"graph": ("tenant",)},
    RedirectDestination: {"policy": ("tenant",)},
    GraphBinding: {"graph": ("tenant",), "subject": ("contract",)},
    StorageAttachment: {"epg": _IN_EPG},
    ManagementAddress: {"management_epg": ("tenant",)},
    SiteOverride: {"template_object": ("template",)},
    Realization: {"template_object": ("template",)},
}


def relation_fields(model_cls: type[Model]) -> list[Field]:
    """Return the foreign keys and many-to-many fields of a model that point at other records.

    Args:
        model_cls: Model.

    Returns:
        Fields in model order, without tags.
    """
    fields = (*model_cls._meta.concrete_fields, *model_cls._meta.many_to_many)
    return [field for field in fields if field.is_relation and field.related_model and field.name != "tags"]


def scope_paths(model_cls: type[Model]) -> dict[str, tuple[str, ...]]:
    """Return the scopes a record belongs to only through its parents, such as the tenant of a static binding.

    Args:
        model_cls: Model.

    Returns:
        Lookup paths by filter name. A record with alternative parents has one path for each.
    """
    paths: dict[str, tuple[str, ...]] = {}
    for parent, names in _PARENT_SCOPES.get(model_cls, {}).items():
        parent_cls = model_cls._meta.get_field(parent).related_model
        own_fields = {field.name for field in relation_fields(parent_cls)}
        for name in names:
            found = (name,) if name in own_fields else scope_paths(parent_cls)[name]
            paths[name] = (*paths.get(name, ()), *(f"{parent}__{path}" for path in found))
    if model_cls is StaticBinding:
        # A vPC is on both leaves of its protection group.
        leaves = ("node", "peer_node", "protection_group__node_a", "protection_group__node_b")
        paths["node"] = tuple(f"path__{leaf}" for leaf in leaves)
    return paths


def link_paths(model_cls: type[Model]) -> dict[str, tuple[str, ...]]:
    """Return the yes/no filters that tell whether a record has each of its optional relations.

    Args:
        model_cls: Model.

    Returns:
        Field names by filter name.
    """
    links: dict[str, tuple[str, ...]] = {}
    by_target: dict[type[Model], list[str]] = {}
    for field in relation_fields(model_cls):
        if field.related_model is not Status and (field.null or field.many_to_many):
            links[f"has_{field.name}"] = (field.name,)
            by_target.setdefault(field.related_model, []).append(field.name)
    for target, name in _CORE_LINKS.items():
        fields = by_target.get(target, [])
        if len(fields) == 1:
            del links[f"has_{fields[0]}"]
        if fields and f"has_{name}" not in links:
            links[f"has_{name}"] = tuple(fields)
    return links


class RelatedObjectFilter(NaturalKeyOrPKMultipleChoiceFilter):
    """Filter by a related record, given its ID or its name, that one or more fields can lead to."""

    paths: tuple[str, ...] = ()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Submit IDs from pickers, because names repeat across fabrics and tenants."""
        kwargs.setdefault("prefers_id", True)
        super().__init__(*args, **kwargs)

    def generate_query(self, value: Iterable[Any], **_kwargs: Any) -> Q:
        """Return the condition for a list of records, IDs, names, or ``null``."""
        query = Q()
        for item in value:
            is_null = item is None or item == self.null_value
            predicate = self.get_filter_predicate(None if is_null else item)
            matches = [
                Q(**{path + lookup.removeprefix(self.field_name): wanted for lookup, wanted in predicate.items()})
                for path in self.paths or (self.field_name,)
            ]
            query |= reduce(and_ if is_null else or_, matches)
        return query

    def filter(self, qs: QuerySet, value: Any) -> QuerySet:
        """Keep the records that lead to any of the chosen ones."""
        if not value:
            return qs
        qs = self.get_method(qs)(self.generate_query(value))
        return qs.distinct() if self.distinct else qs


class LinkedFilter(RelatedMembershipBooleanFilter):
    """Yes/no filter that tells whether any of one or more fields holds a link."""

    paths: tuple[str, ...] = ()

    def generate_query(self, value: bool, **_kwargs: Any) -> Q:
        """Return the condition for missing links (``True``) or present ones, as dynamic groups expect."""
        is_linked = reduce(or_, (Q(**{f"{path}__isnull": False}) for path in self.paths or (self.field_name,)))
        return ~is_linked if value else is_linked

    def filter(self, qs: QuerySet, value: Any) -> QuerySet:
        """Keep the records with a link, or those without."""
        if value in (None, ""):
            return qs
        qs = qs.filter(self.generate_query(not value))
        return qs.distinct() if self.distinct else qs


def _with_paths(filter_cls: type[django_filters.Filter], paths: tuple[str, ...]) -> type[django_filters.Filter]:
    """Return a filter class for several paths. Nautobot rebuilds filters from their class for lookups like ``__n``."""
    return type(filter_cls.__name__, (filter_cls,), {"__module__": __name__, "paths": paths})


def _related_filter(
    model_cls: type[Model], target: type[Model], paths: tuple[str, ...], label: str, distinct: bool = False
) -> django_filters.Filter:
    """Build the filter for a related record, by ID and, where the record has one, by name."""
    options: dict[str, Any] = {
        "field_name": paths[0],
        "queryset": target.objects.all(),
        "label": label,
        "distinct": distinct,
    }
    if target is Status:
        return StatusFilter(**options, query_params={"content_types": [model_cls._meta.label_lower]})
    if target is Prefix:
        return PrefixFilter(**options, prefers_id=True)
    if target is Location:
        return TreeNodeMultipleChoiceFilter(**options, to_field_name="name", prefers_id=True)
    own_fields = {field.name for field in target._meta.concrete_fields if not field.is_relation}
    natural_key = next((name for name in _NATURAL_KEYS if name in own_fields), None)
    if natural_key is None:
        return ModelMultipleChoiceFilter(**options)
    filter_cls = _with_paths(RelatedObjectFilter, paths) if len(paths) > 1 else RelatedObjectFilter
    return filter_cls(**options, to_field_name=natural_key)


def _relation_filters(model_cls: type[Model]) -> dict[str, django_filters.Filter]:
    """Build the filters for everything a model is related to, directly or through its parents."""
    filters: dict[str, django_filters.Filter] = {"tags": TagFilter()}
    for field in relation_fields(model_cls):
        filters[field.name] = _related_filter(
            model_cls, field.related_model, (field.name,), str(field.verbose_name), distinct=field.many_to_many
        )
    for name, paths in scope_paths(model_cls).items():
        scope_field = django_filters.utils.get_model_field(model_cls, paths[0])
        filters[name] = _related_filter(model_cls, scope_field.related_model, paths, str(scope_field.verbose_name))
    for name, paths in link_paths(model_cls).items():
        link = name.removeprefix("has_")
        if link in _CORE_LINKS.values():
            label = f"Linked {_CORE_LINK_LABELS.get(link, link.replace('_', ' ').title())}"
        else:
            label = str(model_cls._meta.get_field(paths[0]).verbose_name)
        filter_cls = _with_paths(LinkedFilter, paths) if len(paths) > 1 else LinkedFilter
        is_many = any(model_cls._meta.get_field(path).many_to_many for path in paths)
        filters[name] = filter_cls(field_name=paths[0], label=f"Has {label}", distinct=is_many)
    return filters


def _build_filterset_for_spec(spec: ModelRouteSpec) -> type[NautobotFilterSet]:
    """Build a compliant ``NautobotFilterSet`` class for a model route spec.

    Args:
        spec: ``ModelRouteSpec`` describing model and search fields.

    Returns:
        Concrete ``NautobotFilterSet`` subclass.
    """
    model_cls = spec.model
    predicates = {f: "icontains" for f in spec.search_fields}
    json_field_names = [f.name for f in model_cls._meta.get_fields() if isinstance(f, JSONField)]
    # Exclude non-filterable JSONField attributes cleanly while using fields = "__all__" when possible.
    if json_field_names:
        non_json_fields = [
            f.name
            for f in model_cls._meta.concrete_fields
            if not isinstance(f, JSONField) and f.name not in ("canonical_key", "key_digest", "_custom_field_data")
        ]
        meta_attrs = {"model": model_cls, "fields": non_json_fields}
    else:
        meta_attrs = {"model": model_cls, "fields": "__all__"}

    meta_cls = type("Meta", (), meta_attrs)
    cls_attrs: dict[str, object] = {
        "__module__": __name__,
        "__doc__": f"FilterSet for {model_cls._meta.verbose_name}.",
        "q": SearchFilter(filter_predicates=predicates, label="Search"),
        **_relation_filters(model_cls),
        "Meta": meta_cls,
    }
    filterset_cls = type(f"{model_cls.__name__}FilterSet", (NautobotFilterSet,), cls_attrs)
    for name, paths in scope_paths(model_cls).items():
        if len(paths) > 1:
            # Nautobot builds this one from the first path only, so it would be wrong. "null" covers it.
            filterset_cls.base_filters.pop(f"{name}__isnull", None)
    return filterset_cls


FILTERSETS_BY_MODEL: dict[type, type[NautobotFilterSet]] = {}
for _spec in MODEL_ROUTE_SPECS:
    _fs_cls = _build_filterset_for_spec(_spec)
    FILTERSETS_BY_MODEL[_spec.model] = _fs_cls
    globals()[_fs_cls.__name__] = _fs_cls


# Explicit convenience aliases for key models
FabricFilterSet = FILTERSETS_BY_MODEL[Fabric]
PodFilterSet = FILTERSETS_BY_MODEL[Pod]
FabricNodeFilterSet = FILTERSETS_BY_MODEL[FabricNode]
ContextFilterSet = FILTERSETS_BY_MODEL[Context]
BridgeDomainFilterSet = FILTERSETS_BY_MODEL[BridgeDomain]
EndpointGroupFilterSet = FILTERSETS_BY_MODEL[EndpointGroup]
StaticBindingFilterSet = FILTERSETS_BY_MODEL[StaticBinding]
ContractFilterSet = FILTERSETS_BY_MODEL[Contract]
L3OutFilterSet = FILTERSETS_BY_MODEL[L3Out]
OrchestratorFilterSet = FILTERSETS_BY_MODEL[Orchestrator]
TemplateFilterSet = FILTERSETS_BY_MODEL[Template]
FindingFilterSet = FILTERSETS_BY_MODEL[Finding]
