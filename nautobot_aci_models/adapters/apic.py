"""Pure-Python Cisco APIC 6.1(x) / 6.2(x) adapter, allowlisted renderer, and read-back comparator."""

from __future__ import annotations

from typing import Any

from nautobot_aci_models.adapters.base import (
    BaseVendorAdapter,
    DecodedObservation,
    RenderResult,
    VendorOperation,
    redact_structure,
    redact_text,
)
from nautobot_aci_models.intent.canonical import canonical_json_bytes, sha256_canonical
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.paths import extract_rspath_target, parse_access_path_dn, split_dn_segments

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
    ),
    "ports": (
        "infraNodeP",
        "infraLeafS",
        "infraNodeBlk",
        "infraRsAccPortP",
        "infraAccPortP",
        "infraHPortS",
        "infraPortBlk",
        "infraRsAccBaseGrp",
        "infraAccPortGrp",
        "infraAccBndlGrp",
        "infraRsAttEntP",
        "infraPortConfig",
        "fabricExplicitGEp",
        "fabricNodePEp",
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
        "vzAny",
        "vzTaboo",
        "vzCPIf",
        "fvESg",
        "fvEPSelector",
    ),
    "external": (
        "l2extOut",
        "l2extInstP",
        "l3extOut",
        "l3extRsEctx",
        "l3extLNodeP",
        "l3extRsNodeL3OutAtt",
        "l3extLIfP",
        "l3extRsPathL3OutAtt",
        "l3extMember",
        "l3extIp",
        "l3extInstP",
        "l3extSubnet",
        "fvRsBDToOut",
    ),
    "routing": (
        "bgpPeerP",
        "bgpAsP",
        "ospfExtP",
        "eigrpExtP",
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


def _parent_dn(dn: str) -> str:
    """Return the parent DN segment using bracket-aware splitting."""
    segs = split_dn_segments(dn)
    if len(segs) <= 1:
        return ""
    return "/".join(segs[:-1])


def _resolve_apic_intent_key(fabric_key: list[Any], cls_name: str, dn: str, attrs: dict[str, Any]) -> list[Any] | None:
    """Resolve a known APIC MO DN into its portable ``nautobot-aci/intent/v1`` record key."""
    segs = split_dn_segments(dn)
    if cls_name == "fabricPod" and len(segs) >= 2 and segs[-1].startswith("pod-"):
        return ["Pod", fabric_key, int(segs[-1].split("-", 1)[1])]
    if cls_name in ("fabricNode", "fabricNodeIdentP") and attrs.get("id") or attrs.get("nodeId"):
        nid = int(attrs.get("nodeId") or attrs["id"])
        return ["FabricNode", fabric_key, nid]
    if cls_name == "fvTenant" and len(segs) >= 2 and segs[1].startswith("tn-"):
        return ["AciTenant", fabric_key, segs[1][3:]]
    if cls_name == "fvCtx" and len(segs) >= 3 and segs[1].startswith("tn-") and segs[2].startswith("ctx-"):
        return ["Context", ["AciTenant", fabric_key, segs[1][3:]], segs[2][4:]]
    if cls_name == "fvBD" and len(segs) >= 3 and segs[1].startswith("tn-") and segs[2].startswith("BD-"):
        return ["BridgeDomain", ["AciTenant", fabric_key, segs[1][3:]], segs[2][3:]]
    if cls_name == "fvAp" and len(segs) >= 3 and segs[1].startswith("tn-") and segs[2].startswith("ap-"):
        return ["ApplicationProfile", ["AciTenant", fabric_key, segs[1][3:]], segs[2][3:]]
    if cls_name == "fvAEPg" and len(segs) >= 4 and segs[3].startswith("epg-"):
        ap_key = ["ApplicationProfile", ["AciTenant", fabric_key, segs[1][3:]], segs[2][3:]]
        return ["EndpointGroup", ap_key, segs[3][4:]]
    if cls_name == "fvSubnet" and len(segs) >= 4 and attrs.get("ip"):
        tn_key = ["AciTenant", fabric_key, segs[1][3:]]
        if segs[2].startswith("BD-"):
            return ["GatewaySubnet", ["BridgeDomain", tn_key, segs[2][3:]], attrs["ip"]]
        if len(segs) >= 5 and segs[2].startswith("ap-") and segs[3].startswith("epg-"):
            epg_key = ["EndpointGroup", ["ApplicationProfile", tn_key, segs[2][3:]], segs[3][4:]]
            return ["GatewaySubnet", epg_key, attrs["ip"]]
    if cls_name == "fvRsPathAtt" and len(segs) >= 5:
        tn_key = ["AciTenant", fabric_key, segs[1][3:]]
        epg_key = ["EndpointGroup", ["ApplicationProfile", tn_key, segs[2][3:]], segs[3][4:]]
        target_dn = attrs.get("tDn") or extract_rspath_target(dn)
        parsed = parse_access_path_dn(target_dn)
        return ["StaticBinding", epg_key, ["AccessPath", fabric_key, parsed.canonical_dn]]
    if cls_name == "vzFilter" and len(segs) >= 3 and segs[2].startswith("flt-"):
        return ["Filter", ["AciTenant", fabric_key, segs[1][3:]], segs[2][4:]]
    if cls_name == "vzEntry" and len(segs) >= 4 and segs[3].startswith("e-"):
        flt_key = ["Filter", ["AciTenant", fabric_key, segs[1][3:]], segs[2][4:]]
        return ["FilterEntry", flt_key, segs[3][2:]]
    if cls_name == "vzBrCP" and len(segs) >= 3 and segs[2].startswith("brc-"):
        return ["Contract", ["AciTenant", fabric_key, segs[1][3:]], "standard", segs[2][4:]]
    if cls_name == "vzSubj" and len(segs) >= 4 and segs[3].startswith("subj-"):
        ctr_key = ["Contract", ["AciTenant", fabric_key, segs[1][3:]], "standard", segs[2][4:]]
        return ["Subject", ctr_key, segs[3][5:]]
    if cls_name == "l3extOut" and len(segs) >= 3 and segs[2].startswith("out-"):
        return ["L3Out", ["AciTenant", fabric_key, segs[1][3:]], segs[2][4:]]
    return None


def _normalize_apic_attributes(cls_name: str, raw_attrs: dict[str, Any]) -> dict[str, Any]:
    """Strip operational/volatile attributes and redact any sensitive fields."""
    sanitized = redact_structure(raw_attrs)
    cleaned = {k: v for k, v in sanitized.items() if k not in _STRIPPED_OPERATIONAL_ATTRS}
    if cls_name == "fvRsPathAtt" and "encap" in cleaned:
        cleaned["encap"] = str(cleaned["encap"]).strip()
    return cleaned


class ApicAdapter(BaseVendorAdapter):
    """Pure Cisco APIC 6.1(x) / 6.2(x) decoder, allowlisted renderer, and read-back comparator."""

    product = "APIC"
    schema_name = "nautobot-aci/apic-plan/v1"

    def __init__(self, profile_id: str = "apic-6.1") -> None:
        """Initialize adapter for the requested APIC release profile."""
        self.profile_id = profile_id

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
                resolved_key = _resolve_apic_intent_key(root_key, cls_name, dn, attrs)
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

            if rtype == "AciTenant":
                tn = key[2]
                if tn in _SYSTEM_TENANTS:
                    warnings.append(f"Skipped built-in system tenant '{tn}'.")
                    continue
                _add_op(
                    f"tn:{tn}", [], f"uni/tn-{tn}", "fvTenant", {"name": tn, "descr": fields.get("description", "")}
                )

            elif rtype == "Context":
                tn, ctx = key[1][2], key[2]
                if tn in _SYSTEM_TENANTS:
                    continue
                enf = "unenforced" if fields.get("enforcement") == "unenforced" else "enforced"
                _add_op(
                    f"ctx:{tn}/{ctx}",
                    [f"tn:{tn}"],
                    f"uni/tn-{tn}/ctx-{ctx}",
                    "fvCtx",
                    {
                        "name": ctx,
                        "pcEnfPref": enf,
                        "pcEnfDir": fields.get("enforcement_direction", "ingress"),
                        "descr": fields.get("description", ""),
                    },
                )

            elif rtype == "BridgeDomain":
                tn, bd = key[1][2], key[2]
                if tn in _SYSTEM_TENANTS:
                    continue
                ctx_ref = refs["context"]
                ctx_name = ctx_ref[2]
                unicast = "yes" if fields.get("unicast_routing", True) else "no"
                arp = "yes" if fields.get("arp_flooding", False) else "no"
                unk_ucast = "flood" if fields.get("unknown_unicast") == "flood" else "proxy"
                _add_op(
                    f"bd:{tn}/{bd}",
                    [f"tn:{tn}", f"ctx:{ctx_ref[1][2]}/{ctx_name}"],
                    f"uni/tn-{tn}/BD-{bd}",
                    "fvBD",
                    {
                        "name": bd,
                        "unicastRoute": unicast,
                        "arpFlood": arp,
                        "unkMacUcastAct": unk_ucast,
                        "ipLearning": "yes" if fields.get("ip_learning", True) else "no",
                        "descr": fields.get("description", ""),
                    },
                )
                _add_op(
                    f"bd-ctx:{tn}/{bd}",
                    [f"bd:{tn}/{bd}"],
                    f"uni/tn-{tn}/BD-{bd}/rsctx",
                    "fvRsCtx",
                    {"tnFvCtxName": ctx_name},
                )

            elif rtype == "GatewaySubnet":
                owner = key[1]
                ip_str = key[2]
                scopes = []
                if fields.get("scope_public"):
                    scopes.append("public")
                if fields.get("scope_shared"):
                    scopes.append("shared")
                if not scopes:
                    scopes.append("private")
                ctrls = []
                if fields.get("ctrl_nd"):
                    ctrls.append("nd")
                if fields.get("ctrl_querier"):
                    ctrls.append("querier")
                if fields.get("ctrl_no_default_gw"):
                    ctrls.append("no-default-gateway")
                if owner[0] == "BridgeDomain":
                    tn, bd = owner[1][2], owner[2]
                    parent_dn = f"uni/tn-{tn}/BD-{bd}"
                    parent_op = f"bd:{tn}/{bd}"
                else:
                    tn, ap, epg = owner[1][1][2], owner[1][2], owner[2]
                    parent_dn = f"uni/tn-{tn}/ap-{ap}/epg-{epg}"
                    parent_op = f"epg:{tn}/{ap}/{epg}"
                _add_op(
                    f"subnet:{parent_dn}/{ip_str}",
                    [parent_op],
                    f"{parent_dn}/subnet-[{ip_str}]",
                    "fvSubnet",
                    {
                        "ip": ip_str,
                        "scope": ",".join(scopes),
                        "ctrl": ",".join(ctrls),
                        "virtual": "yes" if fields.get("is_virtual") else "no",
                    },
                )

            elif rtype == "ApplicationProfile":
                tn, ap = key[1][2], key[2]
                if tn in _SYSTEM_TENANTS:
                    continue
                _add_op(
                    f"ap:{tn}/{ap}",
                    [f"tn:{tn}"],
                    f"uni/tn-{tn}/ap-{ap}",
                    "fvAp",
                    {"name": ap, "descr": fields.get("description", "")},
                )

            elif rtype == "EndpointGroup":
                tn, ap, epg = key[1][1][2], key[1][2], key[2]
                if tn in _SYSTEM_TENANTS:
                    continue
                if fields.get("epg_type") == "micro":
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=key,
                            message="Micro-EPGs are outside the APIC v1 renderer allowlist.",
                        )
                    )
                    continue
                bd_ref = refs["bridge_domain"]
                bd_name = bd_ref[2]
                _add_op(
                    f"epg:{tn}/{ap}/{epg}",
                    [f"ap:{tn}/{ap}", f"bd:{bd_ref[1][2]}/{bd_name}"],
                    f"uni/tn-{tn}/ap-{ap}/epg-{epg}",
                    "fvAEPg",
                    {
                        "name": epg,
                        "prefGrMemb": "include" if fields.get("preferred_group_member") else "exclude",
                        "pcEnfPref": "enforced" if fields.get("intra_epg_isolation") else "unenforced",
                        "descr": fields.get("description", ""),
                    },
                )
                _add_op(
                    f"epg-bd:{tn}/{ap}/{epg}",
                    [f"epg:{tn}/{ap}/{epg}"],
                    f"uni/tn-{tn}/ap-{ap}/epg-{epg}/rsbd",
                    "fvRsBd",
                    {"tnFvBDName": bd_name},
                )

            elif rtype == "EpgDomain":
                epg_key, dom_key = key[1], key[2]
                tn, ap, epg = epg_key[1][1][2], epg_key[1][2], epg_key[2]
                dom_kind, dom_name = dom_key[2], dom_key[4]
                if dom_kind != "physical":
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=key,
                            message=f"Domain kind '{dom_kind}' is outside the APIC v1 physical-domain allowlist.",
                        )
                    )
                    continue
                dom_dn = f"uni/phys-{dom_name}"
                _add_op(
                    f"epg-dom:{tn}/{ap}/{epg}/{dom_name}",
                    [f"epg:{tn}/{ap}/{epg}"],
                    f"uni/tn-{tn}/ap-{ap}/epg-{epg}/rsdomAtt-[{dom_dn}]",
                    "fvRsDomAtt",
                    {
                        "tDn": dom_dn,
                        "instrImedcy": fields.get("deployment_immediacy", "lazy"),
                        "resImedcy": fields.get("resolution_immediacy", "immediate"),
                    },
                )

            elif rtype == "StaticBinding":
                epg_key, path_key = key[1], key[2]
                tn, ap, epg = epg_key[1][1][2], epg_key[1][2], epg_key[2]
                target_dn = path_key[2]
                vid = fields["encap_vid"]
                mode = fields.get("mode", "regular")
                immediacy = fields.get("deployment_immediacy", "immediate")
                _add_op(
                    f"path:{tn}/{ap}/{epg}/{target_dn}",
                    [f"epg:{tn}/{ap}/{epg}"],
                    f"uni/tn-{tn}/ap-{ap}/epg-{epg}/rspathAtt-[{target_dn}]",
                    "fvRsPathAtt",
                    {
                        "tDn": target_dn,
                        "encap": f"vlan-{vid}",
                        "mode": mode,
                        "instrImedcy": immediacy,
                    },
                )

            elif rtype == "Filter":
                tn, flt = key[1][2], key[2]
                if tn in _SYSTEM_TENANTS:
                    continue
                _add_op(f"flt:{tn}/{flt}", [f"tn:{tn}"], f"uni/tn-{tn}/flt-{flt}", "vzFilter", {"name": flt})

            elif rtype == "FilterEntry":
                tn, flt, ent = key[1][1][2], key[1][2], key[2]
                if tn in _SYSTEM_TENANTS:
                    continue
                proto = (fields.get("ip_protocol") or "").lower()
                if proto not in ("", "tcp", "udp"):
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=key,
                            message=f"FilterEntry protocol '{proto}' is outside simple TCP/UDP APIC v1 renderer allowlist.",
                        )
                    )
                    continue
                attrs: dict[str, Any] = {
                    "name": ent,
                    "etherT": fields.get("ether_type", "ip"),
                    "prot": proto or "unspecified",
                    "stateful": "yes" if fields.get("stateful") else "no",
                }
                if fields.get("dst_port_from") is not None:
                    attrs["dFromPort"] = str(fields["dst_port_from"])
                    attrs["dToPort"] = str(fields.get("dst_port_to", fields["dst_port_from"]))
                if fields.get("src_port_from") is not None:
                    attrs["sFromPort"] = str(fields["src_port_from"])
                    attrs["sToPort"] = str(fields.get("src_port_to", fields["src_port_from"]))
                _add_op(
                    f"fent:{tn}/{flt}/{ent}", [f"flt:{tn}/{flt}"], f"uni/tn-{tn}/flt-{flt}/e-{ent}", "vzEntry", attrs
                )

            elif rtype == "Contract":
                tn, kind, ctr = key[1][2], key[2], key[3]
                if tn in _SYSTEM_TENANTS:
                    continue
                if kind != "standard":
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=key,
                            message=f"Contract kind '{kind}' is outside standard-contract APIC v1 allowlist.",
                        )
                    )
                    continue
                _add_op(
                    f"ctr:{tn}/{ctr}",
                    [f"tn:{tn}"],
                    f"uni/tn-{tn}/brc-{ctr}",
                    "vzBrCP",
                    {"name": ctr, "scope": fields.get("scope", "context")},
                )

            elif rtype == "Subject":
                tn, ctr, subj = key[1][1][2], key[1][3], key[2]
                if tn in _SYSTEM_TENANTS:
                    continue
                if fields.get("direction", "both") != "both":
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=key,
                            message="Directional subject terms are outside bidirectional APIC v1 allowlist.",
                        )
                    )
                    continue
                _add_op(
                    f"subj:{tn}/{ctr}/{subj}",
                    [f"ctr:{tn}/{ctr}"],
                    f"uni/tn-{tn}/brc-{ctr}/subj-{subj}",
                    "vzSubj",
                    {"name": subj, "revFltPorts": "yes" if fields.get("reverse_ports", True) else "no"},
                )

            elif rtype == "SubjectFilter":
                subj_key, direction, flt_key = key[1], key[2], key[3]
                tn, ctr, subj = subj_key[1][1][2], subj_key[1][3], subj_key[2]
                flt_name = flt_key[2]
                if direction != "both":
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=key,
                            message="Only direction='both' subject filters are in APIC v1 allowlist.",
                        )
                    )
                    continue
                _add_op(
                    f"sflt:{tn}/{ctr}/{subj}/{flt_name}",
                    [f"subj:{tn}/{ctr}/{subj}", f"flt:{flt_key[1][2]}/{flt_name}"],
                    f"uni/tn-{tn}/brc-{ctr}/subj-{subj}/rssubjFiltAtt-{flt_name}",
                    "vzRsSubjFiltAtt",
                    {"tnVzFilterName": flt_name, "action": fields.get("action", "permit")},
                )

            elif rtype == "ContractBinding":
                tgt_key, role, ref_key = key[1], key[2], key[3]
                if tgt_key[0] != "EndpointGroup" or ref_key[0] != "Contract" or role not in ("provide", "consume"):
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=key,
                            message="Only direct EPG provide/consume bindings on standard contracts are in APIC v1 allowlist.",
                        )
                    )
                    continue
                tn, ap, epg = tgt_key[1][1][2], tgt_key[1][2], tgt_key[2]
                ctr_name = ref_key[3]
                if role == "provide":
                    _add_op(
                        f"prov:{tn}/{ap}/{epg}/{ctr_name}",
                        [f"epg:{tn}/{ap}/{epg}", f"ctr:{ref_key[1][2]}/{ctr_name}"],
                        f"uni/tn-{tn}/ap-{ap}/epg-{epg}/rsprov-{ctr_name}",
                        "fvRsProv",
                        {"tnVzBrCPName": ctr_name},
                    )
                else:
                    _add_op(
                        f"cons:{tn}/{ap}/{epg}/{ctr_name}",
                        [f"epg:{tn}/{ap}/{epg}", f"ctr:{ref_key[1][2]}/{ctr_name}"],
                        f"uni/tn-{tn}/ap-{ap}/epg-{epg}/rscons-{ctr_name}",
                        "fvRsCons",
                        {"tnVzBrCPName": ctr_name},
                    )

        if any(f.is_blocking for f in findings):
            return RenderResult(artifact=None, findings=findings, warnings=warnings)

        op_dicts = [op.to_dict() for op in operations]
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
