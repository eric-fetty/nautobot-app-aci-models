"""Read fabric facts, management addresses, TEP pools, fabric policies and port overrides (zero ORM imports)."""

from __future__ import annotations

import re
from collections import defaultdict
from ipaddress import ip_interface
from typing import Any

from nautobot_aci_models.adapters.apic_records import (
    Attrs,
    Key,
    SnapshotReader,
    describe,
    find_record,
    is_yes,
    number,
    vlan_id,
)
from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.intent.canonical import (
    CanonicalCodecError,
    canonical_json_bytes,
    normalize_ip_address,
    normalize_strict_prefix,
)
from nautobot_aci_models.intent.codes import FindingCode
from nautobot_aci_models.intent.paths import parse_access_path_dn, split_dn_segments

_NODE_DN = re.compile(r"^topology/pod-(\d+)/node-(\d+)(?:/|$)")
# APIC keeps the infrastructure VLAN on this EPG.
_INFRA_EPG = "uni/tn-infra/ap-access/epg-default"
# Switches use IDs from 101; lower ones belong to APICs.
_FIRST_SWITCH_ID = 101
_MANAGEMENT_NODES = {"mgmtRsOoBStNode": "oob", "mgmtRsInBStNode": "inband"}
_MANAGEMENT_ATTRS = {"oob": "oobMgmt", "inband": "inbMgmt"}


def read_fabric(reader: SnapshotReader) -> None:
    """Read facts about the fabric as a whole, switch functions, TEP pools and fabric policies.

    Args:
        reader: Snapshot reader, after switches and L3Outs were read.
    """
    _read_fabric_facts(reader)
    _read_node_functions(reader)
    for cls_name, dn, kind, pod_id, pool in _tep_pools(reader):
        try:
            key = ["TepPool", reader.pod(pod_id), kind, normalize_strict_prefix(pool)]
        except CanonicalCodecError:
            continue
        reader.add(key, cls_name, dn)
    _read_fabric_policies(reader)


def _read_fabric_facts(reader: SnapshotReader) -> None:
    """Describe the fabric itself. People own this record, so discovery only completes its blank fields."""
    fields: Attrs = {}
    source = ("topSystem", "uni")
    for dn, attrs in sorted(reader.by_class.get("topSystem", {}).items()):
        if attrs.get("role") == "controller" and "raw_release" not in fields and attrs.get("version"):
            fields |= {"raw_release": attrs["version"], "fabric_id": number(attrs.get("fabricId")) or None}
            source = ("topSystem", dn)
            reader.contributions[source] = canonical_json_bytes(reader.root)
    for attrs in reader.by_class.get("infraRsFuncToEpg", {}).values():
        if attrs.get("tDn") == _INFRA_EPG and vlan_id(attrs.get("encap")):
            fields["infra_vlan"] = vlan_id(attrs["encap"])
    for dn, attrs in reader.by_class.get("bgpAsP", {}).items():
        if dn.startswith("uni/fabric/bgpInstP-") and number(attrs.get("asn")):
            fields["fabric_asn"] = number(attrs["asn"])
            reader.contributions[("bgpAsP", dn)] = canonical_json_bytes(reader.root)
    fields = {name: value for name, value in fields.items() if value is not None}
    if fields:
        reader.mention(reader.root, *source, fields)
        reader.get(reader.root)["fill_blank"] = True


def _read_node_functions(reader: SnapshotReader) -> None:
    """Work out what each switch does. Needs every class that can add a function, or one would be lost."""
    if not reader.was_read("l3extRsNodeL3OutAtt", "bgpRRNodePEp", "topSystem"):
        for draft in reader.drafts.values():
            if draft["key"][0] == "FabricNode":
                draft["fields"].pop("functions", None)
        return
    functions: dict[int, set[str]] = defaultdict(set)
    for draft in reader.drafts.values():
        if draft["key"][0] == "RoutedNode":
            functions[draft["key"][2][2]].add("border")
    for dn, attrs in reader.by_class["bgpRRNodePEp"].items():
        node_id = number(attrs.get("id"))
        if node_id:
            functions[node_id].add("route_reflector")
            reader.contributions[("bgpRRNodePEp", dn)] = canonical_json_bytes(["FabricNode", reader.root, node_id])
    for dn, attrs in reader.by_class["topSystem"].items():
        key = ["FabricNode", reader.root, number(attrs.get("id")) or 0]
        if attrs.get("role") != "controller" and reader.get(key) is not None:
            reader.contributions[("topSystem", dn)] = canonical_json_bytes(key)
            if is_yes(attrs.get("remoteNode")):
                functions[key[2]].add("remote")
    for draft in reader.drafts.values():
        if draft["key"][0] == "FabricNode":
            known = set(draft["fields"].get("functions") or ())
            draft["fields"]["functions"] = sorted(known | functions[draft["key"][2]])


