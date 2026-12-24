"""Work out the smallest APIC change for reviewed records, and check the result (zero ORM or HTTP imports).

Every function here is pure. ``services/deployer.py`` supplies live values and sends the requests.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Optional

from nautobot_aci_models.adapters.apic_mapping import (
    APIC_ATTRIBUTE_MAPS,
    APIC_FLAG_MAPS,
    decode_attributes,
    describe_unrendered,
    encode_attributes,
)
from nautobot_aci_models.intent.canonical import canonical_json_bytes
from nautobot_aci_models.intent.describe import record_label, record_noun, sentence, tenant_name
from nautobot_aci_models.intent.paths import split_dn_segments

Attrs = dict[str, str]
# DN -> attributes, or None when the object does not exist.
LiveState = dict[str, Optional[Attrs]]

SYSTEM_TENANTS = frozenset({"common", "infra", "mgmt"})
# APIC refuses requests over 1 MB.
MAX_REQUEST_BYTES = 900_000
CONFIRMED = "confirmed"
_REMOVALS = ("delete", "withdraw")

_RN_CLASSES: tuple[tuple[str, str], ...] = (
    ("tn-", "fvTenant"),
    ("ctx-", "fvCtx"),
    ("BD-", "fvBD"),
    ("rsctx", "fvRsCtx"),
    ("subnet-", "fvSubnet"),
    ("ap-", "fvAp"),
    ("epg-", "fvAEPg"),
    ("rsbd", "fvRsBd"),
    ("rsdomAtt-", "fvRsDomAtt"),
    ("rspathAtt-", "fvRsPathAtt"),
    ("rsprov-", "fvRsProv"),
    ("rscons-", "fvRsCons"),
    ("flt-", "vzFilter"),
    ("brc-", "vzBrCP"),
    ("subj-", "vzSubj"),
    ("rssubjFiltAtt-", "vzRsSubjFiltAtt"),
    ("e-", "vzEntry"),
)
# APIC creates these together with their parent.
_IMPLIED_CLASSES = frozenset({"fvRsCtx", "fvRsBd"})
_IMPLIED_FIELDS = {"fvRsCtx": ("context", "tnFvCtxName"), "fvRsBd": ("bridge_domain", "tnFvBDName")}
_RECORD_CLASSES: dict[str, str] = {
    rtype: cls for cls, (rtype, _maps) in APIC_ATTRIBUTE_MAPS.items() if rtype != "ContractBinding"
}
_RN_PREFIXES = {
    "Context": "ctx-",
    "BridgeDomain": "BD-",
    "ApplicationProfile": "ap-",
    "EndpointGroup": "epg-",
    "Filter": "flt-",
    "FilterEntry": "e-",
    "Subject": "subj-",
}
# Reported by APIC in a configuration read, but not accepted or not meaningful in a request.
_GENERATED_ATTRIBUTES = frozenset(
    {"dn", "rn", "userdom", "childAction", "status", "modTs", "uid", "lcOwn", "vrfIndex", "extMngdBy"}
)
_SECRET_ATTRIBUTES = frozenset({"password", "pwd", "key", "authKey", "secret", "privateKey", "passphrase", "sharedSec"})


@dataclass(frozen=True)
class ApicObject:
    """One managed object that a record describes."""

    dn: str
    cls: str
    attributes: Attrs


@dataclass
class Preparation:
    """What a change would do to the fabric, worked out from live values."""

    operations: list[dict[str, Any]] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# Naming


def class_of(dn: str) -> str:
    """Return the APIC class of a tenant object from its DN.

    Args:
        dn: Managed object DN.

    Returns:
        Class name, or an empty string for objects this app never writes.
    """
    segment = split_dn_segments(dn)[-1]
    for prefix, cls in _RN_CLASSES:
        # Relations without a name, such as ``rsbd``, share their beginning with others, such as ``rsbdToEpRet``.
        if segment == prefix or (prefix.endswith("-") and segment.startswith(prefix)):
            return cls
    return ""


def ancestors(dn: str) -> list[str]:
    """Return the DNs of every container of an object, tenant first.

    Args:
        dn: Managed object DN.

    Returns:
        Container DNs, without ``uni`` and without the object itself.
    """
    segments = split_dn_segments(dn)
    return ["/".join(segments[:depth]) for depth in range(2, len(segments))]


def record_dn(key: list[Any]) -> str:
    """Return the DN of the main object for a tenant policy record.

    Args:
        key: Record key of a type this app can write.

    Returns:
        Managed object DN.
    """
    rtype = key[0]
    if rtype == "AciTenant":
        return f"uni/tn-{key[2]}"
    names = {
        "ContractBinding": lambda: f"{'rsprov' if key[2] == 'provide' else 'rscons'}-{key[3][3]}",
        "Contract": lambda: f"brc-{key[3]}",
        "GatewaySubnet": lambda: f"subnet-[{key[2]}]",
        "EpgDomain": lambda: f"rsdomAtt-[uni/phys-{key[2][4]}]",
        "StaticBinding": lambda: f"rspathAtt-[{key[2][2]}]",
        "SubjectFilter": lambda: f"rssubjFiltAtt-{key[3][2]}",
    }
    name = names[rtype]() if rtype in names else _RN_PREFIXES[rtype] + str(key[2])
    return f"{record_dn(key[1])}/{name}"


def record_class(key: list[Any]) -> str:
    """Return the APIC class of a record's main object.

    Args:
        key: Record key.

    Returns:
        Class name.
    """
    if key[0] == "ContractBinding":
        return "fvRsProv" if key[2] == "provide" else "fvRsCons"
    return _RECORD_CLASSES[key[0]]


def describe_dn(dn: str) -> str:
    """Name an object from its DN, for use inside a sentence.

    Args:
        dn: Managed object DN.

    Returns:
        Text such as ``bridge domain web``.
    """
    if dn.startswith("uni/phys-"):
        return f"physical domain {dn.removeprefix('uni/phys-')}"
    segment, cls = split_dn_segments(dn)[-1], class_of(dn)
    if cls in _IMPLIED_CLASSES:
        return f"the {record_noun({'fvRsCtx': 'Context', 'fvRsBd': 'BridgeDomain'}[cls])} of {describe_dn(ancestors(dn)[-1])}"
    if cls not in APIC_ATTRIBUTE_MAPS:
        return dn
    prefix = next(prefix for prefix, name in _RN_CLASSES if name == cls)
    return f"{record_noun(APIC_ATTRIBUTE_MAPS[cls][0])} {segment.removeprefix(prefix).strip('[]')}"


# What can be written


def why_unwritable(key: list[Any], fields: dict[str, Any] | None = None) -> str:
    """Explain why this app cannot write a record to an APIC.

    Args:
        key: Record key.
        fields: Record fields, when known.

    Returns:
        Reason, or an empty string when the record can be written.
    """
    rtype, label = key[0], sentence(record_label(key))
    if rtype != "ContractBinding" and rtype not in _RECORD_CLASSES:
        return f"{label} can't be deployed. This app writes tenant policy only."
    if tenant_name(key) in SYSTEM_TENANTS:
        return f"{label} is in the system tenant '{tenant_name(key)}', which this app never changes."
    limit = _unsupported_variant(key, fields or {})
    if limit:
        return f"{label} can't be deployed: {limit}."
    # A subject is only writable if its contract is, and a subject filter only if its subject is.
    return why_unwritable(key[1]) if rtype in ("Subject", "SubjectFilter") else ""


def _unsupported_variant(key: list[Any], fields: dict[str, Any]) -> str:
    """Return what makes this particular record unsupported, or an empty string."""
    rtype = key[0]
    protocol = str(fields.get("ip_protocol") or "").lower()
    checks = {
        "EndpointGroup": (fields.get("epg_type", "standard") != "standard", "micro-EPGs aren't supported"),
        "EpgDomain": (rtype == "EpgDomain" and key[2][2] != "physical", "only physical domains are supported"),
        "FilterEntry": (protocol not in ("", "tcp", "udp"), "only TCP and UDP rules are supported"),
        "Contract": (key[2] != "standard", "only standard contracts are supported"),
        "Subject": (fields.get("direction", "both") != "both", "one-way subjects aren't supported"),
        "SubjectFilter": (key[2] != "both", "one-way filters aren't supported"),
        "ContractBinding": (
            key[1][0] != "EndpointGroup" or key[2] not in ("provide", "consume"),
            "only EPGs that provide or consume a contract directly are supported",
        ),
    }
    applies, reason = checks.get(rtype, (False, ""))
    return reason if applies else ""


def record_objects(record: dict[str, Any]) -> list[ApicObject]:
    """Return every managed object needed to express one record, main object first.

    Args:
        record: Intent record that passed :func:`why_unwritable`.

    Returns:
        Objects with their naming and policy attributes.
    """
    key, refs = record["key"], record.get("refs", {})
    dn, cls = record_dn(key), record_class(key)
    attributes = _naming_attributes(key)
    attributes.update(encode_attributes(cls, record.get("fields", {})))
    if cls == "vzEntry":
        attributes.setdefault("prot", "unspecified")
        for start, end in (("dFromPort", "dToPort"), ("sFromPort", "sToPort")):
            if start in attributes:
                attributes.setdefault(end, attributes[start])
    objects = [ApicObject(dn, cls, attributes)]
    if key[0] == "BridgeDomain" and refs.get("context"):
        objects.append(ApicObject(f"{dn}/rsctx", "fvRsCtx", {"tnFvCtxName": refs["context"][2]}))
    if key[0] == "EndpointGroup" and refs.get("bridge_domain"):
        objects.append(ApicObject(f"{dn}/rsbd", "fvRsBd", {"tnFvBDName": refs["bridge_domain"][2]}))
    return objects


def _naming_attributes(key: list[Any]) -> Attrs:
    """Return the attributes that identify the main object of a record."""
    rtype = key[0]
    if rtype == "GatewaySubnet":
        return {"ip": key[2]}
    if rtype == "EpgDomain":
        return {"tDn": f"uni/phys-{key[2][4]}"}
    if rtype == "StaticBinding":
        return {"tDn": key[2][2]}
    if rtype == "SubjectFilter":
        return {"tnVzFilterName": key[3][2]}
    if rtype == "ContractBinding":
        return {"tnVzBrCPName": key[3][3]}
    return {"name": key[-1]}


# Comparing values


def same_value(cls: str, attr: str, left: Any, right: Any) -> bool:
    """Compare two attribute values the way APIC does, ignoring order, case and named ports.

    Args:
        cls: APIC class.
        attr: Attribute name.
        left: First value.
        right: Second value.

    Returns:
        True when the values mean the same thing.
    """
    if str(left or "") == str(right or ""):
        return True
    decoded_left, decoded_right = decode_attributes(cls, {attr: left}), decode_attributes(cls, {attr: right})
    return bool(decoded_left) and decoded_left == decoded_right


def watched_attributes(cls: str, attributes: Attrs | None) -> Attrs | None:
    """Keep only the attributes this app reviews, so unrelated live changes don't stop a deployment.

    Args:
        cls: APIC class.
        attributes: Live attributes, or ``None`` when the object does not exist.

    Returns:
        Policy attributes plus the markers that show which tool manages the object.
    """
    if attributes is None:
        return None
    names = {item.attr for item in APIC_ATTRIBUTE_MAPS.get(cls, ("", ()))[1]}
    names.update(APIC_FLAG_MAPS.get(cls, {}))
    names.update(("tnFvCtxName", "tnFvBDName", "tDn", "name", "annotation", "extMngdBy"))
    return {name: str(value) for name, value in sorted(attributes.items()) if name in names}


def _attributes_for_fields(cls: str, fields: set[str]) -> set[str]:
    """Translate intent field and reference names into the attributes that carry them."""
    if cls in _IMPLIED_FIELDS:
        field_name, attr = _IMPLIED_FIELDS[cls]
        return {attr} if field_name in fields else set()
    names = {item.attr for item in APIC_ATTRIBUTE_MAPS.get(cls, ("", ()))[1] if item.field in fields}
    names.update(attr for attr, flags in APIC_FLAG_MAPS.get(cls, {}).items() if fields & set(flags.values()))
    return names


def _unset_value(cls: str, attr: str) -> str:
    """Return the value that clears an attribute."""
    for item in APIC_ATTRIBUTE_MAPS.get(cls, ("", ()))[1]:
        if item.attr == attr:
            return item.unset[0] if item.unset else ""
    return ""


def _changed_attributes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Attrs]:
    """Return the attributes an update must set, by DN."""
    old = {item.dn: item.attributes for item in record_objects(before)}
    changes: dict[str, Attrs] = {}
    for item in record_objects(after):
        previous = old.get(item.dn, {})
        names = set(item.attributes) | set(previous)
        names = {name for name in names if item.attributes.get(name) != previous.get(name)}
        if names:
            changes[item.dn] = {name: item.attributes.get(name, _unset_value(item.cls, name)) for name in sorted(names)}
    return changes


def design_attributes(record: dict[str, Any], field_name: str) -> dict[str, Attrs]:
    """Return the attributes that carry one field or reference of a record, by DN.

    Args:
        record: Intent record this app can write.
        field_name: Field or reference name.

    Returns:
        Attribute values to enforce; empty when the field has no APIC translation.
    """
    found = {}
    for item in record_objects(record):
        names = _attributes_for_fields(item.cls, {field_name})
        if names:
            found[item.dn] = {name: item.attributes.get(name, _unset_value(item.cls, name)) for name in sorted(names)}
    return found


def _unsendable_changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Return changed fields and references that this app has no APIC translation for."""
    cls = record_class(after["key"])
    names = []
    for part in ("fields", "refs"):
        old, new = before.get(part, {}), after.get(part, {})
        for name in sorted(set(old) | set(new)):
            if old.get(name) == new.get(name):
                continue
            # Links to Nautobot core records, and the domain a port was designed for, never reach APIC.
            is_core = any(isinstance(value, dict) for value in (old.get(name), new.get(name)))
            if is_core or name in ("context", "bridge_domain", "domain"):
                continue
            if not _attributes_for_fields(cls, {name}):
                names.append(name)
    return names


