"""Response helpers shared by workflow endpoints."""

from __future__ import annotations

from typing import Any

from django.http import HttpResponse
from rest_framework import status
from rest_framework.response import Response

from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE


def workflow_error(
    http_status: int,
    code: str,
    message: str,
    *,
    record_key: list[Any] | None = None,
    field: str = "",
    request_id: str | None = None,
) -> Response:
    """Build a sanitized structured error response.

    Args:
        http_status: HTTP status code.
        code: Stable error code.
        message: Human-readable message.
        record_key: Record the error is about.
        field: Field the error is about.
        request_id: Client request ID to echo.

    Returns:
        DRF response.
    """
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


def invalid_input(findings: list[Any], request_id: Any = None) -> Response:
    """Report why no change could be created.

    Args:
        findings: Validation findings.
        request_id: Client request ID to echo.

    Returns:
        HTTP 400 response.
    """
    return Response(
        {
            "code": "INVALID_RECORD",
            "findings": [finding.to_dict() for finding in findings],
            "request_id": str(request_id) if request_id else None,
        },
        status=status.HTTP_400_BAD_REQUEST,
    )


def private_no_store(response: Response | HttpResponse) -> Response | HttpResponse:
    """Keep design data out of shared and browser caches.

    Args:
        response: Response to mark.

    Returns:
        The same response.
    """
    response["Cache-Control"] = "private, no-store"
    return response
