"""Nautobot django-tables2 Tables for all nautobot_aci_models models with proper acronym capitalization."""

from __future__ import annotations

from typing import Any

import django_tables2 as tables
from django.db.models import DateTimeField
from nautobot.apps.tables import BaseTable, ButtonsColumn, ToggleColumn

from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    BridgeDomain,
    Context,
    Contract,
    EndpointGroup,
    Fabric,
    FabricNode,
    Finding,
    L3Out,
    Orchestrator,
    Pod,
    StaticBinding,
    Template,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec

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
    "StaticBinding": ("fabric", "epg", "path", "domain", "encap_vid", "mode", "deployment_immediacy"),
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


def _build_table_for_spec(spec: ModelRouteSpec) -> type[BaseTable]:
    """Build a ``BaseTable`` subclass for ``spec.model``.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete ``BaseTable`` subclass.
    """
    model_cls = spec.model
    data_cols = _default_fields_for_model(model_cls)
    all_fields = ("pk", *data_cols, "actions") if not spec.read_only_api else ("pk", *data_cols)
    meta_cls = type(
        "Meta",
        (BaseTable.Meta,),
        {
            "model": model_cls,
            "fields": all_fields,
            "default_columns": all_fields,
        },
    )
    attrs: dict[str, object] = {
        "__module__": __name__,
        "__doc__": f"Table for {model_cls._meta.verbose_name_plural}.",
        "pk": ToggleColumn(),
        "Meta": meta_cls,
    }
    first_col = data_cols[0]
    is_date = isinstance(model_cls._meta.get_field(first_col), DateTimeField)
    attrs[first_col] = tables.DateTimeColumn(linkify=True) if is_date else tables.Column(linkify=True)
    if not spec.read_only_api:
        is_intent = model_cls in INTENT_MODEL_REGISTRY.values()
        attrs["actions"] = IntentButtonsColumn(model_cls) if is_intent else ButtonsColumn(model_cls)
    return type(f"{model_cls.__name__}Table", (BaseTable,), attrs)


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
