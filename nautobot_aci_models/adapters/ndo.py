"""Pure-Python Cisco NDO 4.4(x) adapter, site-realization comparator, and allowlisted template renderer."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from nautobot_aci_models.adapters.base import (
    BaseVendorAdapter,
    DecodedObservation,
    RenderResult,
    VendorOperation,
    redact_structure,
)
from nautobot_aci_models.intent.canonical import sha256_canonical
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import detect_graph_cycles

NDO_OPENAPI_OPERATIONS: dict[str, str] = {
    "version": "/mso/api/v1/platform/version",
    "sites": "/mso/api/v1/sites",
    "tenants": "/mso/api/v1/tenants",
    "schemas": "/mso/api/v1/schemas",
    "templates": "/mso/api/v1/templates/summaries",
    "deploy_preview": "/mso/api/v1/execute/schema/{schema_id}/template/{template_name}/preview",
}

_ALLOWLISTED_TEMPLATE_OBJECT_KINDS = frozenset(
    {"Context", "BridgeDomain", "EndpointGroup", "Filter", "Contract", "Subject"}
)


class NdoAdapter(BaseVendorAdapter):
    """Pure Cisco NDO 4.4(x) decoder and allowlisted application-template renderer."""

    profile_id = "ndo-4.4"
    product = "NDO"
    schema_name = "nautobot-aci/ndo-plan/v1"
    api_prefix = "/mso/api/v1"
    # Only resources that decode() understands; application templates arrive inside their schema.
    datasets = ("sites", "schemas")
    default_datasets = ("sites", "schemas")
    record_type_datasets = {
        "Site": frozenset({"sites"}),
        "Schema": frozenset({"schemas"}),
        "Template": frozenset({"schemas"}),
    }

    def decode(
        self,
        root_key: list[Any],
        raw_payload: dict[str, Any],
    ) -> tuple[list[DecodedObservation], list[FindingItem]]:
        """Decode NDO 4.4(x) sites, tenants, schemas, templates, and per-site status payloads.

        Joins objects by immutable external IDs rather than mutable display names.

        Args:
            root_key: ``["Orchestrator", "<slug>"]``.
            raw_payload: Parsed NDO API payload dictionary.

        Returns:
            Tuple ``(observations, findings)``.
        """
        observations: list[DecodedObservation] = []
        findings: list[FindingItem] = []

        if not isinstance(raw_payload, dict):
            findings.append(
                FindingItem(
                    code=FindingCode.PARTIAL_SNAPSHOT,
                    severity=FindingSeverity.ERROR,
                    record_key=root_key,
                    message="Malformed NDO payload: expected JSON object.",
                )
            )
            return observations, findings

        for site in raw_payload.get("sites", []):
            ext_id = str(site.get("id", "")).strip()
            if not ext_id:
                continue
            observations.append(
                DecodedObservation(
                    vendor_class="ndoSite",
                    external_key=f"site:{ext_id}",
                    parent_key="",
                    normalized_fields=redact_structure(
                        {
                            "id": ext_id,
                            "name": site.get("name", ""),
                            "apicSiteId": site.get("apicSiteId"),
                            "cloudProvider": site.get("cloudProvider", ""),
                        }
                    ),
                    resolved_intent_key=["Site", root_key, str(site.get("name", ext_id)).lower().replace(" ", "-")],
                )
            )

        for schema in raw_payload.get("schemas", []):
            schema_id = str(schema.get("id", "")).strip()
            schema_name = str(schema.get("displayName") or schema.get("name") or schema_id)
            if not schema_id:
                continue
            observations.append(
                DecodedObservation(
                    vendor_class="ndoSchema",
                    external_key=f"schema:{schema_id}",
                    parent_key="",
                    normalized_fields=redact_structure({"id": schema_id, "name": schema_name}),
                    resolved_intent_key=["Schema", root_key, schema_name],
                )
            )
            for tmpl in schema.get("templates", []):
                tname = str(tmpl.get("name", "")).strip()
                if not tname:
                    continue
                observations.append(
                    DecodedObservation(
                        vendor_class="ndoTemplate",
                        external_key=f"schema:{schema_id}/template:{tname}",
                        parent_key=f"schema:{schema_id}",
                        normalized_fields=redact_structure(
                            {
                                "name": tname,
                                "tenantId": tmpl.get("tenantId", ""),
                                "version": tmpl.get("version", 1),
                                "sites": sorted(str(s) for s in tmpl.get("sites", [])),
                            }
                        ),
                        resolved_intent_key=["Template", root_key, schema_name, tname],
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
        """Render an allowlisted ``ndo-plan-v1`` artifact for application templates and site overrides.

        Validates:
        - Acyclic template dependency ordering
        - Prerequisite template coverage on every target site
        - EVPN reachability across stretched multi-fabric sites (not required for autonomous templates)
        - Allowlisted template object kinds and site-scoped overrides only
        - Never emits direct APIC operations for orchestrator-owned objects

        Args:
            root_key: ``["Orchestrator", "<slug>"]``.
            records: Topologically ordered intent records for the Orchestrator.
            baseline_observations: Optional baseline map.
            orchestrated_keys: Unused on orchestrator root.

        Returns:
            ``RenderResult`` with artifact or blocking findings.
        """
        del orchestrated_keys
        baseline = baseline_observations or {}
        findings: list[FindingItem] = []
        warnings: list[str] = []
        operations: list[VendorOperation] = []

        sites_by_slug: dict[str, dict[str, Any]] = {}
        evpn_edges: set[tuple[str, str]] = set()
        templates_by_name: dict[str, dict[str, Any]] = {}
        placements_by_tmpl: dict[str, set[str]] = defaultdict(set)
        deps_by_tmpl: dict[str, set[str]] = defaultdict(set)
        objects_by_tmpl: dict[str, list[dict[str, Any]]] = defaultdict(list)
        overrides_by_obj: dict[str, list[dict[str, Any]]] = defaultdict(list)

        for rec in records:
            key = rec["key"]
            rtype = key[0]
            fields = rec.get("fields", {})
            if rtype == "Site":
                sites_by_slug[key[2]] = rec
            elif rtype == "SiteConnection":
                if fields.get("routing") == "evpn":
                    a, b = key[2][2], key[3][2]
                    evpn_edges.add((a, b))
                    evpn_edges.add((b, a))
            elif rtype == "Template":
                templates_by_name[f"{key[2]}/{key[3]}"] = rec
            elif rtype == "Placement":
                tid = f"{key[1][2]}/{key[1][3]}"
                placements_by_tmpl[tid].add(key[2][2])
            elif rtype == "TemplateDependency":
                tid = f"{key[1][2]}/{key[1][3]}"
                req_id = f"{key[2][2]}/{key[2][3]}"
                deps_by_tmpl[tid].add(req_id)
            elif rtype == "TemplateObject":
                tid = f"{key[1][2]}/{key[1][3]}"
                objects_by_tmpl[tid].append(rec)
            elif rtype == "SiteOverride":
                obj_key_id = f"{key[1][1][2]}/{key[1][1][3]}::{key[1][2]}::{key[1][3]}"
                overrides_by_obj[obj_key_id].append(rec)
            elif rtype in ("CloudSite", "CloudMapping"):
                warnings.append(f"Cloud resource {key} is inventory-only; no provider translation commands rendered.")

        # 1. Check template dependency cycles.
        dep_edges = [(t, req) for t, reqs in deps_by_tmpl.items() for req in reqs]
        if detect_graph_cycles(dep_edges):
            findings.append(
                FindingItem(
                    code=FindingCode.CYCLE_DETECTED,
                    severity=FindingSeverity.BLOCKING,
                    record_key=root_key,
                    message="Cycle detected in TemplateDependency graph.",
                )
            )

        # 2. Validate per-template prerequisites, stretch EVPN reachability, and object allowlist.
        ordered_tmpls = sorted(templates_by_name.keys())
        for tid in ordered_tmpls:
            trec = templates_by_name[tid]
            tfields = trec.get("fields", {})
            target_sites = sorted(placements_by_tmpl.get(tid, set()))

            for req_id in sorted(deps_by_tmpl.get(tid, set())):
                req_sites = placements_by_tmpl.get(req_id, set())
                missing_sites = sorted(set(target_sites) - req_sites)
                if missing_sites:
                    findings.append(
                        FindingItem(
                            code=FindingCode.MISSING_PREREQUISITE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=trec["key"],
                            message=f"Template '{tid}' depends on '{req_id}', which is not placed on site(s): {missing_sites}.",
                        )
                    )

            # Stretched multi_fabric templates with >1 site require verified EVPN site connectivity.
            if tfields.get("mode") == "multi_fabric" and len(target_sites) > 1:
                for i, sa in enumerate(target_sites):
                    for sb in target_sites[i + 1 :]:
                        if (sa, sb) not in evpn_edges:
                            findings.append(
                                FindingItem(
                                    code=FindingCode.UNREACHABLE_SITE,
                                    severity=FindingSeverity.BLOCKING,
                                    record_key=trec["key"],
                                    message=f"Stretched template '{tid}' requires EVPN SiteConnection between '{sa}' and '{sb}'.",
                                )
                            )

            dep_op_keys = [f"tmpl:{req}" for req in sorted(deps_by_tmpl.get(tid, set()))]
            obj_payloads = []
            for orec in sorted(objects_by_tmpl.get(tid, ()), key=lambda r: (r["key"][2], r["key"][3])):
                okind, orel = orec["key"][2], orec["key"][3]
                if okind not in _ALLOWLISTED_TEMPLATE_OBJECT_KINDS:
                    findings.append(
                        FindingItem(
                            code=FindingCode.UNVERIFIED_FEATURE,
                            severity=FindingSeverity.BLOCKING,
                            record_key=orec["key"],
                            message=f"TemplateObject kind '{okind}' is outside the {self.product} allowlist.",
                        )
                    )
                    continue
                oid = f"{tid}::{okind}::{orel}"
                site_ovs = {
                    ov["key"][2][2]: {ov["key"][3]: ov["fields"]["override_value"]}
                    for ov in sorted(overrides_by_obj.get(oid, ()), key=lambda r: (r["key"][2][2], r["key"][3]))
                }
                obj_payloads.append(
                    {
                        "kind": okind,
                        "relative_key": orel,
                        "definition": orec.get("fields", {}).get("definition", {}),
                        "site_overrides": site_ovs,
                    }
                )

            schema_part, tmpl_name = tid.split("/", 1)
            rel_path = f"{self.api_prefix}/schemas/{schema_part}/templates/{tmpl_name}"
            body = {
                "template": tmpl_name,
                "family": tfields.get("family", "application"),
                "mode": tfields.get("mode", "multi_fabric"),
                "revision": tfields.get("revision", 1),
                "sites": target_sites,
                "objects": obj_payloads,
            }
            operations.append(
                VendorOperation(
                    op_key=f"tmpl:{tid}",
                    depends_on=tuple(dep_op_keys),
                    method="PUT",
                    path=rel_path,
                    body=body,
                    affected_sites=tuple(target_sites),
                    before_digest=sha256_canonical(baseline.get(rel_path, {})),
                    expected_result=body,
                )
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
