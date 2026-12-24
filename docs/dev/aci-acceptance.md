# ACI acceptance, release and research

!!! info "Design record"
    This page was written as the specification for the app, before it was built. It explains why things work the way they do, but some of what it describes is not in 1.0.0. In particular, the review plans, export artifacts, and vendor plan renderers were replaced by [changes](../user/changes.md) that can be deployed. For current behavior, see the [User Guide](../user/app_overview.md) and its [known limitations](../user/app_overview.md#known-limitations).

[Work packages](aci-plan.md) | [Data model](aci-model.md) | [Automation](aci-automation.md)

The following are **required future tests**, not claims about a released app. All fixtures are synthetic and redistributable. Build them in code under `nautobot_aci_models/tests/`, render public examples from the same inputs, and verify that every published example loads on a clean installation. No live equipment in public CI.

## Test catalog

### F0: empty Nautobot

Start with core migrations, stock reference data and an administrator only. No app-specific Constance values, API integrations, optional plugins, device types, roles, tenant, device, VLAN, site, prefix or pre-existing discovery metadata.

1. Install and run `post_upgrade` twice. Expect no external requests, no jobs scheduled, no assigned permissions, no sample fabric and no invented core inventory. Open the Installed Apps home and gear links.
2. As an operator, create the [minimal document](aci-automation.md#native-document-v1) from the UI and independently via REST in a second fresh database. Expect one fabric, one pod, zero controller members and a mapping checklist. Export identical bytes. A policy-only plan works without a device or IPAM link.
3. Complete F1 using planned coordinates, then link real records created through standard core forms. Intent and IDs survive mapping. Remove app data in the test installation after unlinking; all core records survive. Test controller-first read-only onboarding with a synthetic integration and no devices.
4. Re-run with custom statuses, pre-existing metadata and localized device roles. Never look up a role, platform, tenant, location or tag by a hard-coded deployment name. Wrong metadata data type fails with a named corrective action, not a destructive replacement.

### F1: network-centric migration

Use fabric `east`, pod 1, leaf 101 `eth1/7`, static block 100-199, physical domain `phys`, AAEP `servers`, access group `edge`, and one switch/interface selector. Start with tenant `shop`, context `blue`, application `store`, segment `web`, tag 120, regular/immediate attachment, external gateway. No pre-existing policy objects.

- Preview creates exactly one each of tenant, context, BD `bd-web`, application profile, EPG `epg-web`, domain relation and path binding. No gateway, contract or implicit permit. Confirm the exact [target DN and body](aci-automation.md#renderer-contract). Repeat produces zero changes.
- Separately preview enabling routing with `192.0.2.1/24` and `2001:db8:1::1/64`. Require an explicit gateway cutover decision; no automatic external router change. Show two gateway objects retaining host bits. A mapped prefix in a different namespace fails.
- Change tag to 200, remove domain from AAEP, overlap blocks, conflict on native attachment, cross-link a second fabric, remove the last eligible port and delete the referenced BD in independent tests. Each must identify the failing edge and prevent a runnable result.

### F2: application-centric coexistence

Add `west` reusing pod 1, node 101, tenant `shop`, context `blue`, tag 120 and the same IPv4 prefix in a different namespace. Use application `checkout`, EPGs `web`, `api`, `db`; web and API share a BD but have different attachments, DB has a separate BD. Keep F1 intact. Repeat the application recipe in `east` alongside the network-centric segment to prove coexistence.

- `web` consumes `api` TCP/8443, `api` consumes `db` TCP/5432. Expect two contracts, two subjects, two entries and four endpoint bindings, no direct web-to-DB edge. Confirm reverse ports. Swap consumer/provider and assert a material diff.
- Add one explicit common shared service, one excluded endpoint, preferred membership and a `vzAny` relationship. Distinguish explicit policy from inherited policy; reject a private cross-tenant contract without export and import.
- Map a VMM domain and cluster with dynamic pool. Add micro-EPG criteria, then ESGs spanning the two BDs in `blue`. Test IP, EPG and tag selectors, conflicting classification and prohibited cross-VRF subscription. Original network bindings and VLANs remain unchanged.
- Map a Kubernetes namespace and deployment to different EPGs. Show both associations without trying to implement Kubernetes NetworkPolicy. A VMM-Lite network attachment in active use must flag a proposed VLAN change; never modify the external cluster.

### F3: physical paths and VLAN reuse

Use leaves 101/102, tier-2 leaf 111, two spines 201/202, FEX 110 on each of 101/102, a breakout port, a local port-channel and a vPC with different member port numbers. Exercise profile selectors and direct interface configuration separately. Parse each [path example](aci-model.md#t03-t04-fabric-and-paths) and a nested `rspathAtt` relation.

- One generated selector plus its direct configuration resolves once. Two conflicting manual assignments fail. Removing one vPC peer yields incomplete readiness. Cross-pod pairing, attaching an interface from a different device, reversed ranges, a malformed bracket and mismatched LAG fail.
- Two EPGs reusing a tag on different ports of one leaf fail under global scope. With verified port-local support and disjoint domains/pools they pass. Same port reuse still fails. A static assignment cannot consume a dynamic-only block.

### F4: Multi-Pod and extensions

Extend `east` with pod 2, leaves 301/302 and spines 401/402. Use separate internal pools `10.1.0.0/16`, `10.2.0.0/16`, dedicated external pools, two IPN exits per pod, explicit MTU, multicast, underlay routing, DHCP relay and route-reflector intent. Place APIC members across locations. Add remote leaf pair 501/502 logically in pod 1, separate remote pool and location, forwarding mode and resiliency membership.

- The same EPG binds in both pods. One tenant tree; no duplicated VRF or shadow tenant. Remote connectivity does not create pod 3. Reusing node 101 in pod 2 fails even though reusing it in `west` succeeds.
- Flag overlapping reachable TEP ranges, missing transport, incompatible multicast or MTU profile, missing required external pools and an unverified remote model. Never infer supported scale from switch platform alone.
- In a separate two-pod fixture replace IPN with direct spine links, infrastructure L3Out and OSPF. Validate the 5.2(3) introduction gate against the exact target train. Reject a third pod, non-OSPF back-to-back routing or identifying the direct link as a tenant connection. Do not assume simultaneous remote-leaf support.

### F5: Multi-Site with a Multi-Pod member

Register `east` (two pods) and `west` (one pod) as different sites in one orchestrator. Run once as NDO and once as unified Nexus Dashboard against distinct fixture adapters. Reuse tenant `shop` and map it explicitly. Start with an autonomous template on both and no ISN; expect no stretch. Then add verified ISN, per-pod routable TEPs, site identities, speakers and EVPN adjacency.

1. Create schema `commerce`, shared VRF template `routing`, application template `store` depending on `routing`, and a site-local template `west-only`. Add stretched BD and EPG, one site-local BD, one local-only contract and two different path overrides (VID 120 vs 220). Provide eligible blocks at each site.
2. Expect one shared desired definition, two site realizations and distinct local paths, no APIC-level write for an owned object. Different observed VNIDs are not drift. Change the shared subject: show both sites. Change west tag: show only west. Reverse input order: identical plan digest for the same review context.
3. Reject a cycle, unmet prerequisite at one site, incompatible template family, global field override, unreachable EVPN site and duplicate writer. A read-only shadow must never become local intent. Simulate one failed deployment: report one verified and one failed, not aggregate success. Verify detach, transfer of ownership and undeploy are distinct proposals; none runs automatically.

### F6: small, virtual, cloud and historical

- Map physical APICs through a redundancy group, a standalone controller through its device, all-VM members through VMs, and Mini through one physical and two virtual members. Include a standby. Never force a virtual member into a fake hardware model. Gate form factor, count and release together. A lab or missing profile stays unverified.
- Model one stretched pod at two locations and a separate historical dual-fabric DCI. Neither becomes Multi-Site by location count. Legacy Virtual Pod/Virtual Edge on a 6.x target must block with a migration advisory; this restriction is not a ban on virtual APIC.
- Map an on-premises and cloud site, then a cloud-only deployment. Expect zero fabricated physical nodes for cloud. Preserve account/network linkage and region. Unverified provider and legacy operations appear in the support report and produce no vendor commands.

### F7: north-south and service insertion

Create an L2 external attachment and a separate L3Out with two border leaves, addresses per vPC side, a shared secondary, BGP peers, a static default with two next hops, external EPG and route profile. Use separate fixtures for routed port, subinterface, SVI, floating SVI, OSPF, EIGRP and transit. Include IPv6, a public BD subnet and explicit BD-to-L3Out link.

- Classifying `0.0.0.0/0` as external must not set export/import flags. Test route control without classification too. Reject an out-of-profile node, invalid AS, incorrect address family, unsupported protocol combination and missing provider contract in a shared-service plan.
- Insert a two-sided firewall graph on a contract subject, with redirect destination, track policy and failure action. Trace graph to inventory. Reject cycles, cross-context redirection and missing connectors. Model BGW, GOLF, SD-Access and legacy DCI handoffs without pretending to provision peers.
- Add management EPG and node address, DNS, NTP, syslog and firmware-group association. Confirm scope and redaction. Optional BGP, SSoT and service plugin absent vs present must not change native object identity.
- Model tenant multicast independently of IPN multicast and an SR-MPLS handoff without a fictitious Multi-Site association. Bind FCoE host and upstream ports on one eligible leaf. Reject a VSAN outside the domain pool, a competing VSAN on the same BD in the FCoE profile or a proposed FCoE path across the spine.

### F8: reconciliation failures and idempotency

Feed synthetic paginated responses through the real parser. Include one tenant with relations before parents, a repeated page, count changes, HTTP 200 with error object, 403, 429, timeout, malformed JSON, unknown enum, missing reference, expired session, wrong cluster peer and cancelled worker. Compare before and after state, not just job status.

- Two identical complete reads yield zero inventory updates on the second, one provenance set and refreshed last-seen times. A manual field remains. Unauthorized access, error, cancellation or partial page preserves the prior baseline. Two genuine complete misses mark stale, never delete. A new scope restarts the counter.
- Edit a local field after preview: commit returns 409 and changes no records. Race two commits, replay the same request and inject failure at the last write. Confirm one winner, idempotent replay and all-or-nothing rollback. Different users cannot replay each other's plans.
- Test tracking, local adoption, management mask removal, orchestrator conflict and observation retention. Inject sensitive sentinel values in synthetic provider errors and ignored fields; assert absent in DB snapshots, traces, JobLogEntry, UI, API, exports and exceptions. Do not use real secrets.

### F9: community, permissions and scale

Run each user path as anonymous, viewer, operator, administrator and a user restricted to `east`. Cover direct URL, HTMX list, reverse panel, CSV, REST, job, artifact and dashboard. Validate permission revocation between enqueue and execution. No count, filter choice, name, link, source or file may disclose `west` to a restricted user. Cross-root reference attempts cannot escalate access.

- Load synthetic 1- and 20-fabric datasets, 100 nodes per large fabric, 1,000 EPGs and 10,000 bindings per large fabric. Use fixed page size 50. Measure query counts after warm-up using the same user. Dashboard data service <= 12 queries and list data service <= 10, excluding Nautobot chrome, with no more than two extra queries as fabric count grows. Use aggregates, `select_related`, `prefetch_related` and batched resolvers. Test the actual rendered HTMX rows.
- Stream a separate 100,000-binding export in ordered chunks of at most 1,000 rows; measure peak incremental worker memory <= 256 MiB. Split large imports under documented limits; test a rejected oversize request and successful explicit batches. Compare recombined semantic output. Do not confuse performance fixtures with Cisco capacity limits.
- On a documented 4-vCPU, 8-GiB PostgreSQL test runner record 30 warm samples, p95 dashboard and paginated list each <= 2 seconds. Archive query counts, memory, latency, versions and fixture sizes. Do not fail public PRs on shared-runner jitter; use deterministic query assertions in PR CI and the timed check on a controlled release runner.

## UI, authorization and operations

### Permissions and migrations

Use `users.ObjectPermission` with Nautobot's restricted querysets. Seed **unassigned** groups of actions as permission records, never create users or automatically grant access. Restrict by object type and action as follows:

| Permission | Allowed | Not implied |
| --- | --- | --- |
| ACI Models - Read Only (Viewer) | View visible topology, policy, redacted findings and permitted exports | Source settings edits, import, discovery, cross-scope visibility, secret values |
| ACI Models - Operator (Read/Write) | Viewer plus add/change local design objects, preview and commit permitted local changes | Delete, change global settings, bind integrations, adopt authority, execute vendor changes |
| ACI Models - Administrator (Full Access) | View/add/change/delete appropriate app models and administer app operations | Permission to modify core objects, read secrets, bypass ownership or write controllers |

Use separate app permission targets for configuration, source and review operations; never include administrative types in the operator change set. Require native Job run authorization plus action-specific rights. Source test/collect requires source change and root view; adoption requires source change and affected inventory add/change. Settings write requires superuser or explicit app settings change. Do not treat staff status alone as authorization. No direct CRUD writes for observations, plans, audit rows or generated projections. Check root **and** child access on every endpoint; Nautobot does not automatically inherit parent restrictions. Never combine a global grant with a narrower grant expecting the latter to deny access.

Seed statuses for app status-bearing types only. Reuse `Planned`, `Active`, `Decommissioning` or create missing ones without changing existing colors or assignments. Attach all applicable app content types to `Discovered By` and `Managed By Discovery` (select) and `Last Discovered` (datetime). Add select choices `ACI Models: APIC`, `ACI Models: NDO`, `ACI Models: ND` idempotently. Use historical models and the migration DB alias, ensure content types exist on fresh installs, and append only missing associations. On reverse detach only app-owned links; never remove shared rows, user grants or historical data. Test re-entry and later model additions.

### Screens and settings

- Navigation: **Overview**, **Fabrics & Paths**, **Access**, **Tenants & Policy**, **External Networks**, **Multi-Site**, **Services**, **Drift & Plans**, **Settings**. On zero data show the [first-run paths](aci-plan.md#first-run-is-a-product-feature). On populated systems provide root/site/pod/tenant/status/authority filters with saved query parameters. Show planned as well as active designs by default.
- Every count and top-N preview links to the corresponding filtered list with total and CSV. Dashboard: unmapped nodes, invalid bindings, shared-service gaps, stale/untracked objects, template inconsistencies, last successful collection and capability blocks. Trace VLAN -> path -> AAEP -> EPG -> BD -> VRF -> subnet -> L3Out, and reverse trace from contract to affected EPGs and sites.
- Use native UI components, keyboard-accessible labels, focusable errors, visible non-color state, light/dark contrast, correct ACI, AAEP, APIC, BD, EPG, ESG, IP, L3Out, MAC, NDO, TEP, VLAN, vPC and VRF capitalization. Avoid `text-dark` on warning badges. No nested bulk forms; use CSRF-protected POST actions. Escape HTML and protect CSV against spreadsheet formula execution.
- Add optional `TemplateExtension` panels on Controller, Device, Interface, Tenant, VRF, VLAN, Prefix and VM. Use `object_detail_panels`, `body_content_template_path` and `get_obj_from_context()` with model-key fallbacks where supported. On earlier versions use tested equivalent native hooks. Hide empty or unauthorized panels. Assert actual labels and rendered rows with `HX-Request: true`.
- Declare Constance settings via app config and `app_settings.py`: `collection_enabled=false`, `endpoint_sampling=false`, `snapshot_retention_days=30` (1-365), `sample_retention_hours=24` (1-24), `dashboard_page_size=50` (10-100). Source-specific schedule choices `disabled/hourly/daily/weekly`, default disabled, use native `ScheduledJob` and explicit UTC next run. Never put secrets or connection URLs in Constance. Expose test, preview, collect, review and schedule actions with separate authorization. Authenticated settings GET read-only without change permission.
- Register Jobs with explicit `job_kwargs`, idempotent scheduling and one collection lease per source. No change hooks that echo imports back to controllers. Test via `run_job_for_testing`, register using `refresh_job_model_from_job_class(Job, job_cls)`, include `default` and `job_logs` database aliases and reset Constance in tests. Audit who requested, reviewed and applied a change, correlation ID, scope, count and outcome.

## Release gate

1. **Compatibility:** extend `.github/workflows/ci.yml`, not a separate private pipeline. Test Nautobot 3.1.0/Python 3.12, latest supported 3.2 and 3.3 patches and current supported 3.x, using each upstream-supported Python boundary within the package range. Include PostgreSQL and a supported MySQL profile using `invoke.mysql.yml`. Record resolved versions. Validate clean install, N-1 upgrade after first release, backup/restore, app disable/re-enable and uninstall with retained core references. No unsupported matrix cell gets a green badge.
2. **Migrations:** generate in a disposable project database. Compare every core dependency against the oldest supported version and the models/fields actually needed. Do not blindly pin an insufficient baseline. App-only changes depend on the preceding app migration. Test clean and incremental graphs on both backends, duplicate races and reversal of data associations. No external I/O during migration.
3. **Docs as tests:** replace Cookiecutter placeholders, bogus compatibility limits and stale links. Publish zero-to-first-fabric quickstart, core mapping, policy migration, multi-site walkthrough, diagrams and glossary, permissions, API schema/client, examples, troubleshooting by finding code, data retention, backup/upgrade/rollback/uninstall, limitations, adapter development and contribution guide. Include sample JSON, one curl workflow using an environment-supplied token, and a no-controller Python client. Execute examples against an ephemeral install. Run strict docs and internal/external link checks.
4. **Open source:** retain Apache-2.0 notices, include full license text in distributions, document unofficial community status and Cisco trademarks. Verify redistribution rights for dependencies, examples, illustrations and icons. No copied vendor manuals, proprietary payloads or private hostnames. Add public security reporting procedure, supported versions, governance, code of conduct, changelog and reproducible issue templates requesting sanitized reproductions. Fork PR checks run without secrets. Require maintainer review for migrations, new outbound actions, authorization and breaking schema changes.
5. **Compatibility promise:** use SemVer. Add optional fields in minor versions. Deprecate API fields with documented replacement and warnings for at least one minor release before removal in a major. Ship document conversion and rollback guidance before a schema-major change. Maintain a table by release, feature, hardware, topology and adapter with separate model/read/render/apply columns, fixture link, lab validation date and limitations. Label untested combinations unknown.
6. **Packaging:** target `1.0.0` with `docs/admin/release_notes/version_1.0.md` and Towncrier fragments. Run the following in a disposable project checkout, inspect formatter changes and require a clean second pass. Test database must be isolated, never shared. Use the existing container path, not host Poetry, for release packages.

```bash
poetry run invoke autoformat
poetry run invoke ruff
poetry run invoke djlint
poetry run invoke djhtml --check
poetry run invoke pylint
poetry run invoke yamllint
poetry run invoke markdownlint
poetry run invoke check-migrations
poetry run invoke validate-app-config
poetry run invoke build-and-check-docs
poetry run invoke unittest --no-input --coverage
poetry run invoke generate-packages
```

Require passing tests, Pylint 10/10, no missing migrations or docs warnings. Build into an empty distribution directory with container Poetry 2.1.x. Inspect wheel and sdist for migrations, templates, schema, docs, license and absence of secrets. Verify Cloud sdist metadata 2.3 without `License-File`. Install both artifacts independently into blank supported environments and repeat F0/F1. Generate checksums, dependency inventory and release provenance. Publish to PyPI only from an approved tag using trusted publishing; verify published hashes and documentation. Confirm worker and web versions match before enabling schedules. Rehearse disabling collection and restoring the pre-upgrade backup; never imply that uninstall automatically reverses controller configuration.

## Research and extension policy

The following Cisco sources inform design boundaries, not blanket certification. Link rather than republish them. Recheck the target release's model, release notes, platform and validated scale before activating a feature.

| Topic and primary sources | Decision tied to evidence |
| --- | --- |
| [ACI design guide](https://www.cisco.com/c/en/us/td/docs/dcn/whitepapers/cisco-application-centric-infrastructure-design-guide.html), [fabric initialization](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/getting-started/cisco-apic-getting-started-guide-61x/fabric-initialization-61x.html), [node and FEX identity](https://www.cisco.com/c/en/us/td/docs/switches/datacenter/aci/apic/sw/1-x/cli/nx/cfg/b_APIC_NXOS_CLI_User_Guide/b_APIC_NXOS_CLI_User_Guide_chapter_011.html) | Separate pod hierarchy, node functions and physical location. Fabric-wide switch ID vs leaf-local FEX ID. |
| [Migration guide](https://www.cisco.com/c/en/us/td/docs/switches/datacenter/aci/apic/sw/migration_guides/migrating_existing_networks_to_aci.html), [access interfaces](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l2-configuration/cisco-apic-layer-2-networking-configuration-guide-61x/access-interfaces-61x.html), [EPGs](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l2-configuration/cisco-apic-layer-2-networking-configuration-guide-61x/epgs-61x.html) | VLAN-to-EPG-to-BD is a migration pattern. Validate AAEP, direct configuration, selectors and VLAN scope. |
| [Contract guide](https://www.cisco.com/c/en/us/products/collateral/networking/cloud-networking/application-centric-infrastructure/contract-guide.html), [ESG design](https://www.cisco.com/c/en/us/td/docs/dcn/whitepapers/cisco-aci-esg-design-guide.pdf) | Model directional relationships, VRF-wide policy, ESG selectors and migration separately from network attachment. |
| [L3Out design](https://www.cisco.com/c/en/us/solutions/collateral/data-center-virtualization/application-centric-infrastructure/guide-c07-743150.html), [service graphs and PBR](https://www.cisco.com/c/en/us/solutions/collateral/data-center-virtualization/application-centric-infrastructure/white-paper-c11-739971.html) | Separate classification, route exchange, policy and service redirection. |
| [Multi-Pod configuration](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l3-configuration/cisco-apic-layer-3-networking-configuration-guide-61x/multipod-layer3-config-61x.html), [Remote Leaf](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l3-configuration/cisco-apic-layer-3-networking-configuration-guide-61x/remote-leaf-switches-layer3-config-61x.html), [Multi-Pod and older DCI](https://www.cisco.com/c/en/us/solutions/collateral/data-center-virtualization/application-centric-infrastructure/white-paper-c11-737855.html) | Distinguish routed IPN, two-pod back-to-back, remote nodes and historical stretched or dual-fabric designs. |
| [Multi-Site architecture](https://www.cisco.com/c/en/us/solutions/collateral/data-center-virtualization/application-centric-infrastructure/white-paper-c11-739609.html), [NDO 4.4 templates](https://www.cisco.com/c/en/us/td/docs/dcn/ndo/4x/articles-441/nexus-dashboard-orchestrator-aci-templates-overview-and-operations-441.html), [ND 4.2.1 templates](https://www.cisco.com/c/en/us/td/docs/dcn/nd/4x/articles-421/templates-overview-and-operations.html) | Model autonomous vs stretched policy, schema boundaries, deployment dependencies and per-site ownership. |
| [Mini ACI](https://www.cisco.com/c/en/us/td/docs/switches/datacenter/aci/apic/sw/kb/cisco-mini-aci-fabric.html), [Virtual Pod lifecycle](https://www.cisco.com/c/en/us/products/collateral/cloud-systems-management/application-policy-infrastructure-controller-apic/eol-apic-virtual-edge-pod-pb.html), [Cloud Network Controller](https://www.cisco.com/c/en/us/solutions/collateral/data-center-virtualization/application-centric-infrastructure/solution-overview-c22-741802.html) | Distinct controller form factors, retired virtual switching features and cloud sites. |
| [EVPN border gateways](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l3-configuration/cisco-apic-layer-3-networking-configuration-guide-62x/vxlan-layer3-config-62x.html), [SD-Access integration](https://www.cisco.com/c/en/us/td/docs/dcn/ndo/4x/configuration/cisco-nexus-dashboard-orchestrator-configuration-guide-aci-401/ndo-configuration-aci-use-case-aci-sda-integration-40x.html), [verified scale example](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/verified-scalability/cisco-aci-verified-scalability-guide-611.html) | Scope handoffs, generated policy and limits to actual version, hardware and topology. |
| [Kubernetes integration](https://www.cisco.com/c/en/us/td/docs/switches/datacenter/aci/apic/sw/kb/b_Kubernetes_Integration_with_ACI.html), [VMM-Lite](https://www.cisco.com/c/en/us/td/docs/dcn/aci/containers/cno/cno-vmmlite-user-guide.html), [FCoE](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l2-configuration/cisco-apic-layer-2-networking-configuration-guide-61x/fcoe-connections-61x.html) | Model workload and storage attachments without owning external controllers or SANs. |
| [APIC REST and object model](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/all/apic-rest-api-configuration-guide/cisco-apic-rest-api-configuration-guide/m_using_the_rest_api.html), [Layer 3 guide](https://www.cisco.com/c/en/us/td/docs/dcn/aci/apic/6x/l3-configuration/cisco-apic-layer-3-networking-configuration-guide-61x.html) | Validate MO properties, paging and routing features. For NDO/ND record the exact target build's OpenAPI operation IDs and schema digest with each fixture; never rely on a moving latest API reference. |
| [Nautobot app development](https://docs.nautobot.com/projects/core/en/stable/development/apps/), [Nautobot best practices](https://docs.nautobot.com/projects/core/en/stable/development/core/best-practices/) | Use public app APIs and core relationships; check version-specific behavior at the supported floor and ceiling. |

**Adding a use case:** open a public issue with a synthetic topology, expected change, release, hardware class and documentation link. Reproduce the unsupported case as a failing fixture. Decide whether it is a new topology dimension, association, policy or renderer capability. Extend the smallest typed model and migration necessary; add permission, import/export, UI, reverse lookup, compatibility and negative tests. A maintainer verifies documentation and evidence before changing support level. Unknown combinations remain visible and non-deployable rather than silently approximated.
