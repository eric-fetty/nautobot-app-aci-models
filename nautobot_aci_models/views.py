"""Nautobot UI ViewSets and operational views (Overview, Settings, Wizard, Traces, Checklist, CSV)."""

from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import BadRequest, PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View
from nautobot.apps.views import (
    NautobotUIViewSet,
    ObjectChangeLogViewMixin,
    ObjectDataComplianceViewMixin,
    ObjectDetailViewMixin,
    ObjectEditViewMixin,
    ObjectListViewMixin,
    ObjectNotesViewMixin,
)
from nautobot.core.views.utils import get_bulk_queryset_from_view
from rest_framework.permissions import IsAuthenticated

from nautobot_aci_models.api.serializers import SERIALIZERS_BY_MODEL
from nautobot_aci_models.app_settings import (
    get_all_settings,
    get_pinned_plugins_config_keys,
    get_setting,
    set_setting,
)
from nautobot_aci_models.change_views import WORKFLOW_ERRORS, error_text
from nautobot_aci_models.choices import AuthorityChoices, ChangeStatusChoices
from nautobot_aci_models.detail_content import build_detail_content
from nautobot_aci_models.filters import FILTERSETS_BY_MODEL
from nautobot_aci_models.forms import (
    BULK_FORMS_BY_MODEL,
    FILTER_FORMS_BY_MODEL,
    FORMS_BY_MODEL,
    AciSettingsForm,
    NetworkSegmentWizardForm,
)
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Change,
    Contract,
    Fabric,
    FabricEvent,
    Finding,
    Source,
    StaticBinding,
)
from nautobot_aci_models.permissions import (
    can_change_settings,
    can_manage_source,
    has_model_perm,
    restrict_queryset,
    user_can_access_root_and_object,
    visible_workflow_records,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec
from nautobot_aci_models.services.approvals import approval_summary
from nautobot_aci_models.services.csv_export import render_safe_csv
from nautobot_aci_models.services.dashboard import get_dashboard_metrics
from nautobot_aci_models.services.deployer import apic_source, prepare_change
from nautobot_aci_models.services.planner import draft_change, save_design
from nautobot_aci_models.services.reconciliation import purge_expired_data
from nautobot_aci_models.services.schedules import sync_source_schedule
from nautobot_aci_models.services.trace import trace_contract, trace_workload_path
from nautobot_aci_models.services.validation import build_core_mapping_checklist, validate_fabric
from nautobot_aci_models.services.wizard import (
    build_recipe_args,
    check_segment_design,
    describe_operations,
    saved_design_links,
    user_can_save_design,
    visible_findings,
)
from nautobot_aci_models.tables import TABLES_BY_MODEL


class OperationalUIViewSet(  # pylint: disable=abstract-method
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectChangeLogViewMixin,
    ObjectNotesViewMixin,
    ObjectDataComplianceViewMixin,
):
    """Read-only UI for changes, events, runs and other records written only by workflows."""

    action_buttons = ("export",)


class _RemovedAction:
    """Hide an inherited action so the router does not build a page for it."""

    def __get__(self, instance: Any, owner: type) -> Any:
        raise AttributeError(f"{owner.__name__} does not support this action.")


class FindingBaseUIViewSet(ObjectEditViewMixin, OperationalUIViewSet):  # pylint: disable=abstract-method
    """Read-only UI plus the edit form that closes a finding."""

    create = _RemovedAction()


class ChangeBaseUIViewSet(OperationalUIViewSet):  # pylint: disable=abstract-method,nb-no-model-found
    """Changes: the user's own, plus others that a permission grants, on fabrics the user may see."""

    permission_classes = [IsAuthenticated]

    def get_required_permission(self) -> list[str]:
        """Let people without the view permission in, because they can always see their own changes."""
        required = super().get_required_permission()
        return [name for name in required if name != "nautobot_aci_models.view_change"]

    def get_queryset(self) -> Any:
        """Apply the same rule as the REST API."""
        if self.get_action() != "view":
            return super().get_queryset()
        return visible_workflow_records(self.queryset.all(), self.request.user)


class SourceBaseUIViewSet(NautobotUIViewSet):  # pylint: disable=nb-no-model-found
    """Source UI that keeps the collection schedule in step with the form."""

    def form_save(self, form: Any, **kwargs: Any) -> Any:
        """Save the source, then create, update or remove its schedule."""
        source = super().form_save(form, **kwargs)
        sync_source_schedule(source, self.request.user)
        return source


class IntentBaseUIViewSet(NautobotUIViewSet):  # pylint: disable=abstract-method,nb-no-model-found
    """UI for ACI records. Bulk edit covers only the locally owned ones, because the others refuse edits."""

    def _is_read_only_list(self) -> bool:
        """Return whether this is a list without a single record that can be edited or deleted."""
        return self.action == "list" and not self.queryset.filter(authority=AuthorityChoices.LOCAL).exists()

    def get_extra_context(self, request: HttpRequest, instance: Any = None) -> dict[str, Any]:
        """Leave the bulk edit and delete buttons out of a read-only list."""
        context = super().get_extra_context(request, instance)
        if self._is_read_only_list():
            # The list template shows its bulk buttons according to these permissions.
            context["permissions"] = {
                action: action in ("add", "view") and has_model_perm(request.user, self.queryset.model, action)
                for action in ("add", "change", "delete", "view")
            }
        return context

    def get_table_class(self) -> type:
        """Leave the checkboxes out of a read-only list, where they would have no use."""
        table_class = super().get_table_class()
        if not self._is_read_only_list():
            return table_class
        meta = type("Meta", (table_class.Meta,), {"exclude": ("pk",)})
        # Nautobot stores each user's column choices under the name of the class.
        return type(table_class.__name__, (table_class,), {"__module__": table_class.__module__, "Meta": meta})

    def _split_selection(self, request: HttpRequest) -> tuple[Any, int]:
        """Return the selected records that can be edited, and the number that cannot."""
        selected = get_bulk_queryset_from_view(user=request.user, action="change", **self.key_params)
        editable = selected.filter(authority=AuthorityChoices.LOCAL)
        return editable, selected.count() - editable.count()

    def _refuse_bulk_update(self, request: HttpRequest) -> HttpResponse:
        """Return to the list when nothing that was selected can be edited."""
        messages.warning(
            request,
            f"None of the selected {self.queryset.model._meta.verbose_name_plural} can be edited. "
            "They follow a controller and are read-only.",
        )
        return redirect(self.get_return_url(request))

    def perform_bulk_update(self, request: HttpRequest, **kwargs: Any) -> HttpResponse:
        """Show the form for the editable part of the selection."""
        response = super().perform_bulk_update(request, **kwargs)
        if "_apply" in request.POST or "objs_count" not in (getattr(response, "data", None) or {}):
            return response
        editable, skipped = self._split_selection(request)
        if not skipped:
            return response
        response.data["objs_count"] = editable.count()
        if not response.data["objs_count"]:
            return self._refuse_bulk_update(request)
        if response.data["table"] is not None:
            self.pk_list = [str(pk) for pk in editable.values_list("pk", flat=True)]
            response.data["table"] = self.get_table_class()(editable, orderable=False, exclude=("actions",))
        messages.warning(
            request, f"{skipped} selected record(s) follow a controller, are read-only, and were left out."
        )
        return response

    def send_bulk_edit_objects_to_job(self, request: HttpRequest, form_data: dict[str, Any]) -> HttpResponse:
        """Hand the job an explicit list of editable records, because one read-only record would fail them all."""
        editable, skipped = self._split_selection(request)
        if skipped:
            pk_list = [str(pk) for pk in editable.values_list("pk", flat=True)]
            if not pk_list:
                return self._refuse_bulk_update(request)
            self.key_params = {**self.key_params, "edit_all": False, "pk_list": pk_list}
            form_data = {**form_data, "pk": pk_list}
        return super().send_bulk_edit_objects_to_job(request, form_data)


def _ui_base_class(spec: ModelRouteSpec) -> type:
    """Return the base viewset for a model."""
    if spec.model is Finding:
        return FindingBaseUIViewSet
    if spec.model is Change:
        return ChangeBaseUIViewSet
    if spec.model is Source:
        return SourceBaseUIViewSet
    if spec.model in INTENT_MODEL_REGISTRY.values():
        return IntentBaseUIViewSet
    return OperationalUIViewSet if spec.read_only_api else NautobotUIViewSet


def _uuid_param(request: HttpRequest, name: str) -> str | None:
    """Return a UUID query parameter, or respond with HTTP 400 when it is malformed."""
    raw = request.GET.get(name)
    if not raw:
        return None
    try:
        return str(uuid.UUID(raw))
    except ValueError as exc:
        raise BadRequest(f"'{name}' must be a UUID.") from exc


def _build_ui_viewset_for_spec(spec: ModelRouteSpec) -> type[NautobotUIViewSet]:
    """Build a ``NautobotUIViewSet`` for ``spec.model``.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete ``NautobotUIViewSet`` subclass.
    """
    model_cls = spec.model
    attrs: dict[str, Any] = {
        "__module__": __name__,
        "__doc__": f"UI ViewSet for {model_cls._meta.verbose_name_plural}.",
        "queryset": model_cls.objects.all(),
        "filterset_class": FILTERSETS_BY_MODEL[model_cls],
        "filterset_form_class": FILTER_FORMS_BY_MODEL[model_cls],
        "form_class": FORMS_BY_MODEL[model_cls],
        "bulk_update_form_class": BULK_FORMS_BY_MODEL[model_cls],
        "serializer_class": SERIALIZERS_BY_MODEL[model_cls],
        "table_class": TABLES_BY_MODEL[model_cls],
        "lookup_field": "pk",
        "object_detail_content": build_detail_content(model_cls),
    }
    return type(f"{model_cls.__name__}UIViewSet", (_ui_base_class(spec),), attrs)


UI_VIEWSETS_BY_MODEL: dict[type, type[NautobotUIViewSet]] = {}
for _spec in MODEL_ROUTE_SPECS:
    _uvs = _build_ui_viewset_for_spec(_spec)
    UI_VIEWSETS_BY_MODEL[_spec.model] = _uvs
    globals()[_uvs.__name__] = _uvs


class OverviewDashboardView(LoginRequiredMixin, View):
    """Zero-state onboarding and scoped ACI KPI overview dashboard."""

    template_name = "nautobot_aci_models/overview.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render zero-state onboarding or scoped dashboard KPIs."""
        page_size = get_setting("dashboard_page_size")
        fabric_id = _uuid_param(request, "fabric")
        orchestrator_id = _uuid_param(request, "orchestrator")
        authority = request.GET.get("authority") or None
        status_name = request.GET.get("status") or None

        metrics = get_dashboard_metrics(
            request.user,
            fabric_id=fabric_id,
            orchestrator_id=orchestrator_id,
            authority=authority,
            status_name=status_name,
            page_size=page_size,
        )
        context = {
            **metrics,
            "recent_events": restrict_queryset(FabricEvent.objects.filter(is_detail=False), request.user)
            .select_related("fabric", "change")
            .order_by("-occurred_at")[:5],
            "waiting_sources": [
                source
                for source in restrict_queryset(Source.objects.filter(fabric=None, orchestrator=None), request.user)
                if source.awaits_fabric
            ],
            "can_create_fabric": has_model_perm(request.user, Fabric, "add"),
            "can_manage_sources": has_model_perm(request.user, Source, "add"),
            "selected_fabric": fabric_id or "",
            "selected_authority": authority or "",
            "selected_status": status_name or "",
        }
        return render(request, self.template_name, context)


class SettingsView(LoginRequiredMixin, View):
    """Constance runtime settings and operational schedule/cleanup controls.

    GET is readable by all authenticated users in read-only mode when lacking change
    permissions; POST is strictly gated behind superuser or explicit settings change
    permission (HTTP 403 otherwise).
    """

    template_name = "nautobot_aci_models/settings.html"

    def _build_context(self, request: HttpRequest, form: AciSettingsForm) -> dict[str, Any]:
        can_edit = can_change_settings(request.user)
        if not can_edit:
            for field in form.fields.values():
                field.disabled = True
        sources = list(restrict_queryset(Source.objects.select_related("deploy_integration"), request.user, "view"))
        return {
            "form": form,
            "can_edit": can_edit,
            "pinned_keys": get_pinned_plugins_config_keys(),
            "sources": sources,
            "approval": approval_summary() if get_setting("require_approval") else None,
        }

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render settings page (read-only for viewers without settings change rights)."""
        form = AciSettingsForm(initial=get_all_settings())
        return render(request, self.template_name, self._build_context(request, form))

    def post(self, request: HttpRequest) -> HttpResponse:
        """Handle settings updates, retention cleanup, or source schedule changes."""
        if not can_change_settings(request.user):
            raise PermissionDenied("You do not have permission to modify ACI Models settings.")

        action = request.POST.get("action", "save_settings")
        if action == "retention_cleanup":
            counts = purge_expired_data()
            messages.success(request, f"Retention cleanup completed: {counts}")
            return redirect("plugins:nautobot_aci_models:settings")

        if action == "update_schedule":
            source_id = request.POST.get("source_id")
            preset = request.POST.get("schedule_preset", "disabled")
            try:
                source = Source.objects.filter(pk=source_id).first()
            except ValidationError as exc:
                raise BadRequest("'source_id' must be a UUID.") from exc
            if source is None or not can_manage_source(request.user, source):
                raise PermissionDenied("You do not have permission to schedule this Source.")
            source.schedule_preset = preset
            try:
                with transaction.atomic():
                    source.validated_save()
                    sync_source_schedule(source, request.user)
            except ValidationError as exc:
                messages.error(request, f"Schedule for '{source.name}' was not changed. {' '.join(exc.messages)}")
                return redirect("plugins:nautobot_aci_models:settings")
            messages.success(request, f"Updated schedule for '{source.name}' to '{preset}'.")
            return redirect("plugins:nautobot_aci_models:settings")

        form = AciSettingsForm(request.POST)
        if form.is_valid():
            for key, value in form.cleaned_data.items():
                set_setting(key, value)
            messages.success(request, "Saved Nautobot ACI Models runtime settings.")
            return redirect("plugins:nautobot_aci_models:settings")
        return render(request, self.template_name, self._build_context(request, form))


class FirstRunWizardView(LoginRequiredMixin, View):
    """Guided and expert Design Wizard: describe a network, review the change, then save it."""

    template_name = "nautobot_aci_models/wizard.html"
    review_step = 4

    def _render(self, request: HttpRequest, form: NetworkSegmentWizardForm, **extra: Any) -> HttpResponse:
        """Render the wizard with the context shared by every state."""
        fabrics = form.fields["fabric"].queryset
        context = {
            "form": form,
            "step": 1,
            "has_fabric": fabrics.exists(),
            "can_create_fabric": has_model_perm(request.user, Fabric, "add"),
            "can_add_source": has_model_perm(request.user, Source, "add"),
            "can_save": user_can_save_design(request.user),
            **extra,
        }
        return render(request, self.template_name, context)

    def _saved_change(self, request: HttpRequest) -> Change | None:
        """Return the change this user just saved, if the URL names one."""
        try:
            change_id = uuid.UUID(request.GET.get("saved", ""))
        except ValueError:
            return None
        return Change.objects.filter(
            pk=change_id,
            created_by=request.user,
            kind="recipe:network_segment",
            status=ChangeStatusChoices.DESIGN_SAVED,
        ).first()

    def get(self, request: HttpRequest) -> HttpResponse:
        """Render an empty wizard, optionally prefilled from the query string, or the saved confirmation."""
        saved = self._saved_change(request)
        if saved is not None:
            context = {
                "saved": saved,
                "operations": describe_operations(saved, request.user),
                "next_query": self._next_network_query(saved),
                **saved_design_links(request.user, saved),
            }
            return render(request, self.template_name, context)
        initial = {name: request.GET[name] for name in NetworkSegmentWizardForm.PREFILL_FIELDS if request.GET.get(name)}
        return self._render(request, NetworkSegmentWizardForm(user=request.user, initial=initial))

    @staticmethod
    def _next_network_query(change: Change) -> str:
        """Build the query string that starts another network in the same VRF and application."""
        names = {op["target"]: op["key"][-1] for op in change.operations}
        params = {
            "fabric": change.fabric_id,
            "tenant": names.get("AciTenant"),
            "context": names.get("Context"),
            "application": names.get("ApplicationProfile"),
        }
        return urlencode({key: value for key, value in params.items() if value})

    def post(self, request: HttpRequest) -> HttpResponse:
        """Preview a design, or save the exact change that was reviewed."""
        form = NetworkSegmentWizardForm(request.POST, user=request.user)
        if request.POST.get("action") in ("commit", "deploy"):
            return self._use(request, form)
        if not form.is_valid():
            return self._render(request, form, step=form.first_error_step)

        recipe_args = build_recipe_args(form.cleaned_data)
        change, findings = draft_change(request.user, recipe="network_segment", recipe_args=recipe_args)
        if change is not None:
            change.title = f"Add network {recipe_args['segment']} (VLAN {recipe_args['vid']})"
            change.save()
            findings = [*findings, *check_segment_design(request.user, form.cleaned_data)]
        writes = change.counts["create"] + change.counts["update"] if change else 0
        return self._render(
            request,
            form,
            step=self.review_step,
            change=change,
            operations=describe_operations(change, request.user) if change else [],
            findings=visible_findings(findings),
            is_saveable=bool(writes and not change.counts["blocked"]),
            is_mirrored=bool(change and any(op.get("mirrored") for op in change.operations)),
            can_deploy=bool(change and not change.counts["blocked"] and apic_source(change.fabric)),
            submitted=[(name, value) for name in form.fields for value in request.POST.getlist(name)],
            api_request=json.dumps({"recipe": "network_segment", "recipe_args": recipe_args}, indent=2),
        )

    def _use(self, request: HttpRequest, form: NetworkSegmentWizardForm) -> HttpResponse:
        """Save the reviewed change in Nautobot, or continue to its page to deploy it."""
        try:
            change = Change.objects.filter(pk=uuid.UUID(request.POST.get("change_id", ""))).first()
        except ValueError:
            change = None
        if change is None:
            raise Http404("Change not found.")
        try:
            if request.POST.get("action") == "deploy":
                if change.created_by_id != request.user.pk:
                    raise Http404("Change not found.")
                prepare_change(change)
                return redirect(change.get_absolute_url())
            save_design(request.user, change, digest=request.POST.get("digest", ""))
        except WORKFLOW_ERRORS as exc:
            messages.error(request, f"Nothing was saved or sent. {error_text(exc)}")
            return self._render(request, form, step=3 if form.is_valid() else form.first_error_step)
        return redirect(f"{reverse('plugins:nautobot_aci_models:wizard')}?{urlencode({'saved': change.pk})}")


class FabricChecklistView(LoginRequiredMixin, View):
    """Core mapping checklist and live semantic validation findings for one Fabric."""

    template_name = "nautobot_aci_models/fabric_checklist.html"

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Render core mapping checklist and validation results for a visible Fabric."""
        fabric = restrict_queryset(Fabric.objects.filter(pk=pk), request.user, "view").first()
        if fabric is None:
            raise Http404("Fabric not found.")
        checklist = build_core_mapping_checklist(fabric)
        findings = [f.to_dict() for f in validate_fabric(fabric)]
        return render(
            request,
            self.template_name,
            {"fabric": fabric, "checklist": checklist, "findings": findings},
        )


class WorkloadTraceView(LoginRequiredMixin, View):
    """Forward VLAN -> Path -> AAEP -> EPG -> BD -> VRF -> Subnet -> L3Out trace screen."""

    template_name = "nautobot_aci_models/trace_workload.html"

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Render forward trace for an authorized StaticBinding."""
        binding = (
            StaticBinding.objects.filter(pk=pk)
            .select_related("fabric", "epg__application__tenant", "epg__bridge_domain__context", "path", "domain")
            .first()
        )
        if binding is None or not user_can_access_root_and_object(request.user, binding, "view"):
            raise Http404("StaticBinding not found.")
        trace = trace_workload_path(request.user, binding)
        return render(request, self.template_name, {"binding": binding, "trace": trace})


class ContractTraceView(LoginRequiredMixin, View):
    """Reverse Contract -> Subjects -> ServiceGraph -> Providers/Consumers/Sites trace screen."""

    template_name = "nautobot_aci_models/trace_contract.html"

    def get(self, request: HttpRequest, pk: Any) -> HttpResponse:
        """Render reverse trace for an authorized Contract."""
        contract = Contract.objects.filter(pk=pk).select_related("fabric", "tenant").first()
        if contract is None or not user_can_access_root_and_object(request.user, contract, "view"):
            raise Http404("Contract not found.")
        trace = trace_contract(request.user, contract)
        return render(request, self.template_name, {"contract": contract, "trace": trace})


class SafeCsvExportView(LoginRequiredMixin, View):
    """Formula-injection-safe CSV export for any authorized app model list."""

    def get(self, request: HttpRequest, model_slug: str) -> HttpResponse:
        """Stream a scoped CSV export for ``model_slug``."""
        spec = next((s for s in MODEL_ROUTE_SPECS if s.slug == model_slug), None)
        if spec is None:
            raise Http404("Unknown model export slug.")
        qs = restrict_queryset(spec.model.objects.all(), request.user, "view")
        fabric_id = _uuid_param(request, "fabric")
        if fabric_id and hasattr(spec.model, "fabric"):
            qs = qs.filter(fabric_id=fabric_id)
        if "authority" in request.GET and hasattr(spec.model, "authority"):
            qs = qs.filter(authority=request.GET["authority"])

        fields = [
            f.name
            for f in spec.model._meta.concrete_fields
            if f.name not in ("_custom_field_data", "canonical_key", "key_digest")
        ]
        rows = [[getattr(obj, f) for f in fields] for obj in qs[:5000]]
        csv_body = render_safe_csv(fields, rows)
        resp = HttpResponse(csv_body, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="aci-{model_slug}.csv"'
        resp["Cache-Control"] = "private, no-store"
        return resp
