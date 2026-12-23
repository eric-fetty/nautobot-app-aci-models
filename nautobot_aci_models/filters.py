"""Nautobot FilterSets for all nautobot_aci_models models with explicit acronym labels."""

from __future__ import annotations

import django_filters
from django.db.models import JSONField
from nautobot.apps.filters import NautobotFilterSet, SearchFilter

from nautobot_aci_models.models import (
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

_JSON_EXCLUDED_MODELS_META = {JSONField: {"filter_class": django_filters.CharFilter}}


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
        "Meta": meta_cls,
    }
    return type(f"{model_cls.__name__}FilterSet", (NautobotFilterSet,), cls_attrs)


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
