"""Pure deterministic recipe compilers producing standard intent-v1 records (zero ORM imports)."""

from __future__ import annotations

from typing import Any

from nautobot_aci_models.intent.canonical import (
    CanonicalCodecError,
    normalize_ip_interface,
    validate_aci_name,
    validate_slug_key,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.intent.paths import parse_access_path_dn
from nautobot_aci_models.intent.registry import INTENT_SCHEMA_URI


def compile_network_segment(args: dict[str, Any]) -> tuple[dict[str, Any] | None, list[FindingItem]]:
    """Compile the ``network_segment`` recipe into standard ``nautobot-aci/intent/v1`` records.

    Reuses named parents, proposes ``bd-<segment>`` and ``epg-<segment>`` (or explicit overrides),
    creates one EPG-domain relation and one static binding per target path. Never creates an
    inferred contract or relaxes VRF enforcement.

    Args:
        args: Recipe input dictionary containing ``fabric``, ``tenant``, ``context``,
            ``application``, ``segment``, ``vid``, ``domain``, ``paths``, ``gateway_mode``,
            and optional ``gateways``, ``bd_name``, ``epg_name``, ``mode``, ``immediacy``,
            ``gateway_cutover_confirmed``.

    Returns:
        Tuple ``(intent_document_or_None, findings)``.
    """
    findings: list[FindingItem] = []
    try:
        fabric_slug = validate_slug_key(args["fabric"], "fabric")
        tenant_name = validate_aci_name(args["tenant"], "tenant")
        context_name = validate_aci_name(args["context"], "context")
        app_name = validate_aci_name(args["application"], "application")
        segment = validate_aci_name(args["segment"], "segment")
        vid = int(args["vid"])
        if vid < 1 or vid > 4094:
            raise CanonicalCodecError("vid must be between 1 and 4094.")
        domain_kind = args.get("domain_kind", "physical")
        domain_provider = args.get("domain_provider", "")
        domain_name = validate_aci_name(args["domain"], "domain")
        paths = args.get("paths") or []
        if not isinstance(paths, list) or not paths:
            raise CanonicalCodecError("At least one access path key is required.")
        gateway_mode = args.get("gateway_mode", "external")
        if gateway_mode not in ("external", "aci"):
            raise CanonicalCodecError("gateway_mode must be 'external' or 'aci'.")
        bd_name = validate_aci_name(args.get("bd_name") or f"bd-{segment}", "bd_name")
        epg_name = validate_aci_name(args.get("epg_name") or f"epg-{segment}", "epg_name")
        mode = args.get("mode", "regular")
        immediacy = args.get("immediacy", "immediate")
        gateways = [normalize_ip_interface(gw) for gw in (args.get("gateways") or [])]
        if gateway_mode == "aci" and not gateways:
            raise CanonicalCodecError("gateway_mode='aci' requires at least one gateway IP/prefix.")
        if gateway_mode == "external" and gateways:
            raise CanonicalCodecError("gateway_mode='external' does not accept ACI gateway subnets.")
    except (KeyError, TypeError, ValueError, CanonicalCodecError) as exc:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                message=f"Invalid network_segment recipe input: {exc}",
            )
        )
        return None, findings

    if tenant_name in ("common", "infra", "mgmt"):
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                field_name="tenant",
                message=f"Special system tenant '{tenant_name}' cannot be created by the network_segment recipe.",
            )
        )
        return None, findings

    if gateway_mode == "aci" and not args.get("gateway_cutover_confirmed", True):
        findings.append(
            FindingItem(
                code=FindingCode.GATEWAY_CUTOVER_REQUIRED,
                severity=FindingSeverity.BLOCKING,
                field_name="gateway_cutover_confirmed",
                message="Enabling unicast routing and ACI gateways requires explicit gateway cutover confirmation.",
            )
        )

    fabric_key = ["Fabric", fabric_slug]
    tenant_key = ["AciTenant", fabric_key, tenant_name]
    ctx_key = ["Context", tenant_key, context_name]
    bd_key = ["BridgeDomain", tenant_key, bd_name]
    ap_key = ["ApplicationProfile", tenant_key, app_name]
    epg_key = ["EndpointGroup", ap_key, epg_name]
    dom_key = ["Domain", fabric_key, domain_kind, domain_provider, domain_name]

    records: list[dict[str, Any]] = [
        {"key": tenant_key, "fields": {}, "refs": {}},
        {
            "key": ctx_key,
            "fields": {
                "enforcement": "enforced",
                "enforcement_direction": "ingress",
                "preferred_group_enabled": False,
                "bd_enforcement": False,
            },
            "refs": {},
        },
        {
            "key": bd_key,
            "fields": {
                "unicast_routing": gateway_mode == "aci",
                "arp_flooding": True,
                "unknown_unicast": "flood" if gateway_mode == "external" else "proxy",
                "l2_multicast_flood": "bd_flood",
                "multi_dest_flood": "bd_flood",
                "ip_learning": gateway_mode == "aci",
                "ep_move_detect": False,
                "multicast_enabled": False,
                "l2_stretch": False,
                "intersite_bum": False,
            },
            "refs": {"context": ctx_key},
        },
        {"key": ap_key, "fields": {}, "refs": {}},
        {
            "key": epg_key,
            "fields": {
                "preferred_group_member": False,
                "intra_epg_isolation": False,
                "epg_type": "standard",
            },
            "refs": {"bridge_domain": bd_key},
        },
        {
            "key": ["EpgDomain", epg_key, dom_key],
            "fields": {"deployment_immediacy": immediacy, "resolution_immediacy": immediacy},
            "refs": {},
        },
    ]

    for gw in gateways:
        records.append(
            {
                "key": ["GatewaySubnet", bd_key, gw],
                "fields": {
                    "scope_public": False,
                    "scope_shared": False,
                    "ctrl_nd": False,
                    "ctrl_querier": False,
                    "ctrl_no_default_gw": False,
                    "is_virtual": False,
                },
                "refs": {},
            }
        )

    for raw_path in paths:
        try:
            parsed = parse_access_path_dn(raw_path)
        except CanonicalCodecError as exc:
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_PATH,
                    severity=FindingSeverity.ERROR,
                    field_name="paths",
                    message=str(exc),
                )
            )
            return None, findings
        path_key = ["AccessPath", fabric_key, parsed.canonical_dn]
        records.append(
            {
                "key": ["StaticBinding", epg_key, path_key],
                "fields": {"encap_vid": vid, "mode": mode, "deployment_immediacy": immediacy},
                "refs": {"domain": dom_key},
            }
        )

    ordered, sort_findings = sort_records_topologically(records, allow_missing_external=True)
    findings.extend(sort_findings)
    if any(f.is_blocking for f in findings):
        return None, findings
    return {"schema": INTENT_SCHEMA_URI, "root": fabric_key, "records": ordered}, findings


