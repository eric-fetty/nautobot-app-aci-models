"""Translate APIC managed objects into intent records (zero ORM imports).

``resolve_key`` names the intent record one managed object describes. ``SnapshotReader`` reads a whole
snapshot at once, because most records combine several objects: a bridge domain and its VRF relation, or a
static binding and the domains, pools and AAEPs that explain its VLAN. ``apic_infrastructure`` and
``apic_routing`` read the rest, and ``apic_snapshot`` puts them together.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from nautobot_aci_models.adapters.apic_mapping import APIC_ATTRIBUTE_MAPS, APIC_DEFAULTS, decode_attributes
from nautobot_aci_models.adapters.base import IntentRecord, RecordSet, redact_text
from nautobot_aci_models.intent.canonical import (
    CanonicalCodecError,
    canonical_json_bytes,
    normalize_ip_address,
    normalize_ip_interface,
    normalize_mac_address,
    normalize_strict_prefix,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.paths import ParsedAccessPath, parse_access_path_dn, split_dn_segments
from nautobot_aci_models.intent.registry import ALIASED_RECORD_TYPES

Key = list[Any]
Attrs = dict[str, Any]

# Every APIC ships these in tenant "common". They are incomplete by design and cannot be deleted.
_BUILT_IN_DNS = ("uni/tn-common/out-default/", "uni/tn-common/l2out-default/", "uni/tn-common/cif-default/")
PLACEHOLDER_NODE = "Placeholder: named by controller configuration but not registered in the fabric."
_DEFAULT_MAC = APIC_DEFAULTS[("BridgeDomain", "mac")]

_VMM_PROVIDERS = {
    "VMware": "vmware",
    "OpenShift": "openshift",
    "Kubernetes": "kubernetes",
    "OpenStack": "openstack",
    "Microsoft": "microsoft",
    "Redhat": "redhat",
}
_DOMAIN_PREFIXES = {"phys-": "physical", "l2dom-": "l2_external", "l3dom-": "l3_external", "fc-": "fc"}
_CONTRACT_PREFIXES = {"brc-": "standard", "taboo-": "taboo", "oobbrc-": "oob"}
_POLICY_PREFIXES = {
    "hintfpol-": "link",
    "cdpIfP-": "cdp",
    "lldpIfP-": "lldp",
    "lacplagp-": "lacp",
    "ifPol-": "stp",
    "mcpIfP-": "mcp",
    "l2IfP-": "l2",
    "stormctrlifp-": "storm_control",
}
_BUNDLE_KINDS = {"node": "vpc", "link": "pc"}
_PLAIN_GROUP_PREFIXES = {"brkoutportgrp-": "breakout", "spaccportgrp-": "spine"}
_ATTACHMENT_TYPES = {"ext-svi": "svi", "sub-interface": "subinterface", "l3-port": "routed_port"}
_VLANNS_RE = re.compile(r"^vlanns-\[(?P<name>.+)\]-(?P<allocation>static|dynamic)$")
_ENCAP_BLOCK_RE = re.compile(r"^from-\[vlan-(?P<first>\d+)\]-to-\[vlan-(?P<last>\d+)\]$")


def _value(segment: str, prefix: str) -> str:
    """Return the name part of a DN segment, without the brackets APIC puts around nested DNs."""
    value = segment[len(prefix) :]
    return value[1:-1] if value.startswith("[") and value.endswith("]") else value


def _named(record_type: str) -> Callable[[Key, Key, str], Key]:
    """Build a rule for records keyed by their parent and name."""
    return lambda _root, parent, value: [record_type, parent, value]


def _contract(kind: str) -> Callable[[Key, Key, str], Key]:
    """Build a rule for one contract kind."""
    return lambda _root, parent, value: ["Contract", parent, kind, value]


def _node_key(root: Key, node_dn: str) -> Key:
    """Return the FabricNode key for ``topology/pod-1/node-101``."""
    match = re.match(r"^topology/pod-\d+/node-(\d+)(?:/|$)", node_dn)
    if match is None:
        raise CanonicalCodecError(f"Invalid node DN '{node_dn}'.")
    return ["FabricNode", root, int(match.group(1))]


def _path_key(root: Key, path_dn: str) -> Key:
    """Return the AccessPath key for an APIC path target DN."""
    return ["AccessPath", root, parse_access_path_dn(path_dn).canonical_dn]


def _host_prefix(address: str) -> str:
    """Return a neighbor address as a prefix; APIC omits the mask for a single host."""
    return normalize_strict_prefix(address if "/" in address else f"{address}/{128 if ':' in address else 32}")


def domain_key(root: Key, dn: str) -> Key | None:
    """Return the Domain key for a domain DN, or ``None`` for other objects.

    Args:
        root: Fabric key.
        dn: Domain DN such as ``uni/phys-servers`` or ``uni/vmmp-VMware/dom-vds1``.

    Returns:
        Domain key or ``None``.
    """
    segments = split_dn_segments(dn) if dn else []
    if len(segments) == 2:
        for prefix, kind in _DOMAIN_PREFIXES.items():
            if segments[1].startswith(prefix):
                return ["Domain", root, kind, "", segments[1][len(prefix) :]]
    if len(segments) == 3 and segments[1].startswith("vmmp-") and segments[2].startswith("dom-"):
        provider = _VMM_PROVIDERS.get(segments[1][len("vmmp-") :], "other")
        return ["Domain", root, "vmm", provider, segments[2][len("dom-") :]]
    return None


# Parent record type -> rules for the DN segments that name a child record.
_CHILD_RULES: dict[str, tuple[tuple[str, Callable[[Key, Key, str], Key | None]], ...]] = {
    "AciTenant": (
        ("ctx-", _named("Context")),
        ("BD-", _named("BridgeDomain")),
        ("ap-", _named("ApplicationProfile")),
        ("flt-", _named("Filter")),
        ("out-", _named("L3Out")),
        ("l2out-", _named("L2Out")),
        ("cif-", _named("ContractInterface")),
        ("prof-", _named("RouteProfile")),
        ("relayp-", _named("RelayPolicy")),
        ("oob-", lambda _r, p, v: ["ManagementEpg", p, "oob", v]),
        ("inb-", lambda _r, p, v: ["ManagementEpg", p, "inband", v]),
        *((prefix, _contract(kind)) for prefix, kind in _CONTRACT_PREFIXES.items()),
    ),
    "BridgeDomain": (("subnet-", lambda _r, p, v: ["GatewaySubnet", p, normalize_ip_interface(v)]),),
    "ApplicationProfile": (("epg-", _named("EndpointGroup")), ("esg-", _named("SecurityGroup"))),
    "EndpointGroup": (
        ("subnet-", lambda _r, p, v: ["GatewaySubnet", p, normalize_ip_interface(v)]),
        ("rspathAtt-", lambda r, p, v: ["StaticBinding", p, _path_key(r, v)]),
        ("rsdomAtt-", lambda r, p, v: ["EpgDomain", p, domain_key(r, v)] if domain_key(r, v) else None),
    ),
    "Filter": (("e-", _named("FilterEntry")),),
    "Contract": (("subj-", _named("Subject")), ("tsubj-", _named("Subject"))),
    "L2Out": (("instP-", _named("ExternalEpg")),),
    "L3Out": (
        ("instP-", _named("ExternalEpg")),
        ("lnodep-", _named("LogicalNodeProfile")),
        ("prof-", _named("RouteProfile")),
    ),
    "ExternalEpg": (("extsubnet-", lambda _r, p, v: ["ExternalSubnet", p, normalize_strict_prefix(v)]),),
    "LogicalNodeProfile": (
        ("lifp-", _named("LogicalInterfaceProfile")),
        ("rsnodeL3OutAtt-", lambda r, p, v: ["RoutedNode", p, _node_key(r, v)]),
    ),
    "LogicalInterfaceProfile": (
        ("rspathL3OutAtt-", lambda r, p, v: ["RoutedAttachment", p, parse_access_path_dn(v).canonical_dn]),
    ),
    "RoutedNode": (
        ("rt-", lambda _r, p, v: ["StaticRoute", p, normalize_strict_prefix(v)]),
        ("peerP-", lambda _r, p, v: ["BgpPeer", p, _host_prefix(v)]),
    ),
    "RoutedAttachment": (("peerP-", lambda _r, p, v: ["BgpPeer", p, _host_prefix(v)]),),
    "StaticRoute": (("nh-", lambda _r, p, v: ["NextHop", p, normalize_ip_address(v)]),),
}


def locate(root: Key, dn: str) -> tuple[Key | None, list[str]]:
    """Find the deepest tenant record a DN belongs to.

    Args:
        root: Fabric key.
        dn: Managed object DN.

    Returns:
        Record key (``None`` outside tenants) and the remaining DN segments below that record.
    """
    segments = split_dn_segments(dn)
    if len(segments) < 2 or segments[0] != "uni" or not segments[1].startswith("tn-"):
        return None, segments
    key: Key = ["AciTenant", root, segments[1][3:]]
    for index, segment in enumerate(segments[2:], start=2):
        if segment.startswith("mgmtp-") and index + 1 < len(segments):
            # The management profile only holds the management EPGs.
            continue
        child = None
        for prefix, rule in _CHILD_RULES.get(key[0], ()):
            if segment.startswith(prefix):
                child = rule(root, key, _value(segment, prefix))
                break
        if child is None:
            return key, segments[index:]
        key = child
    return key, []


def find_record(root: Key, dn: str) -> tuple[Key | None, list[str]]:
    """Find a record like :func:`locate`, but treat a blank or invalid DN as one that names nothing.

    APIC leaves the target of an unresolved relation blank, and accepts subnets that are no valid networks.

    Args:
        root: Fabric key.
        dn: Managed object DN, often the target of a relation.

    Returns:
        Record key or ``None``, and the remaining DN segments below that record.
    """
    try:
        return locate(root, dn)
    except CanonicalCodecError:
        return None, []


def _typed_name(segment: str, prefix: str) -> str:
    """Return the name from selector segments such as ``hports-web-typ-range``."""
    return segment[len(prefix) :].rsplit("-typ-", 1)[0]


def _infra_key(root: Key, dn: str, attrs: Attrs) -> Key | None:
    """Resolve access policy objects under ``uni/infra``."""
    segments = split_dn_segments(dn)[2:]
    if not segments:
        return None
    if segments[0] == "funcprof":
        if len(segments) == 2 and segments[1].startswith("accportgrp-"):
            return ["PolicyGroup", root, "access", segments[1][len("accportgrp-") :]]
        if len(segments) == 2 and segments[1].startswith("accbundle-") and attrs.get("lagT") in _BUNDLE_KINDS:
            return ["PolicyGroup", root, _BUNDLE_KINDS[attrs["lagT"]], segments[1][len("accbundle-") :]]
        for prefix, kind in _PLAIN_GROUP_PREFIXES.items():
            if len(segments) == 2 and segments[1].startswith(prefix):
                return ["PolicyGroup", root, kind, segments[1][len(prefix) :]]
        return None

    head = segments[0]
    if match := _VLANNS_RE.match(head):
        pool = ["VlanPool", root, match["name"], match["allocation"]]
        if len(segments) == 1:
            return pool
        block = _ENCAP_BLOCK_RE.match(segments[1])
        return ["VlanBlock", pool, int(block["first"]), int(block["last"])] if block else None
    if head.startswith("attentp-"):
        return ["AttachableEntityProfile", root, head[len("attentp-") :]]
    if head.startswith("nprof-"):
        profile = ["SwitchProfile", root, head[len("nprof-") :]]
        if len(segments) == 1 or not segments[1].startswith("leaves-"):
            return profile
        selector = ["SwitchSelector", profile, _typed_name(segments[1], "leaves-")]
        if len(segments) == 3 and {"from_", "to_"} <= set(attrs):
            return ["NodeBlock", selector, int(attrs["from_"]), int(attrs["to_"])]
        return selector
    if head.startswith("accportprof-"):
        profile = ["InterfaceProfile", root, head[len("accportprof-") :]]
        if len(segments) == 1 or not segments[1].startswith("hports-"):
            return profile
        selector = ["PortSelector", profile, _typed_name(segments[1], "hports-")]
        for prefix in ("portblk-", "subportblk-"):
            if len(segments) == 3 and segments[2].startswith(prefix):
                return ["PortBlock", selector, segments[2][len(prefix) :]]
        return selector
    if len(segments) == 1:
        for prefix, kind in _POLICY_PREFIXES.items():
            if head.startswith(prefix):
                return ["InterfacePolicy", root, kind, head[len(prefix) :]]
    return None


def _topology_key(root: Key, cls_name: str, dn: str, attrs: Attrs) -> Key | None:
    """Resolve pods, nodes, links, vPC pairs and paths."""
    if cls_name == "fabricPod":
        return ["Pod", root, int(attrs.get("id") or dn.rsplit("pod-", 1)[1])]
    if cls_name in ("fabricNode", "fabricNodeIdentP"):
        node_id = int(attrs.get("nodeId") or attrs["id"])
        return ["ControllerMember" if attrs.get("role") == "controller" else "FabricNode", root, node_id]
    if cls_name == "fabricPathEp":
        return _path_key(root, dn)
    if cls_name == "fabricExplicitGEp":
        return ["ProtectionGroup", root, int(attrs["id"])] if attrs.get("id") else None
    if cls_name == "fabricLink":
        ends = []
        for side in ("1", "2"):
            port = f"eth{attrs[f's{side}']}/{attrs[f'p{side}']}"
            if attrs.get(f"sp{side}") not in (None, "", "0"):
                port += f"/{attrs[f'sp{side}']}"
            ends.append(f"{attrs[f'n{side}']}:{port}")
        return ["NodeLink", root, *sorted(ends)]
    return None


def named_target(root: Key, attrs: Attrs, record_type: str) -> Key | None:
    """Return the record a relation points at, using the target DN APIC resolved."""
    target_dn = str(attrs.get("tDn") or "")
    if not target_dn:
        return None
    key, rest = locate(root, target_dn)
    return key if key is not None and not rest and key[0] == record_type else None


_ROLE_CLASSES: dict[str, tuple[str, str]] = {
    "fvRsProv": ("provide", "Contract"),
    "fvRsCons": ("consume", "Contract"),
    "fvRsConsIf": ("consume_interface", "ContractInterface"),
    "fvRsProtBy": ("protect", "Contract"),
    "vzRsAnyToProv": ("provide", "Contract"),
    "vzRsAnyToCons": ("consume", "Contract"),
    "vzRsAnyToConsIf": ("consume_interface", "ContractInterface"),
    "fvRsIntraEpg": ("intra", "Contract"),
    "mgmtRsOoBProv": ("provide", "Contract"),
}


def _tenant_relation_key(root: Key, cls_name: str, dn: str, attrs: Attrs) -> Key | None:
    """Resolve tenant objects whose key needs an attribute or a relation target."""
    owner, rest = locate(root, dn)
    if owner is None:
        return None
    if cls_name in _ROLE_CLASSES:
        role, target_type = _ROLE_CLASSES[cls_name]
        target = named_target(root, attrs, target_type)
        return ["ContractBinding", owner, role, target] if target else None
    if cls_name in ("vzRsSubjFiltAtt", "vzRsDenyRule", "vzRsFiltAtt"):
        direction = {"intmnl": "in", "outtmnl": "out"}.get(rest[0], "both") if rest else "both"
        target = named_target(root, attrs, "Filter")
        return ["SubjectFilter", owner, direction, target] if target and owner[0] == "Subject" else None
    if cls_name == "fvRsBDToOut":
        target = named_target(root, attrs, "L3Out")
        return ["BdOutside", owner, target] if target else None
    if cls_name == "l3extMember":
        return ["RoutedAddress", owner, attrs["side"], normalize_ip_interface(attrs["addr"])]
    if cls_name == "l3extIp":
        side = rest[0][len("mem-") :] if rest and rest[0].startswith("mem-") else "single"
        return ["RoutedAddress", owner, side, normalize_ip_interface(attrs["addr"])]
    if owner[0] == "SecurityGroup":
        return _selector_key(root, cls_name, owner, attrs)
    return owner


def _selector_key(root: Key, cls_name: str, owner: Key, attrs: Attrs) -> Key | None:
    """Resolve ESG selectors; expressions other than one IP prefix are left as observations."""
    if cls_name == "fvEPgSelector":
        epg, rest = locate(root, str(attrs.get("matchEpgDn") or ""))
        return ["SecuritySelector", owner, "epg", epg[2]] if epg and not rest and epg[0] == "EndpointGroup" else None
    if cls_name == "fvEPSelector":
        match = re.match(r"^ip\s*==\s*'([^']+)'$", str(attrs.get("matchExpression") or ""))
        return ["SecuritySelector", owner, "ip_prefix", _host_prefix(match[1])] if match else None
    if cls_name == "fvTagSelector":
        return ["SecuritySelector", owner, "tag", str(attrs["matchKey"])] if attrs.get("matchKey") else None
    return owner


# These only complete other records, so on their own they describe none.
_SUPPORTING_CLASSES = frozenset(
    {
        "bgpRsPeerToProfile",
        "l3extRsInstPToProfile",
        "l3extRsSubnetToProfile",
        "mgmtInstP",
        "mgmtRsInBStNode",
        "mgmtRsOoBCons",
        "mgmtRsOoBStNode",
        "mgmtSubnet",
        "rtctrlAttrP",
        "rtctrlCtxP",
        "rtctrlMatchCommFactor",
        "rtctrlMatchRtDest",
        "rtctrlRsCtxPToSubjP",
        "rtctrlRsScopeToAttrP",
        "rtctrlSetAddComm",
        "rtctrlSetASPathASN",
        "rtctrlSetComm",
        "rtctrlSetPref",
        "rtctrlSetRtMetric",
        "rtctrlSetTag",
        "rtctrlSubjP",
    }
)


def resolve_key(root: Key, cls_name: str, dn: str, attrs: Attrs) -> Key | None:
    """Return the intent record key that one APIC managed object describes.

    Args:
        root: Fabric key ``["Fabric", "<slug>"]``.
        cls_name: APIC class name.
        dn: Managed object DN.
        attrs: Managed object attributes.

    Returns:
        Record key, or ``None`` when the class has no record or its target cannot be determined.
    """
    if cls_name in _SUPPORTING_CLASSES:
        return None
    if dn.startswith(("topology/", "uni/fabric/", "uni/controller/")):
        return _topology_key(root, cls_name, dn, attrs)
    if dn.startswith("uni/infra/"):
        return _infra_key(root, dn, attrs)
    if dn.startswith("uni/tn-"):
        return _tenant_relation_key(root, cls_name, dn, attrs)
    if dn.startswith("uni/"):
        return domain_key(root, "/".join(split_dn_segments(dn)[: 3 if dn.startswith("uni/vmmp-") else 2]))
    return None


def describe(attrs: Attrs) -> Attrs:
    """Return the description, and the alias of objects that have one."""
    alias = {"alias": attrs["nameAlias"]} if "nameAlias" in attrs else {}
    return {"description": attrs.get("descr"), **alias}


def _icmp_type(attrs: Attrs) -> str | None:
    """Return the ICMP type of a filter entry. APIC reports both versions, but only one can apply."""
    is_v6 = attrs.get("prot") == "icmpv6" or attrs.get("etherT") == "ipv6"
    value = attrs.get("icmpv6T" if is_v6 else "icmpv4T")
    return None if value in (None, "", "unspecified") else value


def is_yes(value: Any) -> bool:
    """Return True for the values APIC uses for a setting that is on."""
    return str(value) in ("yes", "on", "enabled", "true")


def flags(value: Any) -> set[str]:
    """Split a comma-separated list of options."""
    return {part.strip() for part in str(value or "").split(",") if part.strip()}


def identifiers(attrs: Attrs, names: dict[str, str]) -> Attrs:
    """Return generated identifiers; APIC reports 0 or "any" until it has assigned one."""
    return {name: number(attrs[attr]) or None for name, attr in names.items() if attr in attrs}


def number(value: Any) -> int | None:
    """Return a whole number, or ``None`` for words such as "unspecified"."""
    return int(value) if str(value).isdigit() else None


def _percent(value: Any) -> int:
    """Return a storm control rate as a whole percentage. No limit, or a word such as "unspecified", means 100."""
    return round(float(value)) if re.fullmatch(r"\d+(?:\.\d+)?", str(value or "")) else 100


def vlan_id(value: Any) -> int | None:
    """Return the VLAN in ``vlan-100``, or ``None`` for other encapsulations."""
    prefix, _, digits = str(value or "").partition("-")
    return int(digits) if prefix == "vlan" and digits.isdigit() else None


def _policy_fields(kind: str, attrs: Attrs) -> dict[str, Any]:
    """Translate one interface policy."""
    if kind == "link":
        return {"speed": attrs.get("speed"), "auto_neg": is_yes(attrs.get("autoNeg")), "fec": attrs.get("fecMode")}
    if kind in ("cdp", "mcp"):
        return {f"{kind}_enabled": is_yes(attrs.get("adminSt"))}
    if kind == "lldp":
        return {"lldp_receive": is_yes(attrs.get("adminRxSt")), "lldp_transmit": is_yes(attrs.get("adminTxSt"))}
    if kind == "lacp":
        return {
            "lacp_mode": attrs.get("mode"),
            "min_links": number(attrs.get("minLinks")),
            "max_links": number(attrs.get("maxLinks")),
            "lacp_controls": sorted(flags(attrs.get("ctrl"))),
        }
    if kind == "stp":
        options = flags(attrs.get("ctrl"))
        return {"stp_bpdu_guard": "bpdu-guard" in options, "stp_bpdu_filter": "bpdu-filter" in options}
    if kind == "l2":
        return {"vlan_scope": "portLocal" if str(attrs.get("vlanScope")).lower() == "portlocal" else "portGlobal"}
    return _storm_fields(attrs)


def _storm_fields(attrs: Attrs) -> dict[str, Any]:
    """Translate storm control, which limits either all traffic or each kind of traffic separately."""
    split = str(attrs.get("isUcMcBcStormPktCfgValid")).lower() == "valid"
    names = {"storm_rate": "", "storm_broadcast_rate": "bc", "storm_multicast_rate": "mc", "storm_unicast_rate": "uuc"}

    def _attr(prefix: str, suffix: str) -> Any:
        return attrs.get(f"{prefix}Rate{suffix}" if prefix else f"rate{suffix}")

    used = [prefix for prefix in names.values() if bool(prefix) == split]
    in_packets = any(number(_attr(prefix, "Pps")) is not None for prefix in used)
    fields: dict[str, Any] = {"storm_unit": "pps" if in_packets else "percent"}
    for name, prefix in names.items():
        if prefix not in used:
            fields[name] = None
        else:
            fields[name] = number(_attr(prefix, "Pps")) if in_packets else _percent(_attr(prefix, ""))
    if "stormCtrlAction" in attrs:
        fields["storm_action"] = attrs["stormCtrlAction"]
    return fields


_PORT_BLOCK_ATTRS = {
    "from_module": "fromCard",
    "from_port": "fromPort",
    "to_module": "toCard",
    "to_port": "toPort",
    "from_subport": "fromSubPort",
    "to_subport": "toSubPort",
}
_EXTERNAL_SUBNET_FLAGS = {
    "scope": {
        "import-security": "classify",
        "import-rtctrl": "import_control",
        "export-rtctrl": "export_control",
        "shared-rtctrl": "shared_route_control",
        "shared-security": "shared_security",
    },
    "aggregate": {
        "import-rtctrl": "aggregate_import",
        "export-rtctrl": "aggregate_export",
        "shared-rtctrl": "aggregate_shared",
    },
}
# Relation classes that set one reference on the record that owns them: class -> (reference, target record type).
_REFERENCE_CLASSES: dict[str, tuple[str, str]] = {
    "fvRsCtx": ("context", "Context"),
    "fvRsBd": ("bridge_domain", "BridgeDomain"),
    "fvRsScope": ("context", "Context"),
    "l3extRsEctx": ("context", "Context"),
    "l2extRsEBd": ("bridge_domain", "BridgeDomain"),
    "vzRsIf": ("source_contract", "Contract"),
}
# Record types that other objects extend or belong to -> the class that proves they were collected.
_PARENT_CLASSES = {
    "BridgeDomain": "fvBD",
    "L2Out": "l2extOut",
    "L3Out": "l3extOut",
    "ContractInterface": "vzCPIf",
    "EndpointGroup": "fvAEPg",
    "SecurityGroup": "fvESg",
    "ExternalEpg": "l3extInstP",
    "Context": "fvCtx",
    "RoutedNode": "l3extRsNodeL3OutAtt",
    "RoutedAttachment": "l3extRsPathL3OutAtt",
    "StaticRoute": "ipRouteP",
    "ManagementEpg": "mgmtOoB",
}
# Values that are blank when the controller has no such relation: record type -> (section, name, class of the relation).
_BLANK_WITHOUT_RELATION: dict[str, tuple[tuple[str, str, str], ...]] = {
    "Domain": (("refs", "vlan_pool", "infraRsVlanNs"),),
    "L3Out": (
        ("refs", "domain", "l3extRsL3DomAtt"),
        ("fields", "ospf_area", "ospfExtP"),
        ("fields", "ospf_area_type", "ospfExtP"),
        ("fields", "eigrp_asn", "eigrpExtP"),
    ),
    "PolicyGroup": (("refs", "aaep", "infraRsAttEntP"),),
    "PortSelector": (("refs", "policy_group", "infraRsAccBaseGrp"),),
}
# Record types that are kept when one of their references cannot be used.
_KEPT_WITHOUT = {"BridgeDomain": "bridge domain", "L3Out": "L3Out"}
_TARGET_LABELS = {"Context": "VRF", "BridgeDomain": "bridge domain", "Contract": "contract"}
_POLICY_RELATIONS = frozenset(
    {
        "infraRsHIfPol",
        "infraRsCdpIfPol",
        "infraRsLldpIfPol",
        "infraRsLacpPol",
        "infraRsStpIfPol",
        "infraRsMcpIfPol",
        "infraRsL2IfPol",
        "infraRsStormctrlIfPol",
    }
)


class SnapshotReader:
    """Accumulates the records described by one snapshot."""

    def __init__(
        self, root: Key, known_vpc_pairs: dict[tuple[int, int], int], collected: Iterable[str] | None = None
    ) -> None:
        """Start an empty snapshot.

        ``known_vpc_pairs`` maps leaf pairs to protection groups already in Nautobot. ``collected`` names the
        classes that were read; without it, only classes that have objects count as read.
        """
        self.root = root
        self.collected = None if collected is None else frozenset(collected)
        self.vpc_pairs = dict(known_vpc_pairs)
        self.by_class: dict[str, dict[str, Attrs]] = defaultdict(dict)
        self.drafts: dict[bytes, dict[str, Any]] = {}
        self.contributions: dict[tuple[str, str], bytes] = {}
        self.findings: list[FindingItem] = []
        self.bundles: dict[str, Key] = {}
        self.pool_blocks: dict[bytes, list[tuple[int, int]]] = defaultdict(list)
        self.incomplete: dict[bytes, str] = {}
        self.groups: dict[str, Key] = {}
        self.epg_domains: dict[bytes, list[Key]] = defaultdict(list)
        self.unpaired: Counter[tuple[int, int]] = Counter()

    def was_read(self, *class_names: str) -> bool:
        """Return True when a missing object of these classes is known to be absent."""
        known = self.by_class if self.collected is None else self.collected
        return all(name in known for name in class_names)

    # Record assembly

    def add(
        self, key: Key | None, cls_name: str, dn: str, fields: Attrs | None = None, refs: Attrs | None = None
    ) -> None:
        """Create or extend the record that an object describes. Without a key, no record describes it."""
        if key is None:
            return
        identity = canonical_json_bytes(key)
        self._extend(key, cls_name, dn, fields, refs)
        self.contributions[(cls_name, dn)] = identity

    def mention(self, key: Key, cls_name: str, own_dn: str, fields: Attrs, refs: Attrs | None = None) -> None:
        """Create a record that another object only refers to, identified by its own DN."""
        self._extend(key, cls_name, own_dn, fields, refs)

    def _extend(self, key: Key, cls_name: str, dn: str, fields: Attrs | None, refs: Attrs | None) -> None:
        draft = self.drafts.setdefault(
            canonical_json_bytes(key),
            {"key": key, "fields": {}, "refs": {}, "external_key": dn, "vendor_class": cls_name},
        )
        draft["fields"].update(fields or {})
        draft["refs"].update(refs or {})

    def add_facts(self, key: Key, facts: Attrs) -> None:
        """Remember what the controller generated or measured for a record."""
        draft = self.get(key)
        if draft is not None:
            draft.setdefault("facts", {}).update(facts)

    def get(self, key: Key) -> dict[str, Any] | None:
        """Return the record already collected for ``key``."""
        return self.drafts.get(canonical_json_bytes(key))

    def report(self, key: Key | None, code: str, message: str, remediation: str = "") -> None:
        """Record something the operator should know about the controller configuration."""
        self.findings.append(
            FindingItem(
                code=code,
                severity=FindingSeverity.WARNING,
                record_key=key or self.root,
                message=message,
                remediation=remediation,
            )
        )

    def each(self, *class_names: str) -> Iterable[tuple[str, str, Attrs, Key | None]]:
        """Yield ``(class, dn, attributes, key)`` for every object of the given classes, parents first."""
        for cls_name in class_names:
            for dn, attrs in sorted(self.by_class.get(cls_name, {}).items(), key=lambda item: (len(item[0]), item[0])):
                if f"{dn}/".startswith(_BUILT_IN_DNS):
                    continue
                try:
                    yield cls_name, dn, attrs, resolve_key(self.root, cls_name, dn, attrs)
                except (CanonicalCodecError, KeyError, ValueError) as exc:
                    self.report(None, FindingCode.INVALID_PATH, f"Skipped {cls_name} '{dn}': {redact_text(str(exc))}")

    def _is_orphan(self, parent: Key) -> bool:
        """Return True when the parent's class was collected but the parent itself could not be used."""
        witness = _PARENT_CLASSES.get(parent[0])
        return witness is None or (witness in self.by_class and self.get(parent) is None)

    def child_attrs(self, cls_name: str, dn: str) -> Attrs | None:
        """Return the attributes of a specific object, if it was collected."""
        return self.by_class.get(cls_name, {}).get(dn)

    # Topology

    def pod(self, pod_id: int) -> Key:
        """Return the pod key, adding the pod when only other objects mention it."""
        key = ["Pod", self.root, pod_id]
        if self.get(key) is None:
            self.mention(key, "fabricPod", f"topology/pod-{pod_id}", {"name": f"pod-{pod_id}"})
        return key

    def node(self, pod: int, node_id: int) -> Key:
        """Return the leaf key, adding a placeholder for switches that configuration names but are not registered."""
        key = ["FabricNode", self.root, node_id]
        if self.get(key) is None:
            fields = {"name": f"node-{node_id}", "role": "leaf", "tier": 1, "description": PLACEHOLDER_NODE}
            self.mention(key, "fabricNode", f"topology/pod-{pod}/node-{node_id}", fields, {"pod": self.pod(pod)})
            self.drafts[canonical_json_bytes(key)]["is_placeholder"] = True
            self.report(
                key,
                FindingCode.UNREGISTERED_NODE,
                f"Node {node_id} is used by controller configuration but is not registered in the fabric. "
                "A placeholder leaf was used.",
            )
        return key

    def path(self, path_dn: str, *, configured: bool = True) -> Key:
        """Return the access path key, adding the path. A vPC without a protection group names its two leaves."""
        parsed = parse_access_path_dn(path_dn)
        key = ["AccessPath", self.root, parsed.canonical_dn]
        if self.get(key) is not None:
            return key
        fields: Attrs = {"kind": parsed.kind}
        refs: Attrs = {"pod": self.pod(parsed.pod_number)}
        if parsed.kind == "vpc":
            pair = (parsed.node_id, parsed.peer_node_id)
            refs |= {"protection_group": None, "node": None, "peer_node": None}
            if pair in self.vpc_pairs:
                refs["protection_group"] = ["ProtectionGroup", self.root, self.vpc_pairs[pair]]
            else:
                self.unpaired[pair] += configured
                refs["node"], refs["peer_node"] = (self.node(parsed.pod_number, node_id) for node_id in pair)
        else:
            refs["node"] = self.node(parsed.pod_number, parsed.node_id)
        if parsed.kind == "fex":
            refs["fex"] = ["FabricExtender", refs["node"], parsed.fex_id]
            if self.get(refs["fex"]) is None:
                fex_dn = parsed.canonical_dn.rsplit("/pathep-", 1)[0]
                self.mention(refs["fex"], "eqptExtCh", fex_dn, {"name": f"fex-{parsed.fex_id}"})
        if parsed.kind in ("port", "fex"):
            fields |= {"module": parsed.module, "port": parsed.port, "subport": parsed.subport}
        else:
            fields["bundle_name"] = parsed.bundle_name
            if parsed.bundle_name in self.bundles or self.was_read("infraAccBndlGrp"):
                refs["policy_group"] = self.bundles.get(parsed.bundle_name)
        self.mention(key, "fabricPathEp", parsed.canonical_dn, fields, refs)
        return key

    def read_topology(self) -> None:
        """Read pods, switches, controllers, links and vPC pairs."""
        for cls_name, dn, attrs, key in self.each("fabricPod"):
            kind = "legacy_virtual" if attrs.get("podType") == "virtual" else "physical"
            self.add(key, cls_name, dn, {"name": f"pod-{key[2]}", "kind": kind})
        # fabricNode describes joined switches; fabricNodeIdentP also lists switches registered ahead of time.
        for cls_name, dn, attrs, key in self.each("fabricNode", "fabricNodeIdentP"):
            match = re.match(r"^topology/pod-(\d+)/", dn)
            pod = self.pod(int(match[1] if match else attrs.get("podId") or 1))
            if key[0] == "ControllerMember":
                virtual = "VIRTUAL" in str(attrs.get("model", "")).upper() or attrs.get("apicType") == "vapic"
                form_factor = "virtual" if virtual else "physical"
                self.add(key, cls_name, dn, {"role": "active", "form_factor": form_factor}, {"pod": pod})
                self._describe_hardware(key, attrs, node_name=attrs.get("name"), serial=attrs.get("serial"))
                continue
            if self.get(key) is not None:
                # The registration holds the description, even after the switch has joined.
                self.add(key, cls_name, dn, {"description": attrs.get("descr") or ""})
                continue
            role = "spine" if attrs.get("role") == "spine" else "leaf"
            node_type = str(attrs.get("nodeType") or "")
            fields = {
                "name": attrs.get("name") or f"node-{key[2]}",
                "role": role,
                "planned_serial": attrs.get("serial"),
                "functions": ["remote"] if node_type.startswith("remote-leaf") else [],
                "description": attrs.get("descr") or "",
            }
            if role == "leaf":
                fields["tier"] = 2 if node_type == "tier-2-leaf" else 1
            assigned = attrs.get("address") not in (None, "", "0.0.0.0")  # noqa: S104 - APIC's "not assigned" address
            fields["tep"] = attrs["address"] if assigned else None
            if "nameAlias" in attrs:
                fields["alias"] = attrs["nameAlias"]
            self.add(key, cls_name, dn, fields, {"pod": pod})
            if cls_name == "fabricNode":
                self._describe_hardware(key, attrs)
        for cls_name, dn, attrs, key in self.each("fabricLink"):
            nodes = [["FabricNode", self.root, int(end.split(":", 1)[0])] for end in key[2:]]
            if all(self.get(node) is not None for node in nodes):
                self.add(key, cls_name, dn, {"role": "fabric"}, {"node_a": nodes[0], "node_b": nodes[1]})
        self._read_vpc_pairs()

    def _describe_hardware(self, key: Key, attrs: Attrs, **more: Any) -> None:
        """Remember the model and release that a joined node reports."""
        facts = {"hardware_model": attrs.get("model"), "running_release": attrs.get("version"), **more}
        self.add_facts(key, {name: value or "" for name, value in facts.items()})

    def _read_vpc_pairs(self) -> None:
        """Read explicit vPC protection groups and their two members."""
        members: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for dn, attrs in self.by_class.get("fabricNodePEp", {}).items():
            members[dn.rsplit("/", 1)[0]].append((int(attrs["id"]), int(attrs.get("podId") or 1)))
            self.contributions.pop(("fabricNodePEp", dn), None)
        for cls_name, dn, attrs, key in self.each("fabricExplicitGEp"):
            pair = sorted(members.get(dn, ()))
            if key is None or len(pair) != 2:
                continue
            nodes = [self.node(pod, node_id) for node_id, pod in pair]
            fields = {"name": attrs["name"], "mode": "explicit"}
            assigned = attrs.get("virtualIp") not in (None, "", "0.0.0.0", "0.0.0.0/0")  # noqa: S104
            fields["virtual_tep"] = attrs["virtualIp"].split("/")[0] if assigned else None
            self.add(key, cls_name, dn, fields, {"node_a": nodes[0], "node_b": nodes[1]})
            for node_id, _pod in pair:
                self.contributions[("fabricNodePEp", f"{dn}/nodepep-{node_id}")] = canonical_json_bytes(key)
            # A group already in Nautobot keeps its ID, because a leaf can belong to only one group.
            self.vpc_pairs.setdefault((pair[0][0], pair[1][0]), key[2])

    # Access policies

    def read_access(self) -> None:
        """Read VLAN pools, domains, AAEPs, interface policies, policy groups and profiles."""
        for cls_name, dn, attrs, key in self.each("fvnsVlanInstP"):
            if key:
                self.add(key, cls_name, dn, describe(attrs))
        for cls_name, dn, attrs, key in self.each("fvnsEncapBlk"):
            if key:
                fields = {"allocation": attrs.get("allocMode") or "inherit", "role": attrs.get("role") or "external"}
                self.add(key, cls_name, dn, fields | describe(attrs))
                self.pool_blocks[canonical_json_bytes(key[1])].append((key[2], key[3]))
        for cls_name, dn, attrs, key in self.each("physDomP", "vmmDomP", "l2extDomP", "l3extDomP", "fcDomP"):
            if key:
                encap = "vsan" if cls_name == "fcDomP" else "vxlan" if attrs.get("encapMode") == "vxlan" else "vlan"
                alias = {"alias": attrs["nameAlias"]} if "nameAlias" in attrs else {}
                self.add(key, cls_name, dn, {"encap_type": encap, **alias})
        for cls_name, dn, attrs, key in self.each("infraRsVlanNs"):
            pool = resolve_key(self.root, "fvnsVlanInstP", str(attrs.get("tDn") or ""), {})
            if key and pool and self.get(key) is not None:
                self.add(key, cls_name, dn, refs={"vlan_pool": pool})
        self._read_aaeps()
        for cls_name, dn, attrs, key in self.each(
            "fabricHIfPol", "cdpIfPol", "lldpIfPol", "lacpLagPol", "stpIfPol", "mcpIfPol", "l2IfPol", "stormctrlIfPol"
        ):
            # uni/fabric holds the policies of fabric uplinks, which are a different namespace.
            if key and key[0] == "InterfacePolicy":
                self.add(key, cls_name, dn, _policy_fields(key[2], attrs) | describe(attrs))
        self._read_policy_groups()
        self._read_profiles()

    def _read_aaeps(self) -> None:
        for cls_name, dn, attrs, key in self.each("infraAttEntityP"):
            infra_vlan = self.child_attrs("infraProvAcc", f"{dn}/provacc") is not None
            if infra_vlan:
                self.contributions[("infraProvAcc", f"{dn}/provacc")] = canonical_json_bytes(key)
            self.add(key, cls_name, dn, {"infra_vlan_enabled": infra_vlan} | describe(attrs), {"domains": []})
        for cls_name, dn, attrs, key in self.each("infraRsDomP"):
            domain = domain_key(self.root, str(attrs.get("tDn") or ""))
            draft = self.get(key) if key else None
            if draft is not None and domain is not None and self.get(domain) is not None:
                draft["refs"]["domains"].append(domain)
                self.contributions[(cls_name, dn)] = canonical_json_bytes(key)

    def _read_policy_groups(self) -> None:
        groups: dict[str, Key] = {}
        for cls_name, dn, attrs, key in self.each("infraAccPortGrp", "infraAccBndlGrp"):
            if key:
                self.add(key, cls_name, dn, describe(attrs), {"policies": []})
                groups[dn] = key
                if cls_name == "infraAccBndlGrp":
                    self.bundles[key[3]] = key
        for cls_name, dn, attrs, key in self.each("infraSpAccPortGrp", "infraBrkoutPortGrp"):
            if key:
                breakout = {"breakout_map": attrs.get("brkoutMap")} if cls_name == "infraBrkoutPortGrp" else {}
                self.add(key, cls_name, dn, describe(attrs) | breakout, {"policies": []})
                groups[dn] = key
        self.groups = groups
        for cls_name in ("infraRsAttEntP", *sorted(_POLICY_RELATIONS)):
            for dn, attrs in self.by_class.get(cls_name, {}).items():
                key = groups.get(dn.rsplit("/", 1)[0])
                target_dn = str(attrs.get("tDn") or "")
                if key is None or not target_dn.startswith("uni/infra/"):
                    continue
                # A blank policy name means "use the default", which is not a choice anyone made.
                if cls_name in _POLICY_RELATIONS and not any(
                    value for name, value in attrs.items() if name.startswith("tn") and name.endswith("Name")
                ):
                    continue
                target = resolve_key(self.root, "", target_dn, {})
                if target is None or self.get(target) is None:
                    continue
                draft = self.drafts[canonical_json_bytes(key)]
                if cls_name == "infraRsAttEntP":
                    draft["refs"]["aaep"] = target
                else:
                    draft["refs"]["policies"].append(target)
                self.contributions[(cls_name, dn)] = canonical_json_bytes(key)

    def _read_profiles(self) -> None:
        for cls_name, dn, attrs, key in self.each("infraAccPortP"):
            self.add(key, cls_name, dn, describe(attrs))
        # Spine and FEX profiles use the same classes as leaf profiles, but no record describes them.
        for cls_name, dn, attrs, key in self.each("infraHPortS"):
            if key:
                self.add(key, cls_name, dn, describe(attrs))
        for cls_name, dn, attrs, key in self.each("infraRsAccBaseGrp"):
            group = self.groups.get(str(attrs.get("tDn") or ""))
            if key and group and self.get(key) is not None:
                self.add(key, cls_name, dn, refs={"policy_group": group})
        for cls_name, dn, attrs, key in self.each("infraPortBlk", "infraSubPortBlk"):
            if key is None:
                continue
            fields = {name: number(attrs.get(attr)) for name, attr in _PORT_BLOCK_ATTRS.items() if attr in attrs}
            self.add(key, cls_name, dn, fields | describe(attrs))
        for cls_name, dn, attrs, key in self.each("infraNodeP"):
            self.add(key, cls_name, dn, describe(attrs), {"interface_profiles": []})
        for cls_name, dn, attrs, key in self.each("infraRsAccPortP"):
            target = resolve_key(self.root, "infraAccPortP", str(attrs.get("tDn") or ""), {})
            draft = self.get(key) if key else None
            if draft is not None and target is not None and self.get(target) is not None:
                draft["refs"]["interface_profiles"].append(target)
                self.contributions[(cls_name, dn)] = canonical_json_bytes(key)
        for cls_name, dn, attrs, key in self.each("infraLeafS", "infraNodeBlk"):
            if key:
                self.add(key, cls_name, dn, describe(attrs))

    # Tenants

    def read_tenants(self) -> None:
        """Read tenant networking, contracts and security groups."""
        for cls_name, dn, attrs, key in self.each(
            "fvTenant", "fvCtx", "fvBD", "fvAp", "fvAEPg", "fvSubnet", "vzFilter", "vzEntry", "vzBrCP"
        ):
            if cls_name == "fvAEPg" and is_yes(attrs.get("isAttrBasedEPg")):
                self.report(
                    key,
                    FindingCode.UNVERIFIED_FEATURE,
                    f"Micro-segmented EPG '{key[2]}' was not imported; APIC does not name its base EPG.",
                )
                continue
            icmp = {"icmp_type": _icmp_type(attrs)} if "icmpv4T" in attrs or "icmpv6T" in attrs else {}
            self.add(key, cls_name, dn, self._decoded(cls_name, attrs) | icmp)
        for cls_name, dn, attrs, key in self.each("vzTaboo", "vzOOBBrCP", "vzCPIf", "fvESg"):
            fields: Attrs = describe(attrs)
            if cls_name in ("vzTaboo", "vzOOBBrCP"):
                policy = {name: attrs[name] for name in ("scope", "prio", "targetDscp") if attrs.get(name)}
                fields |= decode_attributes("vzBrCP", policy)
            if cls_name == "fvESg":
                fields["preferred_group_member"] = attrs.get("prefGrMemb") == "include"
                fields["intra_esg_isolation"] = attrs.get("pcEnfPref") == "enforced"
            self.add(key, cls_name, dn, fields)
        for cls_name, dn, attrs, key in self.each("vzAny"):
            if key and key[0] == "Context" and self.get(key) is not None:
                self.add(key, cls_name, dn, {"preferred_group_enabled": attrs.get("prefGrMemb") == "enabled"})
        self._read_references("fvRsCtx", "fvRsBd", "fvRsScope", "vzRsIf")
        self._read_subjects()
        self._read_selectors()
        for cls_name, dn, attrs, key in self.each("fvRsDomAtt"):
            if key and key[0] == "EpgDomain":
                fields = self._decoded(cls_name, attrs)
                if key[2][2] != "vmm":
                    # APIC reports a switching mode for every domain, but only virtual switches have one.
                    fields["switching_mode"] = None
                self.add(key, cls_name, dn, fields)
                self.epg_domains[canonical_json_bytes(key[1])].append(key[2])
        self._read_static_bindings()
        self._read_tenant_facts()

    def _read_tenant_facts(self) -> None:
        """Read the identifiers that the controller generated for VRFs, bridge domains and EPGs."""
        for cls_name, _dn, attrs, key in self.each("fvCtx", "fvBD", "fvAEPg", "fvESg"):
            names = {"fvCtx": {"vnid": "scope", "pc_tag": "pcTag"}, "fvBD": {"vnid": "seg"}}.get(
                cls_name, {"pc_tag": "pcTag"}
            )
            self.add_facts(key, identifiers(attrs, names))

    @staticmethod
    def _decoded(cls_name: str, attrs: Attrs) -> Attrs:
        """Translate mapped attributes, dropping values APIC reports for settings nobody configured."""
        fields = decode_attributes(cls_name, attrs)
        record_type = APIC_ATTRIBUTE_MAPS[cls_name][0]
        return {
            name: None if value == APIC_DEFAULTS.get((record_type, name), object()) else value
            for name, value in fields.items()
        }

    def _read_references(self, *class_names: str) -> None:
        """Set a reference on the owning record, noting targets that do not exist on the controller."""
        for cls_name, dn, attrs, key in self.each(*class_names):
            ref_name, target_type = _REFERENCE_CLASSES[cls_name]
            if key is None or self._is_orphan(key):
                continue
            target = named_target(self.root, attrs, target_type)
            if target is not None:
                self.add(key, cls_name, dn, refs={ref_name: target})
                continue
            if key[0] in _KEPT_WITHOUT and self.get(key) is not None:
                # The relation always exists, so an unresolved one means that there really is no VRF.
                self.add(key, cls_name, dn, refs={ref_name: None})
            name = next((v for k, v in attrs.items() if k.startswith("tn") and k.endswith("Name") and v), "")
            label = _TARGET_LABELS[target_type]
            self.incomplete[canonical_json_bytes(key)] = (
                f"{label} '{name}' does not exist on the controller" if name else f"no {label} is assigned"
            )

    def _read_subjects(self) -> None:
        directional: set[bytes] = set()
        for _cls, _dn, _attrs, key in self.each("vzRsFiltAtt"):
            if key:
                directional.add(canonical_json_bytes(key[1]))
        for cls_name, dn, attrs, key in self.each("vzSubj", "vzTSubj"):
            fields = decode_attributes("vzSubj", attrs)
            fields["direction"] = "directional" if canonical_json_bytes(key) in directional else "both"
            self.add(key, cls_name, dn, fields)
        for cls_name, dn, attrs, key in self.each("vzRsSubjFiltAtt", "vzRsFiltAtt", "vzRsDenyRule"):
            if key:
                fields = decode_attributes("vzRsSubjFiltAtt", attrs)
                fields["action"] = "deny" if cls_name == "vzRsDenyRule" else fields.get("action") or "permit"
                self.add(key, cls_name, dn, fields)

    def _read_selectors(self) -> None:
        for cls_name, dn, attrs, key in self.each("fvEPgSelector", "fvEPSelector", "fvTagSelector"):
            if key is None or key[0] != "SecuritySelector":
                self.report(None, FindingCode.UNVERIFIED_FEATURE, f"Selector '{dn}' has no equivalent and was skipped.")
                continue
            fields: Attrs = {**describe(attrs), "comparison": "equals"}
            refs: Attrs = {}
            if cls_name == "fvEPgSelector":
                refs["epg"] = find_record(self.root, attrs["matchEpgDn"])[0]
                fields["inherit_contracts"] = True
            if cls_name == "fvTagSelector":
                fields["match_value"] = attrs.get("matchValue")
                fields["comparison"] = attrs.get("valueOperator") or "equals"
            self.add(key, cls_name, dn, fields, refs)

    def _read_static_bindings(self) -> None:
        untagged: Counter[str] = Counter()
        for cls_name, dn, attrs, key in self.each("fvRsPathAtt"):
            fields = self._decoded(cls_name, attrs)
            if not isinstance(fields.get("encap_vid"), int):
                self.report(key, FindingCode.UNVERIFIED_FEATURE, f"Binding '{dn}' does not use a VLAN; skipped.")
                continue
            path = self.path(key[2][2])
            untagged[key[2][2]] += fields.get("mode") in ("native", "untagged")
            domain = self.resolving_domain(
                self.epg_domains[canonical_json_bytes(key[1])], self._domains_behind(path), fields["encap_vid"]
            )
            self.add(key, cls_name, dn, fields, {"domain": domain})
        shared = {dn: count for dn, count in untagged.items() if count > 1}
        if shared:
            self.report(
                ["AccessPath", self.root, min(shared)],
                FindingCode.INCOMPLETE_ON_CONTROLLER,
                f"{len(shared)} port(s) have more than one untagged or native EPG ({sum(shared.values())} bindings). "
                "All of them were imported, but only one can work on each port.",
            )

    def _covers(self, domain: Key, vid: int) -> bool:
        """Return True when the domain's VLAN pool contains ``vid``."""
        draft = self.get(domain)
        pool = draft["refs"].get("vlan_pool") if draft else None
        return bool(pool) and any(low <= vid <= high for low, high in self.pool_blocks[canonical_json_bytes(pool)])

    def _domains_behind(self, path: Key) -> list[Key]:
        """Return the domains that the policy group on a port allows."""
        group = self.get(self.get(path)["refs"].get("policy_group") or [])
        aaep = self.get(group["refs"].get("aaep") or []) if group else None
        return aaep["refs"]["domains"] if aaep else []

    def resolving_domain(self, attached: list[Key], reachable: list[Key], vid: int) -> Key | None:
        """Work out which domain supplies a binding's VLAN, which APIC does not state.

        The EPG's domains are narrowed by VLAN pool, then by the AAEP behind the port. An EPG with no
        suitable domain, or with several that fit equally, leaves the binding without one.
        """
        candidates = [domain for domain in attached if self._covers(domain, vid)]
        if not candidates and len(attached) == 1:
            return attached[0]
        if len(candidates) > 1:
            candidates = [domain for domain in candidates if domain in reachable] or candidates
        return candidates[0] if len(candidates) == 1 else None

    # External networks

    def read_external(self) -> None:
        """Read L2Outs, L3Outs, external EPGs, routed interfaces, BGP peers and static routes."""
        for cls_name, dn, attrs, key in self.each("l3extOut"):
            enforce = flags(attrs.get("enforceRtctrl"))
            fields = {
                "purpose": "tenant",
                "enforce_import": "import" in enforce,
                "enforce_export": "export" in enforce,
                "protocols": [],
                **describe(attrs),
            }
            self.add(key, cls_name, dn, fields)
        for cls_name, dn, attrs, key in self.each("l2extOut"):
            self.add(key, cls_name, dn, describe(attrs))
        self._read_references("l3extRsEctx", "l2extRsEBd")
        for cls_name, dn, attrs, key in self.each("l3extRsL3DomAtt", "l2extRsL2DomAtt"):
            domain = domain_key(self.root, str(attrs.get("tDn") or ""))
            if not key or not domain or self.get(key) is None:
                continue
            if key[0] == "L3Out" and self.was_read("l3extDomP") and self.get(domain) is None:
                self.contributions[(cls_name, dn)] = canonical_json_bytes(key)
                self.report(
                    key,
                    FindingCode.INCOMPLETE_ON_CONTROLLER,
                    f"L3Out '{key[2]}' uses domain '{domain[-1]}', which does not exist on the controller. "
                    "It was imported without a domain.",
                )
                continue
            self.add(key, cls_name, dn, refs={"domain": domain})
        for cls_name, dn, attrs, key in self.each("bgpExtP", "ospfExtP", "eigrpExtP"):
            draft = self.get(key) if key else None
            if draft is None:
                continue
            draft["fields"]["protocols"] = sorted({*draft["fields"]["protocols"], cls_name[: -len("ExtP")]})
            if cls_name == "ospfExtP":
                draft["fields"] |= {"ospf_area": attrs.get("areaId"), "ospf_area_type": attrs.get("areaType")}
            if cls_name == "eigrpExtP":
                draft["fields"]["eigrp_asn"] = number(attrs.get("asn"))
            self.contributions[(cls_name, dn)] = canonical_json_bytes(key)
        for cls_name, dn, attrs, key in self.each("l3extInstP", "l2extInstP", "l3extLNodeP", "l3extLIfP"):
            fields = describe(attrs)
            if cls_name.endswith("InstP"):
                decoded = decode_attributes("fvAEPg", {n: attrs[n] for n in ("prio", "prefGrMemb") if n in attrs})
                fields |= decoded | decode_attributes("vzBrCP", {n: attrs[n] for n in ("targetDscp",) if n in attrs})
            self.add(key, cls_name, dn, fields)
            if cls_name == "l3extInstP":
                self.add_facts(key, identifiers(attrs, {"pc_tag": "pcTag"}))
        for cls_name, dn, attrs, key in self.each("l3extSubnet"):
            fields = {
                name: flag in flags(attrs.get(attr))
                for attr, names in _EXTERNAL_SUBNET_FLAGS.items()
                for flag, name in names.items()
            }
            self.add(key, cls_name, dn, fields | describe(attrs))
        for cls_name, dn, _attrs, key in self.each("fvRsBDToOut"):
            if key:
                self.add(key, cls_name, dn)
        self._read_routed_interfaces()
        self._read_routing()

    def _read_routed_interfaces(self) -> None:
        for cls_name, dn, attrs, key in self.each("l3extRsNodeL3OutAtt"):
            match = re.search(r"\[topology/pod-(\d+)/node-(\d+)\]", dn)
            self.node(int(match[1]), int(match[2]))
            fields = {
                "router_id": attrs.get("rtrId"),
                "use_router_id_as_loopback": is_yes(attrs.get("rtrIdLoopBack")),
                "loopbacks": [],
            }
            self.add(key, cls_name, dn, fields)
        for cls_name, dn, attrs, key in self.each("l3extLoopBackIfP"):
            draft = self.get(key) if key else None
            if draft is not None and draft["key"][0] == "RoutedNode":
                draft["fields"]["loopbacks"].append(normalize_ip_address(str(attrs["addr"]).split("/", 1)[0]))
                self.contributions[(cls_name, dn)] = canonical_json_bytes(key)
        for cls_name, dn, attrs, key in self.each("l3extRsPathL3OutAtt"):
            kind = _ATTACHMENT_TYPES.get(str(attrs.get("ifInstT")))
            if kind is None:
                continue
            path = self.path(key[2])
            mac = attrs.get("mac")
            fields = {
                "attachment_type": kind,
                "encap_vid": vlan_id(attrs.get("encap")) if kind != "routed_port" else None,
                "encap_scope": attrs.get("encapScope") or "local",
                "mtu": number(attrs.get("mtu")),
                "mode": attrs.get("mode") if kind == "svi" else None,
                "mac": normalize_mac_address(mac) if mac and mac.lower() != _DEFAULT_MAC else None,
                **describe(attrs),
            }
            self.add(key, cls_name, dn, fields, {"path": path})
            if attrs.get("addr") not in (None, "", "0.0.0.0", "::"):  # noqa: S104
                address = ["RoutedAddress", key, "single", normalize_ip_interface(attrs["addr"])]
                self.mention(address, cls_name, dn, {"address_kind": "primary"})
        for cls_name, dn, attrs, key in self.each("l3extMember", "l3extIp"):
            if key and key[0] == "RoutedAddress" and self.get(key[1]) is not None:
                if attrs.get("addr") not in ("0.0.0.0", "::"):  # noqa: S104
                    kind = "primary" if cls_name == "l3extMember" else "secondary"
                    self.add(key, cls_name, dn, {"address_kind": kind, **describe(attrs)})

    def _read_routing(self) -> None:
        for cls_name, dn, attrs, key in self.each("bgpPeerP"):
            if key is None or key[0] != "BgpPeer" or self._is_orphan(key[1]):
                continue
            fields = {
                "remote_asn": number((self.child_attrs("bgpAsP", f"{dn}/as") or {}).get("asn")),
                "local_asn_override": number(
                    (self.child_attrs("bgpLocalAsnP", f"{dn}/localasn") or {}).get("localAsn")
                ),
                "ttl": number(attrs.get("ttl")) or 1,
                "address_families": ["ipv6" if ":" in key[2] else "ipv4"],
                "bfd_enabled": "bfd" in flags(attrs.get("peerCtrl")),
                **self._peer_settings(attrs),
                **describe(attrs),
            }
            if fields["remote_asn"] is None:
                self.report(key, FindingCode.INVALID_RECORD, f"BGP peer '{key[2]}' has no remote ASN; skipped.")
                continue
            self.add(key, cls_name, dn, fields)
            for child, suffix in (("bgpAsP", "as"), ("bgpLocalAsnP", "localasn")):
                if self.child_attrs(child, f"{dn}/{suffix}") is not None:
                    self.contributions[(child, f"{dn}/{suffix}")] = canonical_json_bytes(key)
        for cls_name, dn, attrs, key in self.each("ipRouteP"):
            if key and not self._is_orphan(key[1]):
                self.add(key, cls_name, dn, {"preference": number(attrs.get("pref")) or 1, **describe(attrs)})
                l3out = self.get(key[1][1][1])
                if l3out is not None:
                    l3out["fields"]["protocols"] = sorted({*l3out["fields"]["protocols"], "static"})
        for cls_name, dn, attrs, key in self.each("ipNexthopP"):
            if key and not self._is_orphan(key[1]):
                fields = {
                    "hop_type": "discard" if attrs.get("type") == "none" else "prefix",
                    "preference": number(attrs.get("pref")) or 1,
                    **describe(attrs),
                }
                self.add(key, cls_name, dn, fields)

    @staticmethod
    def _peer_settings(attrs: Attrs) -> Attrs:
        """Translate the options of one BGP peer that the controller reported."""
        fields: Attrs = {}
        options = [name for name in ("ctrl", "ctrlExt", "peerCtrl", "privateASctrl") if name in attrs]
        if options:
            fields["peer_controls"] = sorted(set().union(*(flags(attrs[name]) for name in options)) - {"bfd"})
        if "adminSt" in attrs:
            fields["admin_enabled"] = attrs["adminSt"] != "disabled"
        for name, attr in (("allowed_self_as_count", "allowedSelfAsCnt"), ("weight", "weight")):
            if attr in attrs:
                fields[name] = number(attrs[attr])
        return fields

    def read_contract_bindings(self) -> None:
        """Read provided and consumed contracts, once every possible endpoint is known."""
        consumers: dict[bytes, list[Key]] = defaultdict(list)
        for cls_name, dn, _attrs, key in self.each(*_ROLE_CLASSES):
            if key and key[0] == "ContractBinding" and not self._is_orphan(key[1]):
                self.add(key, cls_name, dn)
                tenant = ["AciTenant", self.root, split_dn_segments(dn)[1][len("tn-") :]]
                if key[3][0] == "ContractInterface" and tenant not in consumers[canonical_json_bytes(key[3])]:
                    consumers[canonical_json_bytes(key[3])].append(tenant)
        for identity, draft in self.drafts.items():
            if draft["key"][0] == "ContractInterface" and self.was_read("fvRsConsIf"):
                draft["refs"]["consuming_tenants"] = consumers.get(identity, [])

    def read_paths(self) -> None:
        """Read the ports and bundles of registered switches, and bundle member ports."""
        for cls_name, dn, attrs, key in self.each("fabricPathEp"):
            parsed: ParsedAccessPath = parse_access_path_dn(key[2])
            if parsed.kind == "vpc" or self.get(["FabricNode", self.root, parsed.node_id]) is not None:
                self.path(key[2], configured=False)
                self.contributions[(cls_name, dn)] = canonical_json_bytes(key)
                if "descr" in attrs:
                    self.get(key)["fields"]["description"] = attrs["descr"]
                if parsed.kind == "port":
                    # A port is its own only member, which is what links it to an interface in Nautobot.
                    node = ["FabricNode", self.root, parsed.node_id]
                    member = ["PathMember", key, node, 0, parsed.module, parsed.port, parsed.subport or 0]
                    self.mention(member, cls_name, dn, {"description": attrs["descr"]} if "descr" in attrs else {})
        bundles: dict[tuple[int, str], Key] = {}
        for draft in self.drafts.values():
            if draft["key"][0] == "AccessPath" and draft["fields"]["kind"] in ("pc", "vpc"):
                parsed = parse_access_path_dn(draft["key"][2])
                for node_id in (parsed.node_id, parsed.peer_node_id):
                    # A vPC path is more specific than the per-leaf port channel of the same name.
                    if node_id and (parsed.kind == "vpc" or (node_id, parsed.bundle_name) not in bundles):
                        bundles[(node_id, parsed.bundle_name)] = draft["key"]
        for dn, attrs in sorted(self.by_class.get("pcRsMbrIfs", {}).items()):
            aggregate = self.child_attrs("pcAggrIf", dn.split("/rsmbrIfs-", 1)[0]) or {}
            port = re.match(
                r"^topology/pod-\d+/node-(\d+)/sys/phys-\[eth(\d+)/(\d+)(?:/(\d+))?\]$", str(attrs.get("tDn") or "")
            )
            path = bundles.get((int(port[1]), str(aggregate.get("name")))) if port else None
            if path is not None:
                node = ["FabricNode", self.root, int(port[1])]
                key = ["PathMember", path, node, 0, int(port[2]), int(port[3]), int(port[4] or 0)]
                interface = self.child_attrs("l1PhysIf", attrs["tDn"]) or {}
                self.add(key, "pcRsMbrIfs", dn, {"description": interface["descr"]} if "descr" in interface else {})

    def finish(self) -> RecordSet:
        """Report what the controller itself lacks, and return the finished records."""
        for (low, high), count in sorted(self.unpaired.items()):
            if count:
                self.report(
                    ["FabricNode", self.root, low],
                    FindingCode.MISSING_PROTECTION_GROUP,
                    f"{count} vPC path(s) use leaves {low} and {high}, but the controller has no vPC protection "
                    "group for that pair. They were imported without one.",
                )
        self._report_kept()
        for draft in self.drafts.values():
            record_type = draft["key"][0]
            if not draft.get("is_placeholder"):
                for section, name, relation in _BLANK_WITHOUT_RELATION.get(record_type, ()):
                    if self.was_read(relation):
                        draft[section].setdefault(name, None)
            if record_type not in ALIASED_RECORD_TYPES:
                draft["fields"].pop("alias", None)
            for name, value in draft["refs"].items():
                if isinstance(value, list) and value and isinstance(value[0], list):
                    draft["refs"][name] = sorted(value, key=canonical_json_bytes)
        records = {identity: IntentRecord(**draft) for identity, draft in self.drafts.items()}
        return RecordSet(
            records=records, contributions=self.contributions, incomplete=self.incomplete, findings=self.findings
        )

    def _report_kept(self) -> None:
        """Report records that were kept although the VRF they name is missing, once per cause."""
        causes: dict[str, list[Key]] = defaultdict(list)
        for identity, reason in list(self.incomplete.items()):
            draft = self.drafts.get(identity)
            if draft is not None and draft["key"][0] in _KEPT_WITHOUT:
                causes[reason].append(draft["key"])
                del self.incomplete[identity]
        for reason, keys in causes.items():
            counts = Counter(_KEPT_WITHOUT[key[0]] for key in keys)
            what = " and ".join(f"{count} {name}(s)" for name, count in sorted(counts.items()))
            self.report(
                min(keys, key=canonical_json_bytes),
                FindingCode.INCOMPLETE_ON_CONTROLLER,
                f"Imported without a VRF: {what}. Reason: {reason}.",
            )
