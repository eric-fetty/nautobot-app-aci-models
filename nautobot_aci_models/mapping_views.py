"""The Mapping Checklist page: preview and make links, decide what is unclear, and create what is missing."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View
from nautobot.apps.forms import BootstrapMixin, DynamicModelChoiceField
from nautobot.dcim.models import Location
from nautobot.extras.models import JobResult, Role
from nautobot.ipam.models import Namespace

from nautobot_aci_models.models import Context, CoreAlias, Fabric, FabricNode, StaticBinding
from nautobot_aci_models.permissions import has_model_perm, restrict_queryset
from nautobot_aci_models.services.core_mapping import (
    AREA_SPECS,
    NAMESPACES,
    SPECS,
    Area,
    MappingError,
    build_areas,
    core_model_of,
    decide,
    dismiss_missing,
    fabric_source,
    find_match,
    list_links,
    map_fabric,
    mapping_options,
    needs_job,
    request_mapping_job,
    saved_decisions,
)
from nautobot_aci_models.services.core_matching import AREAS, READY, VRFS
from nautobot_aci_models.services.validation import validate_fabric

_CREATABLE = [spec for spec in AREA_SPECS if spec.can_create]
_NOT_NEEDED = "none"
_OTHER = "other"
_DEVICE_ROLES = {"content_types": "dcim.device"}
_LISTED = 100


class CreateMissingForm(BootstrapMixin, forms.Form):
    """What to create, and what the new objects need."""

    areas = forms.MultipleChoiceField(
        choices=[(spec.key, spec.title) for spec in _CREATABLE],
        widget=forms.CheckboxSelectMultiple,
        label="Create missing",
        error_messages={"required": "Choose what to create."},
    )
    vrf_namespace = DynamicModelChoiceField(
        queryset=Namespace.objects.all(),
        required=False,
        label="Namespace for new VRFs",
        help_text="Not used for ACI tenants that have a namespace already. Without one, no VRF is created.",
    )
    namespace = DynamicModelChoiceField(
        queryset=Namespace.objects.all(),
        required=False,
        label="Namespace for other addresses",
        help_text="For addresses whose VRF is not linked.",
    )
    vlan_group_location = DynamicModelChoiceField(
        queryset=Location.objects.all(),
        required=False,
        label="Location of new VLAN groups",
        query_params={"content_type": "ipam.vlangroup"},
    )
    device_location = DynamicModelChoiceField(
        queryset=Location.objects.all(),
        required=False,
        label="Location of new devices",
        query_params={"content_type": "dcim.device"},
        help_text="A pod with exactly one location uses that instead.",
    )
    leaf_role = DynamicModelChoiceField(
        queryset=Role.objects.all(), required=False, label="Role of new leaf switches", query_params=_DEVICE_ROLES
    )
    spine_role = DynamicModelChoiceField(
        queryset=Role.objects.all(), required=False, label="Role of new spine switches", query_params=_DEVICE_ROLES
    )
    controller_role = DynamicModelChoiceField(
        queryset=Role.objects.all(), required=False, label="Role of new APICs", query_params=_DEVICE_ROLES
    )

    def __init__(self, *args: Any, user: Any, **kwargs: Any) -> None:
        """Offer only what the user may see."""
        super().__init__(*args, **kwargs)
        # The mixin styles the boxes as text fields, and marks every single one as required.
        self.fields["areas"].widget.attrs = {"class": "form-check-input"}
        for item in self.fields.values():
            if isinstance(item, forms.ModelChoiceField):
                item.queryset = restrict_queryset(item.queryset, user)

    @property
    def choices(self) -> dict[str, Any]:
        """Return the namespaces, roles and locations that were chosen."""
        return {name: value for name, value in self.cleaned_data.items() if name != "areas"}


class DecisionForm(BootstrapMixin, forms.Form):
    """Choose one of the candidates, any other object, or none."""

    def __init__(self, *args: Any, user: Any, area: str, match: Any, **kwargs: Any) -> None:
        """Build the choices for one item."""
        super().__init__(*args, **kwargs)
        model = core_model_of(area)
        self.queryset = restrict_queryset(model.objects.all(), user)
        options = [(str(item.target.pk), str(item.target)) for item in match.ranked]
        other = f"{'Another' if options else 'An existing'} {model._meta.verbose_name}"
        options.append((_OTHER, other))
        if match.current is None:
            options.append((_NOT_NEEDED, "Not needed in Nautobot"))
        self.fields["choice"] = forms.ChoiceField(
            choices=options,
            widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
            error_messages={"required": "Choose one of these."},
        )
        self.fields["other"] = DynamicModelChoiceField(queryset=self.queryset, required=False, label=other)

    def clean(self) -> dict[str, Any]:
        """Turn the choice into an object, or ``None`` when none is needed."""
        cleaned = super().clean()
        choice = cleaned.get("choice")
        if choice == _OTHER and cleaned.get("other") is None:
            self.add_error("other", "Choose an object.")
        cleaned["target"] = None
        if choice == _OTHER:
            cleaned["target"] = cleaned.get("other")
        elif choice and choice != _NOT_NEEDED:
            cleaned["target"] = self.queryset.filter(pk=choice).first()
            if cleaned["target"] is None:
                self.add_error("choice", "This object is gone, or you can't view it.")
        return cleaned


class _FabricView(LoginRequiredMixin, View):
    """Page about one fabric that the user may view."""

    def fabric(self) -> Fabric:
        """Return the fabric, or respond with HTTP 404."""
        fabrics = Fabric.objects.filter(pk=self.kwargs["pk"]).select_related(
            "controller__platform", "managed_group", "software_version__platform"
        )
        fabric = restrict_queryset(fabrics, self.request.user).first()
        if fabric is None:
            raise Http404("Fabric not found.")
        return fabric

    def back(self, fabric: Fabric, anchor: str = "") -> HttpResponse:
        """Return to the checklist."""
        url = reverse("plugins:nautobot_aci_models:fabric_checklist", kwargs={"pk": fabric.pk})
        return redirect(f"{url}#{anchor}" if anchor else url)


class FabricChecklistView(_FabricView):
    """Mapping Checklist and live validation findings for one fabric."""

    template_name = "nautobot_aci_models/fabric_checklist.html"
    preview_template_name = "nautobot_aci_models/fabric_mapping_preview.html"

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Show what is linked, what could be, and what needs a decision."""
        del pk
        fabric = self.fabric()
        source = fabric_source(fabric)
        initial = {"namespace": source.core_namespace_id} if source else {}
        for name in ("leaf_role", "spine_role", "controller_role", "device_location"):
            initial[name] = getattr(source, f"{name}_id", None)
        return self._render(request, fabric, CreateMissingForm(user=request.user, initial=initial))

    def _render(self, request: HttpRequest, fabric: Fabric, form: CreateMissingForm) -> HttpResponse:
        source = fabric_source(fabric)
        areas = build_areas(request.user, fabric, source.core_namespace if source else None)
        creatable = {area.spec.key: area.creatable for area in areas}
        form.fields["areas"].choices = [
            (spec.key, f"{spec.title} ({creatable[spec.key]})") for spec in _CREATABLE if creatable[spec.key]
        ]
        context = {
            "fabric": fabric,
            "rows": [{"area": area, "lists": list_links(area, fabric)} for area in areas],
            "ready": sum(area.counts[READY] for area in areas),
            "decisions": saved_decisions(request.user, fabric),
            "form": form,
            "can_link": any(
                has_model_perm(request.user, model, "change") for model in (FabricNode, Context, StaticBinding)
            ),
            "can_decide": has_model_perm(request.user, CoreAlias, "add"),
            "listed": f":{_LISTED}",
            "findings": [finding.to_dict() for finding in validate_fabric(fabric)],
        }
        return render(request, self.template_name, context)

    def post(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Preview, or do what was previewed."""
        del pk
        fabric = self.fabric()
        if request.POST.get("action") == "dismiss":
            return self._dismiss(request, fabric, request.POST.get("area", ""))
        is_creating = request.POST.get("create") == "1"
        choices: dict[str, Any] = {}
        areas: Any = AREAS
        form = CreateMissingForm(request.POST, user=request.user)
        if is_creating:
            if not form.is_valid():
                return self._render(request, fabric, form)
            choices, areas = form.choices, form.cleaned_data["areas"]
        options = mapping_options(fabric, areas=areas, create=is_creating, **choices)
        checklist = [
            area for area in build_areas(request.user, fabric, options.namespace) if area.spec.key in options.areas
        ]
        is_large = needs_job(checklist, options)
        action = request.POST.get("action")
        try:
            if action in ("job", "job_preview") or (action == "apply" and is_large):
                return self._run_job(request, fabric, options, is_preview=action == "job_preview")
            if action == "apply":
                result = map_fabric(request.user, fabric, options)
                if result.counts:
                    messages.success(request, f"Done: {result.describe()}.")
                else:
                    messages.info(request, "Nothing changed.")
                for note in result.notes:
                    messages.warning(request, note)
                return self.back(fabric)
            result = None if is_large else map_fabric(request.user, fabric, options, dry_run=True)
        except MappingError as exc:
            messages.error(request, str(exc))
            return self.back(fabric)
        return render(request, self.preview_template_name, self._preview(request, fabric, checklist, result))

    def _preview(self, request: HttpRequest, fabric: Fabric, checklist: list[Area], result: Any) -> dict[str, Any]:
        is_creating = request.POST.get("create") == "1"
        return {
            "fabric": fabric,
            "is_creating": is_creating,
            "result": result,
            "counts": sorted(result.counts.items()) if result else [],
            "created": {kind: (names[:_LISTED], len(names)) for kind, names in result.created.items()}
            if result
            else {},
            "estimates": [
                (area, area.counts[READY], area.creatable if is_creating else 0)
                for area in checklist
                if area.counts[READY] or (is_creating and area.creatable)
            ],
            "submitted": [
                (name, value)
                for name in ("create", *CreateMissingForm.base_fields)
                for value in request.POST.getlist(name)
            ],
        }

    def _dismiss(self, request: HttpRequest, fabric: Fabric, area: str) -> HttpResponse:
        """Mark everything without a match in one area as not needed."""
        try:
            count = dismiss_missing(request.user, fabric, area)
        except MappingError as exc:
            messages.error(request, str(exc))
            return self.back(fabric)
        messages.success(request, f"Marked {count} as not needed. To undo this, delete the saved decisions.")
        return self.back(fabric, area)

    def _run_job(self, request: HttpRequest, fabric: Fabric, options: Any, *, is_preview: bool) -> HttpResponse:
        """Hand a large run to a job, and show its result page."""
        queued = request_mapping_job(request.user, fabric, options, dry_run=is_preview)
        if isinstance(queued, JobResult):
            return redirect(reverse("extras:jobresult", kwargs={"pk": queued.pk}))
        messages.info(request, "This job needs approval. It runs as soon as somebody approves it.")
        return redirect(queued.get_absolute_url())


class MappingDecisionView(_FabricView):
    """Decide about one item, or about the VRFs of a whole ACI tenant."""

    template_name = "nautobot_aci_models/fabric_mapping_decision.html"

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Show the candidates with their reasons."""
        del pk
        return self._handle(request, request.GET)

    def post(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Remember the decision."""
        del pk
        return self._handle(request, request.POST, is_saving=True)

    def _handle(self, request: HttpRequest, data: Any, *, is_saving: bool = False) -> HttpResponse:
        fabric, area = self.fabric(), data.get("area", "")
        try:
            match = find_match(request.user, fabric, area, data.get("key", ""))
            arguments = {"user": request.user, "area": area, "match": match}
            form = DecisionForm(data, **arguments) if is_saving else DecisionForm(**arguments)
            if is_saving and form.is_valid():
                target = form.cleaned_data["target"]
                decide(request.user, fabric, area, match, target)
                what = f"{match.label} → {target}" if target else f"{match.label} is not needed in Nautobot"
                messages.success(request, f"Saved: {what}. Discovery applies this from now on.")
                return self.back(fabric, VRFS if area == NAMESPACES else area)
        except MappingError as exc:
            messages.error(request, str(exc))
            return self.back(fabric)
        context = {
            "fabric": fabric,
            "area": area,
            "title": SPECS[area].title if area in SPECS else "VRFs",
            "match": match,
            "form": form,
            "options": list(zip(form["choice"], [*match.ranked, None, None], strict=False)),
            "tenant_rule_url": self._tenant_rule_url(fabric, match) if area == VRFS else "",
        }
        return render(request, self.template_name, context)

    @staticmethod
    def _tenant_rule_url(fabric: Fabric, match: Any) -> str:
        url = reverse("plugins:nautobot_aci_models:fabric_mapping_decision", kwargs={"pk": fabric.pk})
        return f"{url}?{urlencode({'area': NAMESPACES, 'key': f'tenant:{match.tenant}'})}"
