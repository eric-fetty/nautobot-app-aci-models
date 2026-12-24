"""Pure-Python vendor adapter base protocol and redaction helpers (zero ORM or HTTP imports)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from nautobot_aci_models.intent.canonical import canonical_json_bytes, sha256_canonical
from nautobot_aci_models.intent.codes import FindingItem

_SENSITIVE_KEY_RE = re.compile(
    r"(pass(word|phrase)?|secret|token|cookie|authorization|set-cookie|private[_-]?key|psk|auth[_-]?key|pwd|apikey|api[_-]?key|community|key)",
    re.IGNORECASE,
)

_SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"(APIC-cookie=)[^;\s]+", re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE),
    re.compile(r"(Basic\s+)[A-Za-z0-9+/=]+", re.IGNORECASE),
    re.compile(r'("pwd"\s*:\s*")[^"]+(")', re.IGNORECASE),
    re.compile(r'("password"\s*:\s*")[^"]+(")', re.IGNORECASE),
    re.compile(r'("token"\s*:\s*")[^"]+(")', re.IGNORECASE),
)

REDACTED_PLACEHOLDER = "[REDACTED]"


def redact_text(text: str, extra_sentinels: tuple[str, ...] = ()) -> str:
    """Redact credentials, cookies, tokens, and optional sentinel values from text.

    Args:
        text: Input string.
        extra_sentinels: Optional secret substrings to strip if known at runtime.

    Returns:
        Redacted string safe for logs, findings, and API responses.
    """
    if not text:
        return ""
    out = text
    for pattern in _SENSITIVE_VALUE_PATTERNS:
        out = pattern.sub(
            lambda m: f"{m.group(1)}{REDACTED_PLACEHOLDER}{m.group(2) if m.lastindex and m.lastindex >= 2 else ''}", out
        )
    for sentinel in extra_sentinels:
        if sentinel and len(sentinel) >= 4:
            out = out.replace(sentinel, REDACTED_PLACEHOLDER)
    return out


def redact_structure(data: Any, extra_sentinels: tuple[str, ...] = ()) -> Any:
    """Recursively redact sensitive keys and token patterns from nested JSON structures.

    Args:
        data: Arbitrary JSON-like object.
        extra_sentinels: Optional secret values to scrub.

    Returns:
        Sanitized copy safe for persistence and export.
    """
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if _SENSITIVE_KEY_RE.search(key_str) and key_str.lower() not in (
                "key",
                "root_key",
                "record_key",
                "external_key",
                "path_key",
                "scope_key",
                "relative_key",
                "local_key",
                "selector_key",
                "cluster_key",
                "network_key",
                "key_digest",
                "canonical_key",
                "public_key_id",
            ):
                sanitized[key_str] = REDACTED_PLACEHOLDER
            else:
                sanitized[key_str] = redact_structure(v, extra_sentinels=extra_sentinels)
        return sanitized
    if isinstance(data, list):
        return [redact_structure(item, extra_sentinels=extra_sentinels) for item in data]
    if isinstance(data, str):
        return redact_text(data, extra_sentinels=extra_sentinels)
    return data


@dataclass(frozen=True)
class DecodedObservation:
    """Normalized vendor observation produced by a pure adapter decoder."""

    vendor_class: str
    external_key: str
    parent_key: str
    normalized_fields: dict[str, Any]
    resolved_intent_key: list[Any] | None = None
    is_unknown_class: bool = False

    @property
    def external_key_digest(self) -> str:
        """Return SHA-256 digest of the external key."""
        return sha256_canonical(self.external_key)

    @property
    def content_digest(self) -> str:
        """Return SHA-256 digest of the normalized fields."""
        return sha256_canonical(self.normalized_fields)


@dataclass(frozen=True)
class IntentRecord:
    """Intent fields and references proven by one or more controller objects."""

    key: list[Any]
    fields: dict[str, Any]
    refs: dict[str, Any]
    external_key: str
    vendor_class: str
    # True when the controller only mentions the object, so the values here are stand-ins.
    is_placeholder: bool = False


@dataclass(frozen=True)
class RecordSet:
    """Every intent record described by one controller snapshot."""

    # Canonical key bytes -> record.
    records: dict[bytes, IntentRecord] = field(default_factory=dict)
    # (vendor class, external key) -> canonical key bytes of the record that object describes.
    contributions: dict[tuple[str, str], bytes] = field(default_factory=dict)
    # Canonical key bytes -> why a record cannot be created from what the controller reported.
    incomplete: dict[bytes, str] = field(default_factory=dict)
    # Controller configuration problems that affect what can be imported.
    findings: list[FindingItem] = field(default_factory=list)


@dataclass(frozen=True)
class VendorOperation:
    """One reviewable, allowlisted vendor operation inside a rendered plan artifact."""

    op_key: str
    depends_on: tuple[str, ...]
    method: str
    path: str
    body: dict[str, Any]
    affected_sites: tuple[str, ...]
    before_digest: str
    expected_result: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Serialize to canonical plan operation dict."""
        return {
            "key": self.op_key,
            "depends_on": list(self.depends_on),
            "method": self.method,
            "path": self.path,
            "body": self.body,
            "affected_sites": list(self.affected_sites),
            "before_digest": self.before_digest,
            "expected_result": self.expected_result,
        }


