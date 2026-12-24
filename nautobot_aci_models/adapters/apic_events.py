"""Turn what an APIC reports about configuration changes into plain sentences (zero ORM imports)."""

from __future__ import annotations

import re
from typing import Any

from nautobot_aci_models.adapters.apic_deploy import class_of
from nautobot_aci_models.adapters.apic_mapping import APIC_ATTRIBUTE_MAPS, APIC_FLAG_MAPS, decode_attributes
from nautobot_aci_models.adapters.apic_records import domain_key, locate
from nautobot_aci_models.adapters.base import is_sensitive_key
from nautobot_aci_models.intent.canonical import CanonicalCodecError
from nautobot_aci_models.intent.describe import describe_port, record_label, record_name, record_scope, sentence
from nautobot_aci_models.intent.paths import split_dn_segments

CREATED, MODIFIED, DELETED = "created", "modified", "deleted"
AUDIT_ACTIONS = {"creation": CREATED, "modification": MODIFIED, "deletion": DELETED}

# Everything a network engineer configures. User preferences, sessions and page counters are left out.
_CONFIGURATION_ROOTS = (
    "uni/tn-",
    "uni/infra/",
    "uni/phys-",
    "uni/vmmp-",
    "uni/l3dom-",
    "uni/l2dom-",
    "uni/fc-",
    "uni/fabric/",
    "uni/controller/",
)
_CHANGED_VALUE = re.compile(r"(\w+) \(Old: (.*?), New: (.*?)\)(?=, \w+ \(Old: |$)", re.DOTALL)
_SET_VALUE = re.compile(r"(\w+):(.*?)(?=, \w+:|$)", re.DOTALL)
_SECRET_NAME = re.compile(r"(/community-).*$", re.DOTALL)
_BOOKKEEPING = frozenset({"annotation", "userdom", "ownerKey", "ownerTag", "uid", "lcOwn", "modTs"})
_ROLE_SEGMENTS = {"rsprov-": ("provide", "provides"), "rscons-": ("consume", "consumes")}
_RELATION_FIELDS = {
    "rsbd": ("bridge_domain", "tnFvBDName", "bridge domain"),
    "rsctx": ("context", "tnFvCtxName", "VRF"),
}


def is_configuration(dn: str) -> bool:
    """Return True for objects that a network engineer configures.

    Args:
        dn: Managed object DN.

    Returns:
        False for user preferences, sessions and other housekeeping.
    """
    return dn.startswith(_CONFIGURATION_ROOTS)


def hide_secrets(dn: str, text: str, rows: list[dict[str, str]]) -> tuple[str, str, list[dict[str, str]]]:
    """Remove secrets that APIC puts in names and values, such as SNMP community strings.

    Args:
        dn: Managed object DN.
        text: APIC's own description.
        rows: Rows from :func:`parse_change_set`.

    Returns:
        The same values, safe to store.
    """
    hidden = _SECRET_NAME.sub(r"\1[REDACTED]", dn)
    if hidden != dn:
        return hidden, "SNMP community changed", []
    return dn, text, [row for row in rows if not is_sensitive_key(row["attr"])]


def parse_change_set(action: str, text: str) -> list[dict[str, str]]:
    """Read the values from an audit record.

    Args:
        action: ``created``, ``modified`` or ``deleted``.
        text: ``changeSet`` of an ``aaaModLR`` object.

    Returns:
        Rows with ``attr``, ``old`` and ``new``, without APIC bookkeeping.
    """
    if action == MODIFIED:
        rows = [{"attr": name, "old": old, "new": new} for name, old, new in _CHANGED_VALUE.findall(text)]
    else:
        rows = [{"attr": name, "old": "", "new": value} for name, value in _SET_VALUE.findall(text)]
    return [row for row in rows if row["attr"] not in _BOOKKEEPING]


def is_automatic(dn: str, action: str, rows: list[dict[str, str]]) -> bool:
    """Return True for empty relations and containers that APIC adds or removes by itself.

    Args:
        dn: Managed object DN.
        action: What happened.
        rows: Values from :func:`parse_change_set`.

    Returns:
        True when showing the event would only add noise.
    """
    segment = split_dn_segments(dn)[-1]
    if class_of(dn):
        return False
    if segment in ("any", "eptags", "svcCont"):
        return action != MODIFIED
    is_relation = segment.startswith("rs")
    has_target = any(row["attr"].startswith("tn") or row["attr"] == "tDn" for row in rows)
    return is_relation and action != MODIFIED and not has_target


def locate_record(root: list[Any], dn: str) -> tuple[list[Any] | None, str]:
    """Find the record a configuration object belongs to.

    Args:
        root: Fabric key.
        dn: Managed object DN.

    Returns:
        Record key (or ``None``), and the DN segment below that record when the object is only part of it.
    """
    try:
        if not dn.startswith("uni/tn-"):
            return domain_key(root, dn), ""
        key, rest = locate(root, dn)
    except (CanonicalCodecError, ValueError):
        return None, ""
    if key is None or not rest:
        return key, ""
    return key, rest[0]


_ACRONYMS = frozenset(
    ("arp", "bgp", "dscp", "epg", "id", "igmp", "ip", "mac", "mld", "mtu", "nd", "pim", "qos", "vlan", "vrf")
)


