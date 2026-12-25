"""Pure-Python vendor adapter base protocol and redaction helpers (zero ORM or HTTP imports)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from nautobot_aci_models.intent.canonical import sha256_canonical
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


def is_sensitive_key(name: str) -> bool:
    """Return True for attribute names whose values are secret.

    Args:
        name: Attribute name.

    Returns:
        True when the value must not be stored or shown.
    """
    # APIC keeps the SNMP community of a trap destination in "secName".
    return name.lower() == "secname" or (bool(_SENSITIVE_KEY_RE.search(name)) and name.lower() != "ownerkey")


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
    # Attributes that the controller generates. A new value is not a configuration change.
    fact_names: frozenset[str] = frozenset()

    @property
    def external_key_digest(self) -> str:
        """Return SHA-256 digest of the external key."""
        return sha256_canonical(self.external_key)

    @property
    def content_digest(self) -> str:
        """Return SHA-256 digest of the configured fields."""
        return sha256_canonical({k: v for k, v in self.normalized_fields.items() if k not in self.fact_names})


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
    # Identifiers and hardware facts that the controller generates. Stored on discovered records, never compared.
    facts: dict[str, Any] = field(default_factory=dict)
    # True when people own the record, so discovery may only complete its blank fields.
    fill_blank: bool = False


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


class BaseVendorAdapter:
    """Abstract pure-Python adapter that turns controller responses into comparable records."""

    profile_id: str = ""
    product: str = ""
    datasets: tuple[str, ...] = ()
    default_datasets: tuple[str, ...] = ()
    # Datasets that can be limited to one tenant with scope ``tenant:<name>``.
    tenant_scoped_datasets: frozenset[str] = frozenset()
    # Intent record type -> datasets that must all be read before its absence means anything.
    record_type_datasets: dict[str, frozenset[str]] = {}
    # (record type, field) -> value the controller reports when the field is not configured.
    vendor_defaults: dict[tuple[str, str], Any] = {}
    # Intent record type -> classes without which its absence means nothing.
    record_type_classes: dict[str, frozenset[str]] = {}

    def build_records(
        self,
        root_key: list[Any],
        observations: Iterable[tuple[str, str, dict[str, Any]]],
        *,
        known_vpc_pairs: dict[tuple[int, int], int] | None = None,
        collected_classes: Iterable[str] | None = None,
    ) -> RecordSet:
        """Translate a whole snapshot into comparable intent records.

        Args:
            root_key: Document root key.
            observations: ``(vendor class, external key, attributes)`` for every collected object.
            known_vpc_pairs: Leaf pairs with a protection group in Nautobot, mapped to its group ID.
            collected_classes: Classes that were read completely, so a missing object is known to be absent.

        Returns:
            Records, contributions and findings; empty when the adapter has no mapping.
        """
        del root_key, observations, known_vpc_pairs, collected_classes
        return RecordSet()

    def expected_classes(self, datasets: Iterable[str], scope_key: str = "all") -> list[str]:
        """Return the object classes that a complete read of ``datasets`` covers."""
        del datasets, scope_key
        return []

    def decode(
        self,
        root_key: list[Any],
        raw_payload: dict[str, Any],
    ) -> tuple[list[DecodedObservation], list[FindingItem]]:
        """Decode raw controller response JSON into normalized observations and findings."""
        raise NotImplementedError