def compile_application_tiers(args: dict[str, Any]) -> tuple[dict[str, Any] | None, list[FindingItem]]:
    """Compile the ``application_tiers`` recipe into EPGs, filters, contracts, and bindings.

    Generates one EPG per tier (sharing a BD only by explicit BD name), plus one filter/entry,
    standard contract/subject (bidirectional with reverse ports), and directional provide/consume
    bindings per distinct flow. Never generates transitive or implicit permit-all rules.

    Args:
        args: Recipe dictionary with ``fabric``, ``tenant``, ``application``, ``context``,
            ``tiers`` (list of dicts with ``name``, ``bd``, ``domain``, ``attachments``), and
            ``flows`` (list of dicts with ``consumer``, ``provider``, ``protocol``, ``port_from``,
            optional ``port_to``).

    Returns:
        Tuple ``(intent_document_or_None, findings)``.
    """
    findings: list[FindingItem] = []
    try:
        fabric_slug = validate_slug_key(args["fabric"], "fabric")
        tenant_name = validate_aci_name(args["tenant"], "tenant")
        app_name = validate_aci_name(args["application"], "application")
        context_name = validate_aci_name(args["context"], "context")
        tiers = args.get("tiers") or []
        flows = args.get("flows") or []
        if not isinstance(tiers, list) or not tiers:
            raise CanonicalCodecError("At least one tier is required.")
    except (KeyError, TypeError, ValueError, CanonicalCodecError) as exc:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                message=f"Invalid application_tiers recipe input: {exc}",
            )
        )
        return None, findings

    fabric_key = ["Fabric", fabric_slug]
    tenant_key = ["AciTenant", fabric_key, tenant_name]
    ctx_key = ["Context", tenant_key, context_name]
    ap_key = ["ApplicationProfile", tenant_key, app_name]

    records: list[dict[str, Any]] = [
        {"key": tenant_key, "fields": {}, "refs": {}},
        {
            "key": ctx_key,
            "fields": {
                "enforcement": "enforced",
                "enforcement_direction": "ingress",
                "preferred_group_enabled": False,
                "bd_enforcement": False,
            },
            "refs": {},
        },
        {"key": ap_key, "fields": {}, "refs": {}},
    ]

    seen_bds: set[str] = set()
    tier_epg_keys: dict[str, list[Any]] = {}

    for tier in tiers:
        tname = validate_aci_name(tier["name"], "tier.name")
        bd_name = validate_aci_name(tier["bd"], "tier.bd")
        bd_key = ["BridgeDomain", tenant_key, bd_name]
        if bd_name not in seen_bds:
            seen_bds.add(bd_name)
            records.append(
                {
                    "key": bd_key,
                    "fields": {
                        "unicast_routing": True,
                        "arp_flooding": True,
                        "unknown_unicast": "proxy",
                        "l2_multicast_flood": "bd_flood",
                        "multi_dest_flood": "bd_flood",
                        "ip_learning": True,
                        "ep_move_detect": False,
                        "multicast_enabled": False,
                        "l2_stretch": False,
                        "intersite_bum": False,
                    },
                    "refs": {"context": ctx_key},
                }
            )
        epg_key = ["EndpointGroup", ap_key, tname]
        tier_epg_keys[tname] = epg_key
        records.append(
            {
                "key": epg_key,
                "fields": {
                    "preferred_group_member": False,
                    "intra_epg_isolation": False,
                    "epg_type": "standard",
                },
                "refs": {"bridge_domain": bd_key},
            }
        )
        if tier.get("domain"):
            dom_kind = tier.get("domain_kind", "physical")
            dom_provider = tier.get("domain_provider", "")
            dom_key = ["Domain", fabric_key, dom_kind, dom_provider, validate_aci_name(tier["domain"], "tier.domain")]
            records.append(
                {
                    "key": ["EpgDomain", epg_key, dom_key],
                    "fields": {"deployment_immediacy": "immediate", "resolution_immediacy": "immediate"},
                    "refs": {},
                }
            )
            for att in tier.get("attachments", []):
                parsed = parse_access_path_dn(att["path"])
                path_key = ["AccessPath", fabric_key, parsed.canonical_dn]
                records.append(
                    {
                        "key": ["StaticBinding", epg_key, path_key],
                        "fields": {
                            "encap_vid": int(att["vid"]),
                            "mode": att.get("mode", "regular"),
                            "deployment_immediacy": att.get("immediacy", "immediate"),
                        },
                        "refs": {"domain": dom_key},
                    }
                )

    for flow in flows:
        consumer = validate_aci_name(flow["consumer"], "flow.consumer")
        provider = validate_aci_name(flow["provider"], "flow.provider")
        if consumer not in tier_epg_keys or provider not in tier_epg_keys:
            findings.append(
                FindingItem(
                    code=FindingCode.MISSING_REFERENCE,
                    severity=FindingSeverity.ERROR,
                    message=f"Flow references unknown tier '{consumer}' -> '{provider}'.",
                )
            )
            return None, findings
        proto = str(flow["protocol"]).lower()
        p_from = int(flow["port_from"])
        p_to = int(flow.get("port_to", p_from))
        if p_from < 0 or p_to > 65535 or p_from > p_to:
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.ERROR,
                    message=f"Invalid port interval {p_from}-{p_to} on flow {consumer}->{provider}.",
                )
            )
            return None, findings

        port_slug = f"{p_from}" if p_from == p_to else f"{p_from}-{p_to}"
        base_name = flow.get("name") or f"{consumer}-to-{provider}-{proto}-{port_slug}"
        flt_key = ["Filter", tenant_key, f"flt-{base_name}"]
        entry_key = ["FilterEntry", flt_key, f"{proto}-{port_slug}"]
        ctr_key = ["Contract", tenant_key, "standard", f"ctr-{base_name}"]
        subj_key = ["Subject", ctr_key, f"subj-{base_name}"]

        records.extend(
            [
                {"key": flt_key, "fields": {}, "refs": {}},
                {
                    "key": entry_key,
                    "fields": {
                        "ether_type": "ip",
                        "ip_protocol": proto,
                        "dst_port_from": p_from,
                        "dst_port_to": p_to,
                        "stateful": proto == "tcp",
                        "apply_to_frag": False,
                    },
                    "refs": {},
                },
                {"key": ctr_key, "fields": {"scope": "context"}, "refs": {}},
                {
                    "key": subj_key,
                    "fields": {"direction": "both", "reverse_ports": True},
                    "refs": {},
                },
                {
                    "key": ["SubjectFilter", subj_key, "both", flt_key],
                    "fields": {"action": "permit", "log": False},
                    "refs": {},
                },
                {
                    "key": ["ContractBinding", tier_epg_keys[provider], "provide", ctr_key],
                    "fields": {},
                    "refs": {},
                },
                {
                    "key": ["ContractBinding", tier_epg_keys[consumer], "consume", ctr_key],
                    "fields": {},
                    "refs": {},
                },
            ]
        )

    ordered, sort_findings = sort_records_topologically(records, allow_missing_external=True)
    findings.extend(sort_findings)
    if any(f.is_blocking for f in findings):
        return None, findings
    return {"schema": INTENT_SCHEMA_URI, "root": fabric_key, "records": ordered}, findings


