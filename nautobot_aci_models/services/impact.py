"""Work out which EPGs, ports and devices a change or a record reaches."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.db.models import Q, QuerySet

from nautobot_aci_models.intent.canonical import compute_key_digest
from nautobot_aci_models.intent.describe import describe_port, record_label, sentence
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    BridgeDomain,
    Change,
    ContractBinding,
    EndpointGroup,
    PathMember,
    StaticBinding,
)
from nautobot_aci_models.permissions import restrict_queryset

# Enough to recognize what is affected; the totals always cover everything.
MAX_LISTED = 25
MAX_MEMBERS = 500
# Record type -> how to find the EPGs that rely on it.
_EPG_PATHS: dict[str, tuple[str, ...]] = {
    "AciTenant": ("application__tenant",),
    "ApplicationProfile": ("application",),
    "EndpointGroup": ("pk",),
    "BridgeDomain": ("bridge_domain",),
    "Context": ("bridge_domain__context",),
    "Domain": ("domain_bindings__domain", "static_bindings__domain"),
    "VlanPool": ("domain_bindings__domain__vlan_pool", "static_bindings__domain__vlan_pool"),
    "Contract": ("contract_bindings__contract",),
    "Subject": ("contract_bindings__contract__subjects",),
    "Filter": ("contract_bindings__contract__subjects__subject_filters__aci_filter",),
}
# Records whose parent is what other things rely on.
_PART_OF_PARENT = ("GatewaySubnet", "EpgDomain", "ContractBinding", "SubjectFilter", "FilterEntry", "Subject")


@dataclass
class Impact:
    """What a change reaches. Lists hold only records the user may see; totals count everything."""

    epgs: list[EndpointGroup] = field(default_factory=list)
    ports: list[dict[str, Any]] = field(default_factory=list)
    devices: list[Any] = field(default_factory=list)
    epg_total: int = 0
    port_total: int = 0
    device_total: int = 0
    hidden_epgs: int = 0
    new_epgs: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    is_change: bool = True

    @property
    def headline(self) -> str:
        """Return one sentence that sums up the reach."""
        if not self.epg_total and not self.port_total:
            if not self.is_change:
                return "No EPGs or ports use this."
            if self.new_epgs:
                return "Only adds new configuration. Nothing that exists today is affected."
            return "No existing EPGs or ports are affected."
        parts = [_count(self.epg_total, "EPG"), _count(self.port_total, "port")]
        if self.device_total:
            parts.append(_count(self.device_total, "connected device"))
        return f"{'Affects' if self.is_change else 'Used by'} {', '.join(parts[:-1])} and {parts[-1]}."


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _epg_filter(record_type: str, pks: list[Any]) -> Q:
    """Return a filter for the EPGs that rely on records of one type."""
    condition = Q(pk__in=[])
    for path in _EPG_PATHS.get(record_type, ()):
        condition |= Q(**{f"{path}__in": pks})
    return condition


def impact_of_record(user: Any, record: Any) -> Impact:
    """Describe everything that relies on one record.

    Args:
        user: Requesting user.
        record: EPG, bridge domain, VRF, contract, filter, domain, VLAN pool, application or tenant.

    Returns:
        Impact.
    """
    impact = _measure(user, _epg_filter(record.intent_type, [record.pk]), [])
    impact.is_change = False
    return impact


def impact_of_change(user: Any, change: Change) -> Impact:
    """Describe what a change reaches, and what could go wrong.

    Args:
        user: Requesting user.
        change: Change to examine.

    Returns:
        Impact.
    """
    owners: dict[str, set[str]] = {}
    ports: list[str] = []
    new_epgs = []
    # A record that Nautobot already has can still be missing from the fabric, which makes it new there.
    sent = {compute_key_digest(item["key"]) for item in change.device_operations}
    for op in change.operations:
        key = op["key"]
        if op["op"] == "blocked" or (op["op"] == "noop" and compute_key_digest(key) not in sent):
            continue
        is_new = op["op"] in ("create", "noop")
        if is_new and key[0] == "EndpointGroup":
            new_epgs.append(key[2])
        if key[0] == "StaticBinding":
            ports.append(compute_key_digest(key))
        elif key[0] in _PART_OF_PARENT:
            owners.setdefault(key[1][0], set()).add(compute_key_digest(key[1]))
        elif not is_new:
            owners.setdefault(key[0], set()).add(compute_key_digest(key))
    condition = Q(pk__in=[])
    for record_type, digests in owners.items():
        model = INTENT_MODEL_REGISTRY[record_type]
        pks = list(model.objects.filter(key_digest__in=digests).values_list("pk", flat=True))
        condition |= _epg_filter(record_type, pks)
    impact = _measure(user, condition, ports)
    impact.new_epgs = new_epgs
    impact.risks = _risks(change)
    return impact


def _measure(user: Any, condition: Q, port_digests: list[str]) -> Impact:
    """Count and list the EPGs, their ports, and what is plugged into them."""
    reached = EndpointGroup.objects.filter(condition).values("pk")
    bindings = StaticBinding.objects.filter(Q(epg__in=reached) | Q(key_digest__in=port_digests))
    epgs = EndpointGroup.objects.filter(Q(pk__in=reached) | Q(pk__in=bindings.values("epg_id")))
    visible_epgs = restrict_queryset(epgs, user, "view")
    impact = Impact(
        epgs=list(visible_epgs.select_related("application__tenant", "bridge_domain")[:MAX_LISTED]),
        epg_total=epgs.count(),
        port_total=bindings.values("path_id").distinct().count(),
    )
    impact.hidden_epgs = impact.epg_total - visible_epgs.count()
    shown = restrict_queryset(bindings, user, "view").select_related("path", "epg")[:MAX_LISTED]
    impact.ports = [
        {
            "label": sentence(describe_port(row.path.path_key)),
            "vlan": row.encap_vid,
            "epg": row.epg.name,
            "epg_url": row.epg.get_absolute_url(),
            "url": row.get_absolute_url(),
        }
        for row in shown
    ]
    _add_devices(user, impact, bindings)
    return impact


def _add_devices(user: Any, impact: Impact, bindings: QuerySet) -> None:
    """Find what is plugged into the ports, using the cables recorded in Nautobot."""
    members = PathMember.objects.filter(path__in=bindings.values("path_id"), interface__isnull=False)
    devices = {}
    for member in members.select_related("interface")[:MAX_MEMBERS]:
        device = getattr(getattr(member.interface, "connected_endpoint", None), "device", None)
        if device is not None:
            devices[device.pk] = device
    impact.device_total = len(devices)
    if devices:
        model = type(next(iter(devices.values())))
        visible = restrict_queryset(model.objects.filter(pk__in=list(devices)), user, "view")
        impact.devices = list(visible[:MAX_LISTED])


def _risks(change: Change) -> list[str]:
    """Point out effects that are easy to miss in a list of changed fields."""
    removed = {compute_key_digest(op["key"]) for op in change.operations if op["op"] in ("delete", "withdraw")}
    risks: list[str] = []
    for op in change.operations:
        if op["op"] == "update":
            risks.extend(_update_risks(op))
        elif op["op"] in ("delete", "withdraw"):
            risks.extend(_removal_risks(op["key"], removed))
    return list(dict.fromkeys(risks))


def _update_risks(op: dict[str, Any]) -> list[str]:
    """Return the notable effects of changing one record."""
    label = sentence(record_label(op["key"]))
    old, new = op["before"], op["after"]

    def _changed(part: str, name: str) -> bool:
        return old.get(part, {}).get(name) != new.get(part, {}).get(name)

    rtype, risks = op["key"][0], []
    if rtype == "BridgeDomain" and _changed("fields", "unicast_routing"):
        if new["fields"].get("unicast_routing"):
            risks.append(f"{label}: ACI starts routing. If another router has the same gateway address, both answer.")
        else:
            risks.append(f"{label}: ACI stops routing. Devices that use its gateway lose it.")
    if rtype == "BridgeDomain" and _changed("refs", "context"):
        risks.append(f"{label} moves to another VRF. Everything in it loses its current routes.")
    if rtype == "EndpointGroup" and _changed("refs", "bridge_domain"):
        risks.append(f"{label} moves to another bridge domain, which can change its gateway.")
    if rtype == "StaticBinding" and _changed("fields", "encap_vid"):
        risks.append(f"{label}: the VLAN changes. Whatever is plugged in loses its connection until it changes too.")
    if rtype == "Context" and _changed("fields", "enforcement"):
        risks.append(f"{label}: contract enforcement changes for every EPG in this VRF.")
    return risks


def _removal_risks(key: list[Any], removed: set[str]) -> list[str]:
    """Return the notable effects of removing one record."""
    label = sentence(record_label(key))
    if key[0] == "GatewaySubnet" and compute_key_digest(key[1]) not in removed:
        return [f"{label} is removed. Devices that use it as their gateway lose it."]
    if key[0] != "ContractBinding":
        return []
    contract, role = key[3], key[2]
    remaining = ContractBinding.objects.filter(contract__key_digest=compute_key_digest(contract), role=role)
    if remaining.exclude(key_digest__in=removed).exists():
        return []
    side = "provider" if role == "provide" else "consumer"
    return [f"{sentence(record_label(contract))} is left without a {side}, so it no longer allows any traffic."]


def name_users(user: Any, queryset: QuerySet, describe: Callable[[Any], str]) -> list[str]:
    """Name the records in a queryset that a user may see, and count the others.

    Args:
        user: Requesting user.
        queryset: Records.
        describe: Returns the name of one record.

    Returns:
        Names, ending with a count of hidden records.
    """
    visible = restrict_queryset(queryset, user, "view").distinct()
    names = [describe(row) for row in visible[:10]]
    rest = queryset.distinct().count() - len(names)
    return [*names, f"{rest} more"] if rest and names else names or ([f"{rest} that you can't see"] if rest else [])


def other_users(user: Any, record: Any, excluded_epgs: set[Any]) -> list[str]:
    """Return what else uses a shared record.

    Args:
        user: Requesting user.
        record: Bridge domain, VRF, contract or filter.
        excluded_epgs: EPGs that are being removed.

    Returns:
        Names of other users; empty when nothing else needs it.
    """
    others = EndpointGroup.objects.filter(_epg_filter(record.intent_type, [record.pk])).exclude(pk__in=excluded_epgs)
    users = name_users(
        user, others.select_related("application"), lambda epg: f"EPG {epg.name} in application {epg.application.name}"
    )
    if record.intent_type == "Context" and not users:
        idle = BridgeDomain.objects.filter(context=record).exclude(epgs__in=excluded_epgs)
        users = name_users(user, idle, lambda row: f"bridge domain {row.name}")
    return users
