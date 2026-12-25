"""Normalized intent record schema registry and JSON Schema Draft 2020-12 builder (zero ORM imports)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nautobot_aci_models.intent.canonical import (
    MAX_INTERACTIVE_RECORDS,
    CanonicalCodecError,
    canonical_json_bytes,
    normalize_ip_address,
    normalize_ip_interface,
    normalize_mac_address,
    normalize_strict_prefix,
    validate_aci_name,
    validate_slug_key,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity

INTENT_SCHEMA_URI = "nautobot-aci/intent/v1"
INTENT_JSON_SCHEMA_ID = "urn:nautobot-aci:intent:v1"


@dataclass(frozen=True)
class RecordSchema:
    """Typed schema specification for a single ACI intent record type."""

    record_type: str
    root_type: str  # "Fabric" | "Orchestrator"
    key_parts: tuple[str, ...]
    fields: dict[str, str]
    refs: dict[str, str]
    required_fields: tuple[str, ...] = ()
    required_refs: tuple[str, ...] = ()
    layer_hint: int = 10


def _s(
    record_type: str,
    key_parts: tuple[str, ...],
    fields: dict[str, str],
    refs: dict[str, str] | None = None,
    *,
    root_type: str = "Fabric",
    required_fields: tuple[str, ...] = (),
    required_refs: tuple[str, ...] = (),
    layer_hint: int = 10,
) -> RecordSchema:
    """Compact constructor for ``RecordSchema``."""
    return RecordSchema(
        record_type=record_type,
        root_type=root_type,
        key_parts=key_parts,
        fields=fields,
        refs=refs or {},
        required_fields=required_fields,
        required_refs=required_refs,
        layer_hint=layer_hint,
    )


RECORD_SCHEMAS: dict[str, RecordSchema] = {
    # T03-T04: Fabric and paths
    "Fabric": _s(
        "Fabric",
        ("slug",),
        {
            "display_name": "str",
            "description": "str?",
            "raw_release": "str?",
            "fabric_id": "int?",
            "infra_vlan": "int?",
            "fabric_asn": "int?",
            "cluster_kind": "str",
            "deployment": "str",
        },
        {"controller": "core?", "managed_group": "core?", "software_version": "core?"},
        required_fields=("display_name",),
        layer_hint=0,
    ),
    "Pod": _s(
        "Pod",
        ("ref:Fabric", "int"),
        {"name": "str", "description": "str?", "kind": "str", "mesh": "str"},
        {"locations": "core_set", "managed_group": "core?"},
        layer_hint=1,
    ),
    "ControllerMember": _s(
        "ControllerMember",
        ("ref:Fabric", "int"),
        {"role": "str", "form_factor": "str", "description": "str?"},
        {"pod": "ref:Pod?", "device": "core?", "virtual_machine": "core?", "inband_ip": "core?", "oob_ip": "core?"},
        layer_hint=2,
    ),
    "FabricNode": _s(
        "FabricNode",
        ("ref:Fabric", "int"),
        {
            "name": "str",
            "role": "str",
            "tier": "int?",
            "functions": "str_set",
            "planned_serial": "str?",
            "tep": "ip?",
            "description": "str?",
        },
        {
            "pod": "ref:Pod",
            "device": "core?",
            "software_version": "core?",
            "remote_location": "ref:RemoteLocation?",
        },
        required_refs=("pod",),
        layer_hint=2,
    ),
    "NodeLink": _s(
        "NodeLink",
        ("ref:Fabric", "str", "str"),
        {"role": "str", "description": "str?"},
        {"node_a": "ref:FabricNode", "node_b": "ref:FabricNode", "cable": "core?"},
        required_refs=("node_a", "node_b"),
        layer_hint=3,
    ),
    "ProtectionGroup": _s(
        "ProtectionGroup",
        ("ref:Fabric", "int"),
        {"name": "str", "virtual_tep": "ip?", "mode": "str", "description": "str?"},
        {"node_a": "ref:FabricNode", "node_b": "ref:FabricNode"},
        required_refs=("node_a", "node_b"),
        layer_hint=3,
    ),
    "FabricExtender": _s(
        "FabricExtender",
        ("ref:FabricNode", "int"),
        {"name": "str", "upstream_ports": "str_list", "description": "str?"},
        {"device": "core?"},
        layer_hint=3,
    ),
    "AccessPath": _s(
        "AccessPath",
        ("ref:Fabric", "str"),
        {
            "kind": "str",
            "module": "int?",
            "port": "int?",
            "subport": "int?",
            "bundle_name": "str?",
            "description": "str?",
        },
        {
            "pod": "ref:Pod",
            "node": "ref:FabricNode?",
            "peer_node": "ref:FabricNode?",
            "protection_group": "ref:ProtectionGroup?",
            "fex": "ref:FabricExtender?",
            "policy_group": "ref:PolicyGroup?",
        },
        required_refs=("pod",),
        layer_hint=4,
    ),
    "PathMember": _s(
        "PathMember",
        ("ref:AccessPath", "ref:FabricNode", "int", "int", "int", "int"),
        {"description": "str?"},
        {"interface": "core?", "lag": "core?"},
        layer_hint=5,
    ),
    # T05: Access policy
    "VlanPool": _s(
        "VlanPool",
        ("ref:Fabric", "str", "str"),
        {"description": "str?"},
        {"vlan_group": "core?"},
        layer_hint=1,
    ),
    "VlanBlock": _s(
        "VlanBlock",
        ("ref:VlanPool", "int", "int"),
        {"allocation": "str", "role": "str", "description": "str?"},
        {},
        layer_hint=2,
    ),
    "Domain": _s(
        "Domain",
        ("ref:Fabric", "str", "str?", "str"),
        {"encap_type": "str", "description": "str?"},
        {"vlan_pool": "ref:VlanPool?"},
        layer_hint=2,
    ),
    "AttachableEntityProfile": _s(
        "AttachableEntityProfile",
        ("ref:Fabric", "str"),
        {"infra_vlan_enabled": "bool", "description": "str?"},
        {"domains": "ref_set:Domain"},
        layer_hint=3,
    ),
    "InterfacePolicy": _s(
        "InterfacePolicy",
        ("ref:Fabric", "str", "str"),
        {
            "speed": "str?",
            "auto_neg": "bool?",
            "fec": "str?",
            "cdp_enabled": "bool?",
            "lldp_receive": "bool?",
            "lldp_transmit": "bool?",
            "lacp_mode": "str?",
            "min_links": "int?",
            "max_links": "int?",
            "stp_bpdu_guard": "bool?",
            "stp_bpdu_filter": "bool?",
            "mcp_enabled": "bool?",
            "vlan_scope": "str?",
            "storm_unit": "str?",
            "storm_rate": "int?",
            "storm_broadcast_rate": "int?",
            "storm_multicast_rate": "int?",
            "storm_unicast_rate": "int?",
            "storm_action": "str?",
            "lacp_controls": "str_set",
            "description": "str?",
        },
        {},
        layer_hint=2,
    ),
    "PolicyGroup": _s(
        "PolicyGroup",
        ("ref:Fabric", "str", "str"),
        {"breakout_map": "str?", "description": "str?"},
        {"aaep": "ref:AttachableEntityProfile?", "policies": "ref_set:InterfacePolicy"},
        layer_hint=4,
    ),
    "SwitchProfile": _s(
        "SwitchProfile",
        ("ref:Fabric", "str"),
        {"description": "str?"},
        {"interface_profiles": "ref_set:InterfaceProfile"},
        layer_hint=5,
    ),
    "SwitchSelector": _s(
        "SwitchSelector",
        ("ref:SwitchProfile", "str"),
        {"description": "str?"},
        {},
        layer_hint=6,
    ),
    "NodeBlock": _s(
        "NodeBlock",
        ("ref:SwitchSelector", "int", "int"),
        {"description": "str?"},
        {},
        layer_hint=7,
    ),
    "InterfaceProfile": _s(
        "InterfaceProfile",
        ("ref:Fabric", "str"),
        {"description": "str?"},
        {},
        layer_hint=4,
    ),
    "PortSelector": _s(
        "PortSelector",
        ("ref:InterfaceProfile", "str"),
        {"description": "str?"},
        {"policy_group": "ref:PolicyGroup?", "fex": "ref:FabricExtender?"},
        layer_hint=5,
    ),
    "PortBlock": _s(
        "PortBlock",
        ("ref:PortSelector", "str"),
        {
            "from_module": "int",
            "from_port": "int",
            "to_module": "int",
            "to_port": "int",
            "from_subport": "int?",
            "to_subport": "int?",
            "description": "str?",
        },
        {},
        layer_hint=6,
    ),
    "DirectPort": _s(
        "DirectPort",
        ("ref:FabricNode", "str"),
        {
            "admin_state": "bool",
            "breakout_map": "str?",
            "source": "str",
            "description": "str?",
        },
        {"policy_group": "ref:PolicyGroup?"},
        layer_hint=5,
    ),
    # T06: Tenant networking
    "AciTenant": _s(
        "AciTenant",
        ("ref:Fabric", "str"),
        {"alias": "str?", "description": "str?"},
        {"business_tenant": "core?", "vlan_group": "core?"},
        layer_hint=1,
    ),
    "Context": _s(
        "Context",
        ("ref:AciTenant", "str"),
        {
            "enforcement": "str",
            "enforcement_direction": "str",
            "preferred_group_enabled": "bool",
            "bd_enforcement": "bool",
            "route_targets": "str_set",
            "ip_dp_learning": "bool",
            "description": "str?",
        },
        {"vrf": "core?"},
        layer_hint=2,
    ),
    "BridgeDomain": _s(
        "BridgeDomain",
        ("ref:AciTenant", "str"),
        {
            "unicast_routing": "bool",
            "arp_flooding": "bool",
            "unknown_unicast": "str",
            "l2_multicast_flood": "str",
            "multi_dest_flood": "str",
            "ip_learning": "bool",
            "ep_move_detect": "bool",
            "mac": "mac?",
            "multicast_enabled": "bool",
            "l2_stretch": "bool",
            "intersite_bum": "bool",
            "host_routes": "bool",
            "limit_ip_learning": "bool",
            "multicast_arp_drop": "bool",
            "ipv6_multicast_enabled": "bool",
            "virtual_mac": "mac?",
            "description": "str?",
        },
        {"context": "ref:Context", "relay_policies": "ref_set:RelayPolicy"},
        required_refs=("context",),
        layer_hint=3,
    ),
    "ApplicationProfile": _s(
        "ApplicationProfile",
        ("ref:AciTenant", "str"),
        {"description": "str?"},
        {},
        layer_hint=2,
    ),
    "EndpointGroup": _s(
        "EndpointGroup",
        ("ref:ApplicationProfile", "str"),
        {
            "preferred_group_member": "bool",
            "intra_epg_isolation": "bool",
            "qos_class": "str?",
            "epg_type": "str",
            "shutdown": "bool",
            "flood_on_encap": "bool",
            "description": "str?",
        },
        {"bridge_domain": "ref:BridgeDomain", "base_epg": "ref:EndpointGroup?"},
        required_refs=("bridge_domain",),
        layer_hint=4,
    ),
    "GatewaySubnet": _s(
        "GatewaySubnet",
        ("ref:BridgeDomain|EndpointGroup", "ip_interface"),
        {
            "scope_public": "bool",
            "scope_shared": "bool",
            "ctrl_nd": "bool",
            "ctrl_querier": "bool",
            "ctrl_no_default_gw": "bool",
            "is_virtual": "bool",
            "preferred": "bool",
            "ip_dp_learning": "bool",
            "description": "str?",
        },
        {"prefix": "core?", "ip_address": "core?"},
        layer_hint=5,
    ),
    "EpgDomain": _s(
        "EpgDomain",
        ("ref:EndpointGroup", "ref:Domain"),
        {
            "deployment_immediacy": "str",
            "resolution_immediacy": "str",
            "primary_encap": "int?",
            "secondary_encap": "int?",
            "switching_mode": "str?",
            "description": "str?",
        },
        {},
        layer_hint=5,
    ),
    "StaticBinding": _s(
        "StaticBinding",
        ("ref:EndpointGroup", "ref:AccessPath"),
        {
            "encap_vid": "int",
            "primary_vid": "int?",
            "mode": "str",
            "deployment_immediacy": "str",
            "description": "str?",
        },
        {"domain": "ref:Domain", "vlan": "core?"},
        required_refs=("domain",),
        layer_hint=6,
    ),
    "AaepBinding": _s(
        "AaepBinding",
        ("ref:AttachableEntityProfile", "ref:EndpointGroup"),
        {"encap_vid": "int", "mode": "str", "deployment_immediacy": "str", "description": "str?"},
        {"domain": "ref:Domain"},
        required_refs=("domain",),
        layer_hint=6,
    ),
    # T08-T09: Policy and workloads
    "Filter": _s(
        "Filter",
        ("ref:AciTenant", "str"),
        {"description": "str?"},
        {},
        layer_hint=2,
    ),
    "FilterEntry": _s(
        "FilterEntry",
        ("ref:Filter", "str"),
        {
            "ether_type": "str",
            "ip_protocol": "str?",
            "src_port_from": "int?",
            "src_port_to": "int?",
            "dst_port_from": "int?",
            "dst_port_to": "int?",
            "arp_opcode": "str?",
            "icmp_type": "str?",
            "tcp_flags": "str_set",
            "stateful": "bool",
            "apply_to_frag": "bool",
            "description": "str?",
        },
        {},
        layer_hint=3,
    ),
    "Contract": _s(
        "Contract",
        ("ref:AciTenant", "str", "str"),
        {"scope": "str", "priority": "str?", "dscp": "str?", "description": "str?"},
        {},
        layer_hint=2,
    ),
    "Subject": _s(
        "Subject",
        ("ref:Contract", "str"),
        {
            "direction": "str",
            "reverse_ports": "bool",
            "match_criteria": "str?",
            "priority": "str?",
            "consumer_match_criteria": "str?",
            "dscp": "str?",
            "description": "str?",
        },
        {},
        layer_hint=3,
    ),
    "SubjectFilter": _s(
        "SubjectFilter",
        ("ref:Subject", "str", "ref:Filter"),
        {"action": "str", "priority": "str?", "log": "bool", "description": "str?"},
        {},
        layer_hint=4,
    ),
    "ContractInterface": _s(
        "ContractInterface",
        ("ref:AciTenant", "str"),
        {"description": "str?"},
        {"source_contract": "ref:Contract", "consuming_tenants": "ref_set:AciTenant"},
        required_refs=("source_contract",),
        layer_hint=4,
    ),
    "ContractBinding": _s(
        "ContractBinding",
        ("ref:EndpointGroup|SecurityGroup|ExternalEpg|ManagementEpg|Context", "str", "ref:Contract|ContractInterface"),
        {"description": "str?"},
        {},
        layer_hint=6,
    ),
    "ContractInheritance": _s(
        "ContractInheritance",
        ("ref:EndpointGroup", "ref:EndpointGroup"),
        {"description": "str?"},
        {},
        layer_hint=5,
    ),
    "VmmController": _s(
        "VmmController",
        ("ref:Domain", "str"),
        {"vendor": "str", "switch_type": "str?", "datacenter": "str?", "description": "str?"},
        {"controller": "core?", "clusters": "core_set", "integration": "core?"},
        layer_hint=3,
    ),
    "WorkloadBinding": _s(
        "WorkloadBinding",
        ("ref:EndpointGroup", "str"),
        {"port_group_id": "str?", "origin": "str", "description": "str?"},
        {"domain": "ref:Domain", "vm_interface": "core?"},
        required_refs=("domain",),
        layer_hint=6,
    ),
    "ContainerMapping": _s(
        "ContainerMapping",
        ("ref:Fabric", "str", "str", "str?", "str?"),
        {
            "orchestrator": "str",
            "vlan_id": "int?",
            "active_use": "bool",
            "port_group_ref": "str?",
            "description": "str?",
        },
        {"epg": "ref:EndpointGroup", "domain": "ref:Domain?", "aaep": "ref:AttachableEntityProfile?"},
        required_refs=("epg",),
        layer_hint=6,
    ),
    "MicroCriterion": _s(
        "MicroCriterion",
        ("ref:EndpointGroup", "str", "int"),
        {"attribute_type": "str", "comparison": "str", "value": "str", "group_match": "str", "description": "str?"},
        {},
        layer_hint=5,
    ),
    "SecurityGroup": _s(
        "SecurityGroup",
        ("ref:ApplicationProfile", "str"),
        {"preferred_group_member": "bool", "intra_esg_isolation": "bool", "description": "str?"},
        {"context": "ref:Context"},
        required_refs=("context",),
        layer_hint=4,
    ),
    "SecuritySelector": _s(
        "SecuritySelector",
        ("ref:SecurityGroup", "str", "str"),
        {
            "comparison": "str",
            "match_value": "str?",
            "priority": "int?",
            "inherit_contracts": "bool",
            "description": "str?",
        },
        {"epg": "ref:EndpointGroup?", "external_epg": "ref:ExternalEpg?"},
        layer_hint=5,
    ),
    # T10: External networks
    "L2Out": _s(
        "L2Out",
        ("ref:AciTenant", "str"),
        {"description": "str?"},
        {"bridge_domain": "ref:BridgeDomain", "domain": "ref:Domain"},
        required_refs=("bridge_domain", "domain"),
        layer_hint=4,
    ),
    "L2Attachment": _s(
        "L2Attachment",
        ("ref:L2Out", "str", "str", "ref:AccessPath"),
        {"encap_vid": "int", "mode": "str", "mtu": "int?", "description": "str?"},
        {},
        layer_hint=5,
    ),
    "L3Out": _s(
        "L3Out",
        ("ref:AciTenant", "str"),
        {
            "purpose": "str",
            "enforce_import": "bool",
            "enforce_export": "bool",
            "protocols": "str_set",
            "ospf_area": "str?",
            "ospf_area_type": "str?",
            "eigrp_asn": "int?",
            "bgp_policy": "str?",
            "description": "str?",
        },
        {"context": "ref:Context", "domain": "ref:Domain?"},
        required_refs=("context",),
        layer_hint=4,
    ),
    "BdOutside": _s(
        "BdOutside",
        ("ref:BridgeDomain", "ref:L3Out"),
        {"description": "str?"},
        {"route_profile": "ref:RouteProfile?"},
        layer_hint=5,
    ),
    "LogicalNodeProfile": _s(
        "LogicalNodeProfile",
        ("ref:L3Out", "str"),
        {"description": "str?"},
        {},
        layer_hint=5,
    ),
    "RoutedNode": _s(
        "RoutedNode",
        ("ref:LogicalNodeProfile", "ref:FabricNode"),
        {"router_id": "ip", "use_router_id_as_loopback": "bool", "loopbacks": "ip_list", "description": "str?"},
        {},
        layer_hint=6,
    ),
    "LogicalInterfaceProfile": _s(
        "LogicalInterfaceProfile",
        ("ref:LogicalNodeProfile", "str"),
        {"description": "str?"},
        {},
        layer_hint=6,
    ),
    "RoutedAttachment": _s(
        "RoutedAttachment",
        ("ref:LogicalInterfaceProfile", "str"),
        {
            "attachment_type": "str",
            "encap_vid": "int?",
            "encap_scope": "str?",
            "mtu": "int?",
            "mode": "str?",
            "mac": "mac?",
            "bfd_policy": "str?",
            "ospf_if_type": "str?",
            "ospf_cost": "int?",
            "eigrp_policy": "str?",
            "virtual_target": "str?",
            "description": "str?",
        },
        {"path": "ref:AccessPath?", "domain": "ref:Domain?"},
        layer_hint=7,
    ),
    "RoutedAddress": _s(
        "RoutedAddress",
        ("ref:RoutedAttachment", "str", "ip_interface"),
        {"address_kind": "str", "description": "str?"},
        {"ip_address": "core?"},
        layer_hint=8,
    ),
    "BgpPeer": _s(
        "BgpPeer",
        ("ref:RoutedNode|RoutedAttachment", "prefix"),
        {
            "remote_asn": "int",
            "local_asn_override": "int?",
            "ttl": "int",
            "address_families": "str_set",
            "bfd_enabled": "bool",
            "route_control_directions": "str_set",
            "max_prefixes": "int?",
            "auth_required": "bool",
            "admin_enabled": "bool",
            "peer_controls": "str_set",
            "allowed_self_as_count": "int?",
            "weight": "int?",
            "description": "str?",
        },
        {},
        layer_hint=8,
    ),
    "StaticRoute": _s(
        "StaticRoute",
        ("ref:RoutedNode", "prefix"),
        {"preference": "int", "track_policy": "str?", "description": "str?"},
        {},
        layer_hint=7,
    ),
    "NextHop": _s(
        "NextHop",
        ("ref:StaticRoute", "str"),
        {"hop_type": "str", "preference": "int", "description": "str?"},
        {},
        layer_hint=8,
    ),
    "ExternalEpg": _s(
        "ExternalEpg",
        ("ref:L2Out|L3Out", "str"),
        {
            "qos_class": "str?",
            "preferred_group_member": "bool",
            "dscp": "str?",
            "description": "str?",
        },
        {},
        layer_hint=5,
    ),
    "ExternalSubnet": _s(
        "ExternalSubnet",
        ("ref:ExternalEpg", "prefix"),
        {
            "classify": "bool",
            "import_control": "bool",
            "export_control": "bool",
            "shared_route_control": "bool",
            "shared_security": "bool",
            "aggregate_import": "bool",
            "aggregate_export": "bool",
            "aggregate_shared": "bool",
            "description": "str?",
        },
        {"prefix_obj": "core?"},
        layer_hint=6,
    ),
    "RouteProfile": _s(
        "RouteProfile",
        ("ref:AciTenant|L3Out", "str"),
        {"description": "str?"},
        {},
        layer_hint=5,
    ),
    "RouteTerm": _s(
        "RouteTerm",
        ("ref:RouteProfile", "int"),
        {
            "name": "str?",
            "match_mode": "str",
            "action": "str",
            "prefix_matches": "json_list",
            "community_matches": "str_set",
            "set_metric": "int?",
            "set_preference": "int?",
            "set_tag": "int?",
            "set_communities": "str_set",
            "as_prepends": "int_list",
            "description": "str?",
        },
        {},
        layer_hint=6,
    ),
    "RouteAssignment": _s(
        "RouteAssignment",
        ("ref:L3Out|ExternalEpg|ExternalSubnet|BgpPeer", "str", "ref:RouteProfile"),
        {"description": "str?"},
        {},
        layer_hint=9,
    ),
    "SharedService": _s(
        "SharedService",
        ("ref:Context", "ref:Context", "ref:Contract"),
        {"direction": "str", "leak_policy": "str?", "description": "str?"},
        {"provider_subnets": "ref_set:GatewaySubnet", "external_epgs": "ref_set:ExternalEpg"},
        layer_hint=7,
    ),
    "MulticastPolicy": _s(
        "MulticastPolicy",
        ("ref:Context", "str", "str"),
        {
            "mode": "str",
            "group_ranges": "prefix_set",
            "rp_addresses": "ip_set",
            "source_filters": "prefix_set",
            "snooping_enabled": "bool",
            "querier_enabled": "bool",
            "description": "str?",
        },
        {"pim_l3outs": "ref_set:L3Out"},
        layer_hint=6,
    ),
    # T11-T14: Distributed fabrics & orchestration
    "RemoteLocation": _s(
        "RemoteLocation",
        ("ref:Fabric", "slug"),
        {"name": "str", "forwarding_mode": "str", "description": "str?"},
        {"parent_pod": "ref:Pod", "location": "core?"},
        required_refs=("parent_pod",),
        layer_hint=2,
    ),
    "ResiliencyGroup": _s(
        "ResiliencyGroup",
        ("ref:Fabric", "str"),
        {"description": "str?"},
        {"remote_location": "ref:RemoteLocation", "members": "ref_set:FabricNode"},
        required_refs=("remote_location",),
        layer_hint=3,
    ),
    "TepPool": _s(
        "TepPool",
        ("ref:Pod|RemoteLocation|Site", "str", "prefix"),
        {"description": "str?"},
        {"prefix_obj": "core?"},
        layer_hint=3,
    ),
    "TepAddress": _s(
        "TepAddress",
        ("ref:Pod|RemoteLocation|Site", "str", "ip"),
        {"description": "str?"},
        {"ip_address": "core?"},
        layer_hint=3,
    ),
    "Transport": _s(
        "Transport",
        ("ref:Fabric|Orchestrator", "str"),
        {
            "kind": "str",
            "mtu": "int?",
            "routing_protocol": "str?",
            "multicast_mode": "str?",
            "rp_addresses": "ip_set",
            "relay_destinations": "ip_set",
            "description": "str?",
        },
        {"circuit": "core?", "context": "ref:Context?"},
        layer_hint=4,
    ),
    "TransportEnd": _s(
        "TransportEnd",
        ("ref:Transport", "ref:FabricNode", "str", "int"),
        {"local_ip": "ip_interface?", "peer_ip": "ip?", "description": "str?"},
        {"interface": "core?", "infra_l3out": "ref:L3Out?"},
        layer_hint=5,
    ),
    "OverlayPeer": _s(
        "OverlayPeer",
        ("ref:Transport", "ref:FabricNode", "ip", "str"),
        {
            "remote_asn": "int?",
            "ospf_area": "str?",
            "is_route_reflector": "bool",
            "is_evpn_speaker": "bool",
            "description": "str?",
        },
        {},
        layer_hint=5,
    ),
    "Orchestrator": _s(
        "Orchestrator",
        ("slug",),
        {"display_name": "str", "manager": "str", "version": "str?", "description": "str?"},
        {"controller": "core?", "integration": "core?"},
        root_type="Orchestrator",
        required_fields=("display_name",),
        layer_hint=0,
    ),
    "Site": _s(
        "Site",
        ("ref:Orchestrator", "slug"),
        {
            "display_name": "str",
            "external_id": "str?",
            "site_number": "int?",
            "connectivity_enabled": "bool",
            "kind": "str",
            "description": "str?",
        },
        {"fabric": "ref:Fabric?", "cloud_site": "ref:CloudSite?", "external_domain": "ref:ExternalDomain?"},
        root_type="Orchestrator",
        layer_hint=2,
    ),
    "SiteConnection": _s(
        "SiteConnection",
        ("ref:Orchestrator", "ref:Site", "ref:Site"),
        {"routing": "str", "readiness": "str", "source_evidence": "str?", "description": "str?"},
        {"transport": "ref:Transport?"},
        root_type="Orchestrator",
        layer_hint=3,
    ),
    "OrchestratedTenant": _s(
        "OrchestratedTenant",
        ("ref:Orchestrator", "slug"),
        {"policy_name": "str", "description": "str?"},
        {},
        root_type="Orchestrator",
        layer_hint=2,
    ),
    "TenantPlacement": _s(
        "TenantPlacement",
        ("ref:OrchestratedTenant", "ref:Site"),
        {"description": "str?"},
        {"local_tenant": "ref:AciTenant?", "cloud_mapping": "ref:CloudMapping?"},
        root_type="Orchestrator",
        layer_hint=3,
    ),
    "Schema": _s(
        "Schema",
        ("ref:Orchestrator", "str"),
        {"external_id": "str?", "description": "str?"},
        {},
        root_type="Orchestrator",
        layer_hint=2,
    ),
    "Template": _s(
        "Template",
        ("ref:Orchestrator", "str", "str"),
        {"family": "str", "mode": "str", "revision": "int", "external_id": "str?", "description": "str?"},
        {"schema": "ref:Schema?", "orchestrated_tenant": "ref:OrchestratedTenant?"},
        root_type="Orchestrator",
        layer_hint=3,
    ),
    "TemplateDependency": _s(
        "TemplateDependency",
        ("ref:Template", "ref:Template"),
        {"description": "str?"},
        {},
        root_type="Orchestrator",
        layer_hint=4,
    ),
    "Placement": _s(
        "Placement",
        ("ref:Template", "ref:Site"),
        {
            "desired_revision": "int",
            "observed_revision": "int?",
            "status": "str",
            "last_result": "str?",
            "description": "str?",
        },
        {},
        root_type="Orchestrator",
        layer_hint=4,
    ),
    "TemplateObject": _s(
        "TemplateObject",
        ("ref:Template", "str", "str"),
        {"definition": "json_obj", "description": "str?"},
        {},
        root_type="Orchestrator",
        layer_hint=5,
    ),
    "SiteOverride": _s(
        "SiteOverride",
        ("ref:TemplateObject", "ref:Site", "str"),
        {"override_value": "json_any", "description": "str?"},
        {},
        root_type="Orchestrator",
        layer_hint=6,
    ),
    "Realization": _s(
        "Realization",
        ("ref:TemplateObject", "ref:Site", "str"),
        {"role": "str", "external_dn": "str?", "deployment_revision": "int?", "description": "str?"},
        {},
        root_type="Orchestrator",
        layer_hint=7,
    ),
    "CloudSite": _s(
        "CloudSite",
        ("ref:Orchestrator", "slug"),
        {"provider": "str", "account_ref": "str?", "description": "str?"},
        {"cloud_account": "core?", "controller": "core?"},
        root_type="Orchestrator",
        layer_hint=1,
    ),
    "CloudMapping": _s(
        "CloudMapping",
        ("ref:CloudSite", "str", "str"),
        {"context_ref": "str?", "policy_refs": "str_set", "description": "str?"},
        {"cloud_network": "core?"},
        root_type="Orchestrator",
        layer_hint=2,
    ),
    "ExternalDomain": _s(
        "ExternalDomain",
        ("ref:Fabric", "slug"),
        {"kind": "str", "external_identifier": "str", "description": "str?"},
        {"controller": "core?"},
        layer_hint=2,
    ),
    "Handoff": _s(
        "Handoff",
        ("ref:Fabric", "ref:ExternalDomain", "str"),
        {"vni": "int?", "route_targets": "str_set", "external_mappings": "json_obj", "description": "str?"},
        {
            "border_nodes": "ref_set:FabricNode",
            "l3out": "ref:L3Out?",
            "context": "ref:Context?",
            "bridge_domain": "ref:BridgeDomain?",
        },
        layer_hint=6,
    ),
    # T15: Services and fabric operations
    "ServiceCluster": _s(
        "ServiceCluster",
        ("ref:AciTenant", "str"),
        {"function": "str", "management_mode": "str", "form_factor": "str", "description": "str?"},
        {"service": "core?"},
        layer_hint=4,
    ),
    "ServiceMember": _s(
        "ServiceMember",
        ("ref:ServiceCluster", "str"),
        {"description": "str?"},
        {"device": "core?", "virtual_machine": "core?"},
        layer_hint=5,
    ),
    "ServiceConnector": _s(
        "ServiceConnector",
        ("ref:ServiceCluster", "str"),
        {"side": "str", "encap_vid": "int?", "description": "str?"},
        {
            "bridge_domain": "ref:BridgeDomain?",
            "l3out": "ref:L3Out?",
            "path": "ref:AccessPath?",
            "domain": "ref:Domain?",
        },
        layer_hint=6,
    ),
    "ServiceGraph": _s(
        "ServiceGraph",
        ("ref:AciTenant", "str"),
        {"description": "str?"},
        {},
        layer_hint=4,
    ),
    "GraphNode": _s(
        "GraphNode",
        ("ref:ServiceGraph", "str"),
        {"function": "str", "order": "int", "mode": "str", "description": "str?"},
        {"service_cluster": "ref:ServiceCluster?"},
        layer_hint=5,
    ),
    "GraphEdge": _s(
        "GraphEdge",
        ("ref:ServiceGraph", "str", "str"),
        {"source_connector": "str", "destination_connector": "str", "description": "str?"},
        {},
        layer_hint=6,
    ),
    "RedirectPolicy": _s(
        "RedirectPolicy",
        ("ref:AciTenant", "str"),
        {"track_policy": "str?", "hashing": "str?", "failure_action": "str?", "description": "str?"},
        {},
        layer_hint=4,
    ),
    "RedirectDestination": _s(
        "RedirectDestination",
        ("ref:RedirectPolicy", "ip"),
        {"mac": "mac?", "health_group": "str?", "description": "str?"},
        {"pod": "ref:Pod?"},
        layer_hint=5,
    ),
    "GraphBinding": _s(
        "GraphBinding",
        ("ref:Subject", "ref:ServiceGraph", "ref:GraphNode", "str"),
        {"description": "str?"},
        {
            "connector": "ref:ServiceConnector",
            "redirect_policy": "ref:RedirectPolicy?",
            "context": "ref:Context?",
        },
        required_refs=("connector",),
        layer_hint=7,
    ),
    "VsanBlock": _s(
        "VsanBlock",
        ("ref:Domain", "int", "int"),
        {"description": "str?"},
        {},
        layer_hint=3,
    ),
    "StorageAttachment": _s(
        "StorageAttachment",
        ("ref:EndpointGroup", "ref:AccessPath", "int"),
        {
            "mode": "str",
            "fcoe_vlan": "int?",
            "port_role": "str",
            "interface_policy_name": "str?",
            "upstream_san_ref": "str?",
            "description": "str?",
        },
        {"domain": "ref:Domain"},
        required_refs=("domain",),
        layer_hint=6,
    ),
    "ManagementEpg": _s(
        "ManagementEpg",
        ("ref:AciTenant", "str", "str"),
        {"external_prefixes": "prefix_set", "description": "str?"},
        {"bridge_domain": "ref:BridgeDomain?"},
        layer_hint=5,
    ),
    "ManagementAddress": _s(
        "ManagementAddress",
        ("ref:FabricNode|ControllerMember", "str", "str"),
        {"address": "ip_interface", "gateway": "ip?", "description": "str?"},
        {"management_epg": "ref:ManagementEpg?", "ip_address": "core?"},
        layer_hint=6,
    ),
    "FabricPolicy": _s(
        "FabricPolicy",
        ("ref:Fabric", "str", "str"),
        {"parameters": "json_obj", "description": "str?"},
        {},
        layer_hint=2,
    ),
    "PolicyAssignment": _s(
        "PolicyAssignment",
        ("ref:FabricPolicy", "ref:Fabric|Pod|FabricNode"),
        {"description": "str?"},
        {},
        layer_hint=3,
    ),
    "RelayPolicy": _s(
        "RelayPolicy",
        ("ref:AciTenant", "str"),
        {"dhcp_servers": "ip_set", "description": "str?"},
        {"provider_epgs": "ref_set:EndpointGroup"},
        layer_hint=5,
    ),
}

# Record types whose APIC objects can carry a second name (``nameAlias``).
ALIASED_RECORD_TYPES = frozenset(
    {
        "AciTenant",
        "ApplicationProfile",
        "AttachableEntityProfile",
        "BgpPeer",
        "BridgeDomain",
        "Context",
        "Contract",
        "ContractInterface",
        "ControllerMember",
        "Domain",
        "EndpointGroup",
        "ExternalEpg",
        "ExternalSubnet",
        "FabricNode",
        "FabricPolicy",
        "Filter",
        "FilterEntry",
        "GatewaySubnet",
        "InterfacePolicy",
        "InterfaceProfile",
        "L2Out",
        "L3Out",
        "LogicalInterfaceProfile",
        "LogicalNodeProfile",
        "ManagementEpg",
        "NextHop",
        "NodeBlock",
        "PolicyGroup",
        "PortBlock",
        "PortSelector",
        "RelayPolicy",
        "RouteProfile",
        "RouteTerm",
        "RoutedAddress",
        "SecurityGroup",
        "StaticRoute",
        "Subject",
        "SwitchProfile",
        "SwitchSelector",
        "VlanBlock",
        "VlanPool",
    }
)
for _rtype in ALIASED_RECORD_TYPES:
    RECORD_SCHEMAS[_rtype].fields.setdefault("alias", "str?")

# References that a design requires, but that the controller accepts without. Only discovered records may lack them.
DISCOVERED_MAY_LACK: dict[str, frozenset[str]] = {
    "AaepBinding": frozenset({"domain"}),
    "BridgeDomain": frozenset({"context"}),
    "L3Out": frozenset({"context"}),
    "StaticBinding": frozenset({"domain"}),
}


def validate_record_key(key: Any) -> list[Any]:
    """Validate and normalize a structured record key array ``[Type, part_1, ...]``.

    Args:
        key: Candidate JSON key array.

    Returns:
        Normalized key list.
    """
    if not isinstance(key, list) or len(key) < 2:
        raise CanonicalCodecError("Record key must be a list of [Type, part_1, ...].")
    record_type = key[0]
    if not isinstance(record_type, str) or record_type not in RECORD_SCHEMAS:
        raise CanonicalCodecError(f"Unknown record type '{record_type}' in key.")
    schema = RECORD_SCHEMAS[record_type]
    parts = key[1:]
    if len(parts) != len(schema.key_parts):
        raise CanonicalCodecError(
            f"Record key for {record_type} expects {len(schema.key_parts)} part(s), got {len(parts)}."
        )
    normalized: list[Any] = [record_type]
    for spec, part in zip(schema.key_parts, parts):
        normalized.append(_normalize_key_part(spec, part, record_type))
    return normalized


def _normalize_key_part(spec: str, value: Any, record_type: str) -> Any:
    """Validate and canonicalize a single key part against its spec."""
    if spec == "slug":
        return validate_slug_key(value, f"{record_type}.key")
    if spec == "str":
        return validate_aci_name(value, f"{record_type}.key", allow_empty=False)
    if spec == "str?":
        return validate_aci_name(value, f"{record_type}.key", allow_empty=True)
    if spec == "int":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise CanonicalCodecError(f"{record_type} key integer part must be a non-negative integer.")
        return value
    if spec == "ip":
        return normalize_ip_address(value)
    if spec == "ip_interface":
        return normalize_ip_interface(value)
    if spec == "prefix":
        return normalize_strict_prefix(value)
    if spec.startswith("ref:"):
        allowed = set(spec[4:].split("|"))
        subkey = validate_record_key(value)
        if subkey[0] not in allowed:
            raise CanonicalCodecError(
                f"{record_type} key reference expected one of {sorted(allowed)}, got '{subkey[0]}'."
            )
        return subkey
    raise CanonicalCodecError(f"Unsupported key part spec '{spec}'.")


def _normalize_field_value(spec: str, value: Any, field_name: str) -> Any:
    """Validate and canonicalize a single field value according to its schema spec."""
    optional = spec.endswith("?")
    base = spec[:-1] if optional else spec
    if value is None:
        if optional:
            return None
        raise CanonicalCodecError(f"Field '{field_name}' cannot be null.")
    if base == "str":
        return validate_aci_name(value, field_name, allow_empty=optional or field_name == "description")
    if base == "bool":
        if not isinstance(value, bool):
            raise CanonicalCodecError(f"Field '{field_name}' must be a boolean.")
        return value
    if base == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise CanonicalCodecError(f"Field '{field_name}' must be an integer.")
        return value
    if base == "ip":
        return normalize_ip_address(value)
    if base == "ip_interface":
        return normalize_ip_interface(value)
    if base == "prefix":
        return normalize_strict_prefix(value)
    if base == "mac":
        return normalize_mac_address(value)
    if base in ("str_set", "ip_set", "prefix_set"):
        if not isinstance(value, list):
            raise CanonicalCodecError(f"Field '{field_name}' must be a list.")
        norm_fn = {
            "str_set": lambda x: validate_aci_name(x, field_name),
            "ip_set": normalize_ip_address,
            "prefix_set": normalize_strict_prefix,
        }[base]
        normalized = [norm_fn(item) for item in value]
        return sorted(set(normalized), key=canonical_json_bytes)
    if base in ("str_list", "ip_list", "int_list", "json_list"):
        if not isinstance(value, list):
            raise CanonicalCodecError(f"Field '{field_name}' must be a list.")
        if base == "str_list":
            return [validate_aci_name(item, field_name) for item in value]
        if base == "ip_list":
            return [normalize_ip_address(item) for item in value]
        if base == "int_list":
            if any(isinstance(item, bool) or not isinstance(item, int) for item in value):
                raise CanonicalCodecError(f"Field '{field_name}' items must be integers.")
            return list(value)
        return list(value)
    if base == "json_obj":
        if not isinstance(value, dict):
            raise CanonicalCodecError(f"Field '{field_name}' must be a JSON object.")
        return dict(value)
    if base == "json_any":
        return value
    raise CanonicalCodecError(f"Unsupported field spec '{spec}' on '{field_name}'.")


def _normalize_ref_value(spec: str, value: Any, ref_name: str) -> Any:
    """Validate and canonicalize a single reference value."""
    optional = spec.endswith("?")
    base = spec[:-1] if optional else spec
    if value is None:
        if optional:
            return None
        raise CanonicalCodecError(f"Reference '{ref_name}' cannot be null.")
    if base == "core":
        if not isinstance(value, dict) or set(value.keys()) != {"core", "alias"}:
            raise CanonicalCodecError(
                f'Core reference \'{ref_name}\' must be {{"core": "<app.model>", "alias": "<alias>"}}.'
            )
        return {
            "core": validate_aci_name(value["core"], f"{ref_name}.core"),
            "alias": validate_aci_name(value["alias"], f"{ref_name}.alias"),
        }
    if base == "core_set":
        if not isinstance(value, list):
            raise CanonicalCodecError(f"Reference '{ref_name}' must be a list of core alias objects.")
        items = [_normalize_ref_value("core", item, ref_name) for item in value]
        by_bytes = {canonical_json_bytes(i): i for i in items}
        return [by_bytes[b] for b in sorted(by_bytes)]
    if base.startswith("ref:"):
        allowed = set(base[4:].split("|"))
        key = validate_record_key(value)
        if key[0] not in allowed:
            raise CanonicalCodecError(f"Reference '{ref_name}' expected {sorted(allowed)}, got '{key[0]}'.")
        return key
    if base.startswith("ref_set:"):
        allowed = set(base[8:].split("|"))
        if not isinstance(value, list):
            raise CanonicalCodecError(f"Reference '{ref_name}' must be a list of record keys.")
        items = []
        for item in value:
            key = validate_record_key(item)
            if key[0] not in allowed:
                raise CanonicalCodecError(f"Reference '{ref_name}' item expected {sorted(allowed)}, got '{key[0]}'.")
            items.append(key)
        by_bytes = {canonical_json_bytes(i): i for i in items}
        return [by_bytes[b] for b in sorted(by_bytes)]
    raise CanonicalCodecError(f"Unsupported reference spec '{spec}' on '{ref_name}'.")


def validate_intent_document(doc: Any) -> tuple[dict[str, Any] | None, list[FindingItem]]:
    """Validate and normalize a ``nautobot-aci/intent/v1`` document.

    Enforces schema version, root key, record limits, allowed fields/refs,
    duplicate key rejection, and reference type checking without touching the ORM.

    Args:
        doc: Parsed JSON document dictionary.

    Returns:
        Tuple ``(normalized_document_or_None, findings)``.
    """
    findings: list[FindingItem] = []
    if not isinstance(doc, dict):
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                message="Document root must be a JSON object.",
            )
        )
        return None, findings

    allowed_top = {"schema", "root", "records"}
    extra_top = set(doc.keys()) - allowed_top
    if extra_top:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                message=f"Unexpected top-level properties: {sorted(extra_top)}.",
            )
        )
    if doc.get("schema") != INTENT_SCHEMA_URI:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                field_name="schema",
                message=f"Unsupported schema '{doc.get('schema')}'; expected '{INTENT_SCHEMA_URI}'.",
            )
        )

    root_key = None
    try:
        root_key = validate_record_key(doc.get("root"))
        if root_key[0] not in ("Fabric", "Orchestrator"):
            raise CanonicalCodecError("Document root must be a Fabric or Orchestrator key.")
    except CanonicalCodecError as exc:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                field_name="root",
                message=str(exc),
            )
        )

    raw_records = doc.get("records")
    if not isinstance(raw_records, list):
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                field_name="records",
                message="Document 'records' must be a JSON array.",
            )
        )
        return None, findings

    if len(raw_records) > MAX_INTERACTIVE_RECORDS:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                field_name="records",
                message=f"Document contains {len(raw_records)} records; max interactive limit is {MAX_INTERACTIVE_RECORDS}.",
            )
        )
        return None, findings

    seen_keys: set[bytes] = set()
    normalized_records: list[dict[str, Any]] = []

    for idx, raw_rec in enumerate(raw_records):
        if not isinstance(raw_rec, dict):
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.ERROR,
                    field_name=f"records[{idx}]",
                    message="Each record must be a JSON object.",
                )
            )
            continue
        extra_rec = set(raw_rec.keys()) - {"key", "fields", "refs"}
        if extra_rec:
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.ERROR,
                    field_name=f"records[{idx}]",
                    message=f"Unexpected record properties: {sorted(extra_rec)}.",
                )
            )
            continue
        try:
            norm_key = validate_record_key(raw_rec.get("key"))
        except CanonicalCodecError as exc:
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.ERROR,
                    field_name=f"records[{idx}].key",
                    message=str(exc),
                )
            )
            continue

        key_bytes = canonical_json_bytes(norm_key)
        if key_bytes in seen_keys:
            findings.append(
                FindingItem(
                    code=FindingCode.DUPLICATE_KEY,
                    severity=FindingSeverity.ERROR,
                    record_key=norm_key,
                    message=f"Duplicate record key {norm_key}.",
                )
            )
            continue
        seen_keys.add(key_bytes)

        schema = RECORD_SCHEMAS[norm_key[0]]
        raw_fields = raw_rec.get("fields", {})
        raw_refs = raw_rec.get("refs", {})
        if not isinstance(raw_fields, dict) or not isinstance(raw_refs, dict):
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.ERROR,
                    record_key=norm_key,
                    message="Record 'fields' and 'refs' must be JSON objects.",
                )
            )
            continue

        norm_fields: dict[str, Any] = {}
        for fname, fval in raw_fields.items():
            if fname not in schema.fields:
                findings.append(
                    FindingItem(
                        code=FindingCode.INVALID_RECORD,
                        severity=FindingSeverity.ERROR,
                        record_key=norm_key,
                        field_name=fname,
                        message=f"Unknown field '{fname}' for record type '{schema.record_type}'.",
                    )
                )
                continue
            try:
                norm_fields[fname] = _normalize_field_value(schema.fields[fname], fval, fname)
            except CanonicalCodecError as exc:
                findings.append(
                    FindingItem(
                        code=FindingCode.INVALID_RECORD,
                        severity=FindingSeverity.ERROR,
                        record_key=norm_key,
                        field_name=fname,
                        message=str(exc),
                    )
                )

        norm_refs: dict[str, Any] = {}
        for rname, rval in raw_refs.items():
            if rname not in schema.refs:
                findings.append(
                    FindingItem(
                        code=FindingCode.INVALID_RECORD,
                        severity=FindingSeverity.ERROR,
                        record_key=norm_key,
                        field_name=rname,
                        message=f"Unknown reference '{rname}' for record type '{schema.record_type}'.",
                    )
                )
                continue
            try:
                norm_refs[rname] = _normalize_ref_value(schema.refs[rname], rval, rname)
            except CanonicalCodecError as exc:
                findings.append(
                    FindingItem(
                        code=FindingCode.INVALID_RECORD,
                        severity=FindingSeverity.ERROR,
                        record_key=norm_key,
                        field_name=rname,
                        message=str(exc),
                    )
                )

        normalized_records.append({"key": norm_key, "fields": norm_fields, "refs": norm_refs})

    if any(f.is_blocking for f in findings) or root_key is None:
        return None, findings

    return {"schema": INTENT_SCHEMA_URI, "root": root_key, "records": normalized_records}, findings


def extract_record_dependencies(record: dict[str, Any]) -> list[list[Any]]:
    """Extract all referenced record keys (from both nested key parts and ``refs``).

    Args:
        record: Normalized record dict ``{"key": ..., "fields": ..., "refs": ...}``.

    Returns:
        Deduplicated list of dependency record keys sorted by canonical bytes.
    """
    deps: dict[bytes, list[Any]] = {}

    def _collect(item: Any) -> None:
        if isinstance(item, list) and item and isinstance(item[0], str) and item[0] in RECORD_SCHEMAS:
            deps[canonical_json_bytes(item)] = item

    for part in record["key"][1:]:
        _collect(part)

    for rval in record.get("refs", {}).values():
        if isinstance(rval, list):
            if rval and isinstance(rval[0], str) and rval[0] in RECORD_SCHEMAS:
                _collect(rval)
            else:
                for sub in rval:
                    _collect(sub)

    self_bytes = canonical_json_bytes(record["key"])
    deps.pop(self_bytes, None)
    return [deps[b] for b in sorted(deps)]


def build_intent_json_schema() -> dict[str, Any]:
    """Build the published JSON Schema Draft 2020-12 for ``nautobot-aci/intent/v1``.

    Returns:
        JSON Schema dictionary.
    """
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": INTENT_JSON_SCHEMA_ID,
        "title": "Nautobot ACI Intent Document v1",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema", "root", "records"],
        "properties": {
            "schema": {"const": INTENT_SCHEMA_URI},
            "root": {
                "type": "array",
                "minItems": 2,
                "maxItems": 2,
                "prefixItems": [{"enum": ["Fabric", "Orchestrator"]}, {"type": "string", "minLength": 1}],
            },
            "records": {
                "type": "array",
                "maxItems": MAX_INTERACTIVE_RECORDS,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["key", "fields", "refs"],
                    "properties": {
                        "key": {
                            "type": "array",
                            "minItems": 2,
                            "prefixItems": [{"enum": sorted(RECORD_SCHEMAS.keys())}],
                        },
                        "fields": {"type": "object"},
                        "refs": {"type": "object"},
                    },
                },
            },
        },
    }
