"""Bounded read-only controller transport client and deterministic offline fixture transport."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import requests
from django.core.exceptions import ObjectDoesNotExist

from nautobot_aci_models.adapters.base import redact_text

CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 30
WALL_CLOCK_DEADLINE_SECONDS = 15 * 60
MAX_RETRIES = 2
MAX_PAGE_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_PAGES_PER_PARTITION = 1000
MAX_PARTITIONS_PER_RUN = 100
DEFAULT_PAGE_SIZE = 500

_FALLBACK_ACCESS_TYPES = ("HTTP(S)", "REST", "Generic")
_KNOWN_TRAILING_PREFIXES = ("/api", "/api/v0", "/api/v1", "/mso/api/v1")


class TransportError(RuntimeError):
    """Sanitized transport failure with stable machine error code."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize transport error with code and redacted message."""
        self.code = code
        self.message = redact_text(message)
        super().__init__(self.message)


@dataclass(frozen=True)
class TransportCredentials:
    """Resolved read-only credentials (never persisted)."""

    username: str
    password: str
    token: str = ""


def validate_and_normalize_remote_url(raw_url: str) -> str:
    """Enforce HTTPS, no userinfo/query/fragment, and strip known trailing API base prefixes once.

    Args:
        raw_url: Configured ``ExternalIntegration.remote_url``.

    Returns:
        Normalized ``https://host[:port][base]`` URL.
    """
    parsed = urlparse((raw_url or "").strip())
    if parsed.scheme != "https":
        raise TransportError("INSECURE_TRANSPORT", "Controller ExternalIntegration must use HTTPS.")
    if not parsed.hostname:
        raise TransportError("INVALID_ENDPOINT", "Controller ExternalIntegration is missing a hostname.")
    if parsed.username or parsed.password:
        raise TransportError("INVALID_ENDPOINT", "Userinfo credentials are prohibited in remote_url.")
    if parsed.query or parsed.fragment:
        raise TransportError("INVALID_ENDPOINT", "Query strings and fragments are prohibited in remote_url.")

    path = parsed.path.rstrip("/")
    for suffix in sorted(_KNOWN_TRAILING_PREFIXES, key=len, reverse=True):
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break

    netloc = parsed.hostname if parsed.port is None else f"{parsed.hostname}:{parsed.port}"
    return f"https://{netloc}{path}"


def resolve_integration_credentials(integration: Any) -> TransportCredentials:
    """Resolve SecretsGroup values across ``HTTP(S) -> REST -> Generic`` catching ``ObjectDoesNotExist``.

    Args:
        integration: ``extras.ExternalIntegration`` instance.

    Returns:
        ``TransportCredentials`` instance.
    """
    sg = getattr(integration, "secrets_group", None)
    if sg is None:
        raise TransportError("MISSING_SECRETS", "ExternalIntegration has no SecretsGroup assigned.")

    def _get(secret_type: str) -> str | None:
        for access_type in _FALLBACK_ACCESS_TYPES:
            try:
                val = sg.get_secret_value(access_type, secret_type, obj=integration)
                if val:
                    return str(val)
            except ObjectDoesNotExist:
                continue
        return None

    token = _get("Token") or ""
    username = _get("Username") or ""
    password = _get("Password") or ""
    if not token and not (username and password):
        raise TransportError(
            "MISSING_SECRETS",
            "SecretsGroup does not provide Token or Username+Password for HTTP(S)/REST/Generic.",
        )
    return TransportCredentials(username=username, password=password, token=token)