def _tep_pools(reader: SnapshotReader) -> list[tuple[str, str, str, int, str]]:
    """Return ``(class, DN, kind, pod, prefix)`` for every TEP pool."""
    pools = []
    for dn, attrs in reader.by_class.get("fabricSetupP", {}).items():
        if number(attrs.get("podId")) and attrs.get("tepPool") not in (None, "", "0.0.0.0", "0.0.0.0/0"):  # noqa: S104
            pools.append(("fabricSetupP", dn, "internal", int(attrs["podId"]), attrs["tepPool"]))
    for dn, attrs in reader.by_class.get("fabricExtRoutablePodSubnet", {}).items():
        pod = re.search(r"/setupp-(\d+)/", dn)
        if pod and attrs.get("pool"):
            pools.append(("fabricExtRoutablePodSubnet", dn, "external_routable", int(pod[1]), attrs["pool"]))
    return pools


# Management


def read_management(reader: SnapshotReader) -> None:
    """Read management EPGs and the management addresses of switches and APICs.

    Args:
        reader: Snapshot reader, after switches and contracts were read.
    """
    for cls_name, dn, attrs, key in reader.each("mgmtOoB", "mgmtInB"):
        if key and key[0] == "ManagementEpg":
            reader.add(key, cls_name, dn, describe(attrs), {"bridge_domain": None} if cls_name == "mgmtInB" else {})
    for cls_name, dn, attrs, key in reader.each("mgmtRsMgmtBD"):
        target = find_record(reader.root, str(attrs.get("tDn") or ""))[0]
        if key and key[0] == "ManagementEpg" and target and target[0] == "BridgeDomain" and reader.get(target):
            reader.add(key, cls_name, dn, refs={"bridge_domain": target})
    _read_external_management(reader)
    for cls_name, kind in _MANAGEMENT_NODES.items():
        for dn, attrs in sorted(reader.by_class.get(cls_name, {}).items()):
            node = _member(reader, str(attrs.get("tDn") or ""))
            epg = find_record(reader.root, dn)[0]
            for family, address, gateway in (("ipv4", "addr", "gw"), ("ipv6", "v6Addr", "v6Gw")):
                _add_address(
                    reader, node, (kind, family), (cls_name, dn), (attrs.get(address), attrs.get(gateway)), epg
                )
    # Addresses that DHCP or an address pool assigned are only visible on the running system.
    for dn, attrs in sorted(reader.by_class.get("topSystem", {}).items()):
        node = _member(reader, dn)
        for kind, prefix in _MANAGEMENT_ATTRS.items():
            for family, suffix in (("ipv4", ""), ("ipv6", "6")):
                address, mask = attrs.get(f"{prefix}Addr{suffix}"), number(attrs.get(f"{prefix}Addr{suffix}Mask"))
                value = f"{address}/{mask}" if address and mask else None
                gateway = attrs.get(f"{prefix}Gateway{suffix}")
                _add_address(reader, node, (kind, family), ("topSystem", dn), (value, gateway), None)


def _member(reader: SnapshotReader, dn: str) -> Key | None:
    """Return the switch or APIC with a DN, adding a placeholder for switches that never joined."""
    match = _NODE_DN.match(dn)
    if match is None:
        return None
    pod_id, node_id = int(match[1]), int(match[2])
    controller = ["ControllerMember", reader.root, node_id]
    if reader.get(controller) is not None:
        return controller
    return reader.node(pod_id, node_id) if node_id >= _FIRST_SWITCH_ID else None


def _add_address(
    reader: SnapshotReader,
    node: Key | None,
    slot: tuple[str, str],
    origin: tuple[str, str],
    values: tuple[Any, Any],
    epg: Key | None,
) -> None:
    """Add one management address, unless the slot is taken or the address means "not assigned"."""
    address, gateway = values
    if node is None or not address:
        return
    key = ["ManagementAddress", node, *slot]
    try:
        interface = ip_interface(address)
    except ValueError:
        return
    if interface.ip.is_unspecified or interface.ip.is_link_local or reader.get(key) is not None:
        return
    try:
        router = normalize_ip_address(str(gateway or "").split("/", 1)[0])
    except CanonicalCodecError:
        router = None
    fields = {"address": str(interface), "gateway": None if router in ("0.0.0.0", "::") else router}  # noqa: S104
    known_epg = epg if epg and epg[0] == "ManagementEpg" and reader.get(epg) is not None else None
    reader.mention(key, *origin, fields, {"management_epg": known_epg} if reader.was_read("mgmtOoB") else {})
    if origin[0] != "topSystem":
        reader.contributions[origin] = canonical_json_bytes(key)