# Preparing a deployment


def needed_dns(operations: Iterable[dict[str, Any]]) -> list[str]:
    """List every object that must be read before a change can be reviewed or sent.

    Args:
        operations: Reviewed record operations.

    Returns:
        DNs of affected objects, their containers, and the objects they rely on.
    """
    wanted: dict[str, None] = {}
    for op in operations:
        record = op["after"] or op["before"]
        if why_unwritable(record["key"], record.get("fields")):
            continue
        for item in record_objects(record):
            wanted.update(dict.fromkeys([*ancestors(item.dn), item.dn]))
        wanted.update(dict.fromkeys(_reference_dns(record)))
        wanted.update(dict.fromkeys(op.get("expect") or {}))
        wanted.update(dict.fromkeys(op.get("attributes") or {}))
    return list(wanted)


def _reference_dns(record: dict[str, Any]) -> list[str]:
    """Return DNs of objects that a record cannot work without."""
    key, refs = record["key"], record.get("refs", {})
    if key[0] == "EpgDomain":
        return [f"uni/phys-{key[2][4]}"]
    if key[0] == "BridgeDomain" and refs.get("context"):
        return [record_dn(refs["context"])]
    if key[0] == "EndpointGroup" and refs.get("bridge_domain"):
        return [record_dn(refs["bridge_domain"])]
    if key[0] in ("ContractBinding", "SubjectFilter"):
        return [record_dn(key[3])]
    return []


