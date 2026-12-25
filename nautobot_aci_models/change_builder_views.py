"""Pages that build larger changes: a spreadsheet, retiring an application, and copying one."""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import BadRequest
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views import View
from nautobot.apps.forms import BootstrapMixin, DynamicModelChoiceField, EmbeddedActionsFormMixin

from nautobot_aci_models.change_views import WORKFLOW_ERRORS, error_text
from nautobot_aci_models.choices import DomainKindChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError, parse_strict_json
from nautobot_aci_models.models import ApplicationProfile, Change, Domain, EndpointGroup, Fabric
from nautobot_aci_models.permissions import restrict_queryset
from nautobot_aci_models.services.application_copy import Destination, draft_copy, plan_copy
from nautobot_aci_models.services.bulk import COLUMNS, BulkPlanner, describe_row_port, parse_table
from nautobot_aci_models.services.deployer import apic_source, prepare_change
from nautobot_aci_models.services.retire import add_live_endpoints, draft_retirement, plan_retirement
from nautobot_aci_models.services.transport import TransportError

MAX_FILE_BYTES = 2 * 1024 * 1024
_COPY_GROUPS = ("ports", "vlans", "gateways", "domains", "contexts")


def _open_draft(request: HttpRequest, change: Change) -> HttpResponse:
    """Compare a new draft with the fabric when there is one, then show it."""
    if apic_source(change.fabric) is not None and not (change.counts or {}).get("blocked"):
        try:
            prepare_change(change)
        except TransportError as exc:
            messages.warning(request, f"The draft was created, but the fabric could not be read. {exc.message}")
        except WORKFLOW_ERRORS as exc:
            messages.warning(request, error_text(exc))
    return redirect(change.get_absolute_url())


class _RestrictedForm(BootstrapMixin, EmbeddedActionsFormMixin, forms.Form):
    """Form whose choices are limited to what the user may see."""

    class Meta:
        """These pages work on what exists, so pickers offer search but no inline create."""

        embedded_create = ()

    def __init__(self, *args: Any, user: Any, **kwargs: Any) -> None:
        """Limit every model choice."""
        super().__init__(*args, **kwargs)
        for item in self.fields.values():
            if isinstance(item, forms.ModelChoiceField):
                item.queryset = restrict_queryset(item.queryset, user)


class BulkForm(_RestrictedForm):
    """Where the networks go, and the values shared by most rows."""

    class Meta:
        """New networks need a domain, so it can be created here."""

        embedded_create = ("domain",)

    fabric = DynamicModelChoiceField(queryset=Fabric.objects.all(), label="Fabric")
    domain = DynamicModelChoiceField(
        queryset=Domain.objects.filter(kind=DomainKindChoices.PHYSICAL),
        required=False,
        label="Physical domain",
        display_field="name",
        query_params={"fabric": "$fabric", "kind": DomainKindChoices.PHYSICAL},
        help_text="Used for new networks. Existing networks keep their own.",
    )
    tenant = forms.CharField(required=False, max_length=63, label="Tenant", help_text="For rows that leave it blank.")
    vrf = forms.CharField(required=False, max_length=63, label="VRF", help_text="For rows that leave it blank.")
    application = forms.CharField(
        required=False, max_length=63, label="Application", help_text="For rows that leave it blank."
    )
    table = forms.CharField(
        required=False,
        label="Rows",
        widget=forms.Textarea(
            attrs={
                "rows": 12,
                "class": "form-control font-monospace",
                "spellcheck": "false",
                "placeholder": "port\tnetwork\tvlan\tgateway\n101 1/8\tweb\n101 1/9\tdb\t140\t192.0.2.1/24",
            }
        ),
        help_text="Copy the cells in Excel and paste them here, or choose a CSV file below.",
        strip=False,
    )
    file = forms.FileField(required=False, label="CSV file")

    def clean(self) -> dict[str, Any]:
        """Read the file, if there is one."""
        cleaned = super().clean()
        upload = cleaned.get("file")
        if upload is not None:
            if upload.size > MAX_FILE_BYTES:
                raise forms.ValidationError("The file is larger than 2 MB.")
            try:
                cleaned["table"] = upload.read().decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise forms.ValidationError("The file isn't CSV text. In Excel, save it as CSV UTF-8.") from exc
        domain, fabric = cleaned.get("domain"), cleaned.get("fabric")
        if domain and fabric and domain.fabric_id != fabric.pk:
            self.add_error("domain", "This domain belongs to another fabric.")
        return cleaned


