"""Nautobot ModelForms, FilterForms, BulkEditForms, Settings form, and First-Run Wizard forms."""

from __future__ import annotations

import ipaddress
from typing import Any

from django import forms
from nautobot.apps.forms import (
    BootstrapMixin,
    DynamicModelChoiceField,
    DynamicModelMultipleChoiceField,
    NautobotBulkEditForm,
    NautobotFilterForm,
    NautobotModelForm,
    StaticSelect2Multiple,
    StatusModelBulkEditFormMixin,
    TagsBulkEditFormMixin,
)
from nautobot.dcim.models import Location
from nautobot.extras.models import Role
from nautobot.ipam.models import Namespace

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.choices import AdapterProfileChoices, BindingModeChoices, DomainKindChoices, ImmediacyChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError, normalize_ip_interface
from nautobot_aci_models.models import (
    STATUS_BEARING_MODELS,
    AccessPath,
    BridgeDomain,
    Context,
    Contract,
    Domain,
    EndpointGroup,
    Fabric,
    FabricNode,
    Finding,
    Orchestrator,
    Pod,
    Source,
    StaticBinding,
)
from nautobot_aci_models.permissions import restrict_queryset
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec

_NON_EDITABLE_FIELDS = {"canonical_key", "key_digest"}
_DEVICE_ROLES = {"content_types": "dcim.device"}


def _dataset_choices() -> list[tuple[str, list[tuple[str, str]]]]:
    """Group dataset names by controller product."""
    products: dict[str, tuple[str, ...]] = {}
    for profile in AdapterProfileChoices.values():
        adapter = get_adapter(profile)
        products[adapter.product] = adapter.datasets
    return [
        (product, [(name, name.replace("_", " ").capitalize()) for name in datasets])
        for product, datasets in products.items()
    ]


def _source_text(name: str) -> dict[str, Any]:
    """Return the label and help text that the model gives a discovery source field."""
    model_field = Source._meta.get_field(name)
    return {"label": model_field.verbose_name, "help_text": model_field.help_text}