def prepare(operations: list[dict[str, Any]], live: LiveState) -> Preparation:
    """Compare reviewed records with live values and return exactly what would be sent.

    Args:
        operations: Record operations in dependency order. ``withdraw`` removes an object from the fabric but
            keeps its Nautobot record.
        live: Current attributes by DN; ``None`` means the object does not exist.

    Returns:
        Device operations, reasons it cannot be deployed, and things to know before deploying it.
    """
    result = Preparation()
    planned: set[str] = set()
    deleted = {record_dn(op["before"]["key"]) for op in operations if op["op"] in _REMOVALS and not _refusal(op)}
    for op in operations:
        reason = _refusal(op)
        if reason:
            # A record that is only relied on, such as an existing domain, does not have to be writable.
            if op["op"] != "noop":
                result.blockers.append(reason)
            continue
        _check_expected(op, live, result)
        if op["op"] in _REMOVALS:
            _prepare_delete(op, live, result, deleted)
            continue
        if op["op"] == "update":
            _prepare_update(op, live, result)
        else:
            _prepare_create(op, live, result)
        record = op["after"]
        planned.add(record_dn(record["key"]))
        # A reference only matters when this change is what sets it.
        is_set = live.get(record_dn(record["key"])) is None or (
            op["op"] == "update" and op["before"].get("refs") != record.get("refs")
        )
        for dn in _reference_dns(record) if is_set else ():
            if live.get(dn) is None and dn not in planned:
                result.blockers.append(
                    f"{sentence(record_label(record['key']))} needs {describe_dn(dn)}, which isn't on the APIC."
                )
    _check_containers(result, live, planned)
    _check_owners(result, live)
    result.blockers = list(dict.fromkeys(result.blockers))
    result.warnings = list(dict.fromkeys(result.warnings))
    return result