class BaseControllerTransport:
    """Protocol shared by live HTTPS transport and offline ``FixtureTransport``."""

    def test_connection(self) -> dict[str, Any]:
        """Verify authentication, remote identity, and version without writing or importing."""
        raise NotImplementedError

    def fetch_dataset_pages(
        self,
        dataset: str,
        *,
        scope_filter: str = "",
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """Return bounded paginated raw responses for ``dataset``."""
        raise NotImplementedError


class FixtureTransport(BaseControllerTransport):
    """Deterministic offline transport backed by synthetic fixture payloads (no network calls)."""

    def __init__(
        self,
        *,
        identity: str,
        version: str,
        pages_by_dataset: dict[str, list[dict[str, Any]]] | None = None,
        error_by_dataset: dict[str, Exception] | None = None,
        expected_identity: str = "",
    ) -> None:
        """Initialize offline synthetic fixture transport."""
        self.identity = identity
        self.version = version
        self.pages_by_dataset = pages_by_dataset or {}
        self.error_by_dataset = error_by_dataset or {}
        self.expected_identity = expected_identity

    def test_connection(self) -> dict[str, Any]:
        """Verify synthetic cluster identity and return sanitized connection test summary."""
        if self.expected_identity and self.identity != self.expected_identity:
            raise TransportError(
                "IDENTITY_MISMATCH",
                f"Remote cluster identity mismatch (expected '{self.expected_identity}').",
            )
        return {
            "verified": True,
            "identity": self.identity,
            "version": self.version,
            "transport": "fixture",
        }

    def fetch_dataset_pages(
        self,
        dataset: str,
        *,
        scope_filter: str = "",
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """Return fixture pages for ``dataset`` enforcing page limits, count consistency, and duplicate detection."""
        del scope_filter, page_size
        if dataset in self.error_by_dataset:
            err = self.error_by_dataset[dataset]
            if isinstance(err, TransportError):
                raise err
            raise TransportError("TRANSPORT_FAILURE", redact_text(str(err)))

        pages = self.pages_by_dataset.get(dataset, [])
        if len(pages) > MAX_PAGES_PER_PARTITION:
            raise TransportError("PAGE_LIMIT_EXCEEDED", f"Exceeded max {MAX_PAGES_PER_PARTITION} pages.")

        expected_total: int | None = None
        seen_page_digests: set[str] = set()
        validated: list[dict[str, Any]] = []

        for page in pages:
            encoded = json.dumps(page, sort_keys=True).encode("utf-8")
            if len(encoded) > MAX_PAGE_BYTES:
                raise TransportError("PAGE_TOO_LARGE", "Response page exceeds 16 MiB limit.")
            page_digest = str(hash(encoded))
            if page_digest in seen_page_digests:
                raise TransportError("DUPLICATE_PAGE", f"Duplicate pagination page detected in dataset '{dataset}'.")
            seen_page_digests.add(page_digest)

            if "totalCount" in page:
                try:
                    tc = int(page["totalCount"])
                except (TypeError, ValueError) as exc:
                    raise TransportError("MALFORMED_RESPONSE", "Invalid totalCount in response.") from exc
                if expected_total is None:
                    expected_total = tc
                elif expected_total != tc:
                    raise TransportError("COUNT_DRIFT", f"Pagination totalCount drifted ({expected_total} -> {tc}).")

            validated.append(page)

        return validated


class BoundedHttpsTransport(BaseControllerTransport):
    """Read-only bounded HTTPS client for ExternalIntegration endpoints with HA peer failover."""

    def __init__(
        self,
        integrations: list[Any],
        *,
        expected_identity: str = "",
        verify_ssl: bool | str = True,
    ) -> None:
        """Initialize bounded HTTPS client with approved integrations."""
        if not integrations:
            raise TransportError("MISSING_INTEGRATION", "No ExternalIntegration configured for this Source.")
        self.integrations = integrations
        self.expected_identity = expected_identity
        self.verify_ssl = verify_ssl
        self.deadline = time.monotonic() + WALL_CLOCK_DEADLINE_SECONDS

    def _request_json(self, session: requests.Session, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        """Execute one bounded, no-redirect HTTPS request with retry on transient errors only."""
        last_err: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError("DEADLINE_EXCEEDED", "Collection exceeded 15-minute wall-clock deadline.")
            read_timeout = min(READ_TIMEOUT_SECONDS, max(1.0, remaining))
            try:
                resp = session.request(
                    method,
                    url,
                    timeout=(CONNECT_TIMEOUT_SECONDS, read_timeout),
                    allow_redirects=False,
                    verify=self.verify_ssl,
                    **kwargs,
                )
            except requests.Timeout as exc:
                last_err = exc
                if attempt < MAX_RETRIES:
                    time.sleep(min(2**attempt, 5))
                    continue
                raise TransportError("TIMEOUT", "Controller request timed out.") from exc
            except requests.RequestException as exc:
                raise TransportError("CONNECTION_ERROR", redact_text(str(exc))) from exc

            if resp.status_code in (301, 302, 303, 307, 308):
                raise TransportError("REDIRECT_FORBIDDEN", "HTTP redirects are forbidden on controller endpoints.")
            if resp.status_code in (401, 403):
                raise TransportError("UNAUTHORIZED", f"Controller rejected credentials (HTTP {resp.status_code}).")
            if resp.status_code in (429, 502, 503, 504):
                if attempt < MAX_RETRIES:
                    retry_after = min(int(resp.headers.get("Retry-After", "1") or "1"), 10)
                    time.sleep(retry_after)
                    continue
                raise TransportError("RATE_LIMITED", f"Controller returned HTTP {resp.status_code} after retries.")
            if resp.status_code != 200:
                raise TransportError("HTTP_ERROR", f"Controller returned unexpected HTTP {resp.status_code}.")
            if len(resp.content) > MAX_PAGE_BYTES:
                raise TransportError("PAGE_TOO_LARGE", "Response exceeds 16 MiB bound.")
            try:
                return resp.json()
            except ValueError as exc:
                raise TransportError("MALFORMED_JSON", "Controller returned malformed JSON.") from exc
        raise TransportError("TRANSPORT_FAILURE", redact_text(str(last_err or "Request failed.")))

    def test_connection(self) -> dict[str, Any]:
        """Authenticate read-only against primary or HA peer integrations and verify cluster identity."""
        last_error: TransportError | None = None
        for integration in self.integrations:
            try:
                base_url = validate_and_normalize_remote_url(integration.remote_url)
                creds = resolve_integration_credentials(integration)
                with requests.Session() as sess:
                    if creds.token:
                        sess.headers["Authorization"] = f"Bearer {creds.token}"
                        data = self._request_json(sess, "GET", f"{base_url}/api/class/topSystem.json?page-size=1")
                    else:
                        login_payload = {"aaaUser": {"attributes": {"name": creds.username, "pwd": creds.password}}}
                        self._request_json(sess, "POST", f"{base_url}/api/aaaLogin.json", json=login_payload)
                        try:
                            data = self._request_json(sess, "GET", f"{base_url}/api/class/topSystem.json?page-size=1")
                        finally:
                            try:
                                sess.post(
                                    f"{base_url}/api/aaaLogout.json",
                                    json={"aaaUser": {"attributes": {"name": creds.username}}},
                                    timeout=(CONNECT_TIMEOUT_SECONDS, 5),
                                    allow_redirects=False,
                                    verify=self.verify_ssl,
                                )
                            except requests.RequestException:
                                pass
                    imdata = data.get("imdata", [])
                    attrs = imdata[0].get("topSystem", {}).get("attributes", {}) if imdata else {}
                    identity = str(attrs.get("fabricDomain") or attrs.get("name") or "")
                    version = str(attrs.get("version") or "")
                    if self.expected_identity and identity and identity != self.expected_identity:
                        raise TransportError(
                            "IDENTITY_MISMATCH", "Remote cluster identity did not match expected source identity."
                        )
                    return {"verified": True, "identity": identity, "version": version, "transport": "https"}
            except TransportError as exc:
                last_error = exc
                if exc.code in ("UNAUTHORIZED", "IDENTITY_MISMATCH", "INSECURE_TRANSPORT"):
                    raise
        raise last_error or TransportError("CONNECTION_ERROR", "All configured controller peers failed.")

    def fetch_dataset_pages(
        self,
        dataset: str,
        *,
        scope_filter: str = "",
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """Read-only paginated fetch for an APIC class name across primary/peer integrations."""
        del scope_filter
        integration = self.integrations[0]
        base_url = validate_and_normalize_remote_url(integration.remote_url)
        creds = resolve_integration_credentials(integration)
        pages: list[dict[str, Any]] = []
        with requests.Session() as sess:
            if creds.token:
                sess.headers["Authorization"] = f"Bearer {creds.token}"
            else:
                login_payload = {"aaaUser": {"attributes": {"name": creds.username, "pwd": creds.password}}}
                self._request_json(sess, "POST", f"{base_url}/api/aaaLogin.json", json=login_payload)
            try:
                page_idx = 0
                expected_total: int | None = None
                while page_idx < MAX_PAGES_PER_PARTITION:
                    url = f"{base_url}/api/class/{dataset}.json?page={page_idx}&page-size={page_size}&order-by={dataset}.dn|asc"
                    body = self._request_json(sess, "GET", url)
                    if "totalCount" in body:
                        tc = int(body["totalCount"])
                        if expected_total is None:
                            expected_total = tc
                        elif expected_total != tc:
                            raise TransportError("COUNT_DRIFT", "APIC pagination totalCount changed mid-snapshot.")
                    pages.append(body)
                    imdata = body.get("imdata", [])
                    if not imdata or len(imdata) < page_size:
                        break
                    page_idx += 1
            finally:
                if not creds.token:
                    try:
                        sess.post(
                            f"{base_url}/api/aaaLogout.json",
                            json={"aaaUser": {"attributes": {"name": creds.username}}},
                            timeout=(CONNECT_TIMEOUT_SECONDS, 5),
                            allow_redirects=False,
                            verify=self.verify_ssl,
                        )
                    except requests.RequestException:
                        pass
        return pages
