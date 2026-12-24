# External Interactions

## Read-Only Controller Sources

Discovery sources connect exclusively to administrator-configured Nautobot `extras.ExternalIntegration` endpoints backed by a `SecretsGroup`:

- **Transport Security:** HTTPS with TLS certificate and hostname verification is mandatory; HTTP redirects, embedded credentials, query strings, and fragments are rejected.
- **Bounded Reads:** 5s connect timeout, 30s read timeout, 15-minute run deadline, max 16 MiB per page, 1,000 pages per partition, and 2 transient retries on read-only requests.
- **Secret Hygiene:** Credentials and tokens are resolved on demand across `HTTP(S) -> REST -> Generic` access types and are never persisted in models, findings, logs, or artifacts.

## Nautobot REST API Endpoints

All endpoints are served under `/api/plugins/nautobot-aci-models/`:

| Endpoint | Method | Purpose |
| --- | --- | --- |
| `intent-schema/` | `GET` | Draft 2020-12 JSON Schema for `nautobot-aci/intent/v1`. |
| `plans/preview/` | `POST` | Validate and diff an inline document or recipe with zero inventory writes. |
| `plans/{id}/commit/` | `POST` | Transactionally commit an approved `ReviewPlan` by reviewed SHA-256 digest. |
| `plans/{id}/` | `GET` | Inspect scoped `ReviewPlan` operations and findings (`410` if expired). |
| `exports/` | `POST` | Generate a protected `intent-v1`, `apic-plan-v1`, `ndo-plan-v1`, or `nd-plan-v1` artifact. |
| `artifacts/{id}/` | `GET` | Download protected export artifact (`Cache-Control: private, no-store`, `410` if expired). |
| `sources/{id}/test/` | `POST` | Verify read-only authentication and cluster identity without importing. |
| `sources/{id}/collect/` | `POST` | Stage read-only observations and compute drift (`collection_enabled=True` required). |
| `runs/{id}/` | `GET` | Inspect `SyncRun` status, counts, and summary. |
| `runs/{id}/adoption-preview/` | `POST` | Preview `track` or `adopt` candidates from a completed `SyncRun`. |

Every concrete model is also exposed under lowercase kebab-case plural routes (`fabrics/`, `fabric-nodes/`, `bridge-domains/`, `static-bindings/`, `contract-bindings/`, `placements/`, etc.). Read-only operational resources (`sync-runs/`, `observations/`, `findings/`, `review-plans/`, `artifacts/`, `endpoint-samples/`) reject direct writes.
