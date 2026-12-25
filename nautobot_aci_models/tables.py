"""Nautobot django-tables2 Tables for all nautobot_aci_models models with proper acronym capitalization."""

from __future__ import annotations

from typing import Any

import django_tables2 as tables
from django.db.models import CharField, DateTimeField, Field, Model
from django.urls import NoReverseMatch
from django_tables2.data import TableQuerysetData
from nautobot.apps.tables import BaseTable, ButtonsColumn, ColoredLabelColumn, TagColumn, ToggleColumn
from nautobot.apps.utils import maybe_prefetch_related, maybe_select_related
from nautobot.dcim.models import Device, SoftwareVersion
from nautobot.extras.models import Status
from nautobot.ipam.models import VRF

from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    AccessPath,
    AciTenant,
    ApplicationProfile,
    AttachableEntityProfile,
    BgpPeer,
    BridgeDomain,
    CloudMapping,
    CloudSite,
    Context,
    Contract,
    ContractInterface,
    ControllerMember,
    Domain,
    EndpointGroup,
    ExternalDomain,
    ExternalEpg,
    ExternalSubnet,
    Fabric,
    FabricExtender,
    FabricNode,
    FabricPolicy,
    Filter,
    Finding,
    GatewaySubnet,
    GraphNode,
    InterfacePolicy,
    InterfaceProfile,
    L2Out,
    L3Out,
    LogicalInterfaceProfile,
    LogicalNodeProfile,
    ManagementEpg,
    OrchestratedTenant,
    Orchestrator,
    Pod,
    PolicyGroup,
    PortSelector,
    ProtectionGroup,
    RedirectPolicy,
    RelayPolicy,
    RemoteLocation,
    RoutedAttachment,
    RoutedNode,
    RouteProfile,
    Schema,
    SecurityGroup,
    ServiceCluster,
    ServiceConnector,
    ServiceGraph,
    Site,
    StaticBinding,
    StaticRoute,
    Subject,
    SwitchProfile,
    SwitchSelector,
    SyncRun,
    Template,
    TemplateObject,
    Transport,
    VlanPool,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec, is_internal_field

_PREFERRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "Fabric": ("key", "display_name", "status", "cluster_kind", "deployment", "raw_release", "authority"),
    "Pod": ("fabric", "number", "name", "kind", "mesh", "authority"),
    "ControllerMember": ("fabric", "member_id", "pod", "role", "form_factor", "device", "virtual_machine"),
    "FabricNode": ("fabric", "pod", "node_id", "name", "role", "tier", "device", "tep", "authority"),
    "AccessPath": ("fabric", "pod", "kind", "path_key", "bundle_name", "authority"),
    "AciTenant": ("fabric", "name", "kind", "business_tenant", "authority"),
    "Context": ("fabric", "tenant", "name", "vrf", "enforcement", "authority"),
    "BridgeDomain": ("fabric", "tenant", "name", "context", "unicast_routing", "arp_flooding", "authority"),
    "EndpointGroup": ("fabric", "application", "name", "bridge_domain", "epg_type", "authority"),
    "GatewaySubnet": ("fabric", "bridge_domain", "epg", "address_with_mask", "scope_public", "scope_shared"),
    "StaticBinding": ("fabric", "epg", "path", "domain", "encap_vid", "vlan", "mode", "deployment_immediacy"),
    "Contract": ("fabric", "tenant", "kind", "name", "scope", "authority"),
    "L3Out": ("fabric", "tenant", "name", "context", "purpose", "authority"),
    "Orchestrator": ("key", "display_name", "manager", "version", "status", "authority"),
    "Site": ("orchestrator", "key", "display_name", "kind", "fabric", "connectivity_enabled"),
    "Template": ("orchestrator", "scope_key", "name", "family", "mode", "revision"),
    "Placement": ("orchestrator", "template", "site", "desired_revision", "observed_revision", "status"),
    "Source": (
        "name",
        "root_kind",
        "adapter_profile",
        "active",
        "schedule_preset",
        "auto_populate",
        "last_success_at",
    ),
    "SyncRun": (
        "started_at",
        "source",
        "scope_key",
        "status",
        "page_count",
        "object_count",
        "is_complete_baseline",
        "completed_at",
    ),
    "Finding": ("severity", "code", "fabric", "orchestrator", "field_name", "message", "resolved"),
    "Change": ("title", "status", "fabric", "created_by", "ticket_number", "created", "completed_at"),
    "FabricEvent": ("occurred_at", "summary", "action", "person", "tenant_name", "fabric", "change"),
}


class IntentButtonsColumn(ButtonsColumn):
    """Row menu that offers Edit and Delete only for locally owned records; others always refuse both."""

    def __init__(self, model: type, **kwargs: Any) -> None:
        """Build the normal menu and the one used for read-only rows."""
        super().__init__(model, **kwargs)
        self.read_only_column = ButtonsColumn(model, buttons=("changelog",))

    def render(self, record: Any, table: Any, value: Any, bound_column: Any, **kwargs: Any) -> str:
        """Render the menu that matches the record's authority."""
        if record.authority != AuthorityChoices.LOCAL:
            return self.read_only_column.render(record, table, value, bound_column, **kwargs)
        return super().render(record, table, value, bound_column, **kwargs)