def compile_segment_to_esg(args: dict[str, Any]) -> tuple[dict[str, Any] | None, list[FindingItem]]:
    """Compile the ``segment_to_esg`` migration recipe without mutating original EPGs.

    Args:
        args: Recipe dictionary with ``fabric``, ``tenant``, ``application``, ``context``,
            and ``esgs`` (each with ``name``, ``selectors`` list, and optional ``contracts``).

    Returns:
        Tuple ``(intent_document_or_None, findings)``.
    """
    findings: list[FindingItem] = []
    try:
        fabric_slug = validate_slug_key(args["fabric"], "fabric")
        tenant_name = validate_aci_name(args["tenant"], "tenant")
        app_name = validate_aci_name(args["application"], "application")
        context_name = validate_aci_name(args["context"], "context")
        esgs = args.get("esgs") or []
        if not isinstance(esgs, list) or not esgs:
            raise CanonicalCodecError("At least one target ESG definition is required.")
    except (KeyError, TypeError, ValueError, CanonicalCodecError) as exc:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                message=f"Invalid segment_to_esg recipe input: {exc}",
            )
        )
        return None, findings

    fabric_key = ["Fabric", fabric_slug]
    tenant_key = ["AciTenant", fabric_key, tenant_name]
    ctx_key = ["Context", tenant_key, context_name]
    ap_key = ["ApplicationProfile", tenant_key, app_name]

    records: list[dict[str, Any]] = []
    seen_epg_selectors: dict[str, str] = {}

    for esg in esgs:
        esg_name = validate_aci_name(esg["name"], "esg.name")
        esg_key = ["SecurityGroup", ap_key, esg_name]
        records.append(
            {
                "key": esg_key,
                "fields": {
                    "preferred_group_member": bool(esg.get("preferred_group_member", False)),
                    "intra_esg_isolation": bool(esg.get("intra_esg_isolation", False)),
                },
                "refs": {"context": ctx_key},
            }
        )
        selectors = esg.get("selectors") or []
        if not selectors:
            findings.append(
                FindingItem(
                    code=FindingCode.MIGRATION_ADVISORY,
                    severity=FindingSeverity.ADVISORY,
                    record_key=esg_key,
                    message=f"ESG '{esg_name}' has no selectors defined.",
                )
            )
        for sel in selectors:
            kind = sel["kind"]
            sel_key = validate_aci_name(str(sel["key"]), "selector.key")
            refs: dict[str, Any] = {}
            if kind == "epg":
                if sel_key in seen_epg_selectors and seen_epg_selectors[sel_key] != esg_name:
                    findings.append(
                        FindingItem(
                            code=FindingCode.MIGRATION_ADVISORY,
                            severity=FindingSeverity.WARNING,
                            record_key=esg_key,
                            message=f"EPG selector '{sel_key}' overlaps between ESGs '{seen_epg_selectors[sel_key]}' and '{esg_name}'.",
                        )
                    )
                seen_epg_selectors[sel_key] = esg_name
                refs["epg"] = ["EndpointGroup", ap_key, sel_key]
            records.append(
                {
                    "key": ["SecuritySelector", esg_key, kind, sel_key],
                    "fields": {
                        "comparison": sel.get("comparison", "equals"),
                        "match_value": sel.get("value"),
                        "priority": sel.get("priority"),
                        "inherit_contracts": bool(sel.get("inherit_contracts", False)),
                    },
                    "refs": refs,
                }
            )
            if not sel.get("inherit_contracts", False) and kind == "epg":
                findings.append(
                    FindingItem(
                        code=FindingCode.MIGRATION_ADVISORY,
                        severity=FindingSeverity.ADVISORY,
                        record_key=esg_key,
                        message=f"Original EPG '{sel_key}' contracts remain intact; verify mixed EPG/ESG policy coverage before cutover.",
                    )
                )

    ordered, sort_findings = sort_records_topologically(records, allow_missing_external=True)
    findings.extend(sort_findings)
    if any(f.is_blocking for f in findings):
        return None, findings
    return {"schema": INTENT_SCHEMA_URI, "root": fabric_key, "records": ordered}, findings


