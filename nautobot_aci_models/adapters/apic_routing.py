"""Read route maps, DHCP relay, inherited contracts and routing options (zero ORM imports)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from nautobot_aci_models.adapters.apic_records import (
    Attrs,
    SnapshotReader,
    describe,
    find_record,
    is_yes,
    named_target,
    number,
)
from nautobot_aci_models.intent.canonical import CanonicalCodecError, canonical_json_bytes, normalize_ip_address
from nautobot_aci_models.intent.codes import FindingCode

# Relations that assign a route map, and the record type that they belong to.
_ASSIGNMENTS = {
    "bgpRsPeerToProfile": "BgpPeer",
    "l3extRsInstPToProfile": "ExternalEpg",
    "l3extRsSubnetToProfile": "ExternalSubnet",
}
_SET_NUMBERS = {
    "rtctrlSetRtMetric": ("set_metric", "metric"),
    "rtctrlSetPref": ("set_preference", "localPref"),
    "rtctrlSetTag": ("set_tag", "tag"),
}
# Interface policies: relation -> (policy class, field for its name).
_INTERFACE_POLICIES = {
    "bfdRsIfPol": ("bfdIfPol", "bfd_policy"),
    "eigrpRsIfPol": ("eigrpIfPol", "eigrp_policy"),
}


def _parent(dn: str, levels: int = 1) -> str:
    """Return the DN some levels up. Only for DNs whose last segments have no brackets."""
    return dn.rsplit("/", levels)[0]


def _below(reader: SnapshotReader, cls_name: str, parent: str) -> list[Attrs]:
    """Return the attributes of every object of a class below a DN."""
    return [attrs for dn, attrs in sorted(reader.by_class.get(cls_name, {}).items()) if dn.startswith(f"{parent}/")]


# Route maps


def read_route_maps(reader: SnapshotReader) -> None:
    """Read route maps, their entries, and where they apply.

    Args:
        reader: Snapshot reader, after L3Outs were read.
    """
    for cls_name, dn, attrs, key in reader.each("rtctrlProfile"):
        if key and key[0] == "RouteProfile":
            reader.add(key, cls_name, dn, describe(attrs))
    _read_terms(reader)
    directions: dict[bytes, set[str]] = defaultdict(set)
    for cls_name, owner_type in _ASSIGNMENTS.items():
        for dn, attrs in sorted(reader.by_class.get(cls_name, {}).items()):
            owner = find_record(reader.root, dn)[0]
            profile = named_target(reader.root, attrs, "RouteProfile")
            direction = attrs.get("direction")
            if not owner or owner[0] != owner_type or not profile or direction not in ("import", "export"):
                continue
            if reader.get(owner) is None:
                continue
            directions[canonical_json_bytes(owner)].add(direction)
            if reader.get(profile) is not None:
                reader.add(["RouteAssignment", owner, direction, profile], cls_name, dn)
    if reader.was_read("bgpRsPeerToProfile"):
        for identity, draft in reader.drafts.items():
            if draft["key"][0] == "BgpPeer":
                draft["fields"]["route_control_directions"] = sorted(directions[identity])
    if reader.was_read("fvRsBDToProfile"):
        _read_bridge_domain_maps(reader)


def _read_bridge_domain_maps(reader: SnapshotReader) -> None:
    """Set the route map that a bridge domain uses towards one L3Out."""
    outsides = [draft for draft in reader.drafts.values() if draft["key"][0] == "BdOutside"]
    for draft in outsides:
        draft["refs"]["route_profile"] = None
    for dn, attrs in reader.by_class.get("fvRsBDToProfile", {}).items():
        owner = find_record(reader.root, dn)[0]
        profile = named_target(reader.root, attrs, "RouteProfile")
        for draft in outsides:
            if draft["key"][1] == owner and draft["key"][2][2] == attrs.get("tnL3extOutName") and reader.get(profile):
                draft["refs"]["route_profile"] = profile
                reader.contributions[("fvRsBDToProfile", dn)] = canonical_json_bytes(draft["key"])


def _read_terms(reader: SnapshotReader) -> None:
    """Read the entries of every route map, with what they match and set."""
    matches: dict[str, list[str]] = defaultdict(list)
    for dn, attrs in reader.by_class.get("rtctrlRsCtxPToSubjP", {}).items():
        if attrs.get("tDn"):
            matches[_parent(dn)].append(attrs["tDn"])
    actions = {
        _parent(dn, 2): attrs.get("tDn") for dn, attrs in reader.by_class.get("rtctrlRsScopeToAttrP", {}).items()
    }
    names: dict[bytes, str] = {}
    for dn, attrs in sorted(reader.by_class.get("rtctrlCtxP", {}).items()):
        profile = find_record(reader.root, dn)[0]
        order = number(attrs.get("order"))
        if not profile or profile[0] != "RouteProfile" or reader.get(profile) is None or order is None:
            continue
        key = ["RouteTerm", profile, order]
        name = attrs.get("name") or dn.rsplit("/ctx-", 1)[-1]
        taken = names.setdefault(canonical_json_bytes(key), name)
        if taken != name:
            reader.report(
                key,
                FindingCode.INVALID_RECORD,
                f"Route map '{profile[2]}' has two entries with order {order}. '{taken}' was imported, not '{name}'.",
            )
            continue
        fields = {"name": name, "action": attrs.get("action") or "permit", **describe(attrs)}
        subjects = matches[dn]
        if reader.was_read("rtctrlMatchRtDest"):
            fields["prefix_matches"] = [
                _prefix_match(item)
                for subject in sorted(subjects)
                for item in _below(reader, "rtctrlMatchRtDest", subject)
            ]
        if reader.was_read("rtctrlMatchCommFactor"):
            fields["community_matches"] = sorted(
                {
                    item["community"]
                    for subject in subjects
                    for item in _below(reader, "rtctrlMatchCommFactor", subject)
                    if item.get("community")
                }
            )
        if reader.was_read("rtctrlRsScopeToAttrP"):
            fields |= _set_actions(reader, str(actions.get(dn) or ""))
        reader.add(key, "rtctrlCtxP", dn, fields)


def _prefix_match(attrs: Attrs) -> dict[str, Any]:
    """Return one prefix rule; APIC reports 0 for a length that was not set."""
    rule: dict[str, Any] = {"prefix": attrs.get("ip")}
    for name, attr in (("ge", "fromPfxLen"), ("le", "toPfxLen")):
        if number(attrs.get(attr)):
            rule[name] = number(attrs[attr])
    return rule


def _set_actions(reader: SnapshotReader, action_dn: str) -> Attrs:
    """Return the values that a matching route is changed to."""
    fields: Attrs = {}
    for cls_name, (name, attr) in _SET_NUMBERS.items():
        rows = _below(reader, cls_name, action_dn) if action_dn else []
        fields[name] = number(rows[0].get(attr)) if rows else None
    communities = [
        row["community"]
        for cls_name in ("rtctrlSetComm", "rtctrlSetAddComm")
        for row in (_below(reader, cls_name, action_dn) if action_dn else [])
        if row.get("community")
    ]
    fields["set_communities"] = sorted(set(communities))
    prepends = _below(reader, "rtctrlSetASPathASN", action_dn) if action_dn else []
    fields["as_prepends"] = [
        number(row.get("asn"))
        for row in sorted(prepends, key=lambda row: number(row.get("order")) or 0)
        if number(row.get("asn"))
    ]
    return fields


# DHCP relay, route targets and inherited contracts


def read_relay_and_inheritance(reader: SnapshotReader) -> None:
    """Read DHCP relay policies, VRF route targets and contracts that EPGs inherit.

    Args:
        reader: Snapshot reader, after tenants were read.
    """
    if reader.was_read("dhcpRelayP", "dhcpRsProv"):
        _read_relay(reader)
    if reader.was_read("bgpRtTarget"):
        targets: dict[bytes, set[str]] = defaultdict(set)
        for dn, attrs in reader.by_class.get("bgpRtTarget", {}).items():
            owner = find_record(reader.root, dn)[0]
            if owner and owner[0] == "Context" and attrs.get("rt"):
                value = attrs["rt"].removeprefix("route-target:")
                targets[canonical_json_bytes(owner)].add(f"{attrs.get('type') or 'import'} {value}")
                reader.contributions[("bgpRtTarget", dn)] = canonical_json_bytes(owner)
        for identity, draft in reader.drafts.items():
            if draft["key"][0] == "Context":
                draft["fields"]["route_targets"] = sorted(targets[identity])
    for dn, attrs in sorted(reader.by_class.get("fvRsSecInherited", {}).items()):
        epg, source = find_record(reader.root, dn)[0], named_target(reader.root, attrs, "EndpointGroup")
        if epg and epg[0] == "EndpointGroup" and reader.get(epg) and reader.get(source):
            reader.add(["ContractInheritance", epg, source], "fvRsSecInherited", dn)


def _read_relay(reader: SnapshotReader) -> None:
    """Read DHCP relay policies in tenants, and the bridge domains that use them."""
    for cls_name, dn, attrs, key in reader.each("dhcpRelayP"):
        if key and key[0] == "RelayPolicy":
            reader.add(key, cls_name, dn, {"dhcp_servers": [], **describe(attrs)}, {"provider_epgs": []})
    for dn, attrs in sorted(reader.by_class.get("dhcpRsProv", {}).items()):
        policy = reader.get(find_record(reader.root, dn)[0])
        if policy is None or policy["key"][0] != "RelayPolicy":
            continue
        try:
            server = normalize_ip_address(str(attrs.get("addr") or ""))
        except CanonicalCodecError:
            continue
        policy["fields"]["dhcp_servers"] = sorted({*policy["fields"]["dhcp_servers"], server})
        provider = named_target(reader.root, attrs, "EndpointGroup")
        if provider and reader.get(provider) and provider not in policy["refs"]["provider_epgs"]:
            policy["refs"]["provider_epgs"].append(provider)
        reader.contributions[("dhcpRsProv", dn)] = canonical_json_bytes(policy["key"])
    if not reader.was_read("dhcpLbl"):
        return
    for draft in reader.drafts.values():
        if draft["key"][0] == "BridgeDomain":
            draft["refs"]["relay_policies"] = []
    for dn, attrs in sorted(reader.by_class.get("dhcpLbl", {}).items()):
        bridge_domain = reader.get(find_record(reader.root, dn)[0])
        if bridge_domain is None or bridge_domain["key"][0] != "BridgeDomain":
            continue
        for tenant in (bridge_domain["key"][1], ["AciTenant", reader.root, "common"]):
            policy_key = ["RelayPolicy", tenant, attrs.get("name")]
            if attrs.get("name") and reader.get(policy_key) is not None:
                bridge_domain["refs"]["relay_policies"].append(policy_key)
                reader.contributions[("dhcpLbl", dn)] = canonical_json_bytes(bridge_domain["key"])
                break


# Options on L3Outs


def read_routing_options(reader: SnapshotReader) -> None:
    """Read the policies that L3Out interfaces, peers and static routes use.

    Args:
        reader: Snapshot reader, after L3Outs were read.
    """
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for draft in reader.drafts.values():
        by_type[draft["key"][0]].append(draft)
    _read_purposes(reader)
    _read_interface_policies(reader, by_type["RoutedAttachment"])
    if reader.was_read("bgpRsPeerPfxPol", "bgpPeerPfxPol"):
        for draft in by_type["BgpPeer"]:
            relation = reader.child_attrs("bgpRsPeerPfxPol", f"{draft['external_key']}/rspeerPfxPol") or {}
            policy = reader.child_attrs("bgpPeerPfxPol", str(relation.get("tDn") or "")) or {}
            draft["fields"]["max_prefixes"] = number(policy.get("maxPfx"))
    if reader.was_read("ipRsRouteTrack"):
        for draft in by_type["StaticRoute"]:
            relation = reader.child_attrs("ipRsRouteTrack", f"{draft['external_key']}/rsRouteTrack") or {}
            draft["fields"]["track_policy"] = _policy_name(relation.get("tDn"), "tracklist-")
    if reader.was_read("bgpRsBgpNodeCtxPol"):
        for draft in by_type["L3Out"]:
            # Each node profile has its own BGP timers policy, so one L3Out can use several.
            names = {
                _policy_name(attrs.get("tDn"), "bgpCtxP-")
                for attrs in _below(reader, "bgpRsBgpNodeCtxPol", draft["external_key"])
            }
            draft["fields"]["bgp_policy"] = ", ".join(sorted(name for name in names if name)) or None


def _read_purposes(reader: SnapshotReader) -> None:
    """Recognize the L3Outs in tenant ``infra`` that connect pods or sites instead of carrying tenant traffic."""
    for dn, attrs in sorted(reader.by_class.get("l3extInfraNodeP", {}).items()):
        node = find_record(reader.root, dn)[0]
        l3out = reader.get(node[1][1]) if node and node[0] == "RoutedNode" else None
        if l3out is None:
            continue
        reader.contributions[("l3extInfraNodeP", dn)] = canonical_json_bytes(l3out["key"])
        if is_yes(attrs.get("fabricExtIntersiteCtrlPeering")):
            l3out["fields"]["purpose"] = "isn"
        elif is_yes(attrs.get("fabricExtCtrlPeering")):
            l3out["fields"]["purpose"] = "ipn"


def _policy_name(dn: Any, prefix: str) -> str | None:
    """Return the policy name at the end of a DN, or ``None`` when no policy applies."""
    segment = str(dn or "").rsplit("/", 1)[-1]
    return segment[len(prefix) :] if segment.startswith(prefix) else None


def _read_interface_policies(reader: SnapshotReader, attachments: list[dict[str, Any]]) -> None:
    """Set the OSPF, EIGRP and BFD policies of an interface profile on each of its interfaces."""
    by_profile: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for draft in attachments:
        by_profile[str(draft["external_key"]).split("/rspathL3OutAtt-", 1)[0]].append(draft)

    def _apply(relation: str, fields: Any) -> None:
        for dn, attrs in reader.by_class.get(relation, {}).items():
            for draft in by_profile[_parent(dn, 2)]:
                draft["fields"].update(fields(str(attrs.get("tDn") or "")))
                reader.contributions[(relation, dn)] = canonical_json_bytes(draft["key"])

    def _clear(*names: str) -> None:
        for draft in attachments:
            draft["fields"].update(dict.fromkeys(names))

    if reader.was_read("ospfRsIfPol", "ospfIfPol"):
        _clear("ospf_if_type", "ospf_cost")

        def _ospf(policy_dn: str) -> Attrs:
            policy = reader.child_attrs("ospfIfPol", policy_dn) or {}
            network = policy.get("nwT")
            return {
                "ospf_if_type": None if network in (None, "unspecified") else network,
                "ospf_cost": number(policy.get("cost")),
            }

        _apply("ospfRsIfPol", _ospf)
    for relation, (policy_class, name) in _INTERFACE_POLICIES.items():
        if reader.was_read(relation):
            _clear(name)
            _apply(relation, lambda dn, name=name, prefix=f"{policy_class}-": {name: _policy_name(dn, prefix)})