def readable_values(vendor_class: str, rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Add field names and readable values to raw attribute rows.

    Args:
        vendor_class: APIC class, when known.
        rows: Rows with ``attr``, ``old`` and ``new``.

    Returns:
        The rows, each with ``label``, ``before`` and ``after``.
    """
    maps = {item.attr: item.field for item in APIC_ATTRIBUTE_MAPS.get(vendor_class, ("", ()))[1]}
    readable = []
    for row in rows:
        attr = row["attr"]
        if attr in maps:
            field = maps[attr]
            before = decode_attributes(vendor_class, {attr: row["old"]}).get(field)
            after = decode_attributes(vendor_class, {attr: row["new"]}).get(field)
            readable.append({**row, "label": _field_words(field), "before": _words(before), "after": _words(after)})
        elif attr in APIC_FLAG_MAPS.get(vendor_class, {}):
            readable.append({**row, "label": attr, "before": row["old"] or "none", "after": row["new"] or "none"})
        else:
            readable.append({**row, "label": attr, "before": row["old"] or "blank", "after": row["new"] or "blank"})
    return readable


def _field_words(field: str) -> str:
    """Return a field name as words."""
    named = {"encap_vid": "VLAN", "primary_vid": "primary VLAN"}.get(field)
    return named or " ".join(word.upper() if word in _ACRONYMS else word for word in field.split("_"))


def _words(value: Any) -> str:
    """Return a decoded value as words."""
    if value in (None, "", []):
        return "blank"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return ", ".join(value) if isinstance(value, list) else str(value)


def summarize(
    dn: str, action: str, rows: list[dict[str, Any]], key: list[Any] | None, part: str, fallback: str = ""
) -> str:
    """Describe one event in a sentence.

    Args:
        dn: Managed object DN.
        action: What happened.
        rows: Rows from :func:`readable_values`.
        key: Record the object belongs to.
        part: DN segment below that record, when the object is only part of it.
        fallback: APIC's own description, for objects this app does not model.

    Returns:
        Sentence without a final period.
    """
    scope = record_scope(key) if key else ""
    where = f" ({scope})" if scope else ""
    if key is None:
        return sentence(fallback or f"{dn} was {action}")
    for prefix, (_role, verb) in _ROLE_SEGMENTS.items():
        if part.startswith(prefix):
            contract = part.removeprefix(prefix)
            infinitive = verb.removesuffix("s")
            text = (
                f"now {verb}"
                if action == CREATED
                else f"no longer {verb}"
                if action == DELETED
                else f"{infinitive} changed for"
            )
            return f"{sentence(record_label(key))} {text} contract {contract}{where}"
    if part in _RELATION_FIELDS:
        target = next((row for row in rows if row["attr"] == _RELATION_FIELDS[part][1]), None)
        if target:
            noun = _RELATION_FIELDS[part][2]
            return f"{sentence(record_label(key))} moved from {noun} {target['old'] or 'none'} to {target['new'] or 'none'}{where}"
    if part:
        own_scope = f"{record_label(key)}{f', {scope}' if scope else ''}"
        return f"{sentence(fallback or f'{part} {action}')} ({own_scope})"
    if key[0] == "StaticBinding":
        return _port_sentence(key, action, rows, where)
    label = sentence(record_label(key))
    if action == CREATED:
        return f"{label} added{where}"
    if action == DELETED:
        return f"{label} removed{where}"
    if len(rows) == 1:
        return f"{label}: {rows[0]['label']} changed from {rows[0]['before']} to {rows[0]['after']}{where}"
    return f"{label}: {len(rows)} settings changed{where}"


def _port_sentence(key: list[Any], action: str, rows: list[dict[str, Any]], where: str) -> str:
    """Describe a port assignment by its VLAN, the way an engineer would."""
    port = describe_port(key[2][2])
    vlan = next((row for row in rows if row["attr"] == "encap"), None)
    if action == MODIFIED:
        if vlan and len(rows) == 1:
            return f"{sentence(port)}: VLAN changed from {vlan['before']} to {vlan['after']}{where}"
        names = ", ".join(row["label"] for row in rows)
        return f"{sentence(port)}: {names} changed{where}"
    number = (vlan["after"] if vlan["after"] != "blank" else vlan["before"]) if vlan else ""
    subject = f"VLAN {number}" if number else f"EPG {record_name(key[1])}"
    return f"{subject} {'added to' if action == CREATED else 'removed from'} {port}{where}"


def relation_field(part: str) -> tuple[str, str] | None:
    """Return the reference and attribute behind a relation segment.

    Args:
        part: DN segment such as ``rsbd``.

    Returns:
        ``(reference name, attribute name)`` or ``None``.
    """
    found = _RELATION_FIELDS.get(part)
    return (found[0], found[1]) if found else None


def contract_role(part: str) -> tuple[str, str] | None:
    """Return the role and contract name behind a contract relation segment.

    Args:
        part: DN segment such as ``rsprov-web``.

    Returns:
        ``(role, contract name)`` or ``None``.
    """
    for prefix, (role, _verb) in _ROLE_SEGMENTS.items():
        if part.startswith(prefix):
            return role, part.removeprefix(prefix)
    return None