class BulkView(LoginRequiredMixin, View):
    """Paste ports and networks, fix every problem, then create one change."""

    template_name = "nautobot_aci_models/bulk.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render the empty form."""
        initial = {"fabric": request.GET.get("fabric")} if request.GET.get("fabric") else {}
        return render(
            request, self.template_name, {"form": BulkForm(user=request.user, initial=initial), "columns": COLUMNS}
        )

    def post(self, request: HttpRequest) -> HttpResponse:
        """Check the rows, or create the change when nothing is wrong."""
        form = BulkForm(request.POST, request.FILES, user=request.user)
        context: dict[str, Any] = {"form": form, "columns": COLUMNS}
        if not form.is_valid():
            return render(request, self.template_name, context)
        cleaned = form.cleaned_data
        rows, problem = parse_table(cleaned["table"])
        if problem:
            form.add_error("table", problem)
            return render(request, self.template_name, context)
        planner = BulkPlanner(request.user, cleaned["fabric"], cleaned["domain"], cleaned)
        planner.check(rows)
        bad = sum(1 for row in rows if row.errors)
        if request.POST.get("action") == "create" and not bad:
            change, findings = planner.draft(rows)
            if change is not None:
                return _open_draft(request, change)
            for finding in findings:
                messages.error(request, finding.message)
        for row in rows:
            row.port_label = describe_row_port(row)
        return render(
            request,
            self.template_name,
            {
                **context,
                "rows": rows,
                "bad": bad,
                "warned": sum(1 for row in rows if row.warnings and not row.errors),
            },
        )


class RetireForm(_RestrictedForm):
    """What to retire."""

    fabric = DynamicModelChoiceField(queryset=Fabric.objects.all(), label="Fabric")
    application = DynamicModelChoiceField(
        queryset=ApplicationProfile.objects.all(),
        label="Application",
        display_field="display",
        query_params={"fabric": "$fabric"},
    )
    epg = DynamicModelChoiceField(
        queryset=EndpointGroup.objects.all(),
        required=False,
        label="Only this EPG",
        display_field="display",
        query_params={"application": "$application"},
        help_text="Leave blank to retire the whole application.",
    )


class RetireView(LoginRequiredMixin, View):
    """Show what goes and what stays, then create the change that removes an application."""

    template_name = "nautobot_aci_models/retire.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render the choice, or the review once an application is chosen."""
        if "application" not in request.GET:
            return render(request, self.template_name, {"form": RetireForm(user=request.user)})
        return self._review(request, RetireForm(request.GET, user=request.user))

    def post(self, request: HttpRequest) -> HttpResponse:
        """Create the change after the author confirmed it."""
        form = RetireForm(request.POST, user=request.user)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        target = form.cleaned_data["epg"] or form.cleaned_data["application"]
        problems = []
        if request.POST.get("name", "").strip() != target.name:
            problems.append(f"Type {target.name} exactly to confirm.")
        try:
            result = plan_retirement(request.user, target)
            add_live_endpoints(result)
            if result.endpoints and not request.POST.get("accept_active"):
                problems.append("Confirm that the active devices may lose their connection.")
            if not problems and not result.obstacles:
                return _open_draft(request, draft_retirement(request.user, result))
        except WORKFLOW_ERRORS as exc:
            messages.error(request, error_text(exc))
            return render(request, self.template_name, {"form": form})
        return render(
            request,
            self.template_name,
            {"form": form, "target": target, "result": result, "problem": " ".join(problems)},
        )

    def _review(self, request: HttpRequest, form: RetireForm) -> HttpResponse:
        """Show the review for a chosen application."""
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        target = form.cleaned_data["epg"] or form.cleaned_data["application"]
        try:
            result = plan_retirement(request.user, target)
        except WORKFLOW_ERRORS as exc:
            messages.error(request, error_text(exc))
            return render(request, self.template_name, {"form": form})
        add_live_endpoints(result)
        return render(request, self.template_name, {"form": form, "target": target, "result": result})


