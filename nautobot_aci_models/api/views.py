"""REST API ViewSets for all models plus workflow endpoints (plans, exports, sources, runs, artifacts)."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from nautobot.apps.api import NautobotModelViewSet, ReadOnlyModelViewSet
from rest_framework import permissions, status
from rest_framework.exceptions import APIException
from rest_framework.exceptions import ValidationError as DrfValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.api.serializers import (
    SERIALIZERS_BY_MODEL,
    AdoptionPreviewRequestSerializer,
    ExportRequestSerializer,
    PlanCommitRequestSerializer,
    PlanPreviewRequestSerializer,
    SourceCollectRequestSerializer,
    SourceTestRequestSerializer,
)
from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.filters import FILTERSETS_BY_MODEL
from nautobot_aci_models.intent.canonical import MAX_INTERACTIVE_BYTES, CanonicalCodecError, parse_strict_json
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE
from nautobot_aci_models.intent.registry import build_intent_json_schema
from nautobot_aci_models.models import (
    Artifact,
    Fabric,
    Orchestrator,
    ReviewPlan,
    Source,
    SyncRun,
)
from nautobot_aci_models.permissions import (
    can_manage_source,
    restrict_queryset,
    user_can_access_object,
    visible_workflow_records,
)
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS, ModelRouteSpec
from nautobot_aci_models.services.adoption import list_adoption_candidates, preview_adoption
from nautobot_aci_models.services.exporter import create_export_artifact
from nautobot_aci_models.services.planner import (
    PlanConflictError,
    PlanPermissionError,
    commit_plan,
    preview_plan,
)
from nautobot_aci_models.services.reconciliation import collect_source_snapshot, test_source_connection
from nautobot_aci_models.services.schedules import sync_source_schedule
from nautobot_aci_models.services.transport import TransportError, build_source_transport


def _workflow_error(
    http_status: int,
    code: str,
    message: str,
    *,
    record_key: list[Any] | None = None,
    field: str = "",
    request_id: str | None = None,
) -> Response:
    """Build a sanitized structured error response for workflow API endpoints."""
    payload: dict[str, Any] = {
        "code": code,
        "message": redact_text(message),
        "remediation": REMEDIATION_GUIDE.get(code, "Review the error message and retry with valid input."),
        "request_id": str(request_id) if request_id else None,
    }
    if record_key is not None:
        payload["record_key"] = record_key
    if field:
        payload["field"] = field
    return Response(payload, status=http_status)


def _private_no_store(response: Response | HttpResponse) -> Response | HttpResponse:
    """Attach ``Cache-Control: private, no-store`` to protected artifact/plan/run responses."""
    response["Cache-Control"] = "private, no-store"
    return response


def _plan_response(plan: ReviewPlan, findings: list[Any]) -> Response | HttpResponse:
    """Describe a stored plan for review, including the digest needed to commit it."""
    return _private_no_store(
        Response(
            {
                "plan_id": str(plan.pk),
                "base_revision": plan.base_revision,
                "input_digest": plan.input_digest,
                "digest": plan.digest,
                "expires_at": plan.expires_at.isoformat(),
                "status": plan.status,
                "counts": plan.counts,
                "operations": plan.operations,
                "findings": [f.to_dict() for f in findings],
            },
            status=status.HTTP_200_OK,
        )
    )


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


class PlanPreviewAPIView(APIView):
    """``POST plans/preview/`` — Validate and diff an inline document or recipe with zero inventory writes."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request) -> Response:
        """Preview an inline intent document or recipe."""
        if request.body and len(request.body) > MAX_INTERACTIVE_BYTES:
            return _workflow_error(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "PAYLOAD_TOO_LARGE", "Request exceeds 10 MiB limit."
            )
        try:
            if request.body:
                parse_strict_json(request.body)
        except CanonicalCodecError as exc:
            return _workflow_error(status.HTTP_400_BAD_REQUEST, "INVALID_RECORD", str(exc))

        ser = PlanPreviewRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        data = ser.validated_data
        req_id = data.get("request_id")

        try:
            plan, findings = preview_plan(
                request.user,
                document=data.get("document"),
                recipe=data.get("recipe") or None,
                recipe_args=data.get("recipe_args"),
                request_id=str(req_id) if req_id else None,
                expected_base_revision=data.get("base_revision") or None,
            )
        except PlanConflictError as exc:
            return _workflow_error(status.HTTP_409_CONFLICT, exc.code, exc.message, request_id=req_id)

        if plan is None:
            return Response(
                {
                    "code": "INVALID_RECORD",
                    "findings": [f.to_dict() for f in findings],
                    "request_id": str(req_id) if req_id else None,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return _plan_response(plan, findings)


class PlanDetailAPIView(APIView):
    """``GET plans/{id}/`` — Inspect a scoped ReviewPlan (410 if expired/purged)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request: Request, pk: Any) -> Response:
        """Return ReviewPlan status, counts, operations, and findings."""
        plan = visible_workflow_records(ReviewPlan.objects.filter(pk=pk), request.user).first()
        if plan is None:
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "ReviewPlan not found.")
        if timezone.now() > plan.purge_at:
            return _workflow_error(status.HTTP_410_GONE, "PLAN_EXPIRED", "ReviewPlan has expired.")
        return _private_no_store(
            Response(
                {
                    "plan_id": str(plan.pk),
                    "root": plan.root_key,
                    "status": plan.status,
                    "base_revision": plan.base_revision,
                    "input_digest": plan.input_digest,
                    "digest": plan.digest,
                    "expires_at": plan.expires_at.isoformat(),
                    "counts": plan.counts,
                    "operations": plan.operations,
                    "findings": [
                        {
                            "severity": f.severity,
                            "code": f.code,
                            "key": f.record_key,
                            "field": f.field_name,
                            "message": f.message,
                            "remediation": f.remediation,
                        }
                        for f in plan.findings.all()
                    ],
                }
            )
        )


class PlanCommitAPIView(APIView):
    """``POST plans/{id}/commit/`` — Transactional digest-gated commit of approved local creations/updates."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request, pk: Any) -> Response:
        """Commit an approved ReviewPlan."""
        plan = ReviewPlan.objects.filter(pk=pk).first()
        if plan is None:
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "ReviewPlan not found.")
        ser = PlanCommitRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        req_id = ser.validated_data.get("request_id")
        try:
            committed = commit_plan(
                request.user,
                plan,
                digest=ser.validated_data["digest"],
                request_id=str(req_id) if req_id else None,
            )
        except PlanPermissionError as exc:
            return _workflow_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", str(exc), request_id=req_id)
        except PlanConflictError as exc:
            return _workflow_error(status.HTTP_409_CONFLICT, exc.code, exc.message, request_id=req_id)
        except DjangoValidationError as exc:
            return _workflow_error(status.HTTP_400_BAD_REQUEST, "INVALID_RECORD", str(exc), request_id=req_id)

        return _private_no_store(
            Response(
                {
                    "plan_id": str(committed.pk),
                    "status": committed.status,
                    "digest": committed.digest,
                    "committed_at": committed.committed_at.isoformat() if committed.committed_at else None,
                    "result": committed.commit_result,
                },
                status=status.HTTP_200_OK,
            )
        )


class ExportCreateAPIView(APIView):
    """``POST exports/`` — Generate a protected native intent-v1 or vendor-plan artifact."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request) -> Response:
        """Export dependency-closed intent or allowlisted vendor plan."""
        ser = ExportRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        data = ser.validated_data
        root_type, root_slug = data["root"]
        req_id = data.get("request_id")

        root_obj: Fabric | Orchestrator | None = None
        if root_type == "Fabric":
            root_obj = restrict_queryset(Fabric.objects.filter(key=root_slug), request.user, "view").first()
        elif root_type == "Orchestrator":
            root_obj = restrict_queryset(Orchestrator.objects.filter(key=root_slug), request.user, "view").first()
        if root_obj is None:
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Target root not found.", request_id=req_id)

        artifact, findings = create_export_artifact(
            request.user,
            root_obj,
            export_format=data["format"],
            scoped_keys=data.get("scoped_keys"),
            request_id=str(req_id) if req_id else None,
            adapter_profile=data.get("adapter_profile") or None,
        )
        if artifact is None:
            return Response(
                {
                    "code": "EXPORT_BLOCKED",
                    "findings": [f.to_dict() for f in findings],
                    "request_id": str(req_id) if req_id else None,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return _private_no_store(
            Response(
                {
                    "artifact_id": str(artifact.pk),
                    "format": artifact.export_format,
                    "content_digest": artifact.content_digest,
                    "byte_length": artifact.byte_length,
                    "expires_at": artifact.expires_at.isoformat(),
                    "findings": [f.to_dict() for f in findings],
                },
                status=status.HTTP_201_CREATED,
            )
        )


class ArtifactDownloadAPIView(APIView):
    """``GET artifacts/{id}/`` — Authorized download of a protected export artifact (410 if expired)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request: Request, pk: Any) -> Response | HttpResponse:
        """Return canonical JSON artifact payload with ``Cache-Control: private, no-store``."""
        artifact = visible_workflow_records(Artifact.objects.filter(pk=pk), request.user).first()
        if artifact is None:
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Artifact not found.")
        root = artifact.fabric or artifact.orchestrator
        if root is not None and not user_can_access_object(request.user, root, "view"):
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Artifact not found.")
        if timezone.now() > artifact.expires_at:
            return _workflow_error(status.HTTP_410_GONE, "ARTIFACT_EXPIRED", "Export artifact has expired.")
        resp = HttpResponse(artifact.payload, content_type="application/json; charset=utf-8")  # pylint: disable=http-response-with-content-type-json
        resp["X-Content-SHA256"] = artifact.content_digest
        return _private_no_store(resp)


