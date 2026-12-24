"""Pure-Python Cisco Unified Nexus Dashboard (ND 4.2.1) adapter and template renderer."""

from __future__ import annotations

from typing import Any

from nautobot_aci_models.adapters.base import DecodedObservation, redact_structure
from nautobot_aci_models.adapters.ndo import NdoAdapter
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity

# Separate verified OpenAPI paths for Unified Nexus Dashboard 4.2.1 (never guessed from NDO).
ND_4_2_OPENAPI_OPERATIONS: dict[str, str] = {
    "version": "/version.json",
    "fabrics": "/api/v1/manage/fabrics",
    "tenants": "/api/v1/manage/tenants",
    "templates": "/api/v1/manage/templates",
    "deploy_status": "/api/v1/manage/templates/{template_id}/status",
}


class NdAdapter(NdoAdapter):
    """Separate adapter for Unified Nexus Dashboard 4.2.1 with its own OpenAPI contract."""

    profile_id = "nd-4.2.1"
    product = "ND"
    schema_name = "nautobot-aci/nd-plan/v1"
    api_prefix = "/api/v1/manage"
    datasets = ("fabrics", "templates")
    default_datasets = ("fabrics", "templates")
    record_type_datasets = {"Site": frozenset({"fabrics"}), "Template": frozenset({"templates"})}

    def decode(
        self,
        root_key: list[Any],
        raw_payload: dict[str, Any],
    ) -> tuple[list[DecodedObservation], list[FindingItem]]:
        """Decode Unified Nexus Dashboard 4.2.1 fabrics and templates payloads.

        Args:
            root_key: ``["Orchestrator", "<slug>"]``.
            raw_payload: Parsed Unified ND API payload.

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
                    message="Malformed Unified ND payload: expected JSON object.",
                )
            )
            return observations, findings

        for fab in raw_payload.get("fabrics", []):
            ext_id = str(fab.get("fabricId") or fab.get("id") or "").strip()
            if not ext_id:
                continue
            name = str(fab.get("fabricName") or fab.get("name") or ext_id)
            observations.append(
                DecodedObservation(
                    vendor_class="ndFabric",
                    external_key=f"fabric:{ext_id}",
                    parent_key="",
                    normalized_fields=redact_structure(
                        {"fabricId": ext_id, "fabricName": name, "type": fab.get("type", "aci")}
                    ),
                    resolved_intent_key=["Site", root_key, name.lower().replace(" ", "-")],
                )
            )

        for tmpl in raw_payload.get("templates", []):
            tid = str(tmpl.get("templateId") or tmpl.get("id") or "").strip()
            tname = str(tmpl.get("templateName") or tmpl.get("name") or tid)
            family = str(tmpl.get("templateType") or "application")
            if not tid:
                continue
            observations.append(
                DecodedObservation(
                    vendor_class="ndTemplate",
                    external_key=f"template:{tid}",
                    parent_key="",
                    normalized_fields=redact_structure(
                        {
                            "templateId": tid,
                            "templateName": tname,
                            "templateType": family,
                            "revision": tmpl.get("revision", 1),
                            "sites": sorted(str(s) for s in tmpl.get("sites", [])),
                        }
                    ),
                    resolved_intent_key=["Template", root_key, str(tmpl.get("schemaName") or family), tname],
                )
            )

        return observations, findings