def _check_expected(op: dict[str, Any], live: LiveState, result: Preparation) -> None:
    """Refuse to undo something that was changed again afterwards."""
    for dn, expected in (op.get("expect") or {}).items():
        current = live.get(dn)
        if (current is None) != (expected is None) or any(
            not same_value(class_of(dn), name, value, (current or {}).get(name))
            for name, value in (expected or {}).items()
        ):
            result.blockers.append(f"{sentence(describe_dn(dn))} was changed again since, so this can't be undone.")


def _refusal(op: dict[str, Any]) -> str:
    """Return why an operation can't be sent, or an empty string."""
    record = op["after"] or op["before"]
    return why_unwritable(record["key"], record.get("fields"))


def _prepare_create(op: dict[str, Any], live: LiveState, result: Preparation) -> None:
    """Create a record's objects, or confirm that they are already as designed."""
    record = op["after"]
    label = sentence(record_label(record["key"]))
    main, *relations = record_objects(record)
    if live.get(main.dn) is not None:
        # An unchanged Nautobot record says nothing about its live settings; only missing ones are created.
        if op["op"] == "create" and _differs(main, relations, live):
            result.blockers.append(
                f"{label} already exists on the APIC with different settings. "
                "Read the fabric again so Nautobot knows about it, then start over."
            )
        return
    if any(item["action"] == "restore" and main.dn.startswith(f"{item['dn']}/") for item in result.operations):
        return
    if op.get("raw"):
        result.operations.append(_operation(op, main, "restore", main.attributes) | {"raw": op["raw"]})
        return
    omitted = describe_unrendered(main.cls, record)
    if omitted:
        names = ", ".join(name.replace("_", " ") for name in omitted)
        result.warnings.append(f"{label}: these settings aren't sent to the APIC: {names}.")
    result.operations.extend(_operation(op, item, "create", item.attributes) for item in (main, *relations))


