"""Pure-Python Cisco APIC 6.0(x) - 6.2(x) adapter: decoding and comparison."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from nautobot_aci_models.adapters.apic_mapping import APIC_EQUIVALENTS
from nautobot_aci_models.adapters.apic_records import resolve_key
from nautobot_aci_models.adapters.apic_snapshot import build_apic_records
from nautobot_aci_models.adapters.base import (
    BaseVendorAdapter,
    DecodedObservation,
    RecordSet,
    redact_structure,
    redact_text,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.paths import split_dn_segments

# Allowlisted APIC classes across all 9 datasets from aci-automation.md.
APIC_DATASET_CLASSES: dict[str, tuple[str, ...]] = {
    "inventory": (
        "fabricPod",
        "fabricNode",
        "fabricNodeIdentP",
        "topSystem",
        "firmwareRunning",
        "fabricLink",
        "l1PhysIf",
        "fabricPathEp",
        "fabricSetupP",
        "fabricExtRoutablePodSubnet",
        "bgpRRNodePEp",
    ),
    "access": (
        "fvnsVlanInstP",
        "fvnsEncapBlk",
        "physDomP",
        "vmmDomP",
        "l2extDomP",
        "l3extDomP",
        "fcDomP",
        "infraRsVlanNs",
        "infraAttEntityP",
        "infraRsDomP",
        "infraProvAcc",
    ),
    "ports": (
        "infraNodeP",
        "infraLeafS",
        "infraNodeBlk",
        "infraRsAccPortP",
        "infraAccPortP",
        "infraHPortS",
        "infraPortBlk",
        "infraSubPortBlk",
        "infraRsAccBaseGrp",
        "infraAccPortGrp",
        "infraAccBndlGrp",
        "infraSpAccPortGrp",
        "infraBrkoutPortGrp",
        "infraRsAttEntP",
        "infraPortConfig",
        "fabricRsOosPath",
        "fabricExplicitGEp",
        "fabricNodePEp",
        "fabricHIfPol",
        "cdpIfPol",
        "lldpIfPol",
        "lacpLagPol",
        "stpIfPol",
        "mcpIfPol",
        "l2IfPol",
        "stormctrlIfPol",
        "infraRsHIfPol",
        "infraRsCdpIfPol",
        "infraRsLldpIfPol",
        "infraRsLacpPol",
        "infraRsStpIfPol",
        "infraRsMcpIfPol",
        "infraRsL2IfPol",
        "infraRsStormctrlIfPol",
        "pcAggrIf",
        "pcRsMbrIfs",
    ),
    "tenant": (
        "fvTenant",
        "fvCtx",
        "fvBD",
        "fvRsCtx",
        "fvSubnet",
        "fvAp",
        "fvAEPg",
        "fvRsBd",
        "fvRsDomAtt",
        "fvRsPathAtt",
        "infraRsFuncToEpg",
        "fvRsSecInherited",
        "bgpRtTarget",
        "dhcpRelayP",
        "dhcpRsProv",
        "dhcpLbl",
    ),
    "policy": (
        "vzFilter",
        "vzEntry",
        "vzBrCP",
        "vzSubj",
        "vzRsSubjFiltAtt",
        "vzInTerm",
        "vzOutTerm",
        "vzRsFiltAtt",
        "fvRsProv",
        "fvRsCons",
        "fvRsConsIf",
        "fvRsProtBy",
        "vzAny",
        "vzRsAnyToProv",
        "vzRsAnyToCons",
        "vzRsAnyToConsIf",
        "vzTaboo",
        "vzTSubj",
        "vzRsDenyRule",
        "vzOOBBrCP",
        "vzCPIf",
        "vzRsIf",
        "fvESg",
        "fvRsScope",
        "fvEPgSelector",
        "fvEPSelector",
        "fvTagSelector",
        "fvRsIntraEpg",
    ),
    "external": (
        "l2extOut",
        "l2extRsEBd",
        "l2extRsL2DomAtt",
        "l2extInstP",
        "l3extOut",
        "l3extRsEctx",
        "l3extRsL3DomAtt",
        "l3extLNodeP",
        "l3extRsNodeL3OutAtt",
        "l3extLoopBackIfP",
        "l3extLIfP",
        "l3extRsPathL3OutAtt",
        "l3extMember",
        "l3extIp",
        "l3extInstP",
        "l3extSubnet",
        "fvRsBDToOut",
        "bgpExtP",
        "ospfExtP",
        "eigrpExtP",
        "l3extInfraNodeP",
        "ospfRsIfPol",
        "ospfIfPol",
        "eigrpRsIfPol",
        "bfdRsIfPol",
    ),
    "routing": (
        "bgpPeerP",
        "bgpAsP",
        "bgpLocalAsnP",
        "ipRouteP",
        "ipNexthopP",
        "bgpRsPeerPfxPol",
        "bgpPeerPfxPol",
        "bgpRsBgpNodeCtxPol",
        "ipRsRouteTrack",
        "rtctrlProfile",
        "rtctrlCtxP",
        "rtctrlSubjP",
        "rtctrlRsCtxPToSubjP",
        "rtctrlMatchRtDest",
        "rtctrlMatchCommFactor",
        "rtctrlRsScopeToAttrP",
        "rtctrlAttrP",
        "rtctrlSetRtMetric",
        "rtctrlSetPref",
        "rtctrlSetTag",
        "rtctrlSetComm",
        "rtctrlSetAddComm",
        "rtctrlSetASPathASN",
        "bgpRsPeerToProfile",
        "l3extRsInstPToProfile",
        "l3extRsSubnetToProfile",
        "fvRsBDToProfile",
    ),
    "management": (
        "mgmtOoB",
        "mgmtInB",
        "mgmtRsMgmtBD",
        "mgmtRsOoBStNode",
        "mgmtRsInBStNode",
        "mgmtRsOoBProv",
        "mgmtRsOoBCons",
        "mgmtInstP",
        "mgmtSubnet",
    ),
    "fabric_policies": (
        "datetimePol",
        "datetimeNtpProv",
        "dnsProfile",
        "dnsProv",
        "dnsDomain",
        "syslogGroup",
        "syslogRemoteDest",
        "firmwareFwP",
        "firmwareFwGrp",
        "firmwareRsFwgrpp",
        "maintMaintP",
        "maintMaintGrp",
        "maintRsMgrpp",
        "fabricNodeBlk",
        "fabricPodS",
        "fabricRsPodPGrp",
        "fabricRsTimePol",
    ),
    "hardware": (
        "eqptCh",
        "eqptSupC",
        "eqptLC",
        "eqptPsu",
        "eqptFt",
        "ethpmPhysIf",
        "ethpmFcot",
        "mgmtMgmtIf",
        "cnwPhysIf",
        "lldpAdjEp",
    ),
    "services": (
        "vnsAbsGraph",
        "vnsAbsNode",
        "vnsLDevVip",
        "vnsSvcRedirectPol",
        "vnsRedirectDest",
        "faultInst",
        "healthInst",
        "fvCEp",
    ),
    "distribution": (
        "fabricSetupPol",
        "bgpRRP",
    ),
}

ALL_KNOWN_APIC_CLASSES: frozenset[str] = frozenset(cls for classes in APIC_DATASET_CLASSES.values() for cls in classes)

# Endpoint telemetry is opt-in and is never part of a configuration snapshot.
OPT_IN_APIC_CLASSES = frozenset({"fvCEp"})

# Classes that every supported release has. A controller that rejects any other class still gives a usable snapshot.
_REQUIRED_APIC_CLASSES = frozenset(
    """
    fabricPod fabricNode fabricNodeIdentP topSystem firmwareRunning fabricLink l1PhysIf fabricPathEp
    fvnsVlanInstP fvnsEncapBlk physDomP vmmDomP l2extDomP l3extDomP infraRsVlanNs infraAttEntityP infraRsDomP
    infraProvAcc infraNodeP infraLeafS infraNodeBlk infraRsAccPortP infraAccPortP infraHPortS infraPortBlk
    infraSubPortBlk infraRsAccBaseGrp infraAccPortGrp infraAccBndlGrp infraRsAttEntP infraPortConfig
    fabricExplicitGEp fabricNodePEp fabricHIfPol cdpIfPol lldpIfPol lacpLagPol stpIfPol mcpIfPol l2IfPol
    stormctrlIfPol infraRsHIfPol infraRsCdpIfPol infraRsLldpIfPol infraRsLacpPol infraRsStpIfPol infraRsMcpIfPol
    infraRsL2IfPol infraRsStormctrlIfPol pcAggrIf pcRsMbrIfs
    fvTenant fvCtx fvBD fvRsCtx fvSubnet fvAp fvAEPg fvRsBd fvRsDomAtt fvRsPathAtt infraRsFuncToEpg
    vzFilter vzEntry vzBrCP vzSubj vzRsSubjFiltAtt vzInTerm vzOutTerm vzRsFiltAtt fvRsProv fvRsCons fvRsConsIf
    fvRsProtBy vzAny vzRsAnyToProv vzRsAnyToCons vzRsAnyToConsIf vzTaboo vzTSubj vzRsDenyRule vzOOBBrCP vzCPIf
    vzRsIf fvESg fvRsScope fvEPgSelector fvEPSelector fvTagSelector
    l2extOut l2extRsEBd l2extRsL2DomAtt l2extInstP l3extOut l3extRsEctx l3extRsL3DomAtt l3extLNodeP
    l3extRsNodeL3OutAtt l3extLoopBackIfP l3extLIfP l3extRsPathL3OutAtt l3extMember l3extIp l3extInstP l3extSubnet
    fvRsBDToOut bgpExtP ospfExtP eigrpExtP bgpPeerP bgpAsP bgpLocalAsnP ipRouteP ipNexthopP rtctrlProfile rtctrlCtxP
    """.split()
)
OPTIONAL_APIC_CLASSES = ALL_KNOWN_APIC_CLASSES - _REQUIRED_APIC_CLASSES

# "scope" is a generated VNID on most classes but configured policy on these.
_CONFIGURED_SCOPE_CLASSES = frozenset({"vzBrCP", "fvSubnet", "l3extSubnet"})

# Generated identifiers that are stored for troubleshooting. They never count as configuration.
APIC_FACT_ATTRIBUTES: dict[str, frozenset[str]] = {
    "fvCtx": frozenset({"scope", "pcTag"}),
    "fvBD": frozenset({"seg"}),
    "fvAEPg": frozenset({"pcTag"}),
    "fvESg": frozenset({"pcTag"}),
    "l3extInstP": frozenset({"pcTag"}),
}
# Counters, clocks and sensor values, which would make every snapshot different.
_VOLATILE_ATTRS = frozenset(
    {"clusterTimeDiff", "currentTime", "systemUpTime", "drawnCurr", "volt", "almReg", "resetCtr"}
)
# Names that look like secrets but are not.
_PUBLIC_ATTRIBUTES = {
    "fvTagSelector": frozenset({"matchKey"}),
    "rtctrlMatchCommFactor": frozenset({"community"}),
    "rtctrlSetAddComm": frozenset({"community"}),
    "rtctrlSetComm": frozenset({"community"}),
}

# Operational / generated APIC attributes stripped during normalized intent comparison.
_STRIPPED_OPERATIONAL_ATTRS = frozenset(
    {
        "childAction",
        "configIssues",
        "dn",
        "extMngdBy",
        "lcOwn",
        "modTs",
        "monPolDn",
        "pcTag",
        "rn",
        "scope",
        "seg",
        "status",
        "uid",
        "userdom",
        "annotation",
    }
)


def _parent_dn(dn: str) -> str:
    """Return the parent DN segment using bracket-aware splitting."""
    segs = split_dn_segments(dn)
    if len(segs) <= 1:
        return ""
    return "/".join(segs[:-1])


def _normalize_apic_attributes(cls_name: str, raw_attrs: dict[str, Any]) -> dict[str, Any]:
    """Strip operational/volatile attributes and redact any sensitive fields."""
    public = _PUBLIC_ATTRIBUTES.get(cls_name, frozenset())
    sanitized = redact_structure(raw_attrs) | {name: raw_attrs[name] for name in public if name in raw_attrs}
    stripped = (_STRIPPED_OPERATIONAL_ATTRS | _VOLATILE_ATTRS) - APIC_FACT_ATTRIBUTES.get(cls_name, frozenset())
    if cls_name in _CONFIGURED_SCOPE_CLASSES:
        stripped = stripped - {"scope"}
    cleaned = {k: v for k, v in sanitized.items() if k not in stripped}
    if cls_name == "fvRsPathAtt" and "encap" in cleaned:
        cleaned["encap"] = str(cleaned["encap"]).strip()
    return cleaned


# Classes whose meaning depends on other tenants, so reading a single tenant does not prove anything.
CROSS_TENANT_CLASSES = frozenset({"dhcpLbl", "dhcpRsProv", "fvRsBDToProfile", "fvRsConsIf"})

# Record type -> datasets that must all be read before a missing record can be called missing.
_RECORD_TYPE_DATASETS: dict[str, frozenset[str]] = {
    rtype: frozenset(datasets)
    for datasets, rtypes in (
        (("inventory",), ("ControllerMember", "NodeLink")),
        # Placeholder switches and paths also come from the configuration that mentions them.
        (
            ("inventory", "ports", "tenant", "external"),
            ("Pod", "FabricNode", "FabricExtender", "AccessPath", "PathMember"),
        ),
        (("access",), ("VlanPool", "VlanBlock", "Domain", "AttachableEntityProfile")),
        (
            ("ports",),
            (
                "ProtectionGroup",
                "InterfacePolicy",
                "PolicyGroup",
                "InterfaceProfile",
                "PortSelector",
                "PortBlock",
                "SwitchProfile",
                "SwitchSelector",
                "NodeBlock",
            ),
        ),
        (
            ("tenant",),
            (
                "AciTenant",
                "Context",
                "BridgeDomain",
                "ApplicationProfile",
                "EndpointGroup",
                "GatewaySubnet",
                "EpgDomain",
            ),
        ),
        (("tenant", "ports"), ("StaticBinding",)),
        (
            ("policy",),
            ("Filter", "FilterEntry", "Contract", "Subject", "SubjectFilter", "ContractInterface", "SecurityGroup"),
        ),
        (("policy",), ("SecuritySelector",)),
        (("tenant", "policy", "external"), ("ContractBinding",)),
        (("tenant", "external"), ("BdOutside",)),
        (
            ("external",),
            (
                "L2Out",
                "L3Out",
                "ExternalEpg",
                "ExternalSubnet",
                "LogicalNodeProfile",
                "RoutedNode",
                "LogicalInterfaceProfile",
            ),
        ),
        (("external", "ports"), ("RoutedAttachment", "RoutedAddress")),
        (("external", "ports", "routing"), ("BgpPeer", "StaticRoute", "NextHop")),
        (("external", "ports", "routing", "tenant"), ("RouteProfile", "RouteTerm", "RouteAssignment")),
        (("inventory", "ports", "tenant"), ("DirectPort",)),
        (("access", "tenant"), ("AaepBinding",)),
        (("tenant",), ("ContractInheritance", "RelayPolicy")),
        (("inventory",), ("TepPool",)),
        (("inventory", "management", "tenant"), ("ManagementEpg", "ManagementAddress")),
        (("fabric_policies",), ("FabricPolicy",)),
        (("fabric_policies", "inventory"), ("PolicyAssignment",)),
    )
    for rtype in rtypes
}


# Record type -> classes that some releases may not have. Without them, a missing record proves nothing.
_RECORD_TYPE_CLASSES: dict[str, frozenset[str]] = {
    "ContractInheritance": frozenset({"fvRsSecInherited"}),
    "DirectPort": frozenset({"infraPortConfig", "fabricRsOosPath"}),
    "FabricPolicy": frozenset({"datetimePol", "dnsProfile", "syslogGroup", "firmwareFwP", "maintMaintP"}),
    "ManagementAddress": frozenset({"mgmtRsOoBStNode", "mgmtRsInBStNode"}),
    "ManagementEpg": frozenset({"mgmtOoB", "mgmtInB"}),
    "PolicyAssignment": frozenset({"firmwareRsFwgrpp", "maintRsMgrpp", "fabricNodeBlk", "fabricRsPodPGrp"}),
    "RelayPolicy": frozenset({"dhcpRelayP"}),
    "RouteAssignment": frozenset(
        {"bgpRsPeerToProfile", "l3extRsInstPToProfile", "l3extRsSubnetToProfile", "rtctrlProfile"}
    ),
    "TepPool": frozenset({"fabricSetupP", "fabricExtRoutablePodSubnet"}),
}


class ApicAdapter(BaseVendorAdapter):
    """Pure Cisco APIC 6.0(x) - 6.2(x) decoder and comparator."""

    product = "APIC"
    datasets = tuple(APIC_DATASET_CLASSES)
    # Everything population reads. Services (faults and health), distribution and hardware are opt-in.
    default_datasets = (
        "inventory",
        "access",
        "ports",
        "tenant",
        "policy",
        "external",
        "routing",
        "management",
        "fabric_policies",
    )
    tenant_scoped_datasets = frozenset({"tenant", "policy", "external", "routing", "services"})
    record_type_datasets = _RECORD_TYPE_DATASETS
    record_type_classes = _RECORD_TYPE_CLASSES
    vendor_defaults = APIC_EQUIVALENTS

    def __init__(self, profile_id: str = "apic-6.1") -> None:
        """Initialize adapter for the requested APIC release profile."""
        self.profile_id = profile_id

    def build_records(
        self,
        root_key: list[Any],
        observations: Iterable[tuple[str, str, dict[str, Any]]],
        *,
        known_vpc_pairs: dict[tuple[int, int], int] | None = None,
        collected_classes: Iterable[str] | None = None,
    ) -> RecordSet:
        """Translate one APIC snapshot into the intent records it describes."""
        return build_apic_records(
            root_key, observations, known_vpc_pairs=known_vpc_pairs, collected_classes=collected_classes
        )

    def expected_classes(self, datasets: Iterable[str], scope_key: str = "all") -> list[str]:
        """Return the classes that a complete read of ``datasets`` covers, without endpoint telemetry."""
        left_out = OPT_IN_APIC_CLASSES if scope_key == "all" else OPT_IN_APIC_CLASSES | CROSS_TENANT_CLASSES
        return [name for item in datasets for name in APIC_DATASET_CLASSES[item] if name not in left_out]

    def decode(
        self,
        root_key: list[Any],
        raw_payload: dict[str, Any],
    ) -> tuple[list[DecodedObservation], list[FindingItem]]:
        """Decode an APIC ``imdata`` JSON response into normalized observations and findings.

        Detects HTTP 200 ``imdata.error`` payloads, preserves unknown classes with a finding,
        and strips secrets/volatile operational fields.

        Args:
            root_key: Document root key ``["Fabric", "<slug>"]``.
            raw_payload: Parsed APIC response body containing ``imdata`` and optional ``totalCount``.

        Returns:
            Tuple ``(observations, findings)``.
        """
        observations: list[DecodedObservation] = []
        findings: list[FindingItem] = []

        if not isinstance(raw_payload, dict) or not isinstance(raw_payload.get("imdata"), list):
            findings.append(
                FindingItem(
                    code=FindingCode.PARTIAL_SNAPSHOT,
                    severity=FindingSeverity.ERROR,
                    record_key=root_key,
                    message="Malformed APIC payload: missing 'imdata' list.",
                )
            )
            return observations, findings

        for entry in raw_payload["imdata"]:
            if not isinstance(entry, dict) or len(entry) != 1:
                findings.append(
                    FindingItem(
                        code=FindingCode.INVALID_RECORD,
                        severity=FindingSeverity.WARNING,
                        record_key=root_key,
                        message="Skipped malformed APIC imdata object.",
                    )
                )
                continue
            cls_name, body = next(iter(entry.items()))
            if cls_name == "error":
                attrs = (body or {}).get("attributes", {})
                err_code = str(attrs.get("code", "unknown"))
                err_text = redact_text(str(attrs.get("text", "APIC returned an error object.")))
                findings.append(
                    FindingItem(
                        code=FindingCode.PARTIAL_SNAPSHOT,
                        severity=FindingSeverity.ERROR,
                        record_key=root_key,
                        message=f"APIC error ({err_code}): {err_text}",
                    )
                )
                continue

            attrs = (body or {}).get("attributes", {}) if isinstance(body, dict) else {}
            dn = str(attrs.get("dn", "")).strip()
            if not dn:
                findings.append(
                    FindingItem(
                        code=FindingCode.INVALID_RECORD,
                        severity=FindingSeverity.WARNING,
                        record_key=root_key,
                        message=f"APIC object of class '{cls_name}' is missing required 'dn' attribute.",
                    )
                )
                continue

            is_unknown = cls_name not in ALL_KNOWN_APIC_CLASSES
            if is_unknown:
                findings.append(
                    FindingItem(
                        code=FindingCode.UNKNOWN_REMOTE_CLASS,
                        severity=FindingSeverity.WARNING,
                        record_key=root_key,
                        message=f"Preserved unrecognized APIC class '{cls_name}' at '{dn}' as observation only.",
                    )
                )
                observations.append(
                    DecodedObservation(
                        vendor_class=cls_name,
                        external_key=dn,
                        parent_key=_parent_dn(dn),
                        normalized_fields={"reason": "unrecognized_class"},
                        resolved_intent_key=None,
                        is_unknown_class=True,
                    )
                )
                continue

            norm_fields = _normalize_apic_attributes(cls_name, attrs)
            try:
                resolved_key = resolve_key(root_key, cls_name, dn, attrs)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                resolved_key = None
                findings.append(
                    FindingItem(
                        code=FindingCode.INVALID_PATH,
                        severity=FindingSeverity.WARNING,
                        record_key=root_key,
                        message=f"Could not resolve intent key for {cls_name} '{dn}': {redact_text(str(exc))}",
                    )
                )

            observations.append(
                DecodedObservation(
                    vendor_class=cls_name,
                    external_key=dn,
                    parent_key=_parent_dn(dn),
                    normalized_fields=norm_fields,
                    resolved_intent_key=resolved_key,
                    is_unknown_class=False,
                    fact_names=APIC_FACT_ATTRIBUTES.get(cls_name, frozenset()),
                )
            )

        return observations, findings
