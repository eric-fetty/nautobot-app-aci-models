"""Pure-Python Cisco APIC 6.0(x) - 6.2(x) adapter, allowlisted renderer, and read-back comparator."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from nautobot_aci_models.adapters.apic_mapping import (
    APIC_ATTRIBUTE_MAPS,
    APIC_DEFAULTS,
    describe_unrendered,
    encode_attributes,
)
from nautobot_aci_models.adapters.apic_records import build_apic_records, resolve_key
from nautobot_aci_models.adapters.base import (
    BaseVendorAdapter,
    DecodedObservation,
    RecordSet,
    RenderResult,
    VendorOperation,
    redact_structure,
    redact_text,
)
from nautobot_aci_models.intent.canonical import canonical_json_bytes, sha256_canonical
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

_ALLOWLISTED_RENDER_TYPES = frozenset(
    {
        "AciTenant",
        "Context",
        "BridgeDomain",
        "GatewaySubnet",
        "ApplicationProfile",
        "EndpointGroup",
        "EpgDomain",
        "StaticBinding",
        "Filter",
        "FilterEntry",
        "Contract",
        "Subject",
        "SubjectFilter",
        "ContractBinding",
    }
)

_SYSTEM_TENANTS = frozenset({"common", "infra", "mgmt"})

# ContractBinding is absent because its class depends on the binding role.
_RENDER_CLASSES: dict[str, str] = {
    rtype: cls_name for cls_name, (rtype, _) in APIC_ATTRIBUTE_MAPS.items() if rtype != "ContractBinding"
}


def _owning_tenant(key: list[Any]) -> str | None:
    """Return the tenant that contains ``key`` by following its parent chain."""
    if key[0] == "AciTenant":
        return key[2]
    parent = next((part for part in key[1:] if isinstance(part, list)), None)
    return _owning_tenant(parent) if parent else None


def _epg_id(epg_key: list[Any]) -> str:
    """Return the ``tenant/application/epg`` identifier used in operation keys."""
    return f"{epg_key[1][1][2]}/{epg_key[1][2]}/{epg_key[2]}"


def _epg_dn(epg_key: list[Any]) -> str:
    """Return the APIC DN for an EndpointGroup key."""
    return f"uni/tn-{epg_key[1][1][2]}/ap-{epg_key[1][2]}/epg-{epg_key[2]}"


def _outside_allowlist(key: list[Any], fields: dict[str, Any]) -> str:
    """Return why a record is outside the APIC v1 allowlist, or an empty string when it can be rendered."""
    rtype = key[0]
    if rtype == "EndpointGroup" and fields.get("epg_type") == "micro":
        return "Micro-EPGs are outside the APIC v1 renderer allowlist."
    if rtype == "EpgDomain" and key[2][2] != "physical":
        return f"Domain kind '{key[2][2]}' is outside the APIC v1 physical-domain allowlist."
    if rtype == "FilterEntry" and (fields.get("ip_protocol") or "").lower() not in ("", "tcp", "udp"):
        return f"FilterEntry protocol '{fields['ip_protocol']}' is outside simple TCP/UDP APIC v1 renderer allowlist."
    if rtype == "Contract" and key[2] != "standard":
        return f"Contract kind '{key[2]}' is outside standard-contract APIC v1 allowlist."
    if rtype == "Subject" and fields.get("direction", "both") != "both":
        return "Directional subject terms are outside bidirectional APIC v1 allowlist."
    if rtype == "SubjectFilter" and key[2] != "both":
        return "Only direction='both' subject filters are in APIC v1 allowlist."
    if rtype == "ContractBinding" and (
        key[1][0] != "EndpointGroup" or key[3][0] != "Contract" or key[2] not in ("provide", "consume")
    ):
        return "Only direct EPG provide/consume bindings on standard contracts are in APIC v1 allowlist."
    return ""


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

    def render(
        self,
        root_key: list[Any],
        records: list[dict[str, Any]],
        *,
        baseline_observations: dict[str, dict[str, Any]] | None = None,
        orchestrated_keys: set[bytes] | None = None,
    ) -> RenderResult:
        """Render an allowlisted, deterministically ordered ``apic-plan-v1`` artifact.

        Enforces the exact APIC allowlist from ``aci-automation.md``:
        - Never renders system tenants (``common``, ``infra``, ``mgmt``)
        - Never emits APIC writes for objects owned by an Orchestrator (``orchestrated_keys``)
        - Blocks unsupported record types with explicit ``UNVERIFIED_FEATURE`` findings
        - Produces minimal per-MO payloads (exact ``fvRsPathAtt`` schema) and excludes unchanged MOs

        Args:
            root_key: ``["Fabric", "<slug>"]``.
            records: Topologically ordered intent records for the target Fabric.
            baseline_observations: Optional map ``dn -> normalized_attributes`` to skip unchanged MOs.
            orchestrated_keys: Optional set of canonical key bytes owned by an Orchestrator.

        Returns:
            ``RenderResult`` containing either a complete artifact or blocking findings.
        """
        baseline = baseline_observations or {}
        orch_owned = orchestrated_keys or set()
        findings: list[FindingItem] = []
        warnings: list[str] = []
        operations: list[VendorOperation] = []
        site_tag = root_key[1]

        fabric_rec = next((r for r in records if r["key"][0] == "Fabric"), None)
        if fabric_rec is not None:
            ck = fabric_rec.get("fields", {}).get("cluster_kind", "unknown")
            dep = fabric_rec.get("fields", {}).get("deployment", "standard")
            if ck in ("lab", "unknown") or dep == "legacy":
                findings.append(
                    FindingItem(
                        code=FindingCode.UNSUPPORTED_PROFILE,
                        severity=FindingSeverity.BLOCKING,
                        record_key=fabric_rec["key"],
                        message=f"Fabric '{site_tag}' (cluster_kind='{ck}', deployment='{dep}') is blocked for APIC rendering.",
                    )
                )

        def _add_op(
            op_key: str,
            depends_on: list[str],
            dn: str,
            mo_class: str,
            attributes: dict[str, Any],
        ) -> None:
            rel_path = f"/api/node/mo/{dn}.json"
            body = {mo_class: {"attributes": attributes}}
            before_obs = baseline.get(dn)
            before_digest = sha256_canonical(before_obs) if before_obs is not None else ""
            if before_obs is not None and canonical_json_bytes(before_obs) == canonical_json_bytes(attributes):
                return
            operations.append(
                VendorOperation(
                    op_key=op_key,
                    depends_on=tuple(depends_on),
                    method="POST",
                    path=rel_path,
                    body=body,
                    affected_sites=(site_tag,),
                    before_digest=before_digest,
                    expected_result=attributes,
                )
            )

        for rec in records:
            key = rec["key"]
            rtype = key[0]
            fields = rec.get("fields", {})
            refs = rec.get("refs", {})
            kb = canonical_json_bytes(key)

            if rtype in (
                "Fabric",
                "Pod",
                "FabricNode",
                "AccessPath",
                "Domain",
                "VlanPool",
                "VlanBlock",
                "AttachableEntityProfile",
                "PolicyGroup",
                "SwitchProfile",
                "SwitchSelector",
                "NodeBlock",
                "InterfaceProfile",
                "PortSelector",
                "PortBlock",
                "DirectPort",
                "PathMember",
            ):
                # Existing topology & access underlay are prerequisites, never rendered by v1 APIC allowlist.
                continue

            if kb in orch_owned:
                findings.append(
                    FindingItem(
                        code=FindingCode.OWNERSHIP_CONFLICT,
                        severity=FindingSeverity.BLOCKING,
                        record_key=key,
                        message=f"Record {key} is owned by a Multi-Site Orchestrator and cannot emit direct APIC operations.",
                    )
                )
                continue

            if rtype not in _ALLOWLISTED_RENDER_TYPES:
                findings.append(
                    FindingItem(
                        code=FindingCode.UNVERIFIED_FEATURE,
                        severity=FindingSeverity.BLOCKING,
                        record_key=key,
                        message=f"Record type '{rtype}' is outside the allowlisted APIC v1 renderer scope.",
                    )
                )
                continue

            tenant = _owning_tenant(key)
            if tenant in _SYSTEM_TENANTS:
                warnings.append(f"Skipped {rtype} {key} because system tenant '{tenant}' is never rendered.")
                continue

            blocked = _outside_allowlist(key, fields)
            if blocked:
                findings.append(
                    FindingItem(
                        code=FindingCode.UNVERIFIED_FEATURE,
                        severity=FindingSeverity.BLOCKING,
                        record_key=key,
                        message=blocked,
                    )
                )
                continue

            vendor_class = _RENDER_CLASSES.get(rtype) or ("fvRsProv" if key[2] == "provide" else "fvRsCons")
            omitted = describe_unrendered(vendor_class, rec)
            if omitted:
                warnings.append(f"{rtype} {key} has settings this plan does not include: {', '.join(omitted)}.")
            attrs = encode_attributes(vendor_class, fields)

            if rtype == "AciTenant":
                _add_op(f"tn:{tenant}", [], f"uni/tn-{tenant}", "fvTenant", {"name": tenant, **attrs})

            elif rtype == "Context":
                ctx = key[2]
                _add_op(
                    f"ctx:{tenant}/{ctx}",
                    [f"tn:{tenant}"],
                    f"uni/tn-{tenant}/ctx-{ctx}",
                    "fvCtx",
                    {"name": ctx, **attrs},
                )

            elif rtype == "BridgeDomain":
                bd, ctx_ref = key[2], refs["context"]
                _add_op(
                    f"bd:{tenant}/{bd}",
                    [f"tn:{tenant}", f"ctx:{ctx_ref[1][2]}/{ctx_ref[2]}"],
                    f"uni/tn-{tenant}/BD-{bd}",
                    "fvBD",
                    {"name": bd, **attrs},
                )
                _add_op(
                    f"bd-ctx:{tenant}/{bd}",
                    [f"bd:{tenant}/{bd}"],
                    f"uni/tn-{tenant}/BD-{bd}/rsctx",
                    "fvRsCtx",
                    {"tnFvCtxName": ctx_ref[2]},
                )

            elif rtype == "GatewaySubnet":
                owner, ip_str = key[1], key[2]
                if owner[0] == "BridgeDomain":
                    parent_dn, parent_op = f"uni/tn-{tenant}/BD-{owner[2]}", f"bd:{tenant}/{owner[2]}"
                else:
                    parent_dn, parent_op = _epg_dn(owner), f"epg:{_epg_id(owner)}"
                _add_op(
                    f"subnet:{parent_dn}/{ip_str}",
                    [parent_op],
                    f"{parent_dn}/subnet-[{ip_str}]",
                    "fvSubnet",
                    {"ip": ip_str, **attrs},
                )

            elif rtype == "ApplicationProfile":
                ap = key[2]
                _add_op(
                    f"ap:{tenant}/{ap}",
                    [f"tn:{tenant}"],
                    f"uni/tn-{tenant}/ap-{ap}",
                    "fvAp",
                    {"name": ap, **attrs},
                )

            elif rtype == "EndpointGroup":
                bd_ref = refs["bridge_domain"]
                _add_op(
                    f"epg:{_epg_id(key)}",
                    [f"ap:{tenant}/{key[1][2]}", f"bd:{bd_ref[1][2]}/{bd_ref[2]}"],
                    _epg_dn(key),
                    "fvAEPg",
                    {"name": key[2], **attrs},
                )
                _add_op(
                    f"epg-bd:{_epg_id(key)}",
                    [f"epg:{_epg_id(key)}"],
                    f"{_epg_dn(key)}/rsbd",
                    "fvRsBd",
                    {"tnFvBDName": bd_ref[2]},
                )

            elif rtype == "EpgDomain":
                dom_name = key[2][4]
                dom_dn = f"uni/phys-{dom_name}"
                _add_op(
                    f"epg-dom:{_epg_id(key[1])}/{dom_name}",
                    [f"epg:{_epg_id(key[1])}"],
                    f"{_epg_dn(key[1])}/rsdomAtt-[{dom_dn}]",
                    "fvRsDomAtt",
                    {"tDn": dom_dn, **attrs},
                )

            elif rtype == "StaticBinding":
                target_dn = key[2][2]
                _add_op(
                    f"path:{_epg_id(key[1])}/{target_dn}",
                    [f"epg:{_epg_id(key[1])}"],
                    f"{_epg_dn(key[1])}/rspathAtt-[{target_dn}]",
                    "fvRsPathAtt",
                    {"tDn": target_dn, **attrs},
                )

            elif rtype == "Filter":
                flt = key[2]
                _add_op(
                    f"flt:{tenant}/{flt}",
                    [f"tn:{tenant}"],
                    f"uni/tn-{tenant}/flt-{flt}",
                    "vzFilter",
                    {"name": flt, **attrs},
                )

            elif rtype == "FilterEntry":
                flt, ent = key[1][2], key[2]
                attrs.setdefault("prot", "unspecified")
                for start, end in (("dFromPort", "dToPort"), ("sFromPort", "sToPort")):
                    if start in attrs:
                        attrs.setdefault(end, attrs[start])
                _add_op(
                    f"fent:{tenant}/{flt}/{ent}",
                    [f"flt:{tenant}/{flt}"],
                    f"uni/tn-{tenant}/flt-{flt}/e-{ent}",
                    "vzEntry",
                    {"name": ent, **attrs},
                )

            elif rtype == "Contract":
                ctr = key[3]
                _add_op(
                    f"ctr:{tenant}/{ctr}",
                    [f"tn:{tenant}"],
                    f"uni/tn-{tenant}/brc-{ctr}",
                    "vzBrCP",
                    {"name": ctr, **attrs},
                )

            elif rtype == "Subject":
                ctr, subj = key[1][3], key[2]
                _add_op(
                    f"subj:{tenant}/{ctr}/{subj}",
                    [f"ctr:{tenant}/{ctr}"],
                    f"uni/tn-{tenant}/brc-{ctr}/subj-{subj}",
                    "vzSubj",
                    {"name": subj, **attrs},
                )

            elif rtype == "SubjectFilter":
                ctr, subj, flt_key = key[1][1][3], key[1][2], key[3]
                _add_op(
                    f"sflt:{tenant}/{ctr}/{subj}/{flt_key[2]}",
                    [f"subj:{tenant}/{ctr}/{subj}", f"flt:{flt_key[1][2]}/{flt_key[2]}"],
                    f"uni/tn-{tenant}/brc-{ctr}/subj-{subj}/rssubjFiltAtt-{flt_key[2]}",
                    "vzRsSubjFiltAtt",
                    {"tnVzFilterName": flt_key[2], **attrs},
                )

            elif rtype == "ContractBinding":
                epg_key, ref_key = key[1], key[3]
                short, rel = ("prov", "rsprov") if key[2] == "provide" else ("cons", "rscons")
                _add_op(
                    f"{short}:{_epg_id(epg_key)}/{ref_key[3]}",
                    [f"epg:{_epg_id(epg_key)}", f"ctr:{ref_key[1][2]}/{ref_key[3]}"],
                    f"{_epg_dn(epg_key)}/{rel}-{ref_key[3]}",
                    vendor_class,
                    {"tnVzBrCPName": ref_key[3], **attrs},
                )

        if any(f.is_blocking for f in findings):
            return RenderResult(artifact=None, findings=findings, warnings=warnings)

        op_dicts = [op.to_dict() for op in operations]
        # Objects in system tenants or already matching the baseline are not in the plan, so nothing can wait on them.
        rendered_keys = {o["key"] for o in op_dicts}
        for op_dict in op_dicts:
            op_dict["depends_on"] = [dep for dep in op_dict["depends_on"] if dep in rendered_keys]
        artifact = {
            "schema": self.schema_name,
            "profile": self.profile_id,
            "root": root_key,
            "baseline_digest": sha256_canonical(baseline),
            "operations": op_dicts,
            "verification": [
                {"key": o["key"], "path": o["path"], "expected_result": o["expected_result"]} for o in op_dicts
            ],
            "warnings": warnings,
        }
        return RenderResult(artifact=artifact, findings=findings, warnings=warnings)
