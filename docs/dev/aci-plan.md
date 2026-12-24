# Cisco ACI Models: implementation plan

!!! info "Design record"
    This page was written as the specification for the app, before it was built. It explains why things work the way they do, but some of what it describes is not in 1.0.0. In particular, the review plans, export artifacts, and vendor plan renderers were replaced by [changes](../user/changes.md) that can be deployed. For current behavior, see the [User Guide](../user/app_overview.md) and its [known limitations](../user/app_overview.md#known-limitations).

**Design baseline: 2026-12-23. Status: implementation handoff, not shipped functionality.**
Start here. Give each implementer one work package, its prerequisite outputs, and the three companion specifications:

1. [Data model and invariants](aci-model.md) defines what to persist, where it belongs and what to reject.
2. [Automation and reconciliation](aci-automation.md) defines how to build, compare, import and export intent without competing writers.
3. [Acceptance and research](aci-acceptance.md) defines the test fabrics, release evidence and Cisco references.

## Product goal

An operator must be able to start with **a newly migrated Nautobot database, this app and no other apps or controllers**, model two independent fabrics with overlapping names and address space, trace a workload from port to policy and external gateway, and hand a validated, deterministic change set to automation. A second operator must be able to onboard existing fabrics without overwriting that intent. Both must see which system controls each object and which sites would change.

The first useful vertical slice is **one physical port, one VLAN, one EPG, one bridge domain, one VRF**. Complete it through the UI, REST, validation and export before scaling out. It is a workflow, **not** a schema constraint. The final acceptance case combines a Multi-Pod fabric, a second fabric, shared and local templates, different local VLANs, an external routed network and an application contract.

### Decisions that govern every task

| Decision | Implementation consequence |
| --- | --- |
| Fabric = one APIC policy domain, not a building, pod, tenant or orchestrator | Standalone is valid. Multi-Pod shares one tenant tree. Multi-Site relates independent trees. Location is inventory, never an identity key. |
| Network-centric and application-centric are composable recipes | No mutually exclusive fabric mode. A tenant can keep migrated VLANs while introducing multiple EPGs per BD, contracts and ESGs. Never infer permit-all. |
| Reuse Nautobot for facts, add ACI-specific intent | Core remains authoritative for hardware, links, IP allocations and business ownership. An ACI name, wire encapsulation, routing context or contract is not a core object ID. |
| Model planned and existing networks | No controller, API key, external plugin or hardware required for offline design. Unresolved external links are visible and block affected deployable output, not draft editing. |
| Local intent, controller observations and orchestrator definitions are distinct | Read-only discovery. No automatic adoption, pruning, renaming, policy relaxation or writes to APIC, Nexus Dashboard or core inventory. Explicit core creation is a separate reviewed operation. |
| Public Apache-2.0 community project | No organization defaults, telemetry, paid service, private repository, private job runner, vendor SDK, lab credential or external data set required for install, documentation, CI or tutorials. Public API and documented extension process are product features. |
| Scope support by evidence | An inventory record is not a compatibility claim. Unknown release, hardware, site mode, property, ownership or dependency means report and block the affected deployment, never discard it. |
| Ship management through a stable API and reviewable artifacts first | Version 1 includes model CRUD, offline planning, controller reads, drift, import and tested renderers. A separately gated phase specifies explicit controller writes. No Celery task automatically pushes on save. |

### Starting point and constraints

The repository contains a Cookiecutter shell: package `nautobot_aci_models`, base URL `nautobot-aci-models`, app declaration, a docs redirect and empty UI router, empty tests, a placeholder test-data command, Docker/Invoke and MkDocs. There are no ACI models, migrations, REST endpoints, templates or jobs to preserve. Retain the app label, URL prefix, docs route and packaging structure. Do not fork Nautobot or create a second project.

| Evidence | Required action |
| --- | --- |
| `pyproject.toml` declares Nautobot `>=3.1.0,<4.0.0`, Python `>=3.10,<3.15`, prerelease `0.1.0a0`. `invoke.yml` selects 3.1.0 / 3.12. | Test the floor and current supported 3.x branches. Respect upstream Python combinations. Do not silently raise the minimum or infer compatibility from a workstation. |
| No pre-existing inventory, organizational vocabulary, credentials, controller access, discovery metadata or permission assignments may be assumed. | Provide zero-state onboarding, synthetic examples and explicit mappings. An optional driver such as `cisco_aci`, PID or version string alone never proves membership or support. Keep APIC and switch software versions distinct. |
| BGP Models, Device Lifecycle Management, Golden Config and SSoT may coexist. | Optional integrations are links/consumers, not mandatory imports. Require redistributable fixtures and lab evidence before claiming adapter compatibility. |
| `docs/admin/compatibility_matrix.md` has an impossible upper bound; release page is `version_1.0.md`; README and guides contain placeholders. | Replace placeholders during implementation. Target first Cloud release `1.0.0` only after the release gate. Intermediate milestones below are not published versions. |

## First run is a product feature

1. Install the published package, enable only `nautobot_aci_models` in `PLUGINS`, run Nautobot `post_upgrade`, restart web/workers/scheduler and assign the unbound permissions described below. No `PLUGINS_CONFIG`, external calls, credentials or sample inventory. Show **Create fabric**, **Import intent**, **Connect read-only controller** and **Try the synthetic lab** with permission-aware explanations. The last action links to a tutorial; it never seeds a live database.
2. **Design offline** needs a unique fabric key, display name and pod number only. Offer pod 1 explicitly. Offer a tenant, VRF, application profile, VLAN range, AAEP, physical domain, leaf node number and port coordinates. Display the proposed dependency tree, reuse/create choices and collisions before committing. Allow policy-only planning without ports. Show outstanding mappings as a checklist, not a blank table or error page.
3. **Link inventory** is optional. At each step offer existing authorized object, create through the native Nautobot form with return link, or leave unmapped. In order: location type with allowed content types and location; manufacturer, device type, platform, role, status, device and interfaces; APIC device/group or VM and controller; namespace, VRF, prefix, VRF association and gateway IP; VLAN group and VLAN. Business tenant mapping is optional and independent. Never create a device type, assign a role or claim an IP by guessing from a DN. See [mapping rules](aci-model.md#core-mapping).
4. **Import an existing deployment into empty Nautobot** starts with an administrator-configured External Integration and Secrets Group. Allow a fabric with no `dcim.Controller` yet. Bind a verified source, preview topology and policy independently, then explicitly import approved app rows as observed inventory. Queue unmatched serials, ports, VLANs and addresses for the same mapping workflow. Never make discovery of core devices a prerequisite.
5. **Automate** using the same preview, validation, permission checks and output schema from REST, UI and Jobs. Offer a downloadable synthetic document and one complete tutorial per scenario in the [test catalog](aci-acceptance.md). No tutorial should require access to someone else's Nautobot.

## Deployment coverage contract

**Model** means editable intent, scoped validation, UI/API and lossless native export. **Read** adds fixture-tested discovery for the stated adapter. **Render** adds reviewable vendor operations for the allowlist in the automation specification. **Inventory** means preserve and show the topology/association and a reason for blocking unsupported operations. No row implies that every combination is Cisco-supported.

| Scenario | Required representation and support | Work / proof |
| --- | --- | --- |
| Single pod, two-tier; multiple independent fabrics | Separate roots, node registrations, APIC members, TEP allocations and access paths. Model/read; render supported tenant policy. | T03-T09, T17; F1, F2 |
| Multi-tier, tier-2 leaves, FEX, breakout, PC and vPC | Tier and uplinks distinct from port attachment. FEX scoped per leaf. Physical connections stay in DCIM. Model/read. | T04-T06; F3 |
| Multi-Pod via inter-pod network (IPN) | One APIC cluster; pod-local spines, pools, underlay, route reflectors and infrastructure L3Outs. Model/read; no IPN device configuration. | T10, T11; F4 |
| Multi-Pod back-to-back | Two pods, direct spine links, infrastructure L3Out, OSPF; not a missing IPN. Version gate. | T11; F4 |
| Remote Leaf, direct forwarding, resiliency groups | Remote location/pool, logical parent pod, redundant paths and group members, not another pod or site. Model/read. | T11; F4 |
| Multiple fabrics under one manager, no stretch | Independent or autonomous templates, no implied ISN, no shared forwarding or merged local identities. Model/read. | T12, T18; F5 |
| Multi-Site, including Multi-Pod within a site | Site membership, inter-site network (ISN), BGP EVPN connectivity, local vs stretched policies, per-site values, shadow objects and deployment status. Model/read; restricted template render. | T11-T13, T18; F5 |
| Physical APIC, virtual APIC, Mini ACI, standby, simulator/single-node lab | Member placement independent of pod topology. Model/read; lab is never production-ready. Mini is not Virtual Pod. | T03, T14; F6 |
| Stretched single fabric, old dual-fabric DCI, Virtual Pod/Virtual Edge | One logical pod across locations vs separate roots with external connectivity. Inventory and migration report; no provisioning legacy topologies. | T14; F6 |
| Hybrid/cloud-only, Cloud Network Controller | Cloud site, region, account, network and policy mappings without fake leafs or APIC pods. Model associations; provider translation inventory-only. | T12, T14; F6 |
| EVPN border gateway, GOLF, SD-Access, external DCI | Explicit external domain and handoff, not an NDO site by inference. Model links and routing intent; remote domain inventory-only. | T10, T14; F7 |
| Virtual workloads, microsegmentation, L4-L7 insertion, transit and shared services | Extend the same access, policy and routing trees; do not invent additional fabric types. Model/read mapped features; unsupported device-specific operations blocked. | T08-T10, T15; F2, F7 |
| Kubernetes, OpenShift Virtualization, storage, tenant multicast and SR-MPLS | Model CNI/EPG and VMM-Lite associations, FC/VSAN attachments, tenant multicast and external handoff independently. Inventory only for Kubernetes resources, SAN switches and WAN peers. | T09, T10, T14, T15; F2, F7 |
| Unrecognized deployment or new release | Preserve source, parent, class, stable identifier and diagnostic only. Add a capability, typed mapping and regression fixture before promotion. | T02, T16; F8 |

## Work packages

Order by prerequisites, not by number. Each row is an independently reviewable outcome. For large rows submit the named substeps left to right as separate changes. Every substep includes its own tests. Shared files have one owner per merge; regenerate unapplied parallel migrations from the current tip before merging. Never renumber a shipped migration.

### M0: make a safe foundation

| ID | Requires | Deliverables in execution order | Exit condition |
| --- | --- | --- | --- |
| T00 | None | Record actual runtime matrix, inspect `nautobot.apps` exports/core constraints on both versions, establish strict docs and empty test baseline. Capture fixture provenance and exact APIC/ND profiles without customer data. | Clean install and app load on both targets. Missing lab evidence disables that profile, not offline development. |
| T01 | T00 | Add app bounds `3.1.0` / `3.9999`, Constance wrapper, settings/home routes, navigation, authenticated empty dashboard, API router and permission helper. Keep docs route. | Anonymous denied; viewer read-only; unauthorized POST 403; gear and home resolve; config schema validates. |
| T02 | T00 | Implement typed record/key codec, normalized field registry, finding codes, capability evidence and deterministic graph sort. No ORM imports in codec. | Unit tests for case, delimiters, bracketed DNs, IPv6, missing references, cycles, unsupported profiles and stable ordering. |
| T03 | T01, T02 | Implement fabric, controller members, pods, node identity and core mapping. Add initial migration then permission/status/metadata migration. Establish common CRUD, restricted queries, API, metadata, zero-state dashboard and fixture pattern here. | F0 begins on empty Nautobot. Two fabric roots reuse pod/node numbers safely. HA and unmapped drafts work. Run fresh install, upgrade and seed twice. |

### M1: deliver a usable network-centric slice

| ID | Requires | Deliverables in execution order | Exit condition |
| --- | --- | --- | --- |
| T04 | T03 | Add node functions, links, vPC protection, FEX and path endpoints. Implement path builder/parser and DCIM interface resolution. | F3 path fixtures round-trip. Cross-pod vPC, wrong device and duplicate active membership fail. |
| T05 | T04 | Add VLAN pools/blocks, domains, AAEPs, policies/groups; then switch and port selectors, direct configuration and effective port resolver. | Resolve both access styles to one path provenance chain; ambiguous ownership blocks output. |
| T06 | T05 | Add tenant, context, BD, application profile, EPG and subnet; then domain, static path and AAEP bindings. Implement core IPAM links and VLAN conflict rules. | F1 can be created with forms and REST. Same VLAN in F2 works; invalid path and namespace rejected. |
| T07 | T06 | Implement native document schema, CoreAlias, ReviewPlan, Artifact and local Finding records; then preview/apply-to-Nautobot service, plan/diff/export jobs and network recipe. Complete first-run wizard, mapping checklist, preview and download UI. | F0 and F1 dry runs have zero writes to inventory. Apply twice, re-export, compare identical bytes. One invalid row rolls back the batch. |

### M2: model policy and external connectivity

| ID | Requires | Deliverables in execution order | Exit condition |
| --- | --- | --- | --- |
| T08 | T07 | Add filters, entries, contracts, subjects, directional attachments and endpoint roles; then common/shared contracts, exceptions, inheritance, preferred group and `vzAny`. Implement application recipe and path-to-contract trace. | F2 shows providers and consumers, reverse direction and isolation. No implied rule or attempt to simulate hardware forwarding. |
| T09 | T08 | Add VMM and container mappings, dynamic domain resolution, micro-EPG criteria, ESGs/selectors, migration preview. | F2 migration keeps original attachments and flags mixed-policy gaps. Dynamic allocations are not invented. |
| T10 | T08 | Add L2Out, L3Out, logical nodes/interfaces, redundant addressing; then protocols, static routes, external EPGs, route-control profiles, BD links, multicast and shared services. Extend contract targets. | F7 distinguishes external classification, route import/export and permitted reachability. IPv4 and IPv6 round-trip. |
| T11 | T10 | Add TEP pools/addresses, remote groups, transport and peering model, IPN, back-to-back, route reflectors, infra connectivity and Multi-Pod checks. | F4 complete; removing a transport edge blocks readiness but leaves the shared tenant tree unchanged. |
| T12 | T03 | Add orchestrator, site identity, schema, tenant mapping, template families, associations, revisions and dependency graph. | F5 autonomous placement works before any stretch. Non-application templates do not require a schema. |
| T13 | T09, T11, T12 | Implement site connectivity, canonical template objects, typed site overrides, projections, shadow state and ownership checks. | F5 renders one common definition, two local variants and a correct ordered dependency list. A failed site cannot report success. |
| T14 | T11, T12 | Add controller form-factor rules, historical and cloud mappings, external domain handoffs including SR-MPLS and case-specific compatibility reports. | F6 and F7 export associations, but no legacy, remote-domain or unsupported provider commands. |
| T15 | T09, T10 | Add logical services, graph, connectors, PBR and optional service inventory relationships; then storage attachments, management, relay and fabric policies. | F7 traces a contract to two connectors and a redirect destination. No copied appliance or secret. |

### M3: reconcile and hand off to automation

| ID | Requires | Deliverables in execution order | Exit condition |
| --- | --- | --- | --- |
| T16 | T07 | Add source/run, observation and ownership records; extend local findings and plan review for drift; then bounded client, staging, diff and field-scoped adoption. Provide offline fixture transport first. | F8 failure, duplicate page, partial snapshot, authorization and repeat-run cases pass without live credentials. |
| T17 | T09, T11, T14, T15, T16 | Add APIC mapping sets in order: topology, access, tenant, security, external, services. Implement allowlisted APIC renderer and independent read-back comparator. | F1-F4 and F7 use sanitized payloads; unsupported features produce explicit findings. No configuration HTTP calls. |
| T18 | T13, T16 | Add NDO and unified ND adapters separately; join by external IDs, compare definitions and per-site realization, implement template renderer. | F5 shows local drift, inherited/shadow state and partial deployments without producing APIC operations for managed objects. |
| T19 | T17, T18 | Finish schedules, scoped dashboard, bulk workflows, detail panels, CSV, operator docs, synthetic data command and performance tests. Exercise an external automation client using only public API and exports. | F1-F9 and UI/security/query budgets pass. A viewer cannot infer a second fabric through metrics, logs or exports. |
| T20 | T19 | Execute compatibility, migration, recovery, docs, lint, package, public contribution and isolated install gates. Publish a per-feature support matrix with evidence and known exclusions. | [Release checklist](aci-acceptance.md#release-gate) passes. No guessed support claims or placeholder release content. |
| T21 | T20 plus explicit change-control authorization | Separate opt-in write-back increment: approval model, lab adapter, canary, verification and recovery drill. | Only [the controlled deployment gate](aci-automation.md#controlled-deployment-gate) can enable a supported operation. Not required for 1.0. |

## Implementation convention for every package

1. Work under `nautobot_aci_models/`. Use `models/{fabric,access,tenant,policy,external,multisite,services,sync}.py`, re-export concrete models in `models/__init__.py`. Introduce modules only with their first user. Keep enumerations in `choices.py`, pure transformations in `intent/`, orchestration in `services/`, vendor-specific I/O in `adapters/`. No `config.py`.
2. For each model implement constraints, `clean()`, display name, natural key, absolute URL, migrations, scoped filters, forms, table, detail and list view, API serializer/viewset/route, search and tests in the same change. Use `nautobot.apps` interfaces, `PrimaryModel`, `NautobotFilterSet`, `NautobotModelForm`, `NautobotUIViewSet`, `NautobotModelViewSet` and native routers. Use `fields = "__all__"` on model forms/filtersets with explicit non-editable fields; explicitly allowlist serializer inputs. Through rows with payloads are first-class resources. Derived results are read-only.
3. Add the corresponding record type, validation codes, fixture, UI trace and export/import round-trip immediately. Extend automated coverage checks so no new class silently disappears from exports or permissions. No undocumented JSON bags, generic remote API passthrough or copy-pasted workflow logic in views.
4. Add a feature-specific test module under `tests/`, synthetic data in `tests/fixtures/`, operator example under `docs/user/`, compatibility changes under `docs/admin/` and a release fragment under `changes/`. Register new pages in `mkdocs.yml`. Use code annotations for documented arguments and returns.
5. Submit the task ID, prerequisites tested, changed model/endpoint inventory, migration dependencies and reversal behavior, sample output, exact commands/results and outstanding **blocked capabilities**. A failing acceptance case is not a completed task. New vendor evidence changes the registry, tests and this contract together.

### Handoff prompt for an individual task

> Implement only the assigned task ID in this plan, including its applicable model rows, public interfaces, migrations, docs and tests. Verify prerequisites exist before editing. If the task is large, deliver each listed substep as a working slice. Do not create forward dependencies: add new optional relations and extend choices in the task that introduces the target model. For a test spanning later tasks, assert the current slice now and add the remaining assertions with those tasks. Use the task's named fixture and at least one failure path. Do not claim a vendor capability from mocked success. Report changed files, compatibility evidence, test output and any blocked capability.
