"""Canonical JSON codec, IP/CIDR normalization, and SHA-256 digest helpers (zero ORM imports)."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from typing import Any

from django.utils.text import slugify

MAX_INTERACTIVE_BYTES = 10 * 1024 * 1024  # 10 MiB
MAX_INTERACTIVE_RECORDS = 10_000
MAX_JSON_DEPTH = 64
MAX_NAME_LENGTH = 255

_MAX_SLUG_LENGTH = 63
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


class CanonicalCodecError(ValueError):
    """Raised when input violates strict JSON, key, or canonicalization rules."""


def validate_slug_key(value: str, field_name: str = "key") -> str:
    """Validate an immutable lowercase ASCII slug key (for Fabric or Orchestrator).

    Args:
        value: Candidate slug string.
        field_name: Name of the field for error reporting.

    Returns:
        Validated lowercase ASCII slug.
    """
    if not isinstance(value, str) or not _SLUG_RE.match(value):
        raise CanonicalCodecError(
            f"{field_name} must be lowercase ASCII alphanumeric with '-' or '_', starting with [a-z0-9], max 63 chars."
        )
    return value


def make_slug_key(text: str, suffix: str = "") -> str:
    """Return a slug key for a display name, using the same rules as Nautobot's own slugs.

    Args:
        text: Name to convert, such as ``East DC 1.0``.
        suffix: Text to end the key with, which the name makes room for.

    Returns:
        Key that ``validate_slug_key`` accepts, or an empty string when the name has no usable characters.
    """
    slug = slugify(text.replace(".", "-"))[: _MAX_SLUG_LENGTH - len(suffix)].strip("-_")
    return f"{slug}{suffix}" if slug else ""


def validate_aci_name(value: str, field_name: str = "name", allow_empty: bool = False) -> str:
    """Validate a trimmed, case-sensitive ACI name without control characters.

    Args:
        value: Candidate string.
        field_name: Field label for error reporting.
        allow_empty: Whether an empty string is allowed.

    Returns:
        Trimmed, validated name string preserving original case.
    """
    if not isinstance(value, str):
        raise CanonicalCodecError(f"{field_name} must be a string.")
    trimmed = value.strip()
    if trimmed != value:
        raise CanonicalCodecError(f"{field_name} must not have leading or trailing whitespace.")
    if not trimmed and not allow_empty:
        raise CanonicalCodecError(f"{field_name} must be non-empty.")
    if len(trimmed) > MAX_NAME_LENGTH:
        raise CanonicalCodecError(f"{field_name} exceeds maximum length of {MAX_NAME_LENGTH} characters.")
    if _CONTROL_CHAR_RE.search(trimmed):
        raise CanonicalCodecError(f"{field_name} must not contain control characters.")
    return trimmed


def normalize_ip_interface(value: str) -> str:
    """Normalize an IPv4 or IPv6 interface address with prefix length, preserving host bits.

    Never coerces a gateway address (e.g. ``192.0.2.1/24``) into a network prefix.

    Args:
        value: IP interface string such as ``192.0.2.1/24`` or ``2001:db8:0001::1/64``.

    Returns:
        Canonical IP interface string with compressed IPv6 representation and original host bits.
    """
    if not isinstance(value, str) or "/" not in value:
        raise CanonicalCodecError("IP interface must include a prefix length (e.g. 192.0.2.1/24).")
    try:
        iface = ipaddress.ip_interface(value.strip())
    except ValueError as exc:
        raise CanonicalCodecError(f"Invalid IP interface '{value}': {exc}") from exc
    return str(iface)


def normalize_strict_prefix(value: str) -> str:
    """Normalize a strict IPv4 or IPv6 network CIDR prefix (host bits must be zero).

    Args:
        value: Network CIDR string such as ``10.1.0.0/16`` or ``2001:db8:1::/64``.

    Returns:
        Canonical compressed strict CIDR string.
    """
    if not isinstance(value, str) or "/" not in value:
        raise CanonicalCodecError("Prefix must be a strict CIDR network (e.g. 10.1.0.0/16).")
    try:
        net = ipaddress.ip_network(value.strip(), strict=True)
    except ValueError as exc:
        raise CanonicalCodecError(f"Invalid strict network prefix '{value}': {exc}") from exc
    return str(net)


def normalize_ip_address(value: str) -> str:
    """Normalize a bare IPv4 or IPv6 address (no prefix length).

    Args:
        value: Bare IP address string.

    Returns:
        Canonical compressed IP address string.
    """
    if not isinstance(value, str) or "/" in value:
        raise CanonicalCodecError("IP address must not include a prefix length.")
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError as exc:
        raise CanonicalCodecError(f"Invalid IP address '{value}': {exc}") from exc
    return str(addr)


def normalize_mac_address(value: str) -> str:
    """Normalize a MAC address into lowercase colon-delimited canonical form.

    Args:
        value: MAC address in colon, hyphen, or Cisco dotted format.

    Returns:
        Canonical ``aa:bb:cc:dd:ee:ff`` string.
    """
    if not isinstance(value, str):
        raise CanonicalCodecError("MAC address must be a string.")
    cleaned = re.sub(r"[:\-.]", "", value.strip()).lower()
    if len(cleaned) != 12 or not re.fullmatch(r"[0-9a-f]{12}", cleaned):
        raise CanonicalCodecError(f"Invalid MAC address '{value}'.")
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def _check_depth_and_types(obj: Any, depth: int = 0) -> None:
    """Enforce maximum JSON nesting depth and reject floats.

    Args:
        obj: Parsed JSON structure.
        depth: Current recursion depth.
    """
    if depth > MAX_JSON_DEPTH:
        raise CanonicalCodecError(f"JSON nesting exceeds maximum depth of {MAX_JSON_DEPTH}.")
    if isinstance(obj, float):
        raise CanonicalCodecError("Floating-point numbers are not permitted in canonical ACI intent documents.")
    if isinstance(obj, dict):
        for key, val in obj.items():
            if not isinstance(key, str):
                raise CanonicalCodecError("JSON object keys must be strings.")
            _check_depth_and_types(val, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _check_depth_and_types(item, depth + 1)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Object pairs hook that raises on duplicate JSON keys.

    Args:
        pairs: List of key-value pairs from ``json.loads``.

    Returns:
        Constructed dictionary.
    """
    result: dict[str, Any] = {}
    for key, val in pairs:
        if key in result:
            raise CanonicalCodecError(f"Duplicate JSON object key '{key}'.")
        result[key] = val
    return result