class _SourceFormMixin(forms.Form):
    """Explain what the first connection fills in, and offer datasets as a list instead of raw JSON."""

    fabric = DynamicModelChoiceField(
        queryset=Fabric.objects.all(),
        required=False,
        label="Fabric",
        help_text=(
            "Leave blank for an APIC. The first connection finds its fabric in Nautobot, or creates it from what the "
            "APIC reports. Choose one only if you already designed this fabric under another name."
        ),
    )
    expected_remote_identity = forms.CharField(
        required=False,
        max_length=Source._meta.get_field("expected_remote_identity").max_length,
        label="Expected Cluster / Controller Identity",
        help_text=(
            "The APIC's fabric domain name. Leave blank to remember the first cluster that answers. Runs stop if a "
            "different one answers later."
        ),
    )
    enabled_datasets = forms.MultipleChoiceField(
        required=False,
        choices=_dataset_choices,
        label="Datasets",
        widget=StaticSelect2Multiple(),
        help_text="Leave empty to read all configuration, which population needs. Faults and health are never read by default.",
    )
    core_namespace = DynamicModelChoiceField(
        queryset=Namespace.objects.all(), required=False, **_source_text("core_namespace")
    )
    device_location = DynamicModelChoiceField(
        queryset=Location.objects.all(),
        required=False,
        query_params={"content_type": "dcim.device"},
        **_source_text("device_location"),
    )
    leaf_role = DynamicModelChoiceField(
        queryset=Role.objects.all(), required=False, query_params=_DEVICE_ROLES, **_source_text("leaf_role")
    )
    spine_role = DynamicModelChoiceField(
        queryset=Role.objects.all(), required=False, query_params=_DEVICE_ROLES, **_source_text("spine_role")
    )
    controller_role = DynamicModelChoiceField(
        queryset=Role.objects.all(), required=False, query_params=_DEVICE_ROLES, **_source_text("controller_role")
    )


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
    if model_cls is Source:
        # Written by connection tests and collection runs.
        meta_cls.exclude = ["last_success_at", "last_tested_at", "last_verified_version"]
    return type(
        f"{model_cls.__name__}Form",
        (_SourceFormMixin, NautobotModelForm) if model_cls is Source else (NautobotModelForm,),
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
    nullable_fields: list[str] = []
    attrs: dict[str, object] = {
        "__module__": __name__,
        "__doc__": f"Bulk edit form for {model_cls._meta.verbose_name}.",
        "pk": forms.ModelMultipleChoiceField(queryset=model_cls.objects.all(), widget=forms.MultipleHiddenInput),
        "Meta": type("Meta", (), {"model": model_cls, "nullable_fields": nullable_fields}),
    }
    if any(field.name == "description" for field in model_cls._meta.concrete_fields):
        max_length = model_cls._meta.get_field("description").max_length
        attrs["description"] = forms.CharField(required=False, max_length=max_length, label="Description")
        nullable_fields.append("description")
    bases: tuple[type, ...] = (TagsBulkEditFormMixin, NautobotBulkEditForm)
    if model_cls in STATUS_BEARING_MODELS:
        bases = (TagsBulkEditFormMixin, StatusModelBulkEditFormMixin, NautobotBulkEditForm)
    return type(f"{model_cls.__name__}BulkEditForm", bases, attrs)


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
    deploy_enabled = forms.BooleanField(
        required=False,
        label="Allow Deploying Changes to Fabrics",
        help_text=(
            "Let people with the deploy permission change fabrics. Each fabric also needs a deployment integration "
            "on its discovery source. Nautobot workers must be able to reach the APIC over HTTPS."
        ),
    )
    require_approval = forms.BooleanField(
        required=False,
        label="Require Approval Before Deploying",
        help_text=(
            "Uses Nautobot's job approvals. Turning this on creates an approval definition and an empty group, "
            "'ACI Change Approvers'. Add people to the group, or edit the definition."
        ),
    )
    endpoint_sampling = forms.BooleanField(
        required=False,
        label="Enable Operational Endpoint Sampling",
        help_text="Opt-in bounded operational endpoint cache (not part of designs or change logs).",
    )
    snapshot_full_hours = forms.IntegerField(
        min_value=1,
        max_value=336,
        label="Keep Every Snapshot For (Hours)",
        help_text="Older snapshots are thinned to one per day, which keeps hourly collection small (1-336).",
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


class NetworkSegmentWizardForm(BootstrapMixin, forms.Form):
    """Design Wizard form that places one network on existing fabric ports."""

    WHERE_FIELDS = ("fabric", "domain", "paths")
    NETWORK_FIELDS = ("tenant", "context", "application", "segment", "bd_name", "epg_name")
    PREFILL_FIELDS = ("fabric", "domain", "tenant", "context", "application")

    fabric = DynamicModelChoiceField(
        queryset=Fabric.objects.all(),
        label="Fabric",
        help_text="The group of ACI switches this network will run on.",
    )
    domain = DynamicModelChoiceField(
        queryset=Domain.objects.filter(kind=DomainKindChoices.PHYSICAL),
        label="Physical domain",
        display_field="name",
        query_params={"fabric": "$fabric", "kind": DomainKindChoices.PHYSICAL},
        help_text="Decides which VLANs these ports may use. Most fabrics have one for servers.",
    )
    paths = DynamicModelMultipleChoiceField(
        queryset=AccessPath.objects.all(),
        label="Ports",
        display_field="port_label",
        query_params={"fabric": "$fabric"},
        help_text="Where the servers plug in. Choose one or more. Search by port, such as eth1/7, or by leaf number.",
    )
    tenant = forms.CharField(
        max_length=255,
        label="Tenant",
        help_text="The team or customer that owns this network.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. shop"}),
    )
    context = forms.CharField(
        max_length=255,
        label="VRF",
        help_text="The routing table this network belongs to. Networks in different VRFs are isolated.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. blue"}),
    )
    application = forms.CharField(
        max_length=255,
        label="Application profile",
        help_text="A folder that keeps related networks together, usually named after the application.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. store"}),
    )
    segment = forms.CharField(
        max_length=255,
        label="Network name",
        help_text="A short name for this network. The bridge domain and EPG are named after it.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. web"}),
    )
    bd_name = forms.CharField(max_length=255, required=False, label="Bridge domain name")
    epg_name = forms.CharField(max_length=255, required=False, label="EPG name")
    vid = forms.IntegerField(
        min_value=1,
        max_value=4094,
        label="VLAN ID",
        help_text="The VLAN number the servers use on the wire.",
        widget=forms.NumberInput(attrs={"placeholder": "e.g. 120"}),
    )
    mode = forms.ChoiceField(
        choices=[("", "Default (Trunk)"), *BindingModeChoices.CHOICES],
        required=False,
        label="VLAN tagging",
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text="How frames are tagged on the port. Default keeps the setting of a port that already has this network.",
    )
    immediacy = forms.ChoiceField(
        choices=[("", "Default (Immediate)"), *ImmediacyChoices.CHOICES],
        required=False,
        label="Deployment timing",
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text="When the leaf programs the policy: at once, or when the first endpoint appears.",
    )
    gateway_mode = forms.ChoiceField(
        choices=[("external", "Outside ACI"), ("aci", "On ACI")],
        initial="external",
        label="Default gateway",
        widget=forms.RadioSelect,
    )
    gateways = forms.CharField(
        required=False,
        label="Gateway addresses",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "192.0.2.1/24"}),
        help_text="The address servers use as their default gateway, with its prefix length. One per line.",
    )

    def __init__(self, *args: Any, user: Any, **kwargs: Any) -> None:
        """Limit every inventory choice to records ``user`` may view."""
        super().__init__(*args, **kwargs)
        for name in self.WHERE_FIELDS:
            self.fields[name].queryset = restrict_queryset(self.fields[name].queryset, user, "view")
        for name, prompt in (("fabric", "Choose a fabric"), ("domain", "Choose a domain"), ("paths", "Choose ports")):
            self.fields[name].widget.attrs["data-placeholder"] = prompt
        self.fields["domain"].label_from_instance = lambda obj: obj.name
        self.fields["paths"].label_from_instance = lambda obj: obj.port_label
        if not self.is_bound:
            self._select_only_choice("fabric", {})
            self._select_only_choice("domain", {"fabric": self.initial.get("fabric")})

    def _select_only_choice(self, name: str, filters: dict[str, Any]) -> None:
        """Preselect a field when exactly one record is available."""
        if self.initial.get(name) or None in filters.values():
            return
        try:
            choices = list(self.fields[name].queryset.filter(**filters)[:2])
        except forms.ValidationError:  # A prefilled fabric that is not a UUID.
            return
        if len(choices) == 1:
            self.initial[name] = choices[0].pk

    @property
    def first_error_step(self) -> int:
        """Return the number of the earliest wizard step holding an error."""
        if any(name in self.errors for name in self.WHERE_FIELDS):
            return 1
        if any(name in self.errors for name in self.NETWORK_FIELDS):
            return 2
        return 3

    def clean_tenant(self) -> str:
        """Reject the built-in tenants, which this wizard must not modify."""
        tenant = self.cleaned_data["tenant"]
        if tenant in ("common", "infra", "mgmt"):
            raise forms.ValidationError(f"'{tenant}' is built in to ACI. Choose or name a tenant of your own.")
        return tenant

    def _clean_gateways(self, raw: str) -> list[str]:
        """Parse gateway lines into canonical host addresses."""
        gateways = []
        for line in raw.replace(",", "\n").splitlines():
            if not line.strip():
                continue
            try:
                gateway = normalize_ip_interface(line)
            except CanonicalCodecError as exc:
                raise forms.ValidationError(
                    f"'{line.strip()}' is not a valid address with a prefix length, such as 192.0.2.1/24."
                ) from exc
            iface = ipaddress.ip_interface(gateway)
            if iface.network.num_addresses > 2 and iface.ip == iface.network.network_address:
                raise forms.ValidationError(
                    f"{gateway} is the network itself. Enter the gateway's own address, such as "
                    f"{iface.ip + 1}/{iface.network.prefixlen}."
                )
            if gateway not in gateways:
                gateways.append(gateway)
        return gateways

    def clean(self) -> dict[str, Any]:
        """Check that choices belong to the fabric and that an ACI gateway has an address."""
        cleaned = super().clean() or self.cleaned_data
        fabric = cleaned.get("fabric")
        if fabric:
            if cleaned.get("domain") and cleaned["domain"].fabric_id != fabric.pk:
                self.add_error("domain", f"This domain is not in fabric '{fabric.key}'.")
            if any(path.fabric_id != fabric.pk for path in cleaned.get("paths") or []):
                self.add_error("paths", f"Every port must be in fabric '{fabric.key}'.")

        raw_gateways, cleaned["gateways"] = cleaned.get("gateways") or "", []
        if cleaned.get("gateway_mode") == "aci":
            try:
                cleaned["gateways"] = self._clean_gateways(raw_gateways)
            except forms.ValidationError as exc:
                self.add_error("gateways", exc)
            else:
                if not cleaned["gateways"]:
                    self.add_error("gateways", "Enter at least one gateway address.")
        return cleaned