def compile_place_template(args: dict[str, Any]) -> tuple[dict[str, Any] | None, list[FindingItem]]:
    """Compile the ``place_template`` recipe for orchestrator template placement and overrides.

    Args:
        args: Recipe dictionary with ``orchestrator``, ``template_name``, ``family``,
            ``mode``, ``sites`` (list of site keys), optional ``schema``, ``orchestrated_tenant``,
            ``dependencies``, ``objects``, and ``overrides``.

    Returns:
        Tuple ``(intent_document_or_None, findings)``.
    """
    findings: list[FindingItem] = []
    try:
        orch_slug = validate_slug_key(args["orchestrator"], "orchestrator")
        template_name = validate_aci_name(args["template_name"], "template_name")
        family = args.get("family", "application")
        mode = args.get("mode", "multi_fabric")
        sites = [validate_slug_key(s, "site") for s in (args.get("sites") or [])]
        if not sites:
            raise CanonicalCodecError("At least one target site is required.")
        schema_name = validate_aci_name(args["schema"], "schema") if args.get("schema") else None
        otenant_key_slug = (
            validate_slug_key(args["orchestrated_tenant"], "orchestrated_tenant")
            if args.get("orchestrated_tenant")
            else None
        )
        if family == "application" and (not schema_name or not otenant_key_slug):
            raise CanonicalCodecError("Application templates require both 'schema' and 'orchestrated_tenant'.")
    except (KeyError, TypeError, ValueError, CanonicalCodecError) as exc:
        findings.append(
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                message=f"Invalid place_template recipe input: {exc}",
            )
        )
        return None, findings

    orch_key = ["Orchestrator", orch_slug]
    scope_key = schema_name if family == "application" else family
    tmpl_key = ["Template", orch_key, scope_key, template_name]
    revision = int(args.get("revision", 1))

    records: list[dict[str, Any]] = []
    tmpl_refs: dict[str, Any] = {}
    if schema_name:
        schema_key = ["Schema", orch_key, schema_name]
        records.append({"key": schema_key, "fields": {}, "refs": {}})
        tmpl_refs["schema"] = schema_key
    if otenant_key_slug:
        ot_key = ["OrchestratedTenant", orch_key, otenant_key_slug]
        tmpl_refs["orchestrated_tenant"] = ot_key

    records.append(
        {
            "key": tmpl_key,
            "fields": {"family": family, "mode": mode, "revision": revision},
            "refs": tmpl_refs,
        }
    )

    for dep in args.get("dependencies", []):
        dep_scope = dep.get("scope_key", scope_key)
        dep_key = ["Template", orch_key, dep_scope, validate_aci_name(dep["name"], "dependency.name")]
        records.append({"key": ["TemplateDependency", tmpl_key, dep_key], "fields": {}, "refs": {}})

    for site_slug in sites:
        site_key = ["Site", orch_key, site_slug]
        records.append(
            {
                "key": ["Placement", tmpl_key, site_key],
                "fields": {"desired_revision": revision, "status": "planned"},
                "refs": {},
            }
        )

    for obj in args.get("objects", []):
        kind = validate_aci_name(obj["kind"], "object.kind")
        rel_key = validate_aci_name(obj["relative_key"], "object.relative_key")
        tobj_key = ["TemplateObject", tmpl_key, kind, rel_key]
        records.append({"key": tobj_key, "fields": {"definition": obj.get("definition", {})}, "refs": {}})
        for ov in obj.get("overrides", []):
            site_key = ["Site", orch_key, validate_slug_key(ov["site"], "override.site")]
            ov_field = validate_aci_name(ov["field"], "override.field")
            records.append(
                {
                    "key": ["SiteOverride", tobj_key, site_key, ov_field],
                    "fields": {"override_value": ov["value"]},
                    "refs": {},
                }
            )

    ordered, sort_findings = sort_records_topologically(records, allow_missing_external=True)
    findings.extend(sort_findings)
    if any(f.is_blocking for f in findings):
        return None, findings
    return {"schema": INTENT_SCHEMA_URI, "root": orch_key, "records": ordered}, findings


