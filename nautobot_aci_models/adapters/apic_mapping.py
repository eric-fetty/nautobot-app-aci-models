"""Bidirectional APIC attribute <-> intent field mapping shared by deployment and drift comparison (zero ORM imports)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_YES_NO = {True: "yes", False: "no"}
_NAMED_PORTS = {
    "ftpData": 20,
    "ssh": 22,
    "smtp": 25,
    "dns": 53,
    "http": 80,
    "pop3": 110,
    "https": 443,
    "rtsp": 554,
}


@dataclass(frozen=True)
class AttrMap:
    """Map one intent field to one APIC attribute.

    ``values`` holds explicit intent -> APIC translations. ``unset`` lists APIC values that mean
    "not configured". ``default`` is sent when the intent record omits the field. Blank values
    are left out of requests unless ``render_blank`` is set. ``read_only`` attributes are read and compared,
    but never sent to a controller or checked before a deployment.
    """

    field: str
    attr: str
    values: dict[Any, str] | None = None
    unset: tuple[str, ...] = ()
    default: Any = None
    render_blank: bool = False
    kind: str = "str"  # "str" | "vlan" | "port" | "csv" | "mac"
    read_only: bool = False

    def encode(self, value: Any) -> str | None:
        """Return the APIC value for an intent value, or ``None`` to leave the attribute out."""
        if value is None:
            value = self.default
        if value in (None, "", []):
            return "" if self.render_blank else None
        if self.values is not None:
            encoded = self.values.get(value, str(value))
            return encoded if encoded or self.render_blank else None
        if self.kind == "vlan":
            return f"vlan-{value}"
        if self.kind == "csv":
            return ",".join(value)
        return str(value)

    def decode(self, raw: Any) -> Any:
        """Return the intent value for an observed APIC value (``None`` when not configured)."""
        text = str(raw).strip()
        if self.values is not None:
            for intent_value, apic_value in self.values.items():
                if apic_value == text:
                    return intent_value
        if text == "" or text in self.unset:
            return None
        if self.kind == "vlan":
            prefix, _, number = text.partition("-")
            return int(number) if prefix == "vlan" and number.isdigit() else text
        if self.kind == "port":
            return int(text) if text.isdigit() else _NAMED_PORTS.get(text, text)
        if self.kind == "csv":
            return sorted(part for part in text.split(",") if part)
        if self.kind == "mac":
            return text.lower()
        return text


def _bool(field: str, attr: str, default: bool = False) -> AttrMap:
    return AttrMap(field, attr, values=_YES_NO, default=default)


def _read(
    field: str, attr: str, values: dict[Any, str] | None = None, unset: tuple[str, ...] = (), kind: str = "str"
) -> AttrMap:
    return AttrMap(field, attr, values=values, unset=unset, kind=kind, read_only=True)


_ENABLED = {True: "enabled", False: "disabled"}
_ALIAS = _read("alias", "nameAlias")
_DESCR = AttrMap("description", "descr")
_DESCR_ALWAYS = AttrMap("description", "descr", render_blank=True)
_IMMEDIACY = AttrMap("deployment_immediacy", "instrImedcy", default="immediate")
_PRIORITY = AttrMap("priority", "prio", unset=("unspecified",))

# APIC class -> (intent record type, attribute maps). Attributes listed here are sent and compared.
APIC_ATTRIBUTE_MAPS: dict[str, tuple[str, tuple[AttrMap, ...]]] = {
    "fvTenant": ("AciTenant", (_DESCR_ALWAYS, AttrMap("alias", "nameAlias"))),
    "fvCtx": (
        "Context",
        (
            AttrMap("enforcement", "pcEnfPref", default="enforced"),
            AttrMap("enforcement_direction", "pcEnfDir", default="ingress"),
            _bool("bd_enforcement", "bdEnforcedEnable"),
            _read("ip_dp_learning", "ipDataPlaneLearning", _ENABLED),
            _ALIAS,
            _DESCR_ALWAYS,
        ),
    ),
    "fvBD": (
        "BridgeDomain",
        (
            _bool("unicast_routing", "unicastRoute", default=True),
            _bool("arp_flooding", "arpFlood"),
            AttrMap("unknown_unicast", "unkMacUcastAct", default="proxy"),
            AttrMap(
                "multi_dest_flood",
                "multiDstPktAct",
                values={"bd_flood": "bd-flood", "encap_flood": "encap-flood", "drop": "drop"},
                default="bd_flood",
            ),
            _bool("ip_learning", "ipLearning", default=True),
            AttrMap("ep_move_detect", "epMoveDetectMode", values={True: "garp", False: ""}, default=False),
            AttrMap("mac", "mac", kind="mac"),
            _bool("multicast_enabled", "mcastAllow"),
            _bool("l2_stretch", "intersiteL2Stretch"),
            _bool("intersite_bum", "intersiteBumTrafficAllow"),
            _read("l2_multicast_flood", "unkMcastAct", {"bd_flood": "flood", "opt_flood": "opt-flood"}),
            _read("host_routes", "hostBasedRouting", _YES_NO),
            _read("limit_ip_learning", "limitIpLearnToSubnets", _YES_NO),
            _read("multicast_arp_drop", "mcastARPDrop", _YES_NO),
            _read("ipv6_multicast_enabled", "ipv6McastAllow", _YES_NO),
            _read("virtual_mac", "vmac", unset=("not-applicable",), kind="mac"),
            _ALIAS,
            _DESCR_ALWAYS,
        ),
    ),
    "fvAp": ("ApplicationProfile", (_ALIAS, _DESCR_ALWAYS)),
    "fvAEPg": (
        "EndpointGroup",
        (
            AttrMap("preferred_group_member", "prefGrMemb", values={True: "include", False: "exclude"}, default=False),
            AttrMap("intra_epg_isolation", "pcEnfPref", values={True: "enforced", False: "unenforced"}, default=False),
            AttrMap("qos_class", "prio", unset=("unspecified",)),
            _read("shutdown", "shutdown", _YES_NO),
            _read("flood_on_encap", "floodOnEncap", _ENABLED),
            _ALIAS,
            _DESCR_ALWAYS,
        ),
    ),
    "fvSubnet": (
        "GatewaySubnet",
        (
            _bool("is_virtual", "virtual"),
            _read("preferred", "preferred", _YES_NO),
            _read("ip_dp_learning", "ipDPLearning", _ENABLED),
            _ALIAS,
            _DESCR,
        ),
    ),
    "fvRsDomAtt": (
        "EpgDomain",
        (
            AttrMap("deployment_immediacy", "instrImedcy", default="lazy"),
            AttrMap(
                "resolution_immediacy",
                "resImedcy",
                values={"pre_provision": "pre-provision", "immediate": "immediate", "lazy": "lazy"},
                default="immediate",
            ),
            _read("primary_encap", "primaryEncap", unset=("unknown",), kind="vlan"),
            _read("secondary_encap", "encap", unset=("unknown",), kind="vlan"),
            _read("switching_mode", "switchingMode"),
        ),
    ),
    "fvRsPathAtt": (
        "StaticBinding",
        (
            AttrMap("encap_vid", "encap", kind="vlan"),
            AttrMap("primary_vid", "primaryEncap", kind="vlan", unset=("unknown",)),
            AttrMap("mode", "mode", default="regular"),
            _IMMEDIACY,
            _DESCR,
        ),
    ),
    "vzFilter": ("Filter", (_ALIAS, _DESCR)),
    "vzEntry": (
        "FilterEntry",
        (
            AttrMap("ether_type", "etherT", default="ip"),
            AttrMap("ip_protocol", "prot", unset=("unspecified",)),
            AttrMap("src_port_from", "sFromPort", kind="port", unset=("unspecified",)),
            AttrMap("src_port_to", "sToPort", kind="port", unset=("unspecified",)),
            AttrMap("dst_port_from", "dFromPort", kind="port", unset=("unspecified",)),
            AttrMap("dst_port_to", "dToPort", kind="port", unset=("unspecified",)),
            AttrMap("arp_opcode", "arpOpc", unset=("unspecified",)),
            AttrMap("tcp_flags", "tcpRules", kind="csv", unset=("unspecified",)),
            _bool("stateful", "stateful"),
            _bool("apply_to_frag", "applyToFrag"),
            _ALIAS,
            _DESCR,
        ),
    ),
    "vzBrCP": (
        "Contract",
        (
            AttrMap(
                "scope",
                "scope",
                values={
                    "application": "application-profile",
                    "context": "context",
                    "tenant": "tenant",
                    "global": "global",
                },
                default="context",
            ),
            _PRIORITY,
            AttrMap("dscp", "targetDscp", unset=("unspecified",)),
            _ALIAS,
            _DESCR,
        ),
    ),
    "vzSubj": (
        "Subject",
        (
            _bool("reverse_ports", "revFltPorts", default=True),
            _PRIORITY,
            _read("match_criteria", "provMatchT"),
            _read("consumer_match_criteria", "consMatchT"),
            _read("dscp", "targetDscp", unset=("unspecified",)),
            _ALIAS,
            _DESCR,
        ),
    ),
    "vzRsSubjFiltAtt": (
        "SubjectFilter",
        (
            AttrMap("action", "action", default="permit"),
            _read("priority", "priorityOverride", unset=("default", "unspecified")),
        ),
    ),
    "fvRsProv": ("ContractBinding", ()),
    "fvRsCons": ("ContractBinding", ()),
}

# fvSubnet and vzRsSubjFiltAtt pack several intent booleans into one comma-separated attribute.
APIC_FLAG_MAPS: dict[str, dict[str, dict[str, str]]] = {
    "fvSubnet": {
        "scope": {"public": "scope_public", "shared": "scope_shared"},
        "ctrl": {"nd": "ctrl_nd", "querier": "ctrl_querier", "no-default-gateway": "ctrl_no_default_gw"},
    },
    "vzRsSubjFiltAtt": {"directives": {"log": "log"}},
}

# Values APIC reports when nothing is configured, equivalent to a blank intent field.
APIC_DEFAULTS: dict[tuple[str, str], Any] = {("BridgeDomain", "mac"): "00:22:bd:f8:19:ff"}

# Values that mean the same as a blank field in a design. Unlike the ones above, discovered records show them.
APIC_EQUIVALENTS: dict[tuple[str, str], Any] = {
    **APIC_DEFAULTS,
    ("BgpPeer", "allowed_self_as_count"): 3,
    ("BgpPeer", "weight"): 0,
    ("InterfacePolicy", "storm_action"): "drop",
    ("Subject", "consumer_match_criteria"): "AtleastOne",
    ("Subject", "match_criteria"): "AtleastOne",
}

# Non-blank model defaults for intent fields that have no mapping above; any other value earns a warning.
_UNMAPPED_FIELD_DEFAULTS: dict[tuple[str, str], Any] = {
    ("BridgeDomain", "l2_multicast_flood"): "bd_flood",
    ("EndpointGroup", "epg_type"): "standard",
    ("Subject", "direction"): "both",
    ("BridgeDomain", "limit_ip_learning"): True,
    ("BridgeDomain", "multicast_arp_drop"): True,
    ("Context", "ip_dp_learning"): True,
    ("GatewaySubnet", "ip_dp_learning"): True,
    ("Subject", "consumer_match_criteria"): "AtleastOne",
    ("Subject", "match_criteria"): "AtleastOne",
}
# References that other objects express.
_HANDLED_REFS = frozenset({"context", "bridge_domain", "domain"})


def writable_maps(vendor_class: str) -> tuple[AttrMap, ...]:
    """Return the attribute maps of a class that may be sent to a controller."""
    return tuple(item for item in APIC_ATTRIBUTE_MAPS.get(vendor_class, ("", ()))[1] if not item.read_only)


def encode_attributes(vendor_class: str, fields: dict[str, Any]) -> dict[str, str]:
    """Translate mapped intent fields into APIC attributes for ``vendor_class``."""
    attrs: dict[str, str] = {}
    for item in writable_maps(vendor_class):
        encoded = item.encode(fields.get(item.field))
        if encoded is not None:
            attrs[item.attr] = encoded
    for attr, flags in APIC_FLAG_MAPS.get(vendor_class, {}).items():
        active = [flag for flag, fname in flags.items() if fields.get(fname)]
        if active or vendor_class == "fvSubnet":
            attrs[attr] = ",".join(active) or ("private" if attr == "scope" else "")
    return attrs


def decode_attributes(vendor_class: str, attrs: dict[str, Any]) -> dict[str, Any]:
    """Translate observed APIC attributes into intent fields; attributes that were not returned are left out."""
    if vendor_class not in APIC_ATTRIBUTE_MAPS:
        return {}
    fields = {
        item.field: item.decode(attrs[item.attr]) for item in APIC_ATTRIBUTE_MAPS[vendor_class][1] if item.attr in attrs
    }
    for attr, flags in APIC_FLAG_MAPS.get(vendor_class, {}).items():
        if attr in attrs:
            present = {part.strip() for part in str(attrs[attr]).split(",")}
            fields.update({fname: flag in present for flag, fname in flags.items()})
    return fields


def describe_unrendered(vendor_class: str, record: dict[str, Any]) -> list[str]:
    """List configured fields and references on ``record`` that no APIC attribute expresses."""
    rtype = APIC_ATTRIBUTE_MAPS[vendor_class][0]
    covered = {item.field for item in writable_maps(vendor_class)}
    for flags in APIC_FLAG_MAPS.get(vendor_class, {}).values():
        covered.update(flags.values())
    omitted = []
    for fname, value in sorted(record.get("fields", {}).items()):
        default = _UNMAPPED_FIELD_DEFAULTS.get((rtype, fname))
        if fname in covered or value in (None, "", [], {}) or (value is False and default is not True):
            continue
        if value != default:
            omitted.append(fname)
    for rname, value in sorted(record.get("refs", {}).items()):
        # Links to Nautobot core objects never reach a controller, so leaving them out is expected.
        is_core = isinstance(value, dict) or (isinstance(value, list) and value and isinstance(value[0], dict))
        if value and not is_core and rname not in _HANDLED_REFS:
            omitted.append(rname)
    return omitted
