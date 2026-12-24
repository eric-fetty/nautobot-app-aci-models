"""Pure-Python Cisco APIC 6.0(x) - 6.2(x) adapter, allowlisted renderer, and read-back comparator."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from nautobot_aci_models.adapters.apic_mapping import (
    APIC_DEFAULTS,
)
from nautobot_aci_models.adapters.apic_records import build_apic_records, resolve_key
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
    ),
    "access": (
        "fvnsVlanInstP",
        "fvnsEncapBlk",
        "physDomP",
        "vmmDomP",
        "l2extDomP",
        "l3extDomP",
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
        "infraRsAttEntP",
        "infraPortConfig",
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
    ),
    "routing": (
        "bgpPeerP",
        "bgpAsP",
        "bgpLocalAsnP",
        "ipRouteP",
        "ipNexthopP",
        "rtctrlProfile",
        "rtctrlCtxP",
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
        "fabricSetupP",
        "fabricSetupPol",
        "bgpRRP",
        "bgpRRNodePEp",
    ),
}

ALL_KNOWN_APIC_CLASSES: frozenset[str] = frozenset(cls for classes in APIC_DATASET_CLASSES.values() for cls in classes)

# Endpoint telemetry is opt-in and is never part of a configuration snapshot.
OPT_IN_APIC_CLASSES = frozenset({"fvCEp"})

# "scope" is a generated VNID on most classes but configured policy on these.
_CONFIGURED_SCOPE_CLASSES = frozenset({"vzBrCP", "fvSubnet", "l3extSubnet"})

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
    sanitized = redact_structure(raw_attrs)
    stripped = _STRIPPED_OPERATIONAL_ATTRS
    if cls_name in _CONFIGURED_SCOPE_CLASSES:
        stripped = stripped - {"scope"}
    cleaned = {k: v for k, v in sanitized.items() if k not in stripped}
    if cls_name == "fvRsPathAtt" and "encap" in cleaned:
        cleaned["encap"] = str(cleaned["encap"]).strip()
    return cleaned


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
    )
    for rtype in rtypes
}


class ApicAdapter(BaseVendorAdapter):
    """Pure Cisco APIC 6.0(x) - 6.2(x) decoder, allowlisted renderer, and read-back comparator."""

    product = "APIC"
    schema_name = "nautobot-aci/apic-plan/v1"
    datasets = tuple(APIC_DATASET_CLASSES)
    # Everything population reads. Services (faults and health) and distribution are opt-in.
    default_datasets = ("inventory", "access", "ports", "tenant", "policy", "external", "routing")
    tenant_scoped_datasets = frozenset({"tenant", "policy", "external", "routing", "services"})
    record_type_datasets = _RECORD_TYPE_DATASETS
    vendor_defaults = APIC_DEFAULTS

    def __init__(self, profile_id: str = "apic-6.1") -> None:
        """Initialize adapter for the requested APIC release profile."""
        self.profile_id = profile_id

    def build_records(
        self,
        root_key: list[Any],
        observations: Iterable[tuple[str, str, dict[str, Any]]],
        *,
        known_vpc_pairs: dict[tuple[int, int], int] | None = None,
    ) -> RecordSet:
        """Translate one APIC snapshot into the intent records it describes."""
        return build_apic_records(root_key, observations, known_vpc_pairs=known_vpc_pairs)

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
                )
            )

        return observations, findings
