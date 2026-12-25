"""Bounded controller clients: read-only for discovery, and a separate one that can deploy changes."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import timezone as dt_timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlparse

import requests
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.secrets.exceptions import SecretError

from nautobot_aci_models.adapters import (
    APIC_DATASET_CLASSES,
    ND_4_2_OPENAPI_OPERATIONS,
    NDO_OPENAPI_OPERATIONS,
    OPT_IN_APIC_CLASSES,
    OPTIONAL_APIC_CLASSES,
    BaseVendorAdapter,
    get_adapter,
)
from nautobot_aci_models.adapters.apic_deploy import class_of
from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.choices import AdapterProfileChoices

CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 30
WALL_CLOCK_DEADLINE_SECONDS = 15 * 60
MAX_RETRIES = 2
MAX_PAGE_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_PAGES_PER_PARTITION = 1000
DEFAULT_PAGE_SIZE = 500
MAX_AUDIT_RECORDS = 20_000
MAX_ERROR_BYTES = 64 * 1024
# Above this many objects of one class, reading the whole class in the tenant is faster.
MAX_SINGLE_READS = 40
MAX_RETRY_AFTER_SECONDS = 10
# APIC and Nexus Dashboard sessions can expire after 10 minutes; a run may last 15.
SESSION_REFRESH_SECONDS = 8 * 60
# Built-in APIC login domain for local accounts. APIC can refuse it while its remote servers are
# reachable (the "Fallback Check" setting), so a domain named "local" is preferred when there is one.
APIC_FALLBACK_DOMAIN = "fallback"

_FALLBACK_ACCESS_TYPES = (
    SecretsGroupAccessTypeChoices.TYPE_HTTP,
    SecretsGroupAccessTypeChoices.TYPE_REST,
    SecretsGroupAccessTypeChoices.TYPE_GENERIC,
)
# Trying another peer cannot fix these, or must not be attempted.
_TERMINAL_CODES = frozenset(
    {
        "UNAUTHORIZED",
        "IDENTITY_MISMATCH",
        "IDENTITY_UNAVAILABLE",
        "INSECURE_TRANSPORT",
        "TLS_VERIFICATION_REQUIRED",
        "SECRET_PROVIDER_ERROR",
        "DEADLINE_EXCEEDED",
    }
)
# The peer became unreachable mid-run, so restarting the snapshot on another peer is safe.
FAILOVER_CODES = frozenset({"TIMEOUT", "CONNECTION_ERROR", "RATE_LIMITED", "SERVER_ERROR"})
_TENANT_SCOPE_RE = re.compile(r"^tenant:([A-Za-z0-9_.:-]{1,63})$")
_KNOWN_TRAILING_PREFIXES = ("/api", "/api/v0", "/api/v1", "/mso/api/v1")


class TransportError(RuntimeError):
    """Sanitized transport failure with stable machine error code."""

    def __init__(self, code: str, message: str, *, status: int = 0) -> None:
        """Initialize transport error with code, redacted message and the HTTP status, if there was one."""
        self.code = code
        self.status = status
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
            except SecretError as exc:
                raise TransportError(
                    "SECRET_PROVIDER_ERROR",
                    f"Secrets provider could not return the '{secret_type}' secret ({type(exc).__name__}).",
                ) from exc
        return None

    token = _get(SecretsGroupSecretTypeChoices.TYPE_TOKEN) or ""
    username = _get(SecretsGroupSecretTypeChoices.TYPE_USERNAME) or ""
    password = _get(SecretsGroupSecretTypeChoices.TYPE_PASSWORD) or ""
    if not token and not (username and password):
        raise TransportError(
            "MISSING_SECRETS",
            "SecretsGroup does not provide Token or Username+Password for HTTP(S)/REST/Generic.",
        )
    return TransportCredentials(username=username, password=password, token=token)


def resolve_datasets(adapter: BaseVendorAdapter, enabled: list[str], requested: list[str] | None) -> list[str]:
    """Return the datasets to read, rejecting any the adapter does not support or the source has not enabled.

    Args:
        adapter: Adapter for the source's controller profile.
        enabled: ``Source.enabled_datasets`` (``all`` expands to every supported dataset).
        requested: Datasets chosen for this run; all enabled datasets when empty.

    Returns:
        Ordered dataset names without duplicates.
    """

    def _expand(names: list[str]) -> list[str]:
        expanded = list(adapter.datasets) if "all" in names else list(dict.fromkeys(names))
        unknown = sorted(set(expanded) - set(adapter.datasets))
        if unknown:
            raise TransportError(
                "UNKNOWN_DATASET",
                f"Unsupported {adapter.product} dataset(s) {unknown}; choose from {sorted(adapter.datasets)}.",
            )
        return expanded

    allowed = _expand(enabled) if enabled else list(adapter.default_datasets)
    if not requested:
        return allowed
    chosen = _expand(requested)
    if enabled and not set(chosen) <= set(allowed):
        raise TransportError(
            "DATASET_NOT_ENABLED", f"Dataset(s) {sorted(set(chosen) - set(allowed))} are not enabled on this Source."
        )
    return chosen


def validate_scope(adapter: BaseVendorAdapter, datasets: list[str], scope: str) -> str:
    """Validate a collection scope and return its tenant name, or an empty string for ``all``.

    Args:
        adapter: Adapter for the source's controller profile.
        datasets: Datasets the run will read.
        scope: ``all`` or ``tenant:<name>``.

    Returns:
        Tenant name, or an empty string when the scope is the whole root.
    """
    if scope == "all":
        return ""
    match = _TENANT_SCOPE_RE.match(scope)
    if match is None:
        raise TransportError("INVALID_SCOPE", "Collection scope must be 'all' or 'tenant:<name>'.")
    unscoped = sorted(set(datasets) - adapter.tenant_scoped_datasets)
    if unscoped:
        raise TransportError("INVALID_SCOPE", f"Dataset(s) {unscoped} cannot be limited to one tenant.")
    return match.group(1)


def validate_pages(pages: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    """Reject repeated, drifting or incomplete pagination so a partial read is never used as a baseline.

    Args:
        pages: Every page returned for one query.
        label: Dataset or class name used in error messages.

    Returns:
        The same pages when they form one complete result.
    """
    expected_total: int | None = None
    seen_digests: set[str] = set()
    seen_dns: set[str] = set()
    received = 0
    has_error = False
    for page in pages:
        digest = hashlib.sha256(json.dumps(page, sort_keys=True).encode("utf-8")).hexdigest()
        if digest in seen_digests:
            raise TransportError("DUPLICATE_PAGE", f"Duplicate pagination page detected in '{label}'.")
        seen_digests.add(digest)

        imdata = page.get("imdata")
        entries = imdata if isinstance(imdata, list) else []
        received += len(entries)
        for entry in entries:
            for cls_name, body in entry.items() if isinstance(entry, dict) else ():
                has_error = has_error or cls_name == "error"
                dn = (body.get("attributes") or {}).get("dn") if isinstance(body, dict) else None
                if dn and dn in seen_dns:
                    raise TransportError("DUPLICATE_OBJECT", f"The same object was returned twice in '{label}'.")
                if dn:
                    seen_dns.add(dn)

        if "totalCount" in page:
            total = _parse_total(page["totalCount"])
            if expected_total is not None and expected_total != total:
                raise TransportError(
                    "COUNT_DRIFT", f"Pagination totalCount drifted ({expected_total} -> {total}) in '{label}'."
                )
            expected_total = total

    # An APIC error object is reported by the adapter, which marks the run partial.
    if expected_total is not None and received != expected_total and not has_error:
        raise TransportError("INCOMPLETE_RESULT", f"Received {received} of {expected_total} objects in '{label}'.")
    return pages


def _parse_total(raw: Any) -> int:
    """Parse an APIC ``totalCount`` value."""
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise TransportError("MALFORMED_RESPONSE", "Invalid totalCount in response.") from exc


def _retry_delay(header: str | None) -> float:
    """Convert a ``Retry-After`` header (seconds or HTTP date) into a bounded delay."""
    if not header:
        return 1.0
    try:
        delay = float(int(header))
    except ValueError:
        try:
            when = parsedate_to_datetime(header)
        except (TypeError, ValueError):
            return 1.0
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt_timezone.utc)
        delay = (when - timezone.now()).total_seconds()
    return min(max(delay, 0.0), MAX_RETRY_AFTER_SECONDS)


class BaseControllerTransport:
    """Protocol shared by live HTTPS transport and offline ``FixtureTransport``."""

    # Classes that the controller rejected because its release does not have them.
    unsupported_classes: frozenset[str] = frozenset()
    # Cluster that must answer. Blank accepts any cluster.
    expected_identity: str = ""

    def close(self) -> None:
        """Release any open controller session."""

    def failover(self) -> bool:
        """Switch to the next HA peer and return ``True``, or return ``False`` when none is left."""
        return False

    def test_connection(self) -> dict[str, Any]:
        """Verify authentication, remote identity, and version without writing or importing."""
        raise NotImplementedError

    def read_audit_log(self, since: str, until: str = "") -> list[dict[str, str]]:
        """Return who changed what. Controllers without an audit log report nothing."""
        del since, until
        return []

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
        fabric_id: int | None = None,
    ) -> None:
        """Initialize offline synthetic fixture transport."""
        self.identity = identity
        self.version = version
        self.pages_by_dataset = pages_by_dataset or {}
        self.error_by_dataset = error_by_dataset or {}
        self.expected_identity = expected_identity
        self.fabric_id = fabric_id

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
            "fabric_id": self.fabric_id,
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

        for page in pages:
            if len(json.dumps(page).encode("utf-8")) > MAX_PAGE_BYTES:
                raise TransportError("PAGE_TOO_LARGE", "Response page exceeds 16 MiB limit.")
        return validate_pages(list(pages), dataset)


class BoundedHttpsTransport(BaseControllerTransport):
    """Read-only bounded HTTPS client with one verified session and HA peer failover.

    Subclasses supply the login, identity and resource paths for one controller product.
    """

    def __init__(self, integrations: list[Any], *, expected_identity: str = "") -> None:
        """Initialize bounded HTTPS client with approved integrations in priority order."""
        if not integrations:
            raise TransportError("MISSING_INTEGRATION", "No ExternalIntegration configured for this Source.")
        self.integrations = integrations
        self.expected_identity = expected_identity
        self.deadline = time.monotonic() + WALL_CLOCK_DEADLINE_SECONDS
        self._peer_index = 0
        self._session: requests.Session | None = None
        self._session_started = 0.0
        self._base_url = ""
        self._verify: bool | str = True
        self._read_timeout: float = READ_TIMEOUT_SECONDS
        self._credentials: TransportCredentials | None = None
        self._remote: dict[str, Any] = {}

    # Product-specific behavior

    def _login(self, integration: Any, credentials: TransportCredentials) -> None:
        """Authenticate the current session."""
        raise NotImplementedError

    def _logout(self) -> None:
        """End the current authenticated session."""
        raise NotImplementedError

    def _read_identity(self) -> dict[str, Any]:
        """Return the ``identity`` and ``version`` that the controller reports, and any other facts about it."""
        raise NotImplementedError

    # Session lifecycle

    def _open(self, integration: Any) -> None:
        """Open, authenticate and verify a session against one integration."""
        self._base_url = validate_and_normalize_remote_url(integration.remote_url)
        self._verify = _tls_verification(integration)
        self._read_timeout = float(getattr(integration, "timeout", None) or READ_TIMEOUT_SECONDS)
        self._credentials = resolve_integration_credentials(integration)
        self._session = requests.Session()
        self._login(integration, self._credentials)
        self._session_started = time.monotonic()
        reported = self._read_identity()
        identity = reported["identity"]
        if self.expected_identity and not identity:
            raise TransportError(
                "IDENTITY_UNAVAILABLE",
                "The controller did not report a cluster identity, so the expected identity could not be verified.",
            )
        if self.expected_identity and identity != self.expected_identity:
            raise TransportError("IDENTITY_MISMATCH", "Remote cluster identity did not match expected source identity.")
        self._remote = {"verified": True, **reported, "transport": "https"}

    def _connect(self) -> None:
        """Ensure a verified session exists, trying peers in order when one is unreachable."""
        if self._session is not None:
            return
        last_error: TransportError | None = None
        while self._peer_index < len(self.integrations):
            try:
                self._open(self.integrations[self._peer_index])
                return
            except TransportError as exc:
                self.close()
                if exc.code in _TERMINAL_CODES:
                    raise
                last_error = exc
                self._peer_index += 1
        raise last_error or TransportError("CONNECTION_ERROR", "All configured controller peers failed.")

    def _refresh_session(self) -> None:
        """Log in again before a username/password session can expire."""
        if self._credentials and self._credentials.token:
            return
        if time.monotonic() - self._session_started > SESSION_REFRESH_SECONDS:
            integration = self.integrations[self._peer_index]
            self.close()
            self._open(integration)

    def close(self) -> None:
        """Log out and drop the session. Logout is best effort because the session expires on its own."""
        session, self._session = self._session, None
        if session is None:
            return
        try:
            if self._credentials and not self._credentials.token and self._session_started:
                self._session = session
                self._logout()
        except (TransportError, requests.RequestException):
            pass
        finally:
            self._session = None
            self._session_started = 0.0
            session.close()

    def failover(self) -> bool:
        """Close the failed session and select the next peer. Callers must restart the snapshot."""
        self.close()
        if self._peer_index + 1 >= len(self.integrations):
            return False
        self._peer_index += 1
        return True

    def test_connection(self) -> dict[str, Any]:
        """Authenticate read-only against the first reachable peer and verify cluster identity."""
        self._connect()
        return dict(self._remote)

    # Requests

    def _request_json(self, method: str, path: str, *, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute one bounded, no-redirect request. Only reads are retried."""
        if self._session is None:
            raise TransportError("CONNECTION_ERROR", "No open controller session.")
        retries = MAX_RETRIES if method == "GET" else 0
        for attempt in range(retries + 1):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError("DEADLINE_EXCEEDED", "Collection exceeded 15-minute wall-clock deadline.")
            delay = float(2**attempt)
            try:
                with self._session.request(
                    method,
                    f"{self._base_url}{path}",
                    json=payload,
                    timeout=(CONNECT_TIMEOUT_SECONDS, min(self._read_timeout, max(1.0, remaining))),
                    allow_redirects=False,
                    verify=self._verify,
                    stream=True,
                ) as resp:
                    if resp.status_code not in (429, 502, 503, 504):
                        return self._read_response(resp)
                    error = TransportError(
                        "RATE_LIMITED", f"Controller returned HTTP {resp.status_code} after retries."
                    )
                    delay = _retry_delay(resp.headers.get("Retry-After"))
            except requests.Timeout:
                error = TransportError("TIMEOUT", "Controller request timed out.")
            except requests.RequestException as exc:
                raise TransportError(
                    "CONNECTION_ERROR", f"Controller connection failed ({type(exc).__name__})."
                ) from exc
            if attempt == retries:
                raise error
            time.sleep(min(delay, max(0.0, self.deadline - time.monotonic())))
        raise TransportError("TRANSPORT_FAILURE", "Request failed.")

    def _read_response(self, resp: Any) -> dict[str, Any]:
        """Check status, then read and parse the body without exceeding the size or time limits."""
        if 300 <= resp.status_code < 400:
            raise TransportError("REDIRECT_FORBIDDEN", "HTTP redirects are forbidden on controller endpoints.")
        if resp.status_code in (401, 403):
            raise TransportError(
                "UNAUTHORIZED",
                f"Controller rejected credentials (HTTP {resp.status_code}).",
                status=resp.status_code,
            )
        if resp.status_code >= 500:
            raise TransportError("SERVER_ERROR", f"Controller returned HTTP {resp.status_code}.")
        if resp.status_code == 400:
            raise TransportError("BAD_REQUEST", "Controller did not understand the request (HTTP 400).")
        if resp.status_code != 200:
            raise TransportError("HTTP_ERROR", f"Controller returned unexpected HTTP {resp.status_code}.")
        body = bytearray()
        for chunk in resp.iter_content(chunk_size=64 * 1024):
            body.extend(chunk)
            if len(body) > MAX_PAGE_BYTES:
                raise TransportError("PAGE_TOO_LARGE", "Response exceeds 16 MiB bound.")
            if time.monotonic() > self.deadline:
                raise TransportError("DEADLINE_EXCEEDED", "Collection exceeded 15-minute wall-clock deadline.")
        try:
            data = json.loads(bytes(body))
        except ValueError as exc:
            raise TransportError("MALFORMED_JSON", "Controller returned malformed JSON.") from exc
        if not isinstance(data, dict):
            raise TransportError("MALFORMED_RESPONSE", "Controller returned an unexpected JSON document.")
        return data


