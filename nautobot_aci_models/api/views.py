"""REST API ViewSets for all models plus workflow endpoints for designs, sources and runs."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from nautobot.apps.api import NautobotModelViewSet, ReadOnlyModelViewSet
from rest_framework import permissions, status
from rest_framework.exceptions import APIException
from rest_framework.exceptions import ValidationError as DrfValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from nautobot_aci_models.api.changes import ChangeAPIViewSet, change_response
from nautobot_aci_models.api.responses import invalid_input, private_no_store, workflow_error
from nautobot_aci_models.api.serializers import (
    SERIALIZERS_BY_MODEL,
    AdoptionPreviewRequestSerializer,
    SourceCollectRequestSerializer,
    SourceTestRequestSerializer,
)
from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.filters import FILTERSETS_BY_MODEL
from nautobot_aci_models.intent.registry import build_intent_json_schema
from nautobot_aci_models.models import (
    Change,
    Fabric,
    Orchestrator,
    Source,
    SyncRun,
)
from nautobot_aci_models.permissions import (
    can_manage_source,
    restrict_queryset,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec
from nautobot_aci_models.services.adoption import list_adoption_candidates, preview_adoption
from nautobot_aci_models.services.exporter import export_intent_document
from nautobot_aci_models.services.planner import ChangeConflictError
from nautobot_aci_models.services.reconciliation import collect_source_snapshot, test_source_connection
from nautobot_aci_models.services.schedules import sync_source_schedule
from nautobot_aci_models.services.source_fabric import SourceFabricError
from nautobot_aci_models.services.transport import TransportError, build_source_transport


class AuthorityConflict(APIException):
    """Raised when a direct edit targets a record that Nautobot users do not own."""

    status_code = status.HTTP_409_CONFLICT
    default_code = "READ_ONLY_AUTHORITY"


class AciReadOnlyCheckMixin:
    """Reject direct REST edits to non-local (discovered/orchestrated/system) intent records."""

    @staticmethod
    def _require_local(instance: Any) -> None:
        authority = getattr(instance, "authority", AuthorityChoices.LOCAL)
        if authority != AuthorityChoices.LOCAL:
            raise AuthorityConflict(
                f"Records with authority='{authority}' are read-only outside dedicated reconciliation workflows."
            )

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Prevent direct REST updates to non-local authority records."""
        self._require_local(self.get_object())  # type: ignore[attr-defined]
        return super().update(request, *args, **kwargs)  # type: ignore[misc]

    def perform_destroy(self, instance: Any) -> None:
        """Prevent direct REST deletes of non-local authority records."""
        self._require_local(instance)
        super().perform_destroy(instance)  # type: ignore[misc]


class SourceScheduleMixin:
    """Keep the collection schedule in step when a source is written through REST."""

    def perform_create(self, serializer: Any) -> None:
        """Create the source, then its schedule."""
        with transaction.atomic():
            super().perform_create(serializer)  # type: ignore[misc]
            self._sync_schedule(serializer.instance)

    def perform_update(self, serializer: Any) -> None:
        """Update the source, then its schedule."""
        with transaction.atomic():
            super().perform_update(serializer)  # type: ignore[misc]
            self._sync_schedule(serializer.instance)

    def _sync_schedule(self, source: Source) -> None:
        try:
            sync_source_schedule(source, self.request.user)  # type: ignore[attr-defined]
        except DjangoValidationError as exc:
            raise DrfValidationError({"schedule_preset": exc.messages}) from exc


def _build_api_viewset_for_spec(spec: ModelRouteSpec) -> type:
    """Build a ``NautobotModelViewSet`` or ``ReadOnlyModelViewSet`` for ``spec.model``.

    Args:
        spec: ``ModelRouteSpec``.

    Returns:
        Concrete DRF ViewSet class.
    """
    model_cls = spec.model
    if model_cls is Change:
        return ChangeAPIViewSet
    if spec.read_only_api:
        bases: tuple[type, ...] = (ReadOnlyModelViewSet,)
    elif model_cls is Source:
        bases = (SourceScheduleMixin, NautobotModelViewSet)
    else:
        bases = (AciReadOnlyCheckMixin, NautobotModelViewSet)
    return type(
        f"{model_cls.__name__}APIViewSet",
        bases,
        {
            "__module__": __name__,
            "__doc__": f"REST API ViewSet for {model_cls._meta.verbose_name_plural}.",
            "queryset": model_cls.objects.all(),
            "serializer_class": SERIALIZERS_BY_MODEL[model_cls],
            "filterset_class": FILTERSETS_BY_MODEL[model_cls],
        },
    )


API_VIEWSETS_BY_MODEL: dict[type, type] = {}
for _spec in MODEL_ROUTE_SPECS:
    _vs_cls = _build_api_viewset_for_spec(_spec)
    API_VIEWSETS_BY_MODEL[_spec.model] = _vs_cls
    globals()[_vs_cls.__name__] = _vs_cls


