# Using the App

## Preview & Commit via REST API (`curl`)

Set `NAUTOBOT_URL` and `NAUTOBOT_TOKEN` in your environment (never hardcode tokens):

```shell
curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/plans/preview/" \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "document": {
      "schema": "nautobot-aci/intent/v1",
      "root": ["Fabric", "east"],
      "records": [
        {"key": ["Fabric", "east"], "fields": {"display_name": "East", "cluster_kind": "physical", "deployment": "standard", "raw_release": "6.1(1f)"}, "refs": {}},
        {"key": ["Pod", ["Fabric", "east"], 1], "fields": {"name": "Pod 1", "kind": "physical", "mesh": "full"}, "refs": {}}
      ]
    }
  }'
```

Inspect the returned `plan_id`, `digest`, `counts`, and `operations`, then commit with `POST /api/plugins/nautobot-aci-models/plans/{plan_id}/commit/` passing `{"digest": "<sha256>"}`.

## Export Native Intent or Vendor Plans

Request a protected export artifact (`intent-v1`, `apic-plan-v1`, `ndo-plan-v1`, or `nd-plan-v1`):

```shell
curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/exports/" \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"root": ["Fabric", "east"], "format": "apic-plan-v1"}'
```

Download the canonical JSON artifact from `GET /api/plugins/nautobot-aci-models/artifacts/{artifact_id}/` (served with `Cache-Control: private, no-store` and `X-Content-SHA256`).

## Key Operational Workflows

- **Workload Trace:** Navigate to `/plugins/nautobot-aci-models/trace/binding/{uuid}/` to trace VLAN -> Access Path -> Policy Group -> AAEP -> Domain -> EPG -> BD -> VRF -> Gateway Subnets -> L3Outs.
- **Contract Reverse Trace:** Navigate to `/plugins/nautobot-aci-models/trace/contract/{uuid}/` to inspect providers, consumers, inherited EPGs, L4–L7 service graphs, and affected sites.
- **Multi-Site Templates:** Register Fabrics as `Site` records under an `Orchestrator` (NDO 4.4 or Unified ND 4.2.1), configure `SiteConnection` (EVPN) for stretched templates, and export via `ndo-plan-v1` or `nd-plan-v1`.