class CopyForm(_RestrictedForm):
    """What to copy, and where to."""

    fabric = DynamicModelChoiceField(queryset=Fabric.objects.all(), label="From fabric")
    application = DynamicModelChoiceField(
        queryset=ApplicationProfile.objects.all(),
        label="Application",
        display_field="display",
        query_params={"fabric": "$fabric"},
    )
    target_fabric = DynamicModelChoiceField(queryset=Fabric.objects.all(), label="To fabric")
    target_tenant = forms.CharField(
        required=False, max_length=63, label="To tenant", help_text="Leave blank to use the same name."
    )
    target_application = forms.CharField(
        required=False, max_length=63, label="New application name", help_text="Leave blank to use the same name."
    )


class CopyView(LoginRequiredMixin, View):
    """Choose new ports, VLANs and gateways, then create the change that builds the copy."""

    template_name = "nautobot_aci_models/copy.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render the choice, or the mapping once an application is chosen."""
        if "application" not in request.GET:
            return render(request, self.template_name, {"form": CopyForm(user=request.user)})
        form = CopyForm(request.GET, user=request.user)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        return self._mapping(request, form, None, [])

    def post(self, request: HttpRequest) -> HttpResponse:
        """Create the change from the mapping."""
        form = CopyForm(request.POST, user=request.user)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        cleaned = form.cleaned_data
        source = cleaned["application"]
        try:
            plan = plan_copy(request.user, source, cleaned["target_fabric"])
            destination = Destination(
                fabric=cleaned["target_fabric"],
                tenant=cleaned["target_tenant"] or source.tenant.name,
                application=cleaned["target_application"] or source.name,
                **_posted(request),
            )
            change, problems = draft_copy(request.user, plan, source, destination)
        except WORKFLOW_ERRORS as exc:
            messages.error(request, error_text(exc))
            return render(request, self.template_name, {"form": form})
        if change is not None:
            return _open_draft(request, change)
        return self._mapping(request, form, destination, problems)

    def _mapping(
        self, request: HttpRequest, form: CopyForm, chosen: Destination | None, problems: list[str]
    ) -> HttpResponse:
        """Show the mapping table with suggestions or the author's previous answers."""
        cleaned = form.cleaned_data
        try:
            plan = plan_copy(request.user, cleaned["application"], cleaned["target_fabric"])
        except WORKFLOW_ERRORS as exc:
            messages.error(request, error_text(exc))
            return render(request, self.template_name, {"form": form})
        suggestions: list[tuple[str, str, list[dict[str, str]]]] = [
            ("contexts", "VRF", [{"old": name, "label": name, "suggested": name} for name in plan.contexts]),
            ("domains", "Physical domain", [{**item, "label": item["old"]} for item in plan.domains]),
            ("gateways", "Gateway", [{"old": item, "label": item, "suggested": item} for item in plan.gateways]),
            ("vlans", "VLAN", [{"old": str(item), "label": str(item), "suggested": str(item)} for item in plan.vlans]),
            ("ports", "Port", plan.ports),
        ]
        groups = []
        for group, title, items in suggestions:
            answers = getattr(chosen, group) if chosen else {}
            groups.append(
                {
                    "name": group,
                    "title": title,
                    "items": [{**item, "value": answers.get(item["old"], item["suggested"])} for item in items],
                }
            )
        context = {"form": form, "plan": plan, "groups": groups, "problems": problems, "source": cleaned["application"]}
        return render(request, self.template_name, context)


def _posted(request: HttpRequest) -> dict[str, dict[str, str]]:
    """Return what the author entered for each original value, by group."""
    try:
        mapping = parse_strict_json(request.POST.get("mapping") or "{}")
        return {name: {str(old): str(new) for old, new in mapping.get(name, {}).items()} for name in _COPY_GROUPS}
    except (CanonicalCodecError, AttributeError) as exc:
        raise BadRequest("The values for the copy could not be read.") from exc