class IntentSchemaAPIView(APIView):
    """Serve the published JSON Schema Draft 2020-12 for ``nautobot-aci/intent/v1``."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request: Request) -> Response:
        """Return the ``nautobot-aci/intent/v1`` JSON Schema."""
        del request
        return Response(build_intent_json_schema())


class DesignAPIView(APIView):
    """``GET fabrics/{id}/design/`` and ``GET orchestrators/{id}/design/`` — The design as one JSON document."""

    permission_classes = [permissions.IsAuthenticated]
    root_model: type[Fabric] | type[Orchestrator] = Fabric

    def get(self, request: Request, pk: Any) -> Response:
        """Return the design, optionally for one tenant and with records that follow the controller."""
        root = restrict_queryset(self.root_model.objects.filter(pk=pk), request.user, "view").first()
        if root is None:
            return workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Not found.")
        include_discovered = request.query_params.get("include_discovered", "").lower() in ("1", "true", "yes")
        document, findings = export_intent_document(
            request.user, root, include_discovered=include_discovered, tenant=request.query_params.get("tenant") or None
        )
        if document is None:
            return invalid_input(findings)
        return private_no_store(Response(document))


def _source_error(exc: TransportError, request_id: Any) -> Response:
    """Describe why a source could not be read, or could not be given a fabric."""
    code = status.HTTP_400_BAD_REQUEST
    if isinstance(exc, SourceFabricError):
        code = status.HTTP_403_FORBIDDEN if exc.code == "FABRIC_FORBIDDEN" else status.HTTP_409_CONFLICT
    return workflow_error(code, exc.code, exc.message, request_id=request_id)


class SourceTestAPIView(APIView):
    """``POST sources/{id}/test/`` — Read-only authentication & cluster identity verification."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request, pk: Any) -> Response:
        """Test connectivity for a configured Source without importing."""
        source = Source.objects.filter(pk=pk).first()
        if source is None:
            return workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Source not found.")
        if not can_manage_source(request.user, source):
            return workflow_error(
                status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Insufficient permissions to test this Source."
            )

        ser = SourceTestRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        req_id = ser.validated_data.get("request_id")

        try:
            result = test_source_connection(source, build_source_transport(source), user=request.user)
        except TransportError as exc:
            return _source_error(exc, req_id)
        return private_no_store(Response(result, status=status.HTTP_200_OK))


class SourceCollectAPIView(APIView):
    """``POST sources/{id}/collect/`` — Trigger read-only staged snapshot & drift run."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request, pk: Any) -> Response:
        """Run read-only collection when ``collection_enabled`` is True."""
        source = Source.objects.filter(pk=pk).first()
        if source is None:
            return workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Source not found.")
        if not can_manage_source(request.user, source):
            return workflow_error(
                status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Insufficient permissions to collect from this Source."
            )
        if not get_setting("collection_enabled"):
            return workflow_error(
                status.HTTP_403_FORBIDDEN,
                "COLLECTION_DISABLED",
                "Read-only collection is disabled in Constance settings (collection_enabled=False).",
            )

        ser = SourceCollectRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        data = ser.validated_data
        req_id = data.get("request_id")

        try:
            run = collect_source_snapshot(
                source,
                build_source_transport(source),
                user=request.user,
                datasets=data.get("datasets") or None,
                scope_key=data.get("scope_key", "all"),
                request_id=str(req_id) if req_id else None,
            )
        except TransportError as exc:
            return _source_error(exc, req_id)
        return private_no_store(
            Response(
                {
                    "run_id": str(run.pk),
                    "status": run.status,
                    "is_complete_baseline": run.is_complete_baseline,
                    "page_count": run.page_count,
                    "object_count": run.object_count,
                    "summary": run.summary,
                },
                status=status.HTTP_202_ACCEPTED,
            )
        )


class SyncRunDetailAPIView(APIView):
    """``GET runs/{id}/`` — Inspect scoped SyncRun status, counts, and findings."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request: Request, pk: Any) -> Response:
        """Return SyncRun metadata and scoped summary."""
        run = restrict_queryset(SyncRun.objects.filter(pk=pk).select_related("source"), request.user, "view").first()
        if run is None:
            return workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "SyncRun not found.")
        return private_no_store(
            Response(
                {
                    "run_id": str(run.pk),
                    "source": run.source.name,
                    "scope_key": run.scope_key,
                    "status": run.status,
                    "is_complete_baseline": run.is_complete_baseline,
                    "page_count": run.page_count,
                    "object_count": run.object_count,
                    "error_code": run.error_code,
                    "summary": run.summary,
                }
            )
        )


class RunAdoptionPreviewAPIView(APIView):
    """``POST runs/{id}/adoption-preview/`` — List candidates, or change track/adopt for selected ``record_keys``."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request, pk: Any) -> Response:
        """Return a change for the selected records, or the available candidates when none are selected."""
        run = SyncRun.objects.filter(pk=pk).select_related("source").first()
        if run is None:
            return workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "SyncRun not found.")
        if not can_manage_source(request.user, run.source):
            return workflow_error(
                status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Insufficient permissions for adoption preview."
            )

        ser = AdoptionPreviewRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        data = ser.validated_data
        req_id = data.get("request_id")
        if data["record_keys"]:
            try:
                change, findings = preview_adoption(
                    request.user,
                    run,
                    mode=data["mode"],
                    record_keys=data["record_keys"],
                    fields=data["fields"],
                    request_id=str(req_id) if req_id else None,
                )
            except ChangeConflictError as exc:
                return workflow_error(status.HTTP_409_CONFLICT, exc.code, exc.message, request_id=req_id)
            if change is None:
                return invalid_input(findings, req_id)
            return change_response(change, findings)

        candidates = list(list_adoption_candidates(run).values())
        return private_no_store(
            Response(
                {
                    "run_id": str(run.pk),
                    "mode": data["mode"],
                    "is_complete_baseline": run.is_complete_baseline,
                    "candidate_count": len(candidates),
                    "candidates": [
                        {
                            "vendor_class": c["vendor_class"],
                            "external_key": c["external_key"],
                            "intent_key": c["key"],
                            "drift_status": c["drift_status"],
                            "fields": sorted([*c["fields"], *c["refs"]]),
                        }
                        for c in candidates[:100]
                    ],
                },
                status=status.HTTP_200_OK,
            )
        )
