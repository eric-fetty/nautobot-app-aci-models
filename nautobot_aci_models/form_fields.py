"""Fields of the record entry forms: pickers for related records, and keys that fill themselves in."""

from __future__ import annotations

import json
from typing import Any

from django import forms
from django.db.models import Field, ForeignKey, ManyToManyField, Model, OneToOneField
from nautobot.apps.forms import (
    DynamicModelChoiceField,
    DynamicModelMultipleChoiceField,
    NautobotModelForm,
    SlugField,
)
from nautobot.extras.models import Status

from nautobot_aci_models.choices import DomainKindChoices, EpgTypeChoices, NodeRoleChoices
from nautobot_aci_models.models.base import DEFAULT_STATUS, AciRootModel
from nautobot_aci_models.registry_meta import SPECS_BY_MODEL

FORM_SCRIPT = "nautobot_aci_models/js/record_form.js"

# Choices that a model accepts beyond "same fabric" or "same orchestrator". A "$" value follows another field.
# Contexts, bridge domains and contracts may also come from tenant "common", so they don't follow the tenant.
_CHOICE_FILTERS: dict[str, dict[str, str]] = {
    "AccessPath.fex": {"leaf": "$node"},
    "AccessPath.node": {"pod": "$pod"},
    "AccessPath.peer_node": {"pod": "$pod"},
    "Fabric.managed_group": {"controller": "$controller"},
    "FabricExtender.leaf": {"role": NodeRoleChoices.LEAF},
    "GraphBinding.node": {"graph": "$graph"},
    "L2Out.domain": {"kind": DomainKindChoices.L2_EXTERNAL},
    "L3Out.domain": {"kind": DomainKindChoices.L3_EXTERNAL},
    "ManagementEpg.tenant": {"name": "mgmt"},
    "MicroCriterion.micro_epg": {"epg_type": EpgTypeChoices.MICRO},
    "ProtectionGroup.node_a": {"role": NodeRoleChoices.LEAF},
    "ProtectionGroup.node_b": {"role": NodeRoleChoices.LEAF},
    "RouteProfile.l3out": {"tenant": "$tenant"},
    "SiteConnection.transport": {"orchestrator": "$orchestrator"},
    "StorageAttachment.domain": {"kind": DomainKindChoices.FC},
    "VmmController.domain": {"kind": DomainKindChoices.VMM},
    "VsanBlock.domain": {"kind": DomainKindChoices.FC},
}
# Nautobot adds cables between two chosen ports, and creates interfaces in bulk for one device.
_NO_INLINE_CREATE = {"dcim.cable", "dcim.interface", "virtualization.vminterface"}


def allows_inline_create(model: type[Model]) -> bool:
    """Return whether a record of ``model`` makes sense as a form inside another form.

    Args:
        model: Model that a picker chooses from.

    Returns:
        False for records that only workflows write, and for those whose form needs more than itself.
    """
    spec = SPECS_BY_MODEL.get(model)
    if spec is not None:
        return not spec.read_only_api
    return model._meta.label_lower not in _NO_INLINE_CREATE


def choice_filters(db_field: Field) -> dict[str, str]:
    """Return the REST API filters that limit a picker to records which the model accepts.

    Args:
        db_field: Foreign key or many-to-many field.

    Returns:
        Filter names and values, where ``$name`` stands for the value of another field in the form.
    """
    model = db_field.model
    filters = dict(_CHOICE_FILTERS.get(f"{model.__name__}.{db_field.name}", {}))
    scope = getattr(db_field.related_model, "scope_field", "")
    if scope and any(field.name == scope and field.is_relation for field in model._meta.concrete_fields):
        filters[scope] = f"${scope}"
    return filters


def _shared_relations(db_field: Field) -> list[str]:
    """Return the relations that a record and the one it refers to have in common, such as the tenant."""
    targets = {
        field.name: field.related_model
        for field in db_field.related_model._meta.concrete_fields
        if field.is_relation and field.editable
    }
    return [
        field.name
        for field in db_field.model._meta.concrete_fields
        if field.is_relation
        and field.name not in (db_field.name, "status")
        and targets.get(field.name) is field.related_model
    ]


def _relation_field(db_field: ForeignKey | ManyToManyField, **kwargs: Any) -> forms.Field:
    """Return Nautobot's searchable picker for a relation, which also offers inline create and search."""
    item = db_field.formfield(
        form_class=DynamicModelMultipleChoiceField if db_field.many_to_many else DynamicModelChoiceField,
        query_params=choice_filters(db_field),
        # Left undecided, Nautobot turns it on.
        embedded_create=None if allows_inline_create(db_field.related_model) else False,
        **kwargs,
    )
    shared = _shared_relations(db_field)
    if shared:
        item.widget.attrs["data-aci-prefill"] = json.dumps(shared)
    return item


def _key_field(db_field: Field, **kwargs: Any) -> forms.Field:
    """Return a field that suggests a key while the name is typed."""
    model = db_field.model
    names = " and ".join(str(model._meta.get_field(name).verbose_name) for name in model.key_source)
    return db_field.formfield(
        form_class=SlugField,
        slug_source=model.key_source,
        help_text=f"Filled in from the {names}. It identifies the record, so it can't be changed later.",
        **kwargs,
    )


def build_form_field(db_field: Field, **kwargs: Any) -> forms.Field | None:
    """Choose the form field for a model field. Used as the ``formfield_callback`` of every generated form.

    Args:
        db_field: Model field.
        **kwargs: Options that Django passes on from the form's ``Meta``.

    Returns:
        Form field, or ``None`` for a model field that people can't edit.
    """
    if db_field.name == "key" and getattr(db_field.model, "key_source", ()):
        return _key_field(db_field, **kwargs)
    # Nautobot's own field types, such as tags and statuses, bring a picker that is limited to the model.
    if type(db_field) in (ForeignKey, ManyToManyField, OneToOneField):
        return _relation_field(db_field, **kwargs)
    return db_field.formfield(**kwargs)


class AciModelForm(NautobotModelForm):  # pylint: disable=nb-no-model-found
    """Base of every record form."""

    class Media:
        """Script that suggests keys and passes the chosen fabric on to inline forms."""

        js = (FORM_SCRIPT,)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Set up the key, and start a new root record as Active."""
        super().__init__(*args, **kwargs)
        is_new = self.instance._state.adding
        if "key" in self.fields and getattr(self.instance, "key_source", ()):
            self._set_up_key(is_new)
        if is_new and isinstance(self.instance, AciRootModel) and not self.initial.get("status"):
            active = Status.objects.get_for_model(type(self.instance)).filter(name=DEFAULT_STATUS).first()
            self.initial["status"] = active.pk if active else None

    def _set_up_key(self, is_new: bool) -> None:
        """Suggest a key for a new record, and show the one of an existing record without letting it change."""
        key = self.fields["key"]
        if not is_new:
            key.disabled = True
            key.widget = forms.TextInput(attrs={"class": "form-control"})
            key.help_text = "Identifies the record, so it can't be changed."
        # Nautobot's own slug script takes over any field with the ID "id_key". It suggests keys by other rules than
        # the server ("a1_east" instead of "1-east"), and fails in inline forms, which stops their pickers from loading.
        if "%s" in str(self.auto_id):
            key.widget.attrs["id"] = self.auto_id % "record_key"