@dataclass
class RenderResult:
    """Output of a pure vendor renderer."""

    artifact: dict[str, Any] | None
    findings: list[FindingItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_blocking_findings(self) -> bool:
        """Return True when any finding blocks deployable output."""
        return any(f.is_blocking for f in self.findings)


class BaseVendorAdapter:
    """Abstract pure-Python adapter protocol for decode/normalize/validate/diff/render/compare."""

    profile_id: str = ""
    product: str = ""
    schema_name: str = ""
    datasets: tuple[str, ...] = ()
    default_datasets: tuple[str, ...] = ()
    # Datasets that can be limited to one tenant with scope ``tenant:<name>``.
    tenant_scoped_datasets: frozenset[str] = frozenset()
    # Intent record type -> datasets that must all be read before its absence means anything.
    record_type_datasets: dict[str, frozenset[str]] = {}
    # (record type, field) -> value the controller reports when the field is not configured.
    vendor_defaults: dict[tuple[str, str], Any] = {}

    def build_records(
        self,
        root_key: list[Any],
        observations: Iterable[tuple[str, str, dict[str, Any]]],
        *,
        known_vpc_pairs: dict[tuple[int, int], int] | None = None,
    ) -> RecordSet:
        """Translate a whole snapshot into comparable intent records.

        Args:
            root_key: Document root key.
            observations: ``(vendor class, external key, attributes)`` for every collected object.
            known_vpc_pairs: Leaf pairs with a protection group in Nautobot, mapped to its group ID.

        Returns:
            Records, contributions and findings; empty when the adapter has no mapping.
        """
        del root_key, observations, known_vpc_pairs
        return RecordSet()

    def decode(
        self,
        root_key: list[Any],
        raw_payload: dict[str, Any],
    ) -> tuple[list[DecodedObservation], list[FindingItem]]:
        """Decode raw controller response JSON into normalized observations and findings."""
        raise NotImplementedError

    def render(
        self,
        root_key: list[Any],
        records: list[dict[str, Any]],
        *,
        baseline_observations: dict[str, dict[str, Any]] | None = None,
        orchestrated_keys: set[bytes] | None = None,
    ) -> RenderResult:
        """Render allowlisted reviewable vendor operations from validated intent records."""
        raise NotImplementedError

    def compare_readback(
        self,
        expected_operations: list[dict[str, Any]],
        observed_by_path: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Independently compare rendered operations against normalized read-back observations.

        Args:
            expected_operations: Operations from a rendered vendor plan artifact.
            observed_by_path: Normalized observations indexed by relative DN or resource path.

        Returns:
            List of per-operation verification results (``verified`` / ``drifted`` / ``missing``).
        """
        results: list[dict[str, Any]] = []
        for op in expected_operations:
            target = op["path"]
            expected = op.get("expected_result", {})
            observed = observed_by_path.get(target)
            if observed is None:
                results.append(
                    {"key": op["key"], "path": target, "status": "missing", "expected": expected, "observed": None}
                )
            elif canonical_json_bytes(observed) == canonical_json_bytes(expected):
                results.append({"key": op["key"], "path": target, "status": "verified"})
            else:
                results.append(
                    {"key": op["key"], "path": target, "status": "drifted", "expected": expected, "observed": observed}
                )
        return results
