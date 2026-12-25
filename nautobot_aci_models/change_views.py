"""Pages for making changes, and for seeing what changed on a fabric."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views import View
from nautobot.apps.forms import BootstrapMixin

from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import AuthorityChoices, EventActionChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError, compute_key_digest
from nautobot_aci_models.intent.describe import record_label, record_scope, sentence
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    AciTenant,
    Change,
    Fabric,
    FabricEvent,
    Finding,
)
from nautobot_aci_models.permissions import (
    can_manage_source,
    restrict_queryset,
    user_can_access_object,
    visible_workflow_records,
)
from nautobot_aci_models.services.approvals import request_deployment, withdraw_request
from nautobot_aci_models.services.deployer import apic_source, can_work_on, check_outcome, draft_undo, prepare_change
from nautobot_aci_models.services.describe_change import field_label, format_value, record_urls
from nautobot_aci_models.services.history import group_events, refresh_events
from nautobot_aci_models.services.impact import impact_of_record
from nautobot_aci_models.services.planner import ChangeConflictError, ChangePermissionError, save_design
from nautobot_aci_models.services.reversal import (
    can_put_back,
    draft_accept,
    draft_enforce,
    draft_put_back,
    set_control,
)
from nautobot_aci_models.services.ticket import render_ticket
from nautobot_aci_models.services.transport import TransportError

WORKFLOW_ERRORS = (ChangeConflictError, ChangePermissionError, TransportError, ValidationError, CanonicalCodecError)
EVENTS_PER_PAGE = 50
MAX_EVENTS = 5000
RANGES = (("1h", "Last hour"), ("24h", "Last 24 hours"), ("7d", "Last 7 days"), ("30d", "Last 30 days"))
_RANGE_LENGTHS = {
    "1h": timedelta(hours=1),
    "24h": timedelta(days=1),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}

_NEW_CHANGE_CARDS = (
    ("wizard", "lan-connect", "Add a network", "One network on one or more ports, step by step."),
    (
        "bulk",
        "table-large-plus",
        "Add many from a spreadsheet",
        "Paste ports and networks, fix problems, add them at once.",
    ),
    ("copy", "content-copy", "Copy an application", "Build the same application on another fabric or tenant."),
    ("retire", "delete-sweep", "Retire an application", "Remove an application and everything only it uses."),
)


def error_text(exc: Exception) -> str:
    """Return a message for the user.

    Args:
        exc: One of ``WORKFLOW_ERRORS``.

    Returns:
        Text.
    """
    return " ".join(exc.messages) if isinstance(exc, ValidationError) else getattr(exc, "message", str(exc))


def visible_change(request: HttpRequest, pk: Any) -> Change:
    """Return a change the user may open, or respond with 404.

    Args:
        request: Current request.
        pk: Change ID.

    Returns:
        Change.
    """
    change = visible_workflow_records(Change.objects.filter(pk=pk), request.user).first()
    if change is None:
        raise Http404("Change not found.")
    return change


class ChangeActionView(LoginRequiredMixin, View):
    """Move a change forward: compare, save, deploy, withdraw, check, or undo."""

    def post(self, request: HttpRequest, pk: Any, step: str) -> HttpResponse:
        """Run one step, then return to the change."""
        change = visible_change(request, pk)
        handler = getattr(self, f"_{step.replace('-', '_')}", None)
        if handler is None:
            raise Http404("Unknown step.")
        try:
            change = handler(request, change) or change
        except WORKFLOW_ERRORS as exc:
            messages.error(request, error_text(exc))
        return redirect(change.get_absolute_url())

    def _prepare(self, request: HttpRequest, change: Change) -> None:
        if not can_work_on(request.user, change):
            raise ChangePermissionError("Only the author or somebody who can deploy this change can compare it.")
        change = prepare_change(change)
        if change.deploy_notes["blockers"]:
            messages.warning(request, "This change can't be deployed yet. The reasons are listed below.")
        elif not change.device_operations:
            messages.info(request, "The fabric already matches this change, so there is nothing to send.")
        else:
            messages.success(request, "Compared with the fabric. Review what will be sent, then deploy it.")

    def _save_design(self, request: HttpRequest, change: Change) -> None:
        save_design(request.user, change, digest=request.POST.get("digest", ""))
        messages.success(request, "Saved in Nautobot. The fabric was not changed.")

    def _deploy(self, request: HttpRequest, change: Change) -> None:
        start = parse_datetime(request.POST.get("start_time", "")) if request.POST.get("start_time") else None
        if start is not None and timezone.is_naive(start):
            start = timezone.make_aware(start)
        change = request_deployment(request.user, change, digest=request.POST.get("digest", ""), start_time=start)
        messages.success(request, f"{change.get_status_display()}. Refresh this page to follow it.")

    def _withdraw(self, request: HttpRequest, change: Change) -> None:
        withdraw_request(request.user, change)
        messages.success(request, "Canceled. Nothing was sent to the fabric.")

    def _check_outcome(self, request: HttpRequest, change: Change) -> None:
        change = check_outcome(request.user, change)
        messages.info(request, f"The fabric was read again: {change.get_status_display().lower()}.")

    def _undo(self, request: HttpRequest, change: Change) -> Change:
        undo = draft_undo(request.user, change)
        messages.info(request, "This draft reverses the change. Compare it with the fabric, then deploy it.")
        return undo


class ChangeDetailsForm(BootstrapMixin, forms.ModelForm):
    """Title, reason and ticket number of a draft."""

    class Meta:
        """Meta attributes."""

        model = Change
        fields = ("title", "reason", "ticket_number")
        widgets = {"reason": forms.Textarea(attrs={"rows": 3})}


class ChangeEditView(LoginRequiredMixin, View):
    """Edit the title, reason and ticket number of a draft. What the change does cannot be edited."""

    template_name = "nautobot_aci_models/change_edit.html"

    def _editable(self, request: HttpRequest, pk: Any) -> Change:
        change = visible_change(request, pk)
        if change.created_by_id != request.user.pk or not change.is_editable:
            raise Http404("This change can't be edited.")
        return change

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Render the form."""
        change = self._editable(request, pk)
        return render(request, self.template_name, {"change": change, "form": ChangeDetailsForm(instance=change)})

    def post(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Save the form."""
        change = self._editable(request, pk)
        form = ChangeDetailsForm(request.POST, instance=change)
        if not form.is_valid():
            return render(request, self.template_name, {"change": change, "form": form})
        # The change may be deployed at this moment, so nothing but the form's own fields is written.
        change.save(update_fields=[*form.cleaned_data, "last_updated"])
        return redirect(change.get_absolute_url())


class ChangeTicketView(LoginRequiredMixin, View):
    """A write-up of a change to paste into a ticket."""

    template_name = "nautobot_aci_models/change_ticket.html"

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Render the text with a copy button."""
        change = visible_change(request, pk)
        return render(request, self.template_name, {"change": change, "text": render_ticket(request.user, change)})


class NewChangeView(LoginRequiredMixin, View):
    """Choose what kind of change to make."""

    template_name = "nautobot_aci_models/new_change.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render the choices."""
        cards = [
            {"url": reverse(f"plugins:nautobot_aci_models:{name}"), "icon": icon, "title": title, "text": text}
            for name, icon, title, text in _NEW_CHANGE_CARDS
        ]
        has_fabric = restrict_queryset(Fabric.objects.all(), request.user).exists()
        return render(request, self.template_name, {"has_fabric": has_fabric, "cards": cards})


class ImpactView(LoginRequiredMixin, View):
    """Answer "what uses this?" for one record."""

    template_name = "nautobot_aci_models/impact.html"

    def get(self, request: HttpRequest, model: str, pk: Any) -> HttpResponse:
        """Render everything that relies on the record."""
        model_class = next((item for item in INTENT_MODEL_REGISTRY.values() if item._meta.model_name == model), None)
        record = restrict_queryset(model_class.objects.filter(pk=pk), request.user).first() if model_class else None
        if record is None:
            raise Http404("Record not found.")
        return render(request, self.template_name, {"record": record, "impact": impact_of_record(request.user, record)})


class TenantControlView(LoginRequiredMixin, View):
    """Choose whether Nautobot or the APIC is in charge of a tenant."""

    template_name = "nautobot_aci_models/tenant_control.html"

    def _tenant(self, request: HttpRequest, pk: Any) -> AciTenant:
        tenant = restrict_queryset(AciTenant.objects.filter(pk=pk), request.user).first()
        if tenant is None:
            raise Http404("Tenant not found.")
        return tenant

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Explain both choices."""
        tenant = self._tenant(request, pk)
        context = {
            "tenant": tenant,
            "in_nautobot": tenant.authority == AuthorityChoices.LOCAL,
            "can_change": user_can_access_object(request.user, tenant, "change"),
        }
        return render(request, self.template_name, context)

    def post(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Apply the choice."""
        tenant = self._tenant(request, pk)
        in_nautobot = request.POST.get("in_charge") == "nautobot"
        try:
            count = set_control(request.user, tenant, in_nautobot=in_nautobot)
        except WORKFLOW_ERRORS as exc:
            messages.error(request, error_text(exc))
        else:
            who = "Nautobot is in charge of" if in_nautobot else "Nautobot now follows the APIC for"
            messages.success(request, f"{who} tenant {tenant.name} ({count} records).")
        return redirect(tenant.get_absolute_url())


class WhatChangedView(LoginRequiredMixin, View):
    """What changed on a fabric, who did it, and what no longer matches the design."""

    template_name = "nautobot_aci_models/what_changed.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render the timeline for one fabric and time range."""
        fabrics = restrict_queryset(Fabric.objects.all(), request.user)
        fabric = self._chosen_fabric(request.GET.get("fabric", ""), fabrics)
        start, end, chosen_range = self._period(request)
        filters = {name: request.GET.get(name, "").strip() for name in ("tenant", "person", "action", "q")}
        context: dict[str, Any] = {
            "fabrics": fabrics,
            "fabric": fabric,
            "ranges": RANGES,
            "chosen_range": chosen_range,
            "start": start,
            "end": end,
            "filters": filters,
            "actions": EventActionChoices.CHOICES,
        }
        if fabric is not None:
            context.update(self._timeline(request, fabric, start, end, filters))
        return render(request, self.template_name, context)

    @staticmethod
    def _chosen_fabric(wanted: str, fabrics: Any) -> Fabric | None:
        """Return the requested fabric, or the only sensible default."""
        if wanted:
            try:
                return fabrics.filter(pk=wanted).first()
            except ValidationError:
                return None
        return fabrics.filter(sources__active=True).first() or fabrics.first()

    @staticmethod
    def _period(request: HttpRequest) -> tuple[datetime, datetime, str]:
        """Return the start and end of the requested period."""
        now = timezone.now()
        start, end = (parse_datetime(request.GET.get(name) or "") for name in ("start", "end"))
        if start is not None:
            start = timezone.make_aware(start) if timezone.is_naive(start) else start
            end = timezone.make_aware(end) if end is not None and timezone.is_naive(end) else end
            return start, end or now, "custom"
        chosen = request.GET.get("range") if request.GET.get("range") in _RANGE_LENGTHS else "24h"
        return now - _RANGE_LENGTHS[chosen], now, chosen

    @staticmethod
    def _timeline(
        request: HttpRequest, fabric: Fabric, start: datetime, end: datetime, filters: dict[str, str]
    ) -> dict[str, Any]:
        """Return the events, the open differences, and how fresh both are."""
        events = restrict_queryset(FabricEvent.objects.filter(fabric=fabric), request.user)
        events = events.filter(occurred_at__gte=start, occurred_at__lte=end)
        choices = {
            "tenants": sorted(set(events.exclude(tenant_name="").values_list("tenant_name", flat=True).distinct())),
            "people": sorted(set(events.exclude(person="").values_list("person", flat=True).distinct())),
        }
        for name, lookup in (("tenant", "tenant_name"), ("person", "person"), ("action", "action")):
            if filters[name]:
                events = events.filter(**{lookup: filters[name]})
        if filters["q"]:
            events = events.filter(summary__icontains=filters["q"])
        groups = group_events(events.select_related("change", "source")[:MAX_EVENTS])
        page = Paginator(groups, EVENTS_PER_PAGE).get_page(request.GET.get("page"))
        for group in page:
            group["can_put_back"] = can_put_back(group["event"])
        source = apic_source(fabric)
        drift = restrict_queryset(
            Finding.objects.filter(fabric=fabric, code="CONFIG_DRIFT", resolved=False), request.user
        )
        query = request.GET.copy()
        query.pop("page", None)
        shown_drift = list(drift.order_by("-last_updated")[:EVENTS_PER_PAGE])
        urls = record_urls([item.record_key for item in shown_drift], request.user)
        return {
            **choices,
            "page": page,
            "total": len(groups),
            "is_truncated": events.count() > MAX_EVENTS,
            "drift": [_describe_drift(item, urls) for item in shown_drift],
            "drift_total": drift.count(),
            "source": source,
            "last_run": source.runs.order_by("-created").first() if source else None,
            "can_refresh": source is not None
            and get_setting("collection_enabled")
            and can_manage_source(request.user, source),
            "query": query.urlencode(),
        }

    def post(self, request: HttpRequest) -> HttpResponse:
        """Read new audit records now, then return to the timeline."""
        fabric = self._chosen_fabric(
            request.POST.get("fabric", ""), restrict_queryset(Fabric.objects.all(), request.user)
        )
        source = apic_source(fabric)
        if source is None or not can_manage_source(request.user, source) or not get_setting("collection_enabled"):
            raise Http404("This fabric can't be read now.")
        try:
            count = refresh_events(source)
        except WORKFLOW_ERRORS as exc:
            messages.error(request, f"The APIC audit log could not be read. {error_text(exc)}")
        else:
            messages.success(request, f"Read the APIC audit log: {count} new event{'' if count == 1 else 's'}.")
        return redirect(f"{reverse('plugins:nautobot_aci_models:what_changed')}?{request.POST.get('query', '')}")


def _describe_drift(finding: Finding, urls: dict[str, str]) -> dict[str, Any]:
    """Describe one difference between the design and the fabric in plain language."""
    key = finding.record_key
    return {
        "pk": finding.pk,
        "url": urls.get(compute_key_digest(key)),
        "name": sentence(record_label(key)),
        "scope": record_scope(key),
        "field": field_label(key[0], finding.field_name),
        "design": format_value(finding.desired_value),
        "fabric": format_value(finding.observed_value),
    }


class DraftFromEventView(LoginRequiredMixin, View):
    """Turn something seen on the fabric into a draft change."""

    def post(self, request: HttpRequest, kind: str, pk: Any) -> HttpResponse:
        """Create the draft and open it."""
        back = f"{reverse('plugins:nautobot_aci_models:what_changed')}?{request.POST.get('query', '')}"
        model = FabricEvent if kind == "put-back" else Finding
        item = restrict_queryset(model.objects.filter(pk=pk), request.user).select_related("fabric").first()
        if item is None or item.fabric is None or not user_can_access_object(request.user, item.fabric):
            raise Http404("Not found.")
        drafts = {"put-back": draft_put_back, "enforce": draft_enforce, "accept": draft_accept}
        if kind not in drafts:
            raise Http404("Unknown action.")
        try:
            change = drafts[kind](request.user, item)
            if kind != "accept":
                prepare_change(change)
        except WORKFLOW_ERRORS as exc:
            messages.error(request, error_text(exc))
            return redirect(back)
        return redirect(change.get_absolute_url())
