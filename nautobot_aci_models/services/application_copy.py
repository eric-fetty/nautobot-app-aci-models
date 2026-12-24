"""Copy an application to another fabric or tenant, with new ports, VLANs and gateways."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from nautobot_aci_models.adapters.apic_deploy import SYSTEM_TENANTS, why_unwritable
from nautobot_aci_models.choices import DomainKindChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError, canonical_json_bytes, normalize_ip_interface
from nautobot_aci_models.intent.describe import describe_port, record_label, sentence
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.intent.registry import INTENT_SCHEMA_URI
from nautobot_aci_models.models import (
    ApplicationProfile,
    BridgeDomain,
    Change,
    Contract,
    Domain,
    Fabric,
    Filter,
    GatewaySubnet,
)
from nautobot_aci_models.permissions import restrict_queryset
from nautobot_aci_models.services.planner import draft_change
from nautobot_aci_models.services.ports import PortResolver
from nautobot_aci_models.services.reversal import records_under, serialize


@dataclass
class CopyPlan:
    """What is copied, and what the author has to choose for the new place."""

    records: list[dict[str, Any]] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    ports: list[dict[str, str]] = field(default_factory=list)
    vlans: list[int] = field(default_factory=list)
    gateways: list[str] = field(default_factory=list)
    domains: list[dict[str, str]] = field(default_factory=list)
    contexts: list[str] = field(default_factory=list)


@dataclass
class Destination:
    """Where the copy goes, and how names and addresses change on the way."""

    fabric: Fabric
    tenant: str
    application: str
    ports: dict[str, str] = field(default_factory=dict)
    vlans: dict[str, str] = field(default_factory=dict)
    gateways: dict[str, str] = field(default_factory=dict)
    domains: dict[str, str] = field(default_factory=dict)
    contexts: dict[str, str] = field(default_factory=dict)


def plan_copy(user: Any, source: ApplicationProfile, target: Fabric) -> CopyPlan:
    """Collect an application with its bridge domains, contracts and filters, and suggest a mapping.

    Args:
        user: Requesting user.
        source: Application to copy.
        target: Fabric to copy it to.

    Returns:
        Records and suggested values.
    """
    plan = CopyPlan()
    found = {canonical_json_bytes(record["key"]): record for record in records_under(user, source.get_intent_key())}

    def _add(record: Any) -> None:
        # Anything in a system tenant is shared, and exists on every fabric that uses it.
        if record.tenant.name not in SYSTEM_TENANTS:
            found.update((canonical_json_bytes(r["key"]), r) for r in records_under(user, record.get_intent_key()))

    contexts = {}
    for bridge_domain in (
        BridgeDomain.objects.filter(epgs__application=source).distinct().select_related("tenant", "context__tenant")
    ):
        _add(bridge_domain)
        if bridge_domain.context and bridge_domain.context.tenant.name not in SYSTEM_TENANTS:
            contexts[bridge_domain.context_id] = bridge_domain.context
    for context in contexts.values():
        record = serialize(context)
        found[canonical_json_bytes(record["key"])] = record
    contracts = Contract.objects.filter(bindings__epg__application=source).distinct().select_related("tenant")
    for contract in contracts:
        _add(contract)
    for item in (
        Filter.objects.filter(subject_attachments__subject__contract__in=contracts).distinct().select_related("tenant")
    ):
        _add(item)
    tenant = serialize(source.tenant)
    found[canonical_json_bytes(tenant["key"])] = tenant

    supported = []
    for record in found.values():
        reason = why_unwritable(record["key"], record["fields"])
        if reason:
            plan.left_out.append(sentence(record_label(record["key"])))
        else:
            supported.append(record)
    plan.records, _findings = sort_records_topologically(supported, allow_missing_external=True)
    _suggest(user, plan, source.fabric, target)
    plan.contexts = sorted(context.name for context in contexts.values())
    return plan


def _suggest(user: Any, plan: CopyPlan, origin: Fabric, target: Fabric) -> None:
    """Fill in choices that are obvious because the names match."""
    ports = PortResolver(user, target)
    domains = set(Domain.objects.filter(fabric=target, kind=DomainKindChoices.PHYSICAL).values_list("name", flat=True))
    seen_ports: dict[str, None] = {}
    seen_domains: dict[str, None] = {}
    vlans, gateways = set(), set()
    for record in plan.records:
        key = record["key"]
        if key[0] == "StaticBinding":
            seen_ports[key[2][2]] = None
            vlans.add(record["fields"]["encap_vid"])
            domain = record["refs"].get("domain")
            if domain and domain[2] == DomainKindChoices.PHYSICAL:
                seen_domains[domain[4]] = None
        elif key[0] == "EpgDomain":
            seen_domains[key[2][4]] = None
        elif key[0] == "GatewaySubnet":
            gateways.add(key[2])
    # On the same fabric the original already uses these ports, usually with the same VLAN.
    is_elsewhere = origin.pk != target.pk
    plan.ports = [
        {
            "old": dn,
            "label": sentence(describe_port(dn)),
            "suggested": describe_port(dn) if is_elsewhere and dn in ports.by_path else "",
        }
        for dn in seen_ports
    ]
    plan.domains = [{"old": name, "suggested": name if name in domains else ""} for name in seen_domains]
    plan.vlans, plan.gateways = sorted(vlans), sorted(gateways)


def draft_copy(
    user: Any, plan: CopyPlan, source: ApplicationProfile, to: Destination
) -> tuple[Change | None, list[str]]:
    """Create the change that builds the copy.

    Args:
        user: Author.
        plan: Collected records.
        source: Application that is copied.
        to: Destination and mapping.

    Returns:
        Draft (or ``None``) and problems to fix.
    """
    mapping, problems, warnings = _mapping(user, plan, source, to)
    if problems:
        return None, problems
    records = []
    for record in plan.records:
        key = record["key"]
        if key[0] == "StaticBinding" and mapping.get(canonical_json_bytes(key[2])) is None:
            continue
        copied = {
            "key": _remap(key, mapping),
            "fields": dict(record["fields"]),
            # Links to Nautobot's own records belong to the original.
            "refs": {name: _remap(value, mapping) for name, value in record["refs"].items() if not _is_core(value)},
        }
        if key[0] == "StaticBinding":
            vlan = str(record["fields"]["encap_vid"])
            copied["fields"]["encap_vid"] = int(to.vlans.get(vlan) or vlan)
        records.append(copied)
    # Several gateways can be given up, which leaves None in place of their keys.
    records = [record for record in records if None not in record["key"]]
    change, findings = draft_change(
        user,
        document={"schema": INTENT_SCHEMA_URI, "root": to.fabric.get_intent_key(), "records": records},
        explicit=lambda record: set(),
        kind="copy",
    )
    if change is None:
        return None, [finding.message for finding in findings]
    change.title = f"Copy application {source.name} to {to.fabric.key}, tenant {to.tenant}"[:255]
    change.reason = " ".join([f"Copied from {source.fabric.key}, tenant {source.tenant.name}.", *warnings])
    change.save()
    return change, warnings


def _is_core(value: Any) -> bool:
    """Return True for links to Nautobot core objects."""
    return isinstance(value, dict) or (isinstance(value, list) and bool(value) and isinstance(value[0], dict))


def _remap(value: Any, mapping: dict[bytes, Any]) -> Any:
    """Replace every key inside a value, outermost first."""
    if not isinstance(value, list):
        return value
    encoded = canonical_json_bytes(value)
    if encoded in mapping:
        return mapping[encoded]
    return [_remap(item, mapping) for item in value]


def _mapping(
    user: Any, plan: CopyPlan, source: ApplicationProfile, to: Destination
) -> tuple[dict[bytes, Any], list[str], list[str]]:
    """Translate the author's choices into replacement keys."""
    problems, warnings = [], []
    old_fabric, new_fabric = source.fabric.get_intent_key(), to.fabric.get_intent_key()
    old_tenant = ["AciTenant", old_fabric, source.tenant.name]
    new_tenant = ["AciTenant", new_fabric, to.tenant]
    mapping: dict[bytes, Any] = {
        canonical_json_bytes(old_fabric): new_fabric,
        canonical_json_bytes(old_tenant): new_tenant,
        canonical_json_bytes(["ApplicationProfile", old_tenant, source.name]): [
            "ApplicationProfile",
            new_tenant,
            to.application,
        ],
    }
    for old, new in to.contexts.items():
        mapping[canonical_json_bytes(["Context", old_tenant, old])] = ["Context", new_tenant, new or old]
    if to.tenant in SYSTEM_TENANTS:
        problems.append(f"'{to.tenant}' is a system tenant. Choose another one.")
    if old_fabric == new_fabric and source.tenant.name == to.tenant and to.application == source.name:
        problems.append("Choose another fabric, tenant or application name. This is where the original is.")

    resolver = PortResolver(user, to.fabric)
    for item in plan.ports:
        text = to.ports.get(item["old"], "").strip()
        path, reason = resolver.find(text) if text else (None, "")
        if reason:
            problems.append(f"{item['label']}: {reason}")
        mapping[canonical_json_bytes(["AccessPath", old_fabric, item["old"]])] = path.get_intent_key() if path else None
    known = {
        item.name: item
        for item in restrict_queryset(Domain.objects.filter(fabric=to.fabric, kind=DomainKindChoices.PHYSICAL), user)
    }
    for item in plan.domains:
        name = to.domains.get(item["old"], "").strip()
        if name not in known:
            problems.append(f"Domain {item['old']}: choose a physical domain on {to.fabric.key}.")
        else:
            mapping[canonical_json_bytes(["Domain", old_fabric, "physical", "", item["old"]])] = known[
                name
            ].get_intent_key()
    for old, new in to.vlans.items():
        if new and not (new.isdigit() and 1 <= int(new) <= 4094):
            problems.append(f"VLAN {old}: '{new}' isn't a VLAN. Use 1 to 4094.")
    _map_gateways(plan, to, mapping, problems, warnings)
    return mapping, problems, warnings


def _map_gateways(
    plan: CopyPlan, to: Destination, mapping: dict[bytes, Any], problems: list[str], warnings: list[str]
) -> None:
    """Replace gateway addresses, and warn about any that would exist twice."""
    for record in plan.records:
        key = record["key"]
        if key[0] != "GatewaySubnet":
            continue
        text = to.gateways.get(key[2], key[2]).strip()
        if not text:
            mapping[canonical_json_bytes(key)] = [None]
            continue
        try:
            address = normalize_ip_interface(text)
        except CanonicalCodecError:
            problems.append(f"Gateway {key[2]}: '{text}' isn't an address and mask, such as 192.0.2.1/24.")
            continue
        mapping[canonical_json_bytes(key)] = ["GatewaySubnet", _remap(key[1], mapping), address]
        if address == key[2]:
            warnings.append(f"Gateway {address} is also still used by the original.")
        elif GatewaySubnet.objects.filter(fabric=to.fabric, address_with_mask=address).exists():
            warnings.append(f"Gateway {address} already exists on {to.fabric.key}.")