def _differs(main: ApicObject, relations: list[ApicObject], live: LiveState) -> bool:
    """Return True when a live object is not what the record describes."""
    return any(
        not same_value(item.cls, name, value, (live.get(item.dn) or {}).get(name))
        for item in (main, *relations)
        for name, value in item.attributes.items()
    )


def _prepare_update(op: dict[str, Any], live: LiveState, result: Preparation) -> None:
    """Set only the attributes that differ from what is live."""
    before, after = op["before"], op["after"]
    label = sentence(record_label(after["key"]))
    explicit = op.get("attributes")
    for dn, wanted in (explicit if explicit is not None else _changed_attributes(before, after)).items():
        cls, current = class_of(dn), live.get(dn)
        if current is None:
            result.blockers.append(f"{label} is no longer on the APIC, so it can't be changed.")
            return
        changes = {name: value for name, value in wanted.items() if not same_value(cls, name, value, current.get(name))}
        if changes:
            was = {name: current.get(name, "") for name in changes}
            result.operations.append(_operation(op, ApicObject(dn, cls, changes), "update", changes, was))
    lost = [] if explicit is not None else _unsendable_changes(before, after)
    if lost:
        names = ", ".join(name.replace("_", " ") for name in lost)
        result.blockers.append(f"{label}: this app can't change {names} on the APIC.")