def _read_external_management(reader: SnapshotReader) -> None:
    """Set the networks that may reach an out-of-band EPG: those that consume a contract it provides."""
    if not reader.was_read("mgmtInstP", "mgmtSubnet", "mgmtRsOoBCons", "mgmtRsOoBProv"):
        return
    prefixes: dict[str, set[str]] = defaultdict(set)
    for dn, attrs in reader.by_class.get("mgmtRsOoBCons", {}).items():
        profile = dn.rsplit("/", 1)[0]
        for subnet_dn, subnet in reader.by_class.get("mgmtSubnet", {}).items():
            if subnet_dn.startswith(f"{profile}/") and subnet.get("ip"):
                try:
                    prefixes[str(attrs.get("tDn"))].add(normalize_strict_prefix(subnet["ip"]))
                except CanonicalCodecError as exc:
                    message = f"Skipped mgmtSubnet '{subnet_dn}': {redact_text(str(exc))}"
                    reader.report(None, FindingCode.INVALID_PATH, message)
    for draft in reader.drafts.values():
        if draft["key"][0] == "ManagementEpg" and draft["key"][2] == "oob":
            draft["fields"]["external_prefixes"] = []
    for dn, attrs in reader.by_class.get("mgmtRsOoBProv", {}).items():
        epg = reader.get(find_record(reader.root, dn)[0])
        if epg is not None and epg["key"][0] == "ManagementEpg":
            known = set(epg["fields"]["external_prefixes"])
            epg["fields"]["external_prefixes"] = sorted(known | prefixes[str(attrs.get("tDn"))])


# Fabric policies


def _read_fabric_policies(reader: SnapshotReader) -> None:
    """Read NTP, DNS, syslog, firmware and maintenance policies, and the switches or pods that use them."""
    policies: dict[str, Key] = {}

    def _add(cls_name: str, kind: str, parameters: Any) -> None:
        for dn, attrs in sorted(reader.by_class.get(cls_name, {}).items()):
            key = ["FabricPolicy", reader.root, kind, attrs.get("name") or split_dn_segments(dn)[-1].split("-", 1)[-1]]
            reader.add(key, cls_name, dn, {"parameters": parameters(dn, attrs), **describe(attrs)})
            policies[dn] = key

    def _children(cls_name: str, parent: str, key: Key, *names: str) -> list[Attrs]:
        rows = []
        for dn, attrs in sorted(reader.by_class.get(cls_name, {}).items()):
            if dn.startswith(f"{parent}/"):
                rows.append({name: attrs[name] for name in names if attrs.get(name)})
                reader.contributions[(cls_name, dn)] = canonical_json_bytes(key)
        return rows

    def _policy(kind: str, attrs: Attrs) -> Key:
        return ["FabricPolicy", reader.root, kind, attrs.get("name")]

    if reader.was_read("datetimeNtpProv"):
        _add(
            "datetimePol",
            "ntp",
            lambda dn, a: {
                "enabled": is_yes(a.get("adminSt")),
                "servers": _children("datetimeNtpProv", dn, _policy("ntp", a), "name", "preferred"),
            },
        )
    if reader.was_read("dnsProv", "dnsDomain"):
        _add(
            "dnsProfile",
            "dns",
            lambda dn, a: {
                "servers": _children("dnsProv", dn, _policy("dns", a), "addr", "preferred"),
                "domains": _children("dnsDomain", dn, _policy("dns", a), "name", "isDefault"),
            },
        )
    if reader.was_read("syslogRemoteDest"):
        _add(
            "syslogGroup",
            "syslog",
            lambda dn, a: {
                "servers": _children("syslogRemoteDest", dn, _policy("syslog", a), "host", "port", "severity")
            },
        )
    _add("firmwareFwP", "firmware", lambda _dn, a: {"version": a.get("version") or ""})
    _add(
        "maintMaintP",
        "maintenance",
        lambda _dn, a: {name: a[name] for name in ("version", "runMode", "graceful") if a.get(name)},
    )
    _assign_policies(reader, policies)


