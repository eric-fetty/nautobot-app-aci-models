"""Nautobot ModelForms, FilterForms, BulkEditForms, Settings form, and First-Run Wizard forms."""

from __future__ import annotations

from django import forms
from nautobot.apps.forms import NautobotBulkEditForm, NautobotFilterForm, NautobotModelForm

from nautobot_aci_models.models import (
    BridgeDomain,
    Context,
    Contract,
    EndpointGroup,
    Fabric,
    FabricNode,
    Finding,
    Orchestrator,
    Pod,
    StaticBinding,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec

_NON_EDITABLE_FIELDS = {"canonical_key", "key_digest"}


def _build_model_form(spec: ModelRouteSpec) -> type[NautobotModelForm]:
    """Build a compliant ``NautobotModelForm`` subclass for ``spec.model``.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete ``NautobotModelForm`` subclass.
    """
    model_cls = spec.model
    # Operational records are written by workflows; closing a finding is the only edit users make to them.
    fields: object = ["resolved"] if model_cls is Finding else "__all__"
    meta_cls = type("Meta", (), {"model": model_cls, "fields": fields, "exclude": ["authority"]})
    return type(
        f"{model_cls.__name__}Form",
        (NautobotModelForm,),
        {
            "__module__": __name__,
            "__doc__": f"Create/edit form for {model_cls._meta.verbose_name}.",
            "Meta": meta_cls,
        },
    )


def _build_filter_form(spec: ModelRouteSpec) -> type[NautobotFilterForm]:
    """Build a ``NautobotFilterForm`` subclass with explicit acronym labels.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete ``NautobotFilterForm`` subclass.
    """
    model_cls = spec.model
    attrs: dict[str, object] = {
        "__module__": __name__,
        "__doc__": f"Filter form for {model_cls._meta.verbose_name}.",
        "model": model_cls,
        "q": forms.CharField(required=False, label="Search"),
    }
    if hasattr(model_cls, "authority"):
        attrs["authority"] = forms.ChoiceField(
            required=False,
            label="Authority",
            choices=[
                ("", "---------"),
                ("local", "Local"),
                ("discovered", "Discovered"),
                ("orchestrated", "Orchestrated"),
                ("system", "System"),
            ],
        )
    return type(f"{model_cls.__name__}FilterForm", (NautobotFilterForm,), attrs)


def _build_bulk_edit_form(spec: ModelRouteSpec) -> type[NautobotBulkEditForm]:
    """Build a ``NautobotBulkEditForm`` subclass for ``spec.model``.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete ``NautobotBulkEditForm`` subclass.
    """
    model_cls = spec.model
    attrs: dict[str, object] = {
        "__module__": __name__,
        "__doc__": f"Bulk edit form for {model_cls._meta.verbose_name}.",
        "pk": forms.ModelMultipleChoiceField(queryset=model_cls.objects.all(), widget=forms.MultipleHiddenInput),
        "description": forms.CharField(required=False, label="Description"),
        "nullable_fields": ["description"],
    }
    return type(f"{model_cls.__name__}BulkEditForm", (NautobotBulkEditForm,), attrs)


FORMS_BY_MODEL: dict[type, type[NautobotModelForm]] = {}
FILTER_FORMS_BY_MODEL: dict[type, type[NautobotFilterForm]] = {}
BULK_FORMS_BY_MODEL: dict[type, type[NautobotBulkEditForm]] = {}

for _spec in MODEL_ROUTE_SPECS:
    _mf = _build_model_form(_spec)
    _ff = _build_filter_form(_spec)
    _bf = _build_bulk_edit_form(_spec)
    FORMS_BY_MODEL[_spec.model] = _mf
    FILTER_FORMS_BY_MODEL[_spec.model] = _ff
    BULK_FORMS_BY_MODEL[_spec.model] = _bf
    globals()[_mf.__name__] = _mf
    globals()[_ff.__name__] = _ff
    globals()[_bf.__name__] = _bf

FabricForm = FORMS_BY_MODEL[Fabric]
PodForm = FORMS_BY_MODEL[Pod]
FabricNodeForm = FORMS_BY_MODEL[FabricNode]
ContextForm = FORMS_BY_MODEL[Context]
BridgeDomainForm = FORMS_BY_MODEL[BridgeDomain]
EndpointGroupForm = FORMS_BY_MODEL[EndpointGroup]
StaticBindingForm = FORMS_BY_MODEL[StaticBinding]
ContractForm = FORMS_BY_MODEL[Contract]
OrchestratorForm = FORMS_BY_MODEL[Orchestrator]


class AciSettingsForm(forms.Form):
    """Constance runtime settings form rendered on ``/plugins/nautobot-aci-models/settings/``."""

    collection_enabled = forms.BooleanField(
        required=False,
        label="Enable Read-Only Controller Collection",
        help_text="Allow scheduled and on-demand read-only collection jobs for configured ACI/NDO/ND sources.",
    )
    endpoint_sampling = forms.BooleanField(
        required=False,
        label="Enable Operational Endpoint Sampling",
        help_text="Opt-in bounded operational endpoint cache (excluded from intent exports and change logs).",
    )
    snapshot_retention_days = forms.IntegerField(
        min_value=1,
        max_value=365,
        label="Snapshot & Closed Finding Retention (Days)",
        help_text="Days to retain superseded observation snapshots and resolved findings (1-365).",
    )
    sample_retention_hours = forms.IntegerField(
        min_value=1,
        max_value=24,
        label="Endpoint Sample Retention (Hours)",
        help_text="Hours to retain optional endpoint samples before expiration (1-24).",
    )
    dashboard_page_size = forms.IntegerField(
        min_value=10,
        max_value=100,
        label="Dashboard Page Size",
        help_text="Default page size for dashboard previews and paginated lists (10-100).",
    )


class NetworkSegmentWizardForm(forms.Form):
    """First-run offline design & network-centric segment recipe preview form."""

    fabric = forms.CharField(max_length=63, label="Fabric Key (slug)", initial="east")
    display_name = forms.CharField(max_length=255, required=False, label="Fabric Display Name", initial="East")
    pod_number = forms.IntegerField(min_value=1, initial=1, label="Pod ID")
    tenant = forms.CharField(max_length=255, label="ACI Tenant Name", initial="shop")
    context = forms.CharField(max_length=255, label="VRF (Context) Name", initial="blue")
    application = forms.CharField(max_length=255, label="Application Profile Name", initial="store")
    segment = forms.CharField(max_length=255, label="Segment Name", initial="web")
    vid = forms.IntegerField(min_value=1, max_value=4094, initial=120, label="Encapsulation VLAN ID")
    domain = forms.CharField(max_length=255, label="Physical Domain Name", initial="phys")
    path = forms.CharField(
        max_length=255,
        label="Access Path DN",
        initial="topology/pod-1/paths-101/pathep-[eth1/7]",
        help_text="Canonical APIC target path DN (e.g. topology/pod-1/paths-101/pathep-[eth1/7]).",
    )
    gateway_mode = forms.ChoiceField(
        choices=[("external", "External Gateway (L2-Only BD)"), ("aci", "ACI Gateway (Unicast Routing + Subnet)")],
        initial="external",
        label="Gateway Mode",
    )
    gateways = forms.CharField(
        required=False,
        label="ACI Gateway Subnets (Optional, one CIDR per line)",
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Required only when Gateway Mode is ACI (e.g. 192.0.2.1/24).",
    )
