# ACI automation and reconciliation

!!! info "Design record"
    This page was written as the specification for the app, before it was built. It explains why things work the way they do, but some of what it describes is not in 1.0.0. In particular, the review plans, export artifacts, and vendor plan renderers were replaced by [changes](../user/changes.md) that can be deployed. For current behavior, see the [User Guide](../user/app_overview.md) and its [known limitations](../user/app_overview.md#known-limitations).

[Work packages](aci-plan.md) | [Data model](aci-model.md) | [Acceptance fixtures](aci-acceptance.md)

## Public interface

Use `/api/plugins/nautobot-aci-models/` as the REST base. Publish native paginated model endpoints under that base. Use lowercase kebab-case plural nouns (`fabrics/`, `fabric-nodes/`, `bridge-domains/`, `static-bindings/`, `contract-bindings/`, `placements/`), UUID detail URLs and named reverse routes. Explicitly register plurals, including `policies`, `addresses` and `subnets`. Keep native Nautobot authentication, version negotiation, object permissions and serializer validation. Generate OpenAPI descriptions, examples, errors and a route table from the same registry. Test API and browser clients against the documented examples.

- Model endpoints: `GET` list/detail, `POST` create, `PATCH` explicit changes, `DELETE` protected removal. Allow native `PUT` only as validated full replacement. Filter by `q`, root UUID, parent UUID, name, authority and relevant relationship fields; include `pod`, `node_id`, `tenant`, `context`, `bd`, `epg`, `vid`, `site`, `template`, `severity` where applicable. Scope object choices, nested serialization, reverse links, counts, search and exports to the caller.
- Workflow endpoints below are relative to the same base. `POST` JSON only, accept a client `request_id` UUID; return `202` with `job_result_id` and a permission-checked result URL for asynchronous work. Reuse an identical request for the same user, scope and operation; reject reused ID with different input (`409`). Recheck the user's current rights on execution and download. No state changes over `GET`.
- Errors: `400` malformed/invalid, `401` or native login challenge for unauthenticated, `403` forbidden action, `404` absent/invisible object, `409` stale revision or conflicting authority, `413` oversize, `429` busy/rate limit. Native CRUD retains field errors. Workflow failures return `code`, `message`, `record_key?`, `field?`, `remediation`, `request_id`; no traceback, source URL, token, hidden name or raw body.

| Route | Input | Result and side effects |
| --- | --- | --- |
| `POST plans/preview/` | One inline document **or** recipe and arguments, root reference, optional base revision | Validate and diff against Nautobot; store immutable short-lived review result, no inventory writes. |
| `POST plans/{id}/commit/` | Reviewed digest, request ID | Apply only approved local creations/updates transactionally. No deletes, controller requests or core changes. |
| `POST exports/` | Root, optional scoped keys, format `intent-v1/apic-plan-v1/ndo-plan-v1/nd-plan-v1`, optional revision | Resolve dependency closure, require visibility of every dependency, return a protected artifact or blocking findings. |
| `POST sources/{id}/test/` | Request ID only | Authenticate to configured source and return verified identity, version, capabilities and redacted outcome. Does not import. |
| `POST sources/{id}/collect/` | Allowed dataset names, optional tenant/site scope and request ID | Create staged snapshot and drift report. No local intent edits. |
| `POST runs/{id}/adoption-preview/` | Selected record keys and fields, mode `track/adopt` | Produce a reviewed plan. `track` creates discovery-managed rows; `adopt` creates or transitions eligible local rows. Commit through the same digest gate. |
| `GET runs/{id}/`, `GET plans/{id}/`, `GET artifacts/{id}/` | UUID only | Status, scoped counts, paginated findings/operations and authorized download. Use `Cache-Control: private, no-store`; expired data returns `410` to authorized callers. |

## Native document v1

Use JSON as the portable source of truth; publish JSON Schema Draft 2020-12 and validated examples with each release. Schema URI name `nautobot-aci/intent/v1`. No YAML requirement, Python serialization, executable templates or raw passthrough. The following is a **complete minimal design document**, not a controller payload:

```json
{
  "schema": "nautobot-aci/intent/v1",
  "root": ["Fabric", "east"],
  "records": [
    {
      "key": ["Fabric", "east"],
      "fields": {"display_name": "East", "cluster_kind": "unknown", "deployment": "standard"},
      "refs": {}
    },
    {
      "key": ["Pod", ["Fabric", "east"], 1],
      "fields": {"name": "Pod 1", "kind": "physical", "mesh": "full"},
      "refs": {}
    }
  ]
}
```

1. Keys are arrays `[Type, key_part_1, ...]` in the [model table](aci-model.md#reading-the-schema) order; reference parts are nested keys, not concatenated strings. Key data is never repeated in `fields` or `refs`. Other FKs are named `refs` values (a key or sorted array of keys). `fields` uses snake_case, typed scalars, ordered structures and explicit sets. `Fabric` and `Orchestrator` are document roots. For distributed exports provide one document per root with a manifest of root keys, required external keys, dependency order and each content digest. Never use a site's local PK as a portable identity.
2. Record only explicit intent. Absent optional policy values inherit, absent rows never delete. Input is a **merge**: omitted fields preserve existing values; explicit `null` clears a nullable value; arrays replace a complete field. Export the complete modeled state including explicit empty sets. Lifecycle, workflow authority, external IDs, generated defaults, timestamps, local UUIDs and operational data stay outside the document. Export discovered rows only via a deliberate design-copy operation with all generated, shadow and secret attributes removed.
3. Core links use `{"core":"ipam.vrf","alias":"east-blue"}` in `refs`. An optional, separately permissioned mapping file resolves `(core,alias)` to local UUIDs. Persist aliases by root; never export host-specific IDs, endpoints or credentials. Do not drop an unresolved alias; list it as a mapping task. No alias required for literal offline values.
4. Validate strict JSON (UTF-8, no duplicate property names, NaN, extra fields or unknown major versions), max 10 MiB, 10,000 records and nesting 64 per interactive request. Larger inputs split into dependency-closed batches with prior keys referenced; a multi-batch import is **not** atomic across batches. Publish these limits. Enforce schema before reference resolution, then uniqueness, authorization, semantic and capability checks.
5. Canonical bytes: JSON strings in original case, canonical CIDRs, booleans and integers (no floats), sorted field names, compact separators, UTF-8 without BOM or trailing newline. Sort sets by canonical member bytes; preserve order for rules, graph steps and coordinates. Order records by topological layers, then canonical key bytes. Hash with SHA-256. Do not include run timestamps, job IDs or transient state. A download/import/download of unchanged design must be byte-identical even with new database UUIDs.
6. Preview returns `plan_id`, `base_revision`, `input_digest`, `digest`, `expires_at`, `counts`, `operations[]`, `findings[]`. Each operation contains `op`, `key`, `before`, `after`, `depends_on[]`, `target`. Operations are `create/update/noop/blocked`; omitted objects remain untouched. Findings include `severity`, `code`, `key`, `field`, `message`, `remediation`. Hash the canonical input, scope, user, base revision, capability profile, mapping version and ordered operations. Digest identifies reviewed content, not permission to execute.
7. Compute base revision over affected stored records, referenced records, mappings and authority; lock roots (including a unique key reservation for new roots), reload and re-evaluate in a single `transaction.atomic()` on commit. Expire plans after 30 minutes, reject stale or other-user commits, idempotently return a completed result on replay. No remote I/O while locked. Use `validated_save()` and change logging only for actual semantic changes. Roll back the full local batch on any failure. Persist failure status outside the rolled-back transaction.

### Recipes and examples

Recipes compile to normal records, never separate persistent models. Use the same compiler in wizard, job and API. Preview every exact name, reference and permission before commit. Accept explicit names; generate defaults only in the preview. Reject collisions with different definitions; never reinterpret existing objects by naming pattern.

| Recipe | Required input | Deterministic result |
| --- | --- | --- |
| `network_segment` | Fabric, tenant, context, application, segment key, VID, domain, one or more path keys, gateway mode `external/aci`, gateway interfaces for `aci` | Reuse named parents, propose `bd-<segment>` and `epg-<segment>`, one domain relation and one static binding per path. External gateway means L2-only, no new gateway or routing. ACI gateway means routing enabled and explicit subnets. No inferred contract or change to existing enforcement. |
| `application_tiers` | Fabric, tenant, application, context, tiers with explicit BD, domain and attachment list, flow list `(consumer,provider,protocol,destination interval)` | One EPG per tier, share BD only by explicit reference. Generate one filter/entry, contract/subject and provider/consumer pair per distinct flow. Bidirectional subject with reverse ports for the TCP example. No implicit web-to-DB flow or intra-EPG isolation change. |
| `segment_to_esg` | Existing EPGs, target ESGs, selectors, inherited/direct binding decisions | Keep BD, address and port data unchanged. Show overlap, uncovered selectors, contract differences and unsupported mixed mode. Never remove source EPG policy automatically. |
| `place_template` | Orchestrator, tenant placements, schema/application template or non-application family, target sites, dependencies and overrides | Compute site projections and validation per site. Return one ordered orchestration plan, not independent APIC writes. |

Example: assigning VID 120 to `web` on leaf 101 port 7 must produce `fvRsPathAtt` targeting `topology/pod-1/paths-101/pathep-[eth1/7]` with `encap=vlan-120` under `uni/tn-shop/ap-store/epg-epg-web`. `epg-` is both the Cisco relative-name prefix and part of this generated example's object name. Inspect the binding and dependency chain in F1, not just the number of records.

## Controller adapters

Implement pure `decode`, `normalize`, `validate`, `diff` and `render` functions over typed records. Keep HTTP and ORM outside them. Register a profile by vendor, product, release family, exact versions tested, feature, applicable hardware/role, allowed classes/properties, defaults, relation naming, capability level, evidence URL and fixture IDs. Start with APIC 6.1(x) configuration fixtures, compare 6.2(x), NDO 4.4(x) and unified ND 4.2.1 **as separate candidates**, not inferred compatibility. Add older versions through the same process. Don't compare vendor release strings as floats or SemVer.

For each row below capture minimal synthetic positive and negative fixtures and verify class containment, names, relations, configured defaults, supported attributes and cardinality in the version-specific Cisco model. These are starting classes, not permission to import an arbitrary MIT. Store vendor identifiers as data, not URL fragments supplied by users.

| Dataset | APIC classes or resource families | App target |
| --- | --- | --- |
| Inventory | `fabricPod`, `fabricNode`, `fabricNodeIdentP`, `topSystem`, `firmwareRunning`, `fabricLink`, `l1PhysIf`, `fabricPathEp` | Registration vs running node, interface, role, version, links and paths. Never use a discovered unregistered node as an active leaf. |
| Access | `fvnsVlanInstP`, `fvnsEncapBlk`, `physDomP`, `vmmDomP`, `l2extDomP`, `l3extDomP`, `infraRsVlanNs`, `infraAttEntityP`, `infraRsDomP` | Pool, block, domains and AAEP; retain static vs dynamic mode. |
| Ports | `infraNodeP`, `infraLeafS`, `infraNodeBlk`, `infraRsAccPortP`, `infraAccPortP`, `infraHPortS`, `infraPortBlk`, `infraRsAccBaseGrp`, `infraAccPortGrp`, `infraAccBndlGrp`, `infraRsAttEntP`, `infraPortConfig`, `fabricExplicitGEp`, `fabricNodePEp` | Profile and direct configuration, policy/group, vPC pair. Read generated selectors as derived. |
| Tenant | `fvTenant`, `fvCtx`, `fvBD`, `fvRsCtx`, `fvSubnet`, `fvAp`, `fvAEPg`, `fvRsBd`, `fvRsDomAtt`, `fvRsPathAtt`, `infraRsFuncToEpg` | Scoped tenant hierarchy and bindings. Resolve subnet by actual parent. |
| Policy | `vzFilter`, `vzEntry`, `vzBrCP`, `vzSubj`, `vzRsSubjFiltAtt`, `vzInTerm`, `vzOutTerm`, `vzRsFiltAtt`, `fvRsProv`, `fvRsCons`, `vzAny`, `vzTaboo`, `vzCPIf`, `fvESg`, `fvEPSelector` | Preserve direction, target type, inherited vs direct intent and selector type. |
| External | `l2extOut`, `l2extInstP`, `l3extOut`, `l3extRsEctx`, `l3extLNodeP`, `l3extRsNodeL3OutAtt`, `l3extLIfP`, `l3extRsPathL3OutAtt`, `l3extMember`, `l3extIp`, `l3extInstP`, `l3extSubnet`, `fvRsBDToOut` | Out, node, path, member, address, external EPG and subnet flags. |
| Routing | `bgpPeerP`, `bgpAsP`, `ospfExtP`, `eigrpExtP`, `ipRouteP`, `ipNexthopP`, `rtctrlProfile`, `rtctrlCtxP` | Protocol and route policy; exclude all authentication fields. |
| Services and operations | `vnsAbsGraph`, `vnsAbsNode`, `vnsLDevVip`, `vnsSvcRedirectPol`, `vnsRedirectDest`, `faultInst`, `healthInst`, opt-in `fvCEp` | Typed service chain and bounded observations, not a telemetry archive. |
| Distribution | Pod/TEP policies, infra tenant L3Outs, remote leaf and route-reflector policies, site connectivity, schemas, templates, deployment status | Match by source IDs. Resolve infrastructure vs tenant routing separately. Require profile-specific fixtures for each relation before enabling it. |

### Transport rules

- Use only administrator-bound `extras.ExternalIntegration` endpoints and authorized `SecretsGroup` providers. Prefer the selected integration, otherwise the controller's integration; require explicit confirmation if mappings disagree. Resolve controller device or redundancy group and configured peer integrations in priority order. A VM-only setup can use just an integration. No arbitrary URLs in job arguments. Require HTTPS and certificate/hostname verification, explicit trusted CA configuration, no redirects, userinfo, query or fragment; restrict outbound destinations to approved endpoints. Normalize a documented trailing API base once.
- Resolve missing secret associations via `ObjectDoesNotExist` across HTTP(S), REST, Generic with `obj=integration`; consult explicitly associated device/group provider only under the configured credential policy. A provider failure is terminal with a sanitized diagnostic. Never return provider contents, headers, cookies, login payloads, XML or raw responses. Use least-privilege read-only credentials, separate from any future writer. Never persist authentication material.
- APIC: authenticate per supported mechanism, read `/api/class/{class}.json` or `/api/mo/{encoded-dn}.json` using structured filters, detect `imdata.error` even on HTTP 200, end the authenticated session. Start `page=0&page-size=500` with stable DN order where supported. Validate `totalCount`, identity uniqueness, completeness and terminal page. For too-large classes partition by supported subtree and reconcile counts. Reject repeated pages, count drift, unexpected scope, malformed or incomplete results. Never treat access denial as an empty fabric.
- NDO: pin release-specific schemas and operation IDs. Start with documented `/mso/api/v1/sites`, tenant, schema, template, preview and per-site status families. Unified ND uses its own verified OpenAPI paths and authentication, **not** a guessed prefix substitution. Map local site IDs manually once. Validate that the source is the expected cluster on test, every run and failover; stop on mismatch. No credential trial across unaffiliated controllers.
- Default 5 s connect, 30 s read, 15 min wall-clock per source run, 2 retries for idempotent reads only on timeout, 429 or 502/503/504 with bounded backoff and `Retry-After` within deadline. One in-flight collection per source/scope including overlapping scopes; serialize by source. On confirmed HA failover restart the snapshot on the verified peer, never splice pages. Bound responses to 16 MiB per page, 1,000 pages per partition, 100 partitions per run. Return an incomplete diagnostic on limits. Never retry a failed configuration write blindly.

## Observation and ownership

| Resource | Key, state and retention |
| --- | --- |
| `Source` | Root kind plus root UUID, adapter profile, approved integration(s), expected remote identity, enabled datasets, last success and schedule. Unique active source per root/dataset; no competing discoverers. |
| `SyncRun` | UUID, source, initiating user, JobResult, scope, start/end, adapter version, page/object counts, completeness, sanitized error code and last successful baseline. `queued -> collecting -> validating -> complete / partial / failed / cancelled`. |
| `Observation` | Unique `(run,source,class,external_key)`; APIC exact DN, orchestrator native immutable ID plus template-relative path. Store parent key, allowlisted normalized fields, content digest and resolved intent key?. Unknown classes store identity and reason only. |
| `Ownership` | Root, model label, object UUID, source, external key, managed field set and last approved baseline digest. Enforce one writer per field. No generic writable foreign target from user input. |
| `Finding` | Run or local review, scope, typed record key, field, code, severity, sanitized desired/observed values, remediation and resolution state. Index root, severity, code and unresolved status. |
| `ReviewPlan`, `Artifact`, `CoreAlias` | Immutable review metadata and ordered operations, protected export content, alias-to-core mapping with explicit target type. Delete expired plans/artifacts after 24 h; commit window remains 30 min. |

1. Stage by source, dataset and exact parent scope. Validate all required pages, cross-references and permission completeness. Collect parents first, resolve relationships in a second pass. Out-of-order events, unknown classes and unresolved references generate findings. Incomplete runs never replace the last complete baseline or mark records missing. Show stale baseline age.
2. Compare normalized configured properties only. Strip operational state, generated IDs and default-equivalent values only when that release profile proves equivalence. Report `missing_remote`, `untracked_remote`, `changed`, `conflict`, `unknown`, `in_sync` or `unverified`. A new local draft is not a remote deletion. A DN change is two differences until explicitly correlated.
3. For `local`, discovery reports only. For `discovered`, **track** allows refresh of the approved field mask on complete runs; preserve user annotations and unmapped fields. **Adopt** freezes the approved values as local intent and removes the corresponding managed mask. For `orchestrated`, compare manager definition, expected site projection and observed APIC realization separately. `system` and shadow objects are evidence only. Manual handoff requires preview and a new baseline, never a force flag.
4. Never prune missing records. After two complete consecutive misses for the identical scope mark stale and show dependency impact. Reappearance clears stale. Scope changes reset miss counters. An empty first snapshot requires explicit operator confirmation before it becomes the baseline. No automatic wildcard queries against other tenants.
5. Stamp `Discovered By` once on tracked creation, `Managed By Discovery` only for managed fields, `Last Discovered` for successfully matched observations; do not fabricate provenance for offline designs. Preload metadata types, choices and allowed content types once. Use `scoped_fields=[]` for whole-object metadata and the exact field list for scoped ownership; clean up only this source's management metadata on adoption. Batch volatile timestamp updates. Unchanged runs must not create inventory `ObjectChange` rows.
6. Retain the latest complete configuration baseline per scope, purge older snapshots and closed findings after 30 days, expire optional endpoint samples after 24 hours (max 10,000 per fabric, signal truncation). Keep unresolved findings until closed. No endpoint sampling by default. Respect native JobResult and audit retention. Cleanup never changes intent or core data.

## Renderer contract

Native export covers all modeled intent; it is not a promise of vendor deployability. For a vendor plan, build the transitive dependency closure, verify supported release/role/hardware, mapping, ownership, completeness and read permissions, then topologically order **containment and reference dependencies**. Create base objects before relation edges to break mutual references. If prerequisite references still cycle, return the cycle. A blocked dependency blocks the requested plan: no partial runnable output. Export diagnostics separately.

| Target | First supported output after fixture and lab gates | Explicit exclusions |
| --- | --- | --- |
| APIC | Existing verified fabric; named non-system tenant, VRF, BD, subnet, application, standard EPG, existing physical domain and validated path attachment, simple TCP/UDP filter, bidirectional subject, standard contract and direct provider/consumer relations. | Creating access underlay, gateway migration, external routing, shared-service leakage, generated objects, managed templates, destructive changes or unsupported attributes. |
| NDO / ND | Existing verified tenant/schema and pre-associated eligible sites; application template changes for mapped VRF, BD, EPG, filter and contract definitions; validated site-specific attachments. Gate each product independently. | New ISN, site onboarding, cloud translation, ownership transfer, undeploy, template migration or deletion. |
| Other models | Native JSON, documented read API, CSV for lists, planned-vs-observed findings and dependency report. | No invented controller operations or silent degradation to an unsafe default. |

Each vendor artifact contains `schema`, `profile`, `root`, `baseline_digest`, `operations`, `verification` and `warnings`. Operations use a stable key, dependencies, method, relative resource path, allowlisted body, affected sites, before digest and expected normalized result. No hostname, authentication, hidden fields or embedded execution. APIC uses minimal per-MO payloads; never replace an entire tenant. For the F1 example the body fragment is:

```json
{
  "fvRsPathAtt": {
    "attributes": {
      "tDn": "topology/pod-1/paths-101/pathep-[eth1/7]",
      "encap": "vlan-120",
      "mode": "regular",
      "instrImedcy": "immediate"
    }
  }
}
```

APIC operation order: prerequisites and existing access checks -> tenant -> context -> BD and relationship -> subnet -> application -> EPG and BD relationship -> domain -> path. Independently sort filter -> entry -> contract -> subject -> subject-filter -> endpoint bindings. Exclude unchanged operations. For orchestrators, sort template dependencies, then placements, definitions, local overrides, preview and verification. Allow overrides only on per-site paths, domains, encap, subnets where supported and external attachment references. Reject overriding global identity, shared policy or a value absent from the vendor's per-site schema. Validate site reachability and required EVPN connectivity before stretch; do not require ISN for genuinely autonomous copies.

### Controlled deployment gate

T21 is a separate, disabled-by-default release, not part of the read adapters. Require a documented community design review, explicit deployment setting, distinct integration with least-privilege write rights, per-root deploy permission, second approver distinct from author, exact expiring digest and fresh baseline. Begin with one additive canary on an isolated lab fabric. Re-read versions, dependencies, ownership, scope and drift under a per-target lease immediately before execution. Abort on mismatch.

Run ordered operations, verify each by read-back, keep redacted checkpoints, stop on first failure and mark every affected target `verified/failed/unknown/not_started`. A timeout is unknown until reconciled. Never claim cross-controller atomicity. Use vendor preview/status for template changes. Produce a reviewed compensating plan from pre-images, never blanket restore or delete. Rehearse failure, recovery, worker restart, revoked approval and stale lease. No production capability until its compatibility matrix row has passed these tests; destructive operations remain out of scope.