def _assign_policies(reader: SnapshotReader, policies: dict[str, Key]) -> None:
    """Record which switches use a firmware or maintenance policy, and which pods use a time policy."""
    nodes = sorted(draft["key"][2] for draft in reader.drafts.values() if draft["key"][0] == "FabricNode")
    for relation in ("firmwareRsFwgrpp", "maintRsMgrpp"):
        for dn, attrs in reader.by_class.get(relation, {}).items():
            policy, group = policies.get(str(attrs.get("tDn"))), dn.rsplit("/", 1)[0]
            for block_dn, block in reader.by_class.get("fabricNodeBlk", {}).items():
                first, last = number(block.get("from_")), number(block.get("to_"))
                if policy is None or not block_dn.startswith(f"{group}/") or first is None or last is None:
                    continue
                for node_id in (node_id for node_id in nodes if first <= node_id <= last):
                    key = ["PolicyAssignment", policy, ["FabricNode", reader.root, node_id]]
                    reader.mention(key, relation, dn, {})
    groups = {
        dn.rsplit("/", 1)[0]: policies.get(str(attrs.get("tDn")))
        for dn, attrs in reader.by_class.get("fabricRsTimePol", {}).items()
    }
    pods = [draft["key"] for draft in reader.drafts.values() if draft["key"][0] == "Pod"]
    for dn, attrs in reader.by_class.get("fabricRsPodPGrp", {}).items():
        selector = reader.child_attrs("fabricPodS", dn.rsplit("/", 1)[0]) or {}
        policy = groups.get(str(attrs.get("tDn")))
        if policy is not None and str(selector.get("type")).upper() == "ALL":
            for pod in pods:
                reader.mention(["PolicyAssignment", policy, pod], "fabricRsPodPGrp", dn, {})


# Ports


def read_port_overrides(reader: SnapshotReader) -> None:
    """Read EPGs bound to an AAEP, and ports that are configured or shut down directly.

    Args:
        reader: Snapshot reader, after access policies and tenants were read.
    """
    for dn, attrs in sorted(reader.by_class.get("infraRsFuncToEpg", {}).items()):
        aaep = ["AttachableEntityProfile", reader.root, split_dn_segments(dn)[2][len("attentp-") :]]
        epg, rest = find_record(reader.root, str(attrs.get("tDn") or ""))
        vid = vlan_id(attrs.get("encap"))
        if vid is None or not epg or rest or not reader.get(epg) or not reader.get(aaep):
            continue
        attached = reader.epg_domains[canonical_json_bytes(epg)]
        domain = reader.resolving_domain(attached, reader.get(aaep)["refs"]["domains"], vid)
        fields = {
            "encap_vid": vid,
            "mode": attrs.get("mode") or "regular",
            "deployment_immediacy": attrs.get("instrImedcy") or "lazy",
        }
        reader.add(["AaepBinding", aaep, epg], "infraRsFuncToEpg", dn, fields, {"domain": domain})
    for dn, attrs in sorted(reader.by_class.get("infraPortConfig", {}).items()):
        node_id, card, port = (number(attrs.get(name)) for name in ("node", "card", "port"))
        if not node_id or not card or not port:
            continue
        subport = number(attrs.get("subPort"))
        coordinates = f"eth{card}/{port}" + (f"/{subport}" if subport else "")
        fields = {
            "admin_state": not is_yes(attrs.get("shutdown")),
            "breakout_map": None if attrs.get("brkoutMap") in (None, "", "none") else attrs["brkoutMap"],
            "source": "explicit",
            **describe(attrs),
        }
        group = reader.groups.get(str(attrs.get("assocGrp") or ""))
        key = ["DirectPort", reader.node(1, node_id), coordinates]
        reader.add(key, "infraPortConfig", dn, fields, {"policy_group": group})
    for dn, attrs in sorted(reader.by_class.get("fabricRsOosPath", {}).items()):
        try:
            path = parse_access_path_dn(str(attrs.get("tDn") or ""))
        except CanonicalCodecError as exc:
            reader.report(None, FindingCode.INVALID_PATH, f"Skipped fabricRsOosPath '{dn}': {exc}")
            continue
        if path.kind == "port":
            coordinates = f"eth{path.module}/{path.port}" + (f"/{path.subport}" if path.subport else "")
            key = ["DirectPort", reader.node(path.pod_number, path.node_id), coordinates]
            reader.add(key, "fabricRsOosPath", dn, {"admin_state": False, "source": "explicit"})
