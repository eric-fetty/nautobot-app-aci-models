"""REST API for changes: draft, compare with the fabric, save, deploy, undo."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from nautobot.apps.api import ReadOnlyModelViewSet
from rest_framework import permissions, status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from nautobot_aci_models.api.responses import invalid_input, private_no_store, workflow_error
from nautobot_aci_models.api.serializers import (
    SERIALIZERS_BY_MODEL,
    ChangeDeployRequestSerializer,
    ChangeDigestRequestSerializer,
    ChangeDraftRequestSerializer,
)
from nautobot_aci_models.filters import FILTERSETS_BY_MODEL
from nautobot_aci_models.intent.canonical import MAX_INTERACTIVE_BYTES, CanonicalCodecError, parse_strict_json
from nautobot_aci_models.models import Change
from nautobot_aci_models.permissions import visible_workflow_records
from nautobot_aci_models.services.approvals import request_deployment, withdraw_request
from nautobot_aci_models.services.deployer import can_work_on, check_outcome, draft_undo, prepare_change
from nautobot_aci_models.services.planner import (
    ChangeConflictError,
    ChangePermissionError,
    draft_change,
    save_design,
)
from nautobot_aci_models.services.ticket import render_ticket
from nautobot_aci_models.services.transport import TransportError


def change_response(change: Change, findings: list[Any] | None = None, http_status: int = status.HTTP_200_OK) -> Any:
    """Describe a change, including the digests needed to act on it.

    Args:
        change: Change to describe.
        findings: Findings from the request that created it; stored findings by default.
        http_status: HTTP status code.

    Returns:
        DRF response.
    """
    items = findings if findings is not None else change.findings.all()
    return private_no_store(
        Response(
            {
                "id": str(change.pk),
                "title": change.title,
                "status": change.status,
                "kind": change.kind,
                "root": change.root_key,
                "base_revision": change.base_revision,
                "input_digest": change.input_digest,
                "digest": change.digest,
                "counts": change.counts,
                "operations": change.operations,
                "deploy_digest": change.deploy_digest,
                "device_operations": change.device_operations,
                "blockers": change.deploy_notes.get("blockers", []),
                "warnings": change.deploy_notes.get("warnings", []),
                "result": change.result,
                "completed_at": change.completed_at,
                "findings": [
                    {
                        "severity": item.severity,
                        "code": item.code,
                        "key": item.record_key,
                        "field": item.field_name,
                        "message": item.message,
                        "remediation": item.remediation,
                    }
                    for item in items
                ],
            },
            status=http_status,
        )
    )


class ChangeAPIViewSet(ReadOnlyModelViewSet):
    """Changes. They are created by ``POST`` and move forward through actions, never by editing fields."""

    queryset = Change.objects.all()
    serializer_class = SERIALIZERS_BY_MODEL[Change]
    filterset_class = FILTERSETS_BY_MODEL[Change]
    # Every action checks who may do it; authors can use their own drafts without a model permission.
    permission_classes = [permissions.IsAuthenticated]

    def restrict_queryset(self, request: Request, *args: Any, **kwargs: Any) -> None:
        """Show changes granted by permission, plus the user's own."""
        self.queryset = visible_workflow_records(self.queryset, request.user)

    def create(self, request: Request) -> Response:
        """Check a document or recipe against Nautobot and store it as a draft. No records are changed."""
        if request.body and len(request.body) > MAX_INTERACTIVE_BYTES:
            return workflow_error(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "PAYLOAD_TOO_LARGE", "Request exceeds 10 MiB limit."
            )
        try:
            if request.body:
                parse_strict_json(request.body)
        except CanonicalCodecError as exc:
            return workflow_error(status.HTTP_400_BAD_REQUEST, "INVALID_RECORD", str(exc))
        serializer = ChangeDraftRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        request_id = data.get("request_id")
        try:
            change, findings = draft_change(
                request.user,
                document=data.get("document"),
                recipe=data.get("recipe") or None,
                recipe_args=data.get("recipe_args"),
                request_id=str(request_id) if request_id else None,
                expected_base_revision=data.get("base_revision") or None,
            )
        except ChangeConflictError as exc:
            return workflow_error(status.HTTP_409_CONFLICT, exc.code, exc.message, request_id=request_id)
        if change is None:
            return invalid_input(findings, request_id)
        if change.is_editable:
            for name in ("title", "reason", "ticket_number"):
                if data[name]:
                    setattr(change, name, data[name])
            change.save()
        return change_response(change, findings)

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Return one change with its operations, blockers and result."""
        del request, args, kwargs
        return change_response(self.get_object())

    def _run(self, work: Any) -> Response:
        """Run one step and translate its errors."""
        try:
            return change_response(work(self.get_object()))
        except ChangePermissionError as exc:
            return workflow_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", str(exc))
        except ChangeConflictError as exc:
            return workflow_error(status.HTTP_409_CONFLICT, exc.code, exc.message)
        except TransportError as exc:
            return workflow_error(status.HTTP_502_BAD_GATEWAY, exc.code, exc.message)
        except DjangoValidationError as exc:
            return workflow_error(status.HTTP_400_BAD_REQUEST, "INVALID_RECORD", " ".join(exc.messages))

    @action(detail=True, methods=["post"], url_path="save-design")
    def save_design(self, request: Request, pk: Any = None) -> Response:
        """Save the draft in Nautobot only. ``digest`` is the change's ``digest``."""
        del pk
        serializer = ChangeDigestRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        request_id = data.get("request_id")
        return self._run(
            lambda change: save_design(
                request.user, change, digest=data["digest"], request_id=str(request_id) if request_id else None
            )
        )

    @action(detail=True, methods=["post"])
    def prepare(self, request: Request, pk: Any = None) -> Response:
        """Compare the draft with the live fabric and return exactly what would be sent."""
        del pk

        def _prepare(change: Change) -> Change:
            if not can_work_on(request.user, change):
                raise ChangePermissionError("Only the author or somebody who can deploy this change can compare it.")
            return prepare_change(change)

        return self._run(_prepare)

    @action(detail=True, methods=["post"])
    def deploy(self, request: Request, pk: Any = None) -> Response:
        """Queue the deployment. ``digest`` is the change's ``deploy_digest``."""
        del pk
        serializer = ChangeDeployRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        return self._run(
            lambda change: request_deployment(
                request.user, change, digest=data["digest"], start_time=data.get("start_time")
            )
        )

    @action(detail=True, methods=["post"])
    def withdraw(self, request: Request, pk: Any = None) -> Response:
        """Cancel a deployment that is waiting for approval or for its start time."""
        del pk
        return self._run(lambda change: withdraw_request(request.user, change))

    @action(detail=True, methods=["post"], url_path="check-outcome")
    def check_outcome(self, request: Request, pk: Any = None) -> Response:
        """Read the fabric to find out what happened to an interrupted deployment."""
        del pk
        return self._run(lambda change: check_outcome(request.user, change))

    @action(detail=True, methods=["post"])
    def undo(self, request: Request, pk: Any = None) -> Response:
        """Create a draft that reverses a deployed change."""
        del pk
        return self._run(lambda change: draft_undo(request.user, change))

    @action(detail=True, methods=["get"])
    def ticket(self, request: Request, pk: Any = None) -> Response:
        """Return a write-up for a change ticket, in Markdown."""
        del pk
        return private_no_store(Response({"text": render_ticket(request.user, self.get_object())}))
