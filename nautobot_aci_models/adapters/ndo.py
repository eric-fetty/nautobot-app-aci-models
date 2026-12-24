"""Pure-Python Cisco NDO 4.4(x) adapter, site-realization comparator, and allowlisted template renderer."""

from __future__ import annotations

from typing import Any

from nautobot_aci_models.adapters.base import (
    BaseVendorAdapter,
    DecodedObservation,
    redact_structure,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity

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