def _prepare_delete(op: dict[str, Any], live: LiveState, result: Preparation, deleted: set[str]) -> None:
    """Delete an object, unless it is already gone or goes away with one of its parents."""
    main = record_objects(op["before"])[0]
    if live.get(main.dn) is not None and not deleted.intersection(ancestors(main.dn)):
        result.operations.append(_operation(op, main, "delete", {}))


def _operation(
    op: dict[str, Any], item: ApicObject, action: str, new: Attrs, old: Attrs | None = None
) -> dict[str, Any]:
    """Describe one device operation as JSON-safe data."""
    return {
        "action": action,
        "dn": item.dn,
        "class": item.cls,
        "set": dict(new),
        "was": dict(old or {}),
        "key": (op["after"] or op["before"])["key"],
    }


def _check_containers(result: Preparation, live: LiveState, planned: set[str]) -> None:
    """Require every container to exist already or to be created by the same change."""
    for item in result.operations:
        if item["action"] != "delete":
            for parent in ancestors(item["dn"]):
                if live.get(parent) is None and parent not in planned:
                    result.blockers.append(
                        f"{sentence(describe_dn(parent))} isn't on the APIC. If Nautobot still lists it, read the "
                        "fabric again."
                    )


def _check_owners(result: Preparation, live: LiveState) -> None:
    """Refuse objects managed by Nexus Dashboard Orchestrator, and mention other tools."""
    result.blockers.extend(orchestrated(result.operations, live))
    for item in result.operations:
        owner = managing_tool(live.get(item["dn"]) or {})
        if owner and owner != "msc":
            result.warnings.append(
                f"{sentence(describe_dn(item['dn']))} is managed by {owner}, which may change it back."
            )


def orchestrated(operations: list[dict[str, Any]], live: LiveState) -> list[str]:
    """Find objects that Nexus Dashboard Orchestrator manages, among those a change touches and their parents.

    Args:
        operations: Device operations.
        live: Current values.

    Returns:
        One sentence per object.
    """
    found = {}
    for item in operations:
        for dn in (item["dn"], *ancestors(item["dn"])):
            if managing_tool(live.get(dn) or {}) == "msc":
                found[dn] = f"{sentence(describe_dn(dn))} is managed by Nexus Dashboard Orchestrator. Change it there."
    return list(found.values())


def orchestrated_inside(node: dict[str, Any]) -> bool:
    """Return True when an object, or anything below it, belongs to Nexus Dashboard Orchestrator.

    Args:
        node: Full subtree from APIC.

    Returns:
        True when an orchestrator would lose something.
    """
    body = next(iter(node.values()))
    return managing_tool(body.get("attributes", {})) == "msc" or any(
        orchestrated_inside(child) for child in body.get("children", [])
    )