RECIPE_COMPILERS = {
    "network_segment": compile_network_segment,
    "application_tiers": compile_application_tiers,
    "segment_to_esg": compile_segment_to_esg,
    "place_template": compile_place_template,
}


def compile_recipe(recipe: str, args: Any) -> tuple[dict[str, Any] | None, list[FindingItem]]:
    """Compile a named recipe, reporting missing or malformed arguments as findings.

    Args:
        recipe: Name registered in ``RECIPE_COMPILERS``.
        args: Recipe arguments supplied by the caller.

    Returns:
        Tuple ``(intent_document_or_None, findings)``.
    """
    compiler = RECIPE_COMPILERS.get(recipe)
    if compiler is None:
        message = f"Unknown recipe '{recipe}'."
    elif not isinstance(args, dict):
        message = f"Arguments for recipe '{recipe}' must be a JSON object."
    else:
        try:
            return compiler(args)
        except KeyError as exc:
            message = f"Recipe '{recipe}' is missing required argument {exc}."
        except (AttributeError, TypeError, ValueError) as exc:
            message = f"Recipe '{recipe}' has a malformed argument: {exc}"
    return None, [FindingItem(code=FindingCode.INVALID_RECORD, severity=FindingSeverity.ERROR, message=message)]


def _given(source: dict[str, Any], names: dict[str, str]) -> set[str]:
    """Return the record fields whose recipe argument was supplied."""
    return {field_name for argument, field_name in names.items() if argument in source}


