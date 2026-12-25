"""Filter forms of the list pages, generated from each model and its filterset."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from django import forms
from django.db.models import BooleanField, CharField, DateTimeField, Field, Model, TextField
from nautobot.apps.forms import (
    DateTimePicker,
    DynamicModelMultipleChoiceField,
    NautobotFilterForm,
    StaticSelect2,
    StaticSelect2Multiple,
    StatusModelFilterFormMixin,
    TagFilterField,
)
from nautobot.extras.models import Role, Status

from nautobot_aci_models.filters import FILTERSETS_BY_MODEL, link_paths, scope_paths
from nautobot_aci_models.models import AccessPath, ApplicationProfile, EndpointGroup, SyncRun
from nautobot_aci_models.registry_meta import ModelRouteSpec, is_internal_field

# Fields shown first: where a record lives, then what it is called. The others follow in model order.
_SCOPE_FIELDS = (
    "fabric",
    "orchestrator",
    "source",
    "tenant",
    "application",
    "epg",
    "context",
    "bridge_domain",
    "contract",
    "l3out",
    "pod",
    "node",
)
_IDENTITY_FIELDS = ("key", "name", "title", "display_name", "alias")
_LAST_FIELDS = ("authority", "description")
_YES_NO_CHOICES = (("", "---------"), ("True", "Yes"), ("False", "No"))
_LEFT_OUT = {"id", "created", "last_updated", "base_revision", "transaction_id", "audit_id"}

# Names are matched exactly, as in Nautobot's own forms. Search covers parts of a name.
_EXACT_TEXT = {"key", "name"}

# Pickers follow the fabric and orchestrator chosen in the same form. These also follow what contains them. Bridge
# domains, VRFs and contracts don't follow the tenant, because an EPG often uses those of tenant "common".
_ROOTS = ("fabric", "orchestrator")
_CONTAINERS: dict[type[Model], tuple[str, ...]] = {
    ApplicationProfile: ("tenant",),
    EndpointGroup: ("tenant", "application"),
    AccessPath: ("pod",),
    SyncRun: ("source",),
}


class _OneValueMixin:
    """Accept the lists that Nautobot passes to the form, even for inputs that hold one value."""

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        """Return the first value."""
        value = super().value_from_datadict(data, files, name)
        return value[0] if isinstance(value, list) and value else value


class _DateTimeInput(_OneValueMixin, DateTimePicker):
    """Date and time picker."""


class _NumberInput(_OneValueMixin, forms.NumberInput):
    """Number box."""


class _TextInput(_OneValueMixin, forms.TextInput):
    """Text box."""


class _YesNoSelect(_OneValueMixin, StaticSelect2):
    """Yes, no, or any. Links may say ``true`` as well as ``True``."""

    def value_from_datadict(self, data: Any, files: Any, name: str) -> str:
        """Return the value as the choices spell it."""
        return str(super().value_from_datadict(data, files, name) or "").capitalize()


def _yes_no_field(label: str) -> forms.Field:
    return forms.NullBooleanField(required=False, label=label, widget=_YesNoSelect(choices=_YES_NO_CHOICES))


def _picker(model_cls: type[Model], name: str, siblings: set[str]) -> forms.Field:
    """Build the picker for a related record, narrowed by the other choices in the form."""
    record_filter = FILTERSETS_BY_MODEL[model_cls].base_filters[name]
    queryset = record_filter.extra["queryset"]
    target = queryset.model
    params = {}
    if target in FILTERSETS_BY_MODEL:
        followed = (*_ROOTS, *_CONTAINERS.get(target, ()))
        available = FILTERSETS_BY_MODEL[target].base_filters
        params = {item: f"${item}" for item in followed if item in siblings and item in available and item != name}
    elif target is Role:
        params = {"content_types": "dcim.device"}
    return DynamicModelMultipleChoiceField(
        queryset=queryset,
        required=False,
        label=record_filter.label,
        query_params=params,
    )


def _value_fields(field: Field) -> Iterator[tuple[str, forms.Field]]:
    """Build the inputs for a plain model field, named after the filters they set."""
    label = str(field.verbose_name)
    if field.choices:
        choices = [choice for choice in field.choices if choice[0] != ""]
        yield (
            field.name,
            forms.MultipleChoiceField(choices=choices, required=False, label=label, widget=StaticSelect2Multiple()),
        )
    elif isinstance(field, BooleanField):
        yield field.name, _yes_no_field(label)
    elif isinstance(field, DateTimeField):
        # The picker uses the time zone of the site.
        label = label.removesuffix(" (UTC)")
        for lookup, bound in (("gte", "From"), ("lte", "Until")):
            yield (
                f"{field.name}__{lookup}",
                forms.DateTimeField(required=False, label=f"{label} ({bound})", widget=_DateTimeInput()),
            )
    elif not isinstance(field, (CharField, TextField)):
        yield field.name, forms.IntegerField(required=False, min_value=0, label=label, widget=_NumberInput())
    elif field.name in _EXACT_TEXT:
        # Nautobot 3.1 scripts treat "id_key" as a slug field that fills itself in, and stop with an error here.
        widget = _TextInput(attrs={"id": f"id_filter_{field.name}"})
        yield field.name, forms.CharField(required=False, label=label, widget=widget)
    else:
        yield f"{field.name}__ic", forms.CharField(required=False, label=f"{label} (Contains)", widget=_TextInput())


def _filter_fields(model_cls: type[Model]) -> dict[str, forms.Field]:
    """Build the fields of a filter form, the most useful first."""
    scopes, links = scope_paths(model_cls), link_paths(model_cls)
    model_fields = {
        field.name: field
        for field in (*model_cls._meta.concrete_fields, *model_cls._meta.many_to_many)
        if field.name not in _LEFT_OUT and field.name != "tags" and not is_internal_field(field)
    }
    available = {**dict.fromkeys(scopes), **model_fields}
    first = [name for name in (*_SCOPE_FIELDS, *_IDENTITY_FIELDS) if name in available]
    last = [name for name in _LAST_FIELDS if name in available]
    middle = [name for name in available if name not in first and name not in last]

    form_fields: dict[str, forms.Field] = {}
    for name in (*first, *middle, *last):
        field = model_fields.get(name)
        if field is None or (field.is_relation and field.related_model is not Status):
            form_fields[name] = _picker(model_cls, name, set(available))
        elif not field.is_relation:
            form_fields.update(_value_fields(field))
        else:
            form_fields[name] = forms.Field()  # StatusModelFilterFormMixin provides the real one.
        for link, paths in links.items():
            if paths[-1] == name:
                form_fields[link] = _yes_no_field(FILTERSETS_BY_MODEL[model_cls].base_filters[link].label)
    return form_fields


def build_filter_form(spec: ModelRouteSpec) -> type[NautobotFilterForm]:
    """Build the filter form of a model's list page.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete ``NautobotFilterForm`` subclass.
    """
    model_cls = spec.model
    fields = {"q": forms.CharField(required=False, label="Search"), **_filter_fields(model_cls)}
    has_status = any(field.related_model is Status for field in model_cls._meta.concrete_fields if field.is_relation)
    order = [*fields, "tags"]
    if has_status:
        del fields["status"]
    attrs: dict[str, object] = {
        "__module__": "nautobot_aci_models.forms",
        "__doc__": f"Filter form for {model_cls._meta.verbose_name}.",
        "model": model_cls,
        "field_order": order,
        **fields,
        "tags": TagFilterField(model_cls),
    }
    bases = (NautobotFilterForm, StatusModelFilterFormMixin) if has_status else (NautobotFilterForm,)
    return type(f"{model_cls.__name__}FilterForm", bases, attrs)