# What __str__ reads from related records, so that a list loads it together with the rows.
_DISPLAY_RELATIONS: dict[type[Model], tuple[str, ...]] = {
    # Nautobot core
    Device: ("virtual_chassis", "device_type__manufacturer"),
    SoftwareVersion: ("platform",),
    VRF: ("namespace",),
    # Fabrics
    AccessPath: ("fabric",),
    ControllerMember: ("fabric",),
    FabricExtender: ("fabric", "leaf"),
    FabricNode: ("fabric",),
    FabricPolicy: ("fabric",),
    Pod: ("fabric",),
    ProtectionGroup: ("fabric",),
    RemoteLocation: ("fabric",),
    # Access
    AttachableEntityProfile: ("fabric",),
    Domain: ("fabric",),
    InterfacePolicy: ("fabric",),
    InterfaceProfile: ("fabric",),
    PolicyGroup: ("fabric",),
    PortSelector: ("interface_profile",),
    SwitchProfile: ("fabric",),
    SwitchSelector: ("profile",),
    VlanPool: ("fabric",),
    # Tenants
    AciTenant: ("fabric",),
    ApplicationProfile: ("tenant",),
    BridgeDomain: ("tenant",),
    Context: ("tenant",),
    Contract: ("tenant",),
    ContractInterface: ("tenant", "source_contract"),
    EndpointGroup: ("application",),
    Filter: ("tenant",),
    GatewaySubnet: ("bridge_domain", "epg"),
    ManagementEpg: ("fabric",),
    RelayPolicy: ("tenant",),
    SecurityGroup: ("application",),
    Subject: ("contract",),
    # External networks
    BgpPeer: ("routed_node", "routed_attachment"),
    ExternalEpg: ("l2out", "l3out"),
    ExternalSubnet: ("external_epg",),
    L2Out: ("tenant",),
    L3Out: ("tenant",),
    LogicalInterfaceProfile: ("node_profile",),
    LogicalNodeProfile: ("l3out",),
    RoutedAttachment: ("profile",),
    RoutedNode: ("profile", "node"),
    RouteProfile: ("tenant", "l3out"),
    StaticRoute: ("routed_node",),
    # Multi-Site
    CloudMapping: ("cloud_site",),
    CloudSite: ("orchestrator",),
    ExternalDomain: ("fabric",),
    OrchestratedTenant: ("orchestrator",),
    Schema: ("orchestrator",),
    Site: ("orchestrator",),
    Template: ("orchestrator",),
    TemplateObject: ("template",),
    Transport: ("fabric", "orchestrator"),
    # Services
    GraphNode: ("graph",),
    RedirectPolicy: ("tenant",),
    ServiceCluster: ("tenant",),
    ServiceConnector: ("cluster",),
    ServiceGraph: ("tenant",),
    # Discovery
    SyncRun: ("source",),
}


def display_paths(model_cls: type[Model]) -> tuple[str, ...]:
    """Return the relations to load before ``str()`` is called on records of a model.

    Args:
        model_cls: Model.

    Returns:
        Lookup paths for ``select_related()``.
    """
    paths = []
    for name in _DISPLAY_RELATIONS.get(model_cls, ()):
        deeper = () if "__" in name else display_paths(model_cls._meta.get_field(name).related_model)
        paths.extend([f"{name}__{path}" for path in deeper] or [name])
    return tuple(paths)


def detail_url(record: Any) -> str | None:
    """Return the page of a record, or ``None`` for models without one, such as users.

    Args:
        record: Record shown in a table cell.

    Returns:
        URL.
    """
    try:
        return record.get_absolute_url()
    except (AttributeError, NoReverseMatch):
        return None


class RelatedObjectColumn(tables.Column):
    """Link to a related record."""

    def __init__(self, **kwargs: Any) -> None:
        """Link the cell to the related record instead of the row's own."""
        super().__init__(linkify=lambda value: detail_url(value), **kwargs)  # pylint: disable=unnecessary-lambda


class RelatedObjectsColumn(tables.ManyToManyColumn):
    """Links to every record of a many-to-many field."""

    def __init__(self, **kwargs: Any) -> None:
        """Link each item to its own page."""
        super().__init__(linkify_item=lambda record: detail_url(record), **kwargs)  # pylint: disable=unnecessary-lambda

    def render(self, value: Any, table: Any) -> str:  # pylint: disable=arguments-differ
        """Render the links, or the usual placeholder when there are none."""
        return super().render(value) or table.default


class AciTable(BaseTable):  # pylint: disable=nb-no-model-found
    """Table that loads what its related records need to show their names, in the same queries as the rows."""

    class Meta(BaseTable.Meta):
        """Meta attributes."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Extend the loading that Nautobot does for each visible column."""
        super().__init__(*args, **kwargs)
        if not isinstance(self.data, TableQuerysetData):
            return
        select, prefetch = [], []
        for column in self.columns.itervisible():
            if isinstance(column.column, (RelatedObjectColumn, RelatedObjectsColumn)):
                field = self._meta.model._meta.get_field(column.name)
                paths = [f"{field.name}__{path}" for path in display_paths(field.related_model)]
                (prefetch if field.many_to_many else select).extend(paths)
        if select:
            self.data.data = maybe_select_related(self.data.data, select)
        if prefetch:
            self.data.data = maybe_prefetch_related(self.data.data, prefetch)