class SourceTestAPIView(APIView):
    """``POST sources/{id}/test/`` — Read-only authentication & cluster identity verification."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request, pk: Any) -> Response:
        """Test connectivity for a configured Source without importing."""
        source = Source.objects.filter(pk=pk).first()
        if source is None:
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Source not found.")
        if not can_manage_source(request.user, source):
            return _workflow_error(
                status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Insufficient permissions to test this Source."
            )

        ser = SourceTestRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        req_id = ser.validated_data.get("request_id")

        try:
            result = test_source_connection(source, build_source_transport(source))
        except TransportError as exc:
            return _workflow_error(status.HTTP_400_BAD_REQUEST, exc.code, exc.message, request_id=req_id)
        return _private_no_store(Response(result, status=status.HTTP_200_OK))


class SourceCollectAPIView(APIView):
    """``POST sources/{id}/collect/`` — Trigger read-only staged snapshot & drift run."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request, pk: Any) -> Response:
        """Run read-only collection when ``collection_enabled`` is True."""
        source = Source.objects.filter(pk=pk).first()
        if source is None:
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Source not found.")
        if not can_manage_source(request.user, source):
            return _workflow_error(
                status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Insufficient permissions to collect from this Source."
            )
        if not get_setting("collection_enabled"):
            return _workflow_error(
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
            return _workflow_error(status.HTTP_400_BAD_REQUEST, exc.code, exc.message, request_id=req_id)
        return _private_no_store(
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
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "SyncRun not found.")
        return _private_no_store(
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
    """``POST runs/{id}/adoption-preview/`` — List candidates, or plan track/adopt for selected ``record_keys``."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request: Request, pk: Any) -> Response:
        """Return a plan for the selected records, or the available candidates when none are selected."""
        run = SyncRun.objects.filter(pk=pk).select_related("source").first()
        if run is None:
            return _workflow_error(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "SyncRun not found.")
        if not can_manage_source(request.user, run.source):
            return _workflow_error(
                status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Insufficient permissions for adoption preview."
            )

        ser = AdoptionPreviewRequestSerializer(data=request.data)
        if not ser.is_valid():
            return Response(ser.errors, status=status.HTTP_400_BAD_REQUEST)
        data = ser.validated_data
        req_id = data.get("request_id")
        if data["record_keys"]:
            try:
                plan, findings = preview_adoption(
                    request.user,
                    run,
                    mode=data["mode"],
                    record_keys=data["record_keys"],
                    fields=data["fields"],
                    request_id=str(req_id) if req_id else None,
                )
            except PlanConflictError as exc:
                return _workflow_error(status.HTTP_409_CONFLICT, exc.code, exc.message, request_id=req_id)
            if plan is None:
                return Response(
                    {
                        "code": "INVALID_RECORD",
                        "findings": [f.to_dict() for f in findings],
                        "request_id": str(req_id) if req_id else None,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return _plan_response(plan, findings)

        candidates = list(list_adoption_candidates(run).values())
        return _private_no_store(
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