def _reject_constant(token: str) -> Any:
    """Reject non-standard JSON constants (NaN, Infinity, -Infinity).

    Args:
        token: Token string.

    Returns:
        Never returns; always raises ``CanonicalCodecError``.
    """
    raise CanonicalCodecError(f"Non-standard JSON constant '{token}' is not permitted.")


def parse_strict_json(raw: bytes | str, max_bytes: int = MAX_INTERACTIVE_BYTES) -> Any:
    """Parse UTF-8 strict JSON without duplicate keys, floats, NaN, or excessive depth.

    Args:
        raw: UTF-8 bytes or string.
        max_bytes: Maximum allowed payload byte length.

    Returns:
        Parsed JSON object.
    """
    if isinstance(raw, str):
        raw_bytes = raw.encode("utf-8")
    elif isinstance(raw, (bytes, bytearray)):
        raw_bytes = bytes(raw)
    else:
        raise CanonicalCodecError("Input payload must be UTF-8 bytes or str.")

    if len(raw_bytes) > max_bytes:
        raise CanonicalCodecError(f"Payload exceeds maximum allowed size of {max_bytes} bytes.")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise CanonicalCodecError("UTF-8 BOM is not permitted in canonical JSON.")

    try:
        text = raw_bytes.decode("utf-8")
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except UnicodeDecodeError as exc:
        raise CanonicalCodecError(f"Invalid UTF-8 encoding: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CanonicalCodecError(f"Malformed JSON: {exc}") from exc

    _check_depth_and_types(parsed)
    return parsed


def canonical_json_bytes(value: Any) -> bytes:
    """Encode a Python structure into canonical compact UTF-8 JSON bytes.

    Sorted keys, compact separators ``(",", ":")``, UTF-8 without BOM or trailing
    newline, rejecting floats and NaN/Infinity.

    Args:
        value: JSON-serializable Python value.

    Returns:
        Canonical UTF-8 bytes.
    """
    _check_depth_and_types(value)
    text = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return text.encode("utf-8")


def canonical_json_str(value: Any) -> str:
    """Return canonical compact JSON as a string.

    Args:
        value: JSON-serializable Python value.

    Returns:
        Canonical compact JSON string.
    """
    return canonical_json_bytes(value).decode("utf-8")


def sha256_canonical(value: Any) -> str:
    """Compute a lowercase hex SHA-256 digest over canonical JSON bytes.

    Args:
        value: JSON-serializable Python value.

    Returns:
        64-character lowercase hex SHA-256 digest.
    """
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def sort_canonical_set(items: list[Any]) -> list[Any]:
    """Deduplicate and sort a set of JSON values by their canonical JSON bytes.

    Args:
        items: Sequence of JSON-serializable items.

    Returns:
        Deduplicated list sorted deterministically by canonical UTF-8 bytes.
    """
    by_bytes: dict[bytes, Any] = {}
    for item in items:
        key_bytes = canonical_json_bytes(item)
        if key_bytes not in by_bytes:
            by_bytes[key_bytes] = item
    return [by_bytes[k] for k in sorted(by_bytes)]


def compute_key_digest(parts: list[Any]) -> str:
    """Compute a case-sensitive SHA-256 uniqueness digest for database key constraints.

    Used alongside storing the canonical key JSON bytes so MySQL case-insensitive
    collations cannot collapse distinct case-sensitive ACI names.

    Args:
        parts: Ordered list of canonical key parts.

    Returns:
        64-character hex SHA-256 digest.
    """
    return sha256_canonical(parts)