def _default_fields_for_model(model_cls: type) -> tuple[str, ...]:
    """Select clean default columns for a model table."""
    if model_cls.__name__ in _PREFERRED_COLUMNS:
        return _PREFERRED_COLUMNS[model_cls.__name__]
    cols = []
    for f in model_cls._meta.concrete_fields:
        if f.name in ("id", "created", "last_updated", "_custom_field_data", "canonical_key", "key_digest"):
            continue
        cols.append(f.name)
        if len(cols) >= 6:
            break
    return tuple(cols)


def _record_link_columns(model_cls: type[Model], columns: tuple[str, ...]) -> set[str]:
    """Choose the columns that open the row's own record: the first one, and one that always has a value."""
    fields = [model_cls._meta.get_field(name) for name in columns]
    own = [field for field in fields if not field.is_relation]
    names = {field.name for field in own}
    filled = [field for field in own if not (field.blank or field.null) and field.name != "authority"]
    distinctive = [field for field in filled if isinstance(field, CharField) and not field.choices]
    numbers = [field for field in filled if not field.choices and field.get_internal_type() != "BooleanField"]
    named = next((name for name in ("name", "key") if name in names), None)
    candidates = distinctive or numbers or filled
    always = named or (candidates[0].name if candidates else "authority")
    return {always, *(field.name for field in fields[:1] if not field.is_relation)}


def _column_for_field(field: Field, is_record_link: bool) -> tables.Column | None:
    """Return the column for a model field, or ``None`` where the default one is right."""
    if field.name == "tags":
        return TagColumn(url_name=f"plugins:nautobot_aci_models:{field.model._meta.model_name}_list")
    if field.is_relation:
        if field.related_model is Status:
            return ColoredLabelColumn()
        return RelatedObjectsColumn() if field.many_to_many else RelatedObjectColumn()
    if is_record_link:
        return tables.DateTimeColumn(linkify=True) if isinstance(field, DateTimeField) else tables.Column(linkify=True)
    return None


def _build_table_for_spec(spec: ModelRouteSpec) -> type[BaseTable]:
    """Build a ``BaseTable`` subclass for ``spec.model``.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete ``BaseTable`` subclass.
    """
    model_cls = spec.model
    default_cols = _default_fields_for_model(model_cls)
    fields = {field.name: field for field in (*model_cls._meta.concrete_fields, *model_cls._meta.many_to_many)}
    # Users can add these through Nautobot's table configuration.
    more_cols = [name for name, field in fields.items() if name not in default_cols and not is_internal_field(field)]
    actions = () if spec.read_only_api else ("actions",)
    meta_cls = type(
        "Meta",
        (AciTable.Meta,),
        {
            "model": model_cls,
            "fields": ("pk", *default_cols, *more_cols, *actions),
            "default_columns": ("pk", *default_cols, *actions),
        },
    )
    attrs: dict[str, object] = {
        "__module__": __name__,
        "__doc__": f"Table for {model_cls._meta.verbose_name_plural}.",
        "pk": ToggleColumn(),
        "Meta": meta_cls,
    }
    record_links = _record_link_columns(model_cls, default_cols)
    for name in (*default_cols, *more_cols):
        column = _column_for_field(fields[name], name in record_links)
        if column is not None:
            attrs[name] = column
    if not spec.read_only_api:
        is_intent = model_cls in INTENT_MODEL_REGISTRY.values()
        attrs["actions"] = IntentButtonsColumn(model_cls) if is_intent else ButtonsColumn(model_cls)
    return type(f"{model_cls.__name__}Table", (AciTable,), attrs)


TABLES_BY_MODEL: dict[type, type[BaseTable]] = {}
for _spec in MODEL_ROUTE_SPECS:
    _tbl_cls = _build_table_for_spec(_spec)
    TABLES_BY_MODEL[_spec.model] = _tbl_cls
    globals()[_tbl_cls.__name__] = _tbl_cls

FabricTable = TABLES_BY_MODEL[Fabric]
PodTable = TABLES_BY_MODEL[Pod]
FabricNodeTable = TABLES_BY_MODEL[FabricNode]
ContextTable = TABLES_BY_MODEL[Context]
BridgeDomainTable = TABLES_BY_MODEL[BridgeDomain]
EndpointGroupTable = TABLES_BY_MODEL[EndpointGroup]
StaticBindingTable = TABLES_BY_MODEL[StaticBinding]
ContractTable = TABLES_BY_MODEL[Contract]
L3OutTable = TABLES_BY_MODEL[L3Out]
OrchestratorTable = TABLES_BY_MODEL[Orchestrator]
TemplateTable = TABLES_BY_MODEL[Template]
FindingTable = TABLES_BY_MODEL[Finding]