def explicit_fields(recipe: str, args: dict[str, Any], record: dict[str, Any]) -> set[str]:
    """Return the fields of ``record`` that the caller asked for, as opposed to recipe defaults.

    Defaults shape new records only. The planner drops them for records that already exist, so a recipe
    never resets the policy of a VRF, bridge domain or EPG it reuses.

    Args:
        recipe: Recipe name.
        args: Arguments that were compiled successfully.
        record: One compiled intent record.

    Returns:
        Field names to apply even when the record already exists.
    """
    key = record["key"]
    rtype = key[0]
    if recipe == "network_segment":
        immediacy = {"immediacy": "deployment_immediacy"}
        if rtype == "StaticBinding":
            return {"encap_vid"} | _given(args, {"mode": "mode", **immediacy})
        if rtype == "EpgDomain" and "immediacy" in args:
            return {"deployment_immediacy", "resolution_immediacy"}
        if rtype == "BridgeDomain" and args.get("gateway_mode") == "aci":
            return {"unicast_routing"}
    elif recipe == "application_tiers":
        if rtype == "FilterEntry":
            return {"ip_protocol", "dst_port_from", "dst_port_to"}
        if rtype == "StaticBinding":
            for tier in args["tiers"]:
                for att in tier.get("attachments", []) if tier["name"] == key[1][2] else []:
                    if parse_access_path_dn(att["path"]).canonical_dn == key[2][2]:
                        return {"encap_vid"} | _given(att, {"mode": "mode", "immediacy": "deployment_immediacy"})
    elif recipe == "segment_to_esg":
        esg_name = key[2] if rtype == "SecurityGroup" else key[1][2]
        esg = next((e for e in args["esgs"] if e["name"] == esg_name), {})
        if rtype == "SecurityGroup":
            return _given(esg, {n: n for n in ("preferred_group_member", "intra_esg_isolation")})
        for sel in esg.get("selectors") or []:
            if rtype == "SecuritySelector" and sel["kind"] == key[2] and str(sel["key"]) == key[3]:
                return _given(
                    sel,
                    {
                        "comparison": "comparison",
                        "value": "match_value",
                        "priority": "priority",
                        "inherit_contracts": "inherit_contracts",
                    },
                )
    elif recipe == "place_template":
        if rtype == "Template":
            return _given(args, {n: n for n in ("family", "mode", "revision")})
        if rtype == "Placement":
            return _given(args, {"revision": "desired_revision"})
        if rtype == "TemplateObject":
            return {
                "definition"
                for obj in args.get("objects", [])
                if (obj["kind"], obj["relative_key"]) == (key[2], key[3]) and "definition" in obj
            }
        if rtype == "SiteOverride":
            return {"override_value"}
    return set()
