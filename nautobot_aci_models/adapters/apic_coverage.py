"""What discovery does with every field and every class, so nothing is dropped without a decision.

``tests/test_apic_coverage.py`` fails when a field or class is in none of these lists and is not imported.
"""

from __future__ import annotations

# Fields and references that the controller does not state.
NOT_ON_CONTROLLER: dict[str, frozenset[str]] = {
    "AaepBinding": frozenset({"description"}),
    "AccessPath": frozenset({"peer_node"}),  # Only for leaves without a protection group.
    "BdOutside": frozenset({"description"}),
    "BgpPeer": frozenset({"auth_required"}),  # APIC never returns passwords.
    "ContractBinding": frozenset({"description"}),
    "ContractInheritance": frozenset({"description"}),
    "ControllerMember": frozenset({"description", "alias"}),
    "Domain": frozenset({"description"}),
    "EndpointGroup": frozenset({"base_epg"}),
    "EpgDomain": frozenset({"description"}),
    "Fabric": frozenset({"cluster_kind", "deployment", "description", "display_name"}),
    "ManagementAddress": frozenset({"description"}),
    "NodeLink": frozenset({"description"}),
    "Pod": frozenset({"description", "mesh"}),
    "PolicyAssignment": frozenset({"description"}),
    "ProtectionGroup": frozenset({"description"}),
    "RouteAssignment": frozenset({"description"}),
    "RouteTerm": frozenset({"match_mode"}),
    "RoutedNode": frozenset({"description"}),
    "SecuritySelector": frozenset({"priority"}),
    "SubjectFilter": frozenset({"description"}),
    "TepPool": frozenset({"description"}),
}
# Links to Nautobot objects, which come from ``services/core_inventory.py`` and an administrator's choices.
CORE_LINKS_SET_BY_PEOPLE = frozenset(
    {
        "ControllerMember.virtual_machine",
        "Fabric.controller",
        "Fabric.managed_group",
        "Fabric.software_version",
        "FabricExtender.device",
        "Pod.locations",
        "Pod.managed_group",
    }
)
# On the controller, but not imported yet, because no fabric was available to test them on.
PLANNED_FIELDS: dict[str, frozenset[str]] = {
    "EndpointGroup": frozenset({"epg_type"}),
    "FabricExtender": frozenset({"description", "upstream_ports"}),
    "FabricNode": frozenset({"remote_location"}),
    "PortSelector": frozenset({"fex"}),
    "RoutedAttachment": frozenset({"domain", "virtual_target"}),
    "SecuritySelector": frozenset({"external_epg"}),
}
PLANNED_RECORD_TYPES = frozenset(
    {
        "ContainerMapping",
        "ExternalDomain",
        "GraphBinding",
        "GraphEdge",
        "GraphNode",
        "Handoff",
        "L2Attachment",
        "MicroCriterion",
        "MulticastPolicy",
        "OverlayPeer",
        "RedirectDestination",
        "RedirectPolicy",
        "RemoteLocation",
        "ResiliencyGroup",
        "ServiceCluster",
        "ServiceConnector",
        "ServiceGraph",
        "ServiceMember",
        "SharedService",
        "StorageAttachment",
        "TepAddress",
        "Transport",
        "TransportEnd",
        "VmmController",
        "VsanBlock",
        "WorkloadBinding",
    }
)
# Read for comparison, history or troubleshooting only. They describe no record of their own.
EVIDENCE_CLASSES = frozenset(
    {
        "bgpRRP",
        "fabricSetupPol",
        "faultInst",
        "firmwareRunning",
        "fvCEp",
        "healthInst",
        "vnsAbsGraph",
        "vnsAbsNode",
        "vnsLDevVip",
        "vnsRedirectDest",
        "vnsSvcRedirectPol",
        "vzInTerm",
        "vzOutTerm",
    }
)
# Read to link and complete Nautobot's own objects.
INVENTORY_CLASSES = frozenset(
    {
        "cnwPhysIf",
        "eqptCh",
        "eqptFt",
        "eqptLC",
        "eqptPsu",
        "eqptSupC",
        "ethpmFcot",
        "ethpmPhysIf",
        "lldpAdjEp",
        "mgmtMgmtIf",
    }
)
