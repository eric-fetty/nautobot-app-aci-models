"""Buttons and panels that connect an ACI record to its impact, its history, and who is in charge of it."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode

from django.db.models import Model, Q, QuerySet
from django.urls import reverse
from nautobot.apps.ui import Button, Panel, SectionChoices

from nautobot_aci_models.adapters.apic_deploy import record_dn
from nautobot_aci_models.models import (
    AciTenant,
    ApplicationProfile,
    BridgeDomain,
    Context,
    Contract,
    Domain,
    EndpointGroup,
    Fabric,
    FabricEvent,
    Filter,
    VlanPool,
)
from nautobot_aci_models.permissions import restrict_queryset

_SHARED_RECORDS = (
    AciTenant,
    ApplicationProfile,
    BridgeDomain,
    Context,
    Contract,
    Domain,
    EndpointGroup,
    Filter,
    VlanPool,
)
_RECORDS_WITH_HISTORY = (AciTenant, ApplicationProfile, BridgeDomain, Context, Contract, EndpointGroup, Filter)
_MAX_EVENTS = 5
_BUTTON_COLOR = "outline-primary"


def what_changed_url(fabric_id: Any, **filters: Any) -> str:
    """Return a link to the What Changed page.

    Args:
        fabric_id: Fabric ID.
        filters: Extra filters.

    Returns:
        URL.
    """
    return f"{reverse('plugins:nautobot_aci_models:what_changed')}?{urlencode({'fabric': fabric_id, **filters})}"


class _ImpactButton(Button):
    """Button that lists everything relying on the record."""

    def get_link(self, context: Any) -> str:
        """Return the impact page of the record."""
        record = context["object"]
        kwargs = {"model": record._meta.model_name, "pk": record.pk}
        return reverse("plugins:nautobot_aci_models:impact", kwargs=kwargs)


class _WhatChangedButton(Button):
    """Button that opens the history of a fabric or tenant."""

    def get_link(self, context: Any) -> str:
        """Return the filtered history page."""
        record = context["object"]
        if isinstance(record, AciTenant):
            return what_changed_url(record.fabric_id, tenant=record.name, range="30d")
        return what_changed_url(record.pk)


def events_for(user: Any, record: Any) -> QuerySet:
    """Return what happened on the fabric to one record and the things inside it.

    Args:
        user: Requesting user.
        record: Tenant policy record.

    Returns:
        Events, newest first.
    """
    dn = record_dn(json.loads(record.canonical_key))
    events = FabricEvent.objects.filter(fabric_id=record.fabric_id, is_detail=False)
    events = events.filter(Q(external_key=dn) | Q(external_key__startswith=f"{dn}/"))
    return restrict_queryset(events, user, "view").select_related("change")


class _RecentChangesPanel(Panel):
    """Panel with the latest changes made to a record on the fabric."""

    def should_render(self, context: Any) -> bool:
        """Hide the panel when nothing is known."""
        return super().should_render(context) and events_for(context["request"].user, context["object"]).exists()

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add the newest events and a link to the rest."""
        record = context["object"]
        tenant = record if isinstance(record, AciTenant) else _tenant_of(record)
        return {
            "events": events_for(context["request"].user, record)[:_MAX_EVENTS],
            "history_url": what_changed_url(record.fabric_id, tenant=tenant.name, range="30d"),
        }


def _tenant_of(record: Any) -> AciTenant:
    """Return the tenant that holds a record."""
    return record.application.tenant if isinstance(record, EndpointGroup) else record.tenant


def record_buttons(model_cls: type[Model]) -> tuple[Button, ...]:
    """Return the extra buttons for a model's detail page.

    Args:
        model_cls: Model whose page is being built.

    Returns:
        Buttons.
    """
    buttons: list[Button] = []
    if model_cls in _SHARED_RECORDS:
        buttons.append(
            _ImpactButton(label="What Uses This?", icon="mdi-sitemap-outline", color=_BUTTON_COLOR, weight=200)
        )
    if model_cls in (Fabric, AciTenant):
        buttons.append(
            _WhatChangedButton(
                label="What Changed",
                icon="mdi-history",
                color=_BUTTON_COLOR,
                required_permissions=["nautobot_aci_models.view_fabricevent"],
                weight=300,
            )
        )
    if model_cls is AciTenant:
        buttons.append(
            Button(
                label="Who Is In Charge",
                icon="mdi-account-key-outline",
                color=_BUTTON_COLOR,
                link_name="plugins:nautobot_aci_models:tenant_control",
                weight=400,
            )
        )
    return tuple(buttons)


def record_panels(model_cls: type[Model]) -> tuple[Panel, ...]:
    """Return the extra panels for a model's detail page.

    Args:
        model_cls: Model whose page is being built.

    Returns:
        Panels.
    """
    if model_cls not in _RECORDS_WITH_HISTORY:
        return ()
    return (
        _RecentChangesPanel(
            label="Recent Changes On The Fabric",
            section=SectionChoices.RIGHT_HALF,
            weight=200,
            body_content_template_path="nautobot_aci_models/inc/recent_changes.html",
        ),
    )