class ApicHttpsTransport(BoundedHttpsTransport):
    """APIC class-query client."""

    # Username that only worked as a local account, so later logins skip the default domain.
    _local_username = ""

    def _login(self, integration: Any, credentials: TransportCredentials) -> None:
        """Log in with ``aaaLogin``, or use a configured bearer token.

        APIC checks a plain username only against its default login domain, such as TACACS+. When that
        returns 401, the login is tried once more as a local account. A username that names its own
        login domain (``apic:<domain>``) is used as is.
        """
        del integration
        if credentials.token:
            self._session.headers["Authorization"] = f"Bearer {credentials.token}"
            return
        username = credentials.username
        if username != self._local_username:
            try:
                self._send_login(username, credentials.password)
                return
            except TransportError as exc:
                if exc.status != 401 or "\\" in username:
                    raise
        try:
            self._send_login(f"apic:{self._local_domain()}\\{username}", credentials.password)
        except TransportError as exc:
            if exc.status != 401:
                raise
            raise TransportError(
                "UNAUTHORIZED",
                "APIC rejected the credentials in its default login domain and as a local account (HTTP 401).",
                status=401,
            ) from exc
        self._local_username = username

    def _local_domain(self) -> str:
        """Return the login domain for local accounts, from the list APIC shows on its login page."""
        try:
            rows = self._request_json("GET", "/api/aaaListDomains.json").get("imdata")
        except TransportError:
            return APIC_FALLBACK_DOMAIN
        names = [str(row.get("name") or "") for row in rows or [] if isinstance(row, dict)]
        return next((name for name in names if name.casefold() == "local"), APIC_FALLBACK_DOMAIN)

    def _send_login(self, name: str, password: str) -> None:
        """Send one ``aaaLogin`` request."""
        payload = {"aaaUser": {"attributes": {"name": name, "pwd": password}}}
        self._request_json("POST", "/api/aaaLogin.json", payload=payload)

    def _logout(self) -> None:
        """End the APIC session."""
        payload = {"aaaUser": {"attributes": {"name": self._credentials.username}}}
        self._request_json("POST", "/api/aaaLogout.json", payload=payload)

    def _read_identity(self) -> dict[str, Any]:
        """Read the fabric domain, fabric ID and release of an APIC. Switches report a release of their own."""
        condition = quote('eq(topSystem.role,"controller")')
        data = self._request_json(
            "GET", f"/api/class/topSystem.json?query-target-filter={condition}&page=0&page-size=1"
        )
        imdata = data.get("imdata") or [{}]
        first = imdata[0] if isinstance(imdata, list) and isinstance(imdata[0], dict) else {}
        attrs = (first.get("topSystem") or {}).get("attributes") or {}
        fabric_id = str(attrs.get("fabricId") or "")
        return {
            "identity": str(attrs.get("fabricDomain") or ""),
            "version": str(attrs.get("version") or ""),
            "fabric_id": (int(fabric_id) or None) if fabric_id.isdecimal() else None,
        }

    def fetch_dataset_pages(
        self,
        dataset: str,
        *,
        scope_filter: str = "",
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """Read every APIC class in ``dataset``, optionally limited to one tenant subtree."""
        adapter = get_adapter(AdapterProfileChoices.APIC_6_1)
        resolve_datasets(adapter, [], [dataset])
        tenant = validate_scope(adapter, [dataset], scope_filter or "all")
        pages: list[dict[str, Any]] = []
        for cls_name in APIC_DATASET_CLASSES[dataset]:
            if cls_name in OPT_IN_APIC_CLASSES or cls_name in self.unsupported_classes:
                continue
            try:
                pages.extend(self._fetch_class(cls_name, tenant, page_size))
            except TransportError as exc:
                # A release that lacks a class rejects the request. The rest of the snapshot is still complete.
                if exc.code != "BAD_REQUEST" or cls_name not in OPTIONAL_APIC_CLASSES:
                    raise
                self.unsupported_classes |= {cls_name}
        return pages

    def read_objects(self, dns: list[str]) -> dict[str, dict[str, str] | None]:
        """Read the current attributes of specific objects.

        Args:
            dns: Managed object DNs.

        Returns:
            Attributes by DN, with ``None`` for objects that do not exist.
        """
        found: dict[str, dict[str, str] | None] = dict.fromkeys(dns)
        by_class: dict[tuple[str, str], list[str]] = {}
        for dn in dns:
            tenant = dn.split("/", 2)[1].removeprefix("tn-") if dn.startswith("uni/tn-") else ""
            by_class.setdefault((tenant, class_of(dn) if tenant else ""), []).append(dn)
        for (tenant, cls_name), wanted in by_class.items():
            if cls_name and len(wanted) > MAX_SINGLE_READS:
                pages = self._fetch_class(cls_name, tenant, DEFAULT_PAGE_SIZE)
                rows = [row for page in pages for row in page["imdata"]]
            else:
                rows = [row for dn in wanted for row in self._read_mo(dn)]
            for row in rows:
                attributes = next(iter(row.values())).get("attributes", {})
                if attributes.get("dn") in found:
                    found[attributes["dn"]] = attributes
        return found

    def read_tree(self, dn: str) -> dict[str, Any] | None:
        """Read the configuration of an object and everything below it.

        Args:
            dn: Managed object DN.

        Returns:
            Nested APIC document, or ``None`` when the object does not exist.
        """
        rows = self._read_mo(dn, "rsp-subtree=full&rsp-prop-include=config-only")
        return rows[0] if rows else None

    def read_related(self, dn: str, query: str) -> list[dict[str, Any]]:
        """Run a read-only query below one object, such as faults or learned endpoints.

        Args:
            dn: Managed object DN.
            query: APIC query options.

        Returns:
            Returned objects.
        """
        return self._read_mo(dn, query)

    def _read_mo(self, dn: str, query: str = "") -> list[dict[str, Any]]:
        """Read one managed object."""
        self._connect()
        self._refresh_session()
        path = f"/api/node/mo/{quote(dn, safe='/[]-:._,=@')}.json"
        body = self._request_json("GET", f"{path}?{query}" if query else path)
        rows = body.get("imdata")
        if not isinstance(rows, list):
            raise TransportError("MALFORMED_RESPONSE", "APIC response is missing imdata.")
        return rows

    def read_audit_log(self, since: str, until: str = "", *, limit: int = MAX_AUDIT_RECORDS) -> list[dict[str, str]]:
        """Read who changed what, newest first.

        Args:
            since: Earliest time, in ISO format with a UTC offset.
            until: Latest time; blank reads up to now.
            limit: Most records to return.

        Returns:
            ``aaaModLR`` attributes.
        """
        condition = f'gt(aaaModLR.created,"{since}")'
        if until:
            condition = f'and({condition},lt(aaaModLR.created,"{until}"))'
        records: list[dict[str, str]] = []
        for page_index in range(MAX_PAGES_PER_PARTITION):
            self._connect()
            self._refresh_session()
            body = self._request_json(
                "GET",
                f"/api/class/aaaModLR.json?query-target-filter={quote(condition)}"
                f"&order-by=aaaModLR.created|desc&page={page_index}&page-size={DEFAULT_PAGE_SIZE}",
            )
            rows = body.get("imdata")
            if not isinstance(rows, list):
                raise TransportError("MALFORMED_RESPONSE", "APIC response is missing imdata.")
            records.extend(row["aaaModLR"]["attributes"] for row in rows if "aaaModLR" in row)
            if len(rows) < DEFAULT_PAGE_SIZE or len(records) >= limit:
                break
        return records[:limit]

    def _fetch_class(self, cls_name: str, tenant: str, page_size: int) -> list[dict[str, Any]]:
        """Read all pages of one class and confirm the result is complete."""
        if tenant:
            base = f"/api/mo/uni/tn-{tenant}.json?query-target=subtree&target-subtree-class={cls_name}&"
        else:
            base = f"/api/class/{cls_name}.json?"
        pages: list[dict[str, Any]] = []
        received = 0
        for page_index in range(MAX_PAGES_PER_PARTITION):
            self._connect()
            self._refresh_session()
            body = self._request_json(
                "GET", f"{base}page={page_index}&page-size={page_size}&order-by={cls_name}.dn|asc"
            )
            imdata = body.get("imdata")
            if not isinstance(imdata, list) or "totalCount" not in body:
                raise TransportError(
                    "MALFORMED_RESPONSE", f"APIC response for '{cls_name}' is missing imdata or totalCount."
                )
            pages.append(body)
            received += len(imdata)
            if not imdata or received >= _parse_total(body["totalCount"]):
                return validate_pages(pages, cls_name)
        raise TransportError("PAGE_LIMIT_EXCEEDED", f"'{cls_name}' exceeds {MAX_PAGES_PER_PARTITION} pages.")


class ChangeRejectedError(TransportError):
    """Raised when APIC refuses a request. APIC applies nothing from a refused request."""


class ApicWriteTransport(ApicHttpsTransport):
    """APIC client that can also change configuration. Only the deployment job creates one."""

    def send(self, path: str, body: dict[str, Any]) -> None:
        """Send one all-or-nothing configuration request. It is never retried.

        Args:
            path: Managed object path.
            body: Nested APIC document.

        Raises:
            ChangeRejectedError: When APIC refused the request.
            TransportError: When the outcome is unknown.
        """
        self._connect()
        self._refresh_session()
        self._request_json("POST", path, payload=body)

    def _read_response(self, resp: Any) -> dict[str, Any]:
        """Turn a refusal into an error that carries APIC's own explanation."""
        if resp.status_code == 400:
            text = ""
            try:
                error = json.loads(resp.raw.read(MAX_ERROR_BYTES, decode_content=True))["imdata"][0]["error"]
                text = str(error["attributes"]["text"])
            except (ValueError, KeyError, IndexError, TypeError):
                pass
            raise ChangeRejectedError("REJECTED", redact_text(text) or "APIC refused the request without a reason.")
        return super()._read_response(resp)


class NexusDashboardHttpsTransport(BoundedHttpsTransport):
    """Client for NDO 4.4 and Unified Nexus Dashboard 4.2, which share the Nexus Dashboard login."""

    def __init__(self, integrations: list[Any], *, expected_identity: str = "", adapter_profile: str) -> None:
        """Initialize with the resource paths for the selected product."""
        super().__init__(integrations, expected_identity=expected_identity)
        self._adapter = get_adapter(adapter_profile)
        self._paths = (
            NDO_OPENAPI_OPERATIONS if adapter_profile == AdapterProfileChoices.NDO_4_4 else ND_4_2_OPENAPI_OPERATIONS
        )

    def _login(self, integration: Any, credentials: TransportCredentials) -> None:
        """Log in to Nexus Dashboard. ``extra_config.login_domain`` overrides the default login domain."""
        token = credentials.token
        if not token:
            extra = getattr(integration, "extra_config", None) or {}
            payload = {
                "userName": credentials.username,
                "userPasswd": credentials.password,
                "domain": str(extra.get("login_domain") or "DefaultAuth"),
            }
            data = self._request_json("POST", "/login", payload=payload)
            token = str(data.get("token") or data.get("jwttoken") or "")
            if not token:
                raise TransportError("UNAUTHORIZED", "Nexus Dashboard login did not return a session token.")
        self._session.headers["Authorization"] = f"Bearer {token}"
        self._session.headers["Cookie"] = f"AuthCookie={token}"

    def _logout(self) -> None:
        """End the Nexus Dashboard session."""
        self._request_json("POST", "/logout")

    def _read_identity(self) -> dict[str, Any]:
        """Read the product version. Neither API reports a cluster identity here."""
        data = self._request_json("GET", self._paths["version"])
        version = data.get("version") or ".".join(
            str(data[part]) for part in ("major", "minor", "maintenance") if part in data
        )
        return {"identity": "", "version": str(version or "")}

    def fetch_dataset_pages(
        self,
        dataset: str,
        *,
        scope_filter: str = "",
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """Read one resource collection. These endpoints return the whole collection in one document."""
        del page_size
        resolve_datasets(self._adapter, [], [dataset])
        validate_scope(self._adapter, [dataset], scope_filter or "all")
        self._connect()
        self._refresh_session()
        body = self._request_json("GET", self._paths[dataset])
        if not isinstance(body.get(dataset), list):
            raise TransportError("MALFORMED_RESPONSE", f"{self._adapter.product} response is missing '{dataset}'.")
        counts = ((body.get("meta") or {}).get("counts") or {}) if isinstance(body.get("meta"), dict) else {}
        if counts.get("remaining"):
            raise TransportError("INCOMPLETE_RESULT", f"{self._adapter.product} returned only part of '{dataset}'.")
        return [body]


def _tls_verification(integration: Any) -> bool | str:
    """Return the ``requests`` verify argument for an integration.

    Certificate checks can be turned off only while Nautobot runs in ``DEBUG`` mode, because
    controller credentials are sent over this connection.
    """
    if not getattr(integration, "verify_ssl", True):
        if settings.DEBUG:
            return False
        raise TransportError(
            "TLS_VERIFICATION_REQUIRED",
            "This ExternalIntegration disables certificate verification. Set its CA file path instead.",
        )
    return getattr(integration, "ca_file_path", "") or True


def build_source_transport(source: Any) -> BoundedHttpsTransport:
    """Build the live transport that matches a Source's controller profile.

    Args:
        source: ``Source`` instance with a primary integration and optional HA peers.

    Returns:
        Transport for APIC, NDO or Unified Nexus Dashboard.
    """
    integrations = [i for i in [source.primary_integration, *source.peer_integrations.all()] if i is not None]
    if source.adapter_profile in AdapterProfileChoices.APIC_PROFILES:
        return ApicHttpsTransport(integrations, expected_identity=source.expected_remote_identity)
    return NexusDashboardHttpsTransport(
        integrations,
        expected_identity=source.expected_remote_identity,
        adapter_profile=source.adapter_profile,
    )


def build_deploy_transport(source: Any) -> ApicWriteTransport:
    """Build the client that may change a fabric, using the source's separate write account.

    Args:
        source: APIC ``Source`` with a deployment integration.

    Returns:
        Write-capable APIC client.
    """
    if source.deploy_integration is None:
        raise TransportError("DEPLOY_NOT_CONFIGURED", "This fabric has no deployment integration.")
    return ApicWriteTransport([source.deploy_integration], expected_identity=source.expected_remote_identity)