def same_tree(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Compare two documents from :func:`restorable_tree`, ignoring the order of children.

    Args:
        left: Document.
        right: Document.

    Returns:
        True when they describe the same configuration.
    """
    return _sorted_tree(left) == _sorted_tree(right)


def _sorted_tree(node: dict[str, Any]) -> bytes:
    cls, body = next(iter(node.items()))
    children = sorted(_sorted_tree(child).decode() for child in body.get("children", []))
    return canonical_json_bytes([cls, body.get("attributes", {}), children])


def managing_tool(attributes: Attrs) -> str:
    """Return the automation tool that marked an object as its own.

    Args:
        attributes: Live APIC attributes.

    Returns:
        ``msc`` for Nexus Dashboard Orchestrator, another tool name such as ``ansible``, or an empty string.
    """
    if "msc" in str(attributes.get("extMngdBy") or ""):
        return "msc"
    prefix, _, tool = str(attributes.get("annotation") or "").partition(":")
    if prefix != "orchestrator":
        return ""
    return "msc" if tool.startswith("msc") else tool


# Requests


def build_requests(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group device operations into one all-or-nothing request per tenant.

    APIC applies a request completely or not at all. The ``created`` and ``modified`` markers make it refuse
    the request when an object unexpectedly exists or is missing.

    Args:
        operations: Device operations from :func:`prepare`.

    Returns:
        Requests with ``tenant``, ``path``, ``body`` and the ``dns`` they touch.
    """
    by_tenant: dict[str, list[dict[str, Any]]] = {}
    for item in operations:
        by_tenant.setdefault("/".join(split_dn_segments(item["dn"])[:2]), []).append(item)
    return [
        {
            "tenant": tenant_dn.removeprefix("uni/tn-"),
            "path": f"/api/node/mo/{tenant_dn}.json",
            "body": _build_tree(tenant_dn, chunk),
            "dns": [item["dn"] for item in chunk],
        }
        for tenant_dn, items in by_tenant.items()
        for chunk in _split_by_size(tenant_dn, items)
    ]


def _split_by_size(tenant_dn: str, items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split oversized requests in dependency order, keeping each object with its relations."""
    if len(items) < 2 or len(canonical_json_bytes(_build_tree(tenant_dn, items))) <= MAX_REQUEST_BYTES:
        return [items]
    middle = len(items) // 2
    while middle < len(items) and items[middle]["class"] in _IMPLIED_CLASSES:
        middle += 1
    if middle == len(items):
        return [items]
    return _split_by_size(tenant_dn, items[:middle]) + _split_by_size(tenant_dn, items[middle:])


def _build_tree(tenant_dn: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Build one nested APIC document."""
    nodes: dict[str, dict[str, Any]] = {}

    def _node(dn: str) -> dict[str, Any]:
        if dn not in nodes:
            nodes[dn] = {"attributes": {"dn": dn, "status": "modified"}, "children": []}
            if dn != tenant_dn:
                _node(ancestors(dn)[-1])["children"].append({class_of(dn): nodes[dn]})
        return nodes[dn]

    for item in items:
        if item["action"] == "restore":
            _node(ancestors(item["dn"])[-1])["children"].append(_attributes_first(item["raw"]))
            continue
        status = {"create": "created", "update": "modified", "delete": "deleted"}[item["action"]]
        if item["class"] in _IMPLIED_CLASSES:
            status = "created,modified"
        attributes = {"dn": item["dn"]}
        attributes.update(item["set"])
        attributes["status"] = status
        _node(item["dn"])["attributes"] = attributes
    return {"fvTenant": _node(tenant_dn)}


def _attributes_first(node: dict[str, Any]) -> dict[str, Any]:
    """Put attributes before children again. APIC requires that order, and the database doesn't keep it."""
    cls, body = next(iter(node.items()))
    children = [_attributes_first(child) for child in body.get("children", [])]
    return {cls: {"attributes": body["attributes"], "children": children}}


# Checking


def moved_since(reviewed: LiveState, current: LiveState) -> list[str]:
    """List objects whose live values are no longer what was reviewed.

    Args:
        reviewed: Watched attributes stored when the change was prepared.
        current: Values read just now.

    Returns:
        Descriptions of objects that were added, removed or edited in between.
    """
    moved = []
    for dn, before in reviewed.items():
        now = watched_attributes(class_of(dn), current.get(dn))
        # An empty value means the object only has to exist.
        if before == now or (before == {} and now is not None):
            continue
        name = sentence(describe_dn(dn))
        if before is None:
            moved.append(f"{name} was added")
        elif now is None:
            moved.append(f"{name} was removed")
        else:
            changed = sorted(attr for attr in set(before) | set(now) if before.get(attr) != now.get(attr))
            moved.append(f"{name} was changed ({', '.join(changed)})")
    return moved


def confirm(operations: list[dict[str, Any]], live: LiveState) -> dict[str, str]:
    """Check each device operation against values read after sending.

    Args:
        operations: Device operations that were sent.
        live: Values read back.

    Returns:
        ``confirmed``, or what is wrong, by DN.
    """
    outcome: dict[str, str] = {}
    for item in operations:
        current = live.get(item["dn"])
        if item["action"] == "delete":
            outcome[item["dn"]] = CONFIRMED if current is None else "Still on the APIC."
        elif current is None:
            outcome[item["dn"]] = "Not on the APIC."
        else:
            wrong = [n for n, v in item["set"].items() if not same_value(item["class"], n, v, current.get(n))]
            outcome[item["dn"]] = f"Different on the APIC: {', '.join(wrong)}." if wrong else CONFIRMED
    return outcome


def restorable_tree(node: dict[str, Any], dn: str = "") -> dict[str, Any]:
    """Turn a configuration-only read of an object into a document that recreates it and everything below it.

    Args:
        node: One managed object from APIC, with its children.
        dn: DN of the top object.

    Returns:
        Document to nest under the object's parent.
    """
    cls, body = next(iter(node.items()))
    attributes = {"dn": dn} if dn else {}
    attributes.update((k, v) for k, v in body.get("attributes", {}).items() if k not in _GENERATED_ATTRIBUTES)
    return {cls: {"attributes": attributes, "children": [restorable_tree(child) for child in body.get("children", [])]}}


def has_secret(node: dict[str, Any]) -> bool:
    """Return True when an object holds a password, which APIC always reports as blank.

    Args:
        node: Configuration-only read of an object, with its children.

    Returns:
        True when a copy could not be restored completely.
    """
    body = next(iter(node.values()))
    return bool(_SECRET_ATTRIBUTES.intersection(body.get("attributes", {}))) or any(
        has_secret(child) for child in body.get("children", [])
    )


def extra_children(node: dict[str, Any], dn: str, known: set[str]) -> list[str]:
    """List configuration under an object that the reviewed records do not account for.

    Args:
        node: Configuration-only read of the object, with its children.
        dn: DN of the object.
        known: DNs of every reviewed record.

    Returns:
        Descriptions of the unexpected objects.
    """
    _cls, body = next(iter(node.items()))
    extras = []
    for child in body.get("children", []):
        child_cls, child_body = next(iter(child.items()))
        attributes = child_body.get("attributes", {})
        if child_cls in _IMPLIED_CLASSES or _is_default_relation(child_cls, attributes):
            continue
        prefix = next((prefix for prefix, cls in _RN_CLASSES if cls == child_cls), "")
        value = next((attributes[name] for name in _NAMING_ATTRS if attributes.get(name)), "")
        child_dn = f"{dn}/{prefix}[{value}]" if child_cls in _BRACKETED_CLASSES else f"{dn}/{prefix}{value}"
        if not prefix:
            extras.append(f"{child_cls} {value}".strip())
        elif child_dn not in known:
            extras.append(describe_dn(child_dn))
        else:
            extras.extend(extra_children(child, child_dn, known))
    return extras


_NAMING_ATTRS = ("name", "ip", "tDn", "tnVzFilterName", "tnVzBrCPName")
_BRACKETED_CLASSES = frozenset({"fvSubnet", "fvRsDomAtt", "fvRsPathAtt"})


def _is_default_relation(cls: str, attributes: Attrs) -> bool:
    """Return True for the empty relations and containers APIC adds to every object."""
    if cls in ("vzAny", "fvEpTags", "vnsSvcCont"):
        return True
    targets = [value for name, value in attributes.items() if name.startswith("tn") or name == "tDn"]
    return "Rs" in cls and not any(targets)
