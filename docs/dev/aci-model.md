# ACI data model and invariants

!!! info "Design record"
    This page was written as the specification for the app, before it was built. It explains why things work the way they do, but some of what it describes is not in 1.0.0. In particular, the review plans, export artifacts, and vendor plan renderers were replaced by [changes](../user/changes.md) that can be deployed. For current behavior, see the [User Guide](../user/app_overview.md) and its [known limitations](../user/app_overview.md#known-limitations).

[Work packages](aci-plan.md) | [Automation](aci-automation.md) | [Acceptance fixtures](aci-acceptance.md)

## Reading the schema

Each backticked `Type(key fields)` below is an app model and its scoped business uniqueness constraint. Field names in parentheses are also stored. A lowercase reference to a named object is a foreign key. `?` means optional, `[]` means a set with no duplicates, `/` separates closed choices. Use an explicit through model when a relationship carries attributes. No comma-separated reference lists. The tables describe the normalized app, not Cisco's entire Management Information Tree (MIT).

- Use Nautobot UUIDs for local references. Keep exact case of controller names. Use nonempty, trimmed, case-sensitive names (255 characters maximum locally); reject control characters, overlength and normalization collisions rather than truncating. Apply narrower Cisco naming and reserved-value rules per object and release at render time. Never use a display name, IP, VLAN, serial or controller URL as a global key.
- Use positive integers for identifiers, 32-bit unsigned range for ASNs and router-policy numbers where applicable, normalized IP interfaces for addresses with masks and strict networks for prefixes. Do not coerce a gateway to a network. Use typed booleans; optional policy parameters default to **inherit** (absent), not false. Preserve explicit `false`, zero where legal, and empty collections. Use UTC timestamps. Canonicalize before model and DRF length validation.
- Every fabric-local row carries a required, indexed `fabric` populated from its root, even where implicit in the key. An orchestrator-local row carries `orchestrator` instead. Compute scope server-side; reject conflicting input and changes of scope. Root records carry `description`, lifecycle `Status` and optional tags. Child rows have description and inherit root lifecycle unless specified. Default new roots to `Planned`. Use `Active` and `Decommissioning` for subsequent transitions; lifecycle is not deployment health.
- Every intent row carries `authority = local / discovered / orchestrated / system`, default `local`. Discovery, orchestration projections and generated system rows are read-only outside dedicated reconciliation services. Distinguish origin from authority: an imported row can later be adopted. Keep external identity and timestamps outside intent. Do not derive ownership from ACI annotation alone.
- Enforce required/unique/check constraints in the database and cross-row checks in one validation service called by model, serializer, forms, bulk import and Jobs. Use short unique index names. For nullable alternatives, enforce exactly one via checks and compute a non-null canonical discriminator/key for uniqueness; do not rely on SQL `NULL` equality or partial indexes on MySQL. Use a SHA-256 digest of canonical JSON key bytes for long/case-sensitive keys, compare original bytes on a digest match and fail on collision. Test case distinctions on both DBs.
- Protect all core and referenced objects with `PROTECT`; cascade only private, payload-free join rows with their owner. Deny reparenting, identity edits and deletion while references exist. Show a dependency list; require explicit reverse-order removals. Never delete core records. A move or vendor rename is a separate migration proposal, never an update to a DN. Bulk writes lock affected roots in stable UUID order and revalidate incident edges before commit.
- **Invalid** (cross-scope, malformed, duplicate, contradictory) rejects the write. **Incomplete** (unlinked draft, absent required child, unknown version) saves with an actionable finding and blocks affected render. **Advisory** (design convention or capacity concern) is visible but does not mutate intent. Preserve invalid remote data as a sanitized observation with a finding, not a partially valid intent row.

```mermaid
flowchart TD
    O[Orchestrator] --> S[Site]
    O --> T[Template]
    T --> P[Placement and site override]
    P --> S
    S --> F[Fabric]
    S --> C[Cloud mapping]
    F --> D[Pod]
    D --> N[Node]
    N --> A[Path]
    F --> X[ACI tenant]
    X --> V[Context / VRF]
    X --> APP[Application profile]
    APP --> E[EPG]
    E --> B[Bridge domain]
    B --> V
    V --> L[L3Out]
    E --> M[Static binding]
    M --> A
    A --> G[Policy group]
    G --> AA[AAEP]
    AA --> H[Domain]
    H --> VP[VLAN pool]
    E --> H
    E --> K[Contract binding]
    K --> Q[Contract / subject / filter]
```

## Core mapping

App records describe ACI configuration or relationships. Core links are optional unless a workflow explicitly needs them. Never make installing another app a migration dependency.

| Nautobot owns | ACI app adds | Resolution and refusal rule |
| --- | --- | --- |
| `dcim.Controller`, `DeviceRedundancyGroup`, `ControllerManagedDeviceGroup`, `extras.ExternalIntegration` and `SecretsGroup` | Fabric cluster role, member number, pod placement, source binding | Resolve `controller_device` **or** `controller_device_redundancy_group`, not both. For an integration-only mapping both may be empty. A mapped managed group must belong to that controller. Do not modify existing device group membership. |
| `dcim.Location`, `Rack`, `Device`, `DeviceType`, `Platform`, `SoftwareVersion`, `Interface`, `Cable` | Node ID, functions, TEP, logical link role, path and selectors | Use Device for switch/appliance, Interface for a real member or LAG and Cable for actual wiring. No fabricated cables, duplicate chassis, or physical interface named after a vPC. Explicit model/PID and serial match narrows candidates; operator confirms. |
| `virtualization.VirtualMachine`, `Cluster`, `VMInterface` | vAPIC membership, VMM domain and workload association | VM is not a DCIM device. A VMM domain can serve multiple clusters. Map by confirmed IDs, never VM display name alone. |
| `tenancy.Tenant` and `TenantGroup` | `AciTenant` policy boundary | Zero or one business tenant per ACI tenant, many ACI tenants per business tenant. Special `common`, `infra`, `mgmt` are fabric-local, not business tenants to auto-create. |
| `ipam.Namespace`, `VRF`, `VRFPrefixAssignment`, `Prefix`, `IPAddress`, `RouteTarget` | ACI context policy, gateway placement, subnet flags, route policy | Map a context to zero or one core VRF. Derive its namespace from that VRF. Check prefix membership and namespace, IP host and mask. One core VRF can back multiple *explicitly* related site contexts. Do not collapse identical CIDRs. |
| `ipam.VLANGroup`, `VLAN` | Pool ranges, allocation mode, wire tag, domain/path scope | The pair group + VID resolves a candidate, not VID alone. Optional VLAN reference must match the tag and configured group. Do not allocate every ID in a block or require a universal VLAN per BD. |
| `cloud.CloudAccount`, `CloudNetwork`, `circuits.Circuit`, `ipam.Service`, load balancer and firewall inventory | Cloud policy mapping, transport reference, service insertion | Use direct core links where supported on the minimum release. Use optional Nautobot Relationships for additional/third-party resources. No ownership of provider credentials, firewall rules or external equipment. |

**Greenfield allocation procedure:** allow literal planned CIDRs, gateway interfaces, VID ranges and port coordinates, not duplicate core inventory catalogs. When the operator selects a core link, compare the intended value and binding scope; return `CORE_MISMATCH` on conflict. Subsequent core changes trigger revalidation on preview and scheduled audit, not a silent copy. Provide explicit remap. For independently overlapping address spaces propose separate namespaces (default suggestion `aci-<fabric-key>-<tenant>-<context>`); one namespace has unique prefixes by network and mask even if VRFs differ. For shared routing, explicitly select the same namespace and VRF. Create prefixes before addresses through native forms; never infer ownership of imported default routes, external prefixes or transit networks.

## T03-T04: fabric and paths

| Model and key | Additional data and rules |
| --- | --- |
| `Fabric(key)` | Immutable lowercase ASCII slug, made from the display name when left out, display name, status (default Active), `controller?` unique when set, managed group?, APIC software version?, raw release?, fabric ID?, infrastructure VLAN?, fabric ASN?, cluster kind `physical/virtual/mini/lab/unknown`, deployment `standard/stretched/legacy`. Numeric fabric ID is not globally unique. |
| `Pod(fabric,number)` | Name, locations[], kind `physical/legacy_virtual`, managed group?, spine/leaf mesh `full/partial`. Derive single vs multi from pod count, not another editable flag. |
| `ControllerMember(fabric,member_id)` | Pod?, active/standby, physical/virtual, Device? or VM?, in-band and out-of-band IP references?. Allow neither for planned members, never both. Check membership against mapped HA group for physical devices. |
| `FabricNode(fabric,node_id)` | Pod, name, leaf/spine, tier `1/2` for leaves only, functions set `border/service/remote/route_reflector/external_rr/evpn_speaker/bgw`, Device? unique, planned serial?, software version?, observed release via observation, TEP?, remote location?. Node numbers are unique **across pods**, not across fabrics. APIC members are not switch nodes. |
| `NodeLink(fabric,endpoint_a,endpoint_b)` | Sorted endpoints `(node,port coordinates)`, role `fabric/tier/remote/back_to_back`, Cable?. No loop, duplicate reverse edge or reused physical termination. Tier-2 connects to tier-1. Exempt explicit cross-pod back-to-back links from within-pod mesh rules. |
| `ProtectionGroup(fabric,group_id)` | Name, ordered pair of different leaf nodes in one pod, optional virtual TEP, explicit/automatic. A leaf cannot belong to two active vPC pairs. Require corresponding placements for remote pairs. |
| `FabricExtender(leaf,fex_id)` | Name, Device?, upstream ports[]. FEX ID may repeat on another leaf. |
| `AccessPath(fabric,path_key)` | Pod, kind `port/pc/vpc/fex`, node or protection group, FEX?, module/port/subport? or bundle policy group. Compute `path_key` from the canonical target DN. PC requires one node, vPC requires a pair, plain port and FEX require coordinates. |
| `PathMember(path,node,fex_id,module,port,subport)` | Interface?, LAG?. Use zero for absent FEX and subport in keys. Check member ownership and device. One port for a physical target; PC members on one node; vPC members on both peers before ready. |

Use `topology/pod-1/paths-101/pathep-[eth1/7]`, `topology/pod-1/paths-101/pathep-[pc-db]`, `topology/pod-1/protpaths-101-102/pathep-[vpc-db]` and `topology/pod-1/paths-101/extpaths-110/pathep-[eth1/7]` as distinct parser fixtures. Retain bracket depth when parsing nested relation DNs. Never split on every slash. A bundle's name is the policy group name, not its observed numeric port-channel ID. Defer the bundle FK to T05; until then T04 parses bundle names without creating ready bundle rows.

## T05-T06: access policy and tenant networking

| Model and key | Additional data and rules |
| --- | --- |
| `VlanPool(fabric,name,allocation)` | `static/dynamic`, VLAN group?. `VlanBlock(pool,first,last)` has allocation `inherit/static/dynamic`, role `external/internal`. Inclusive 1-4094, first <= last, no overlap within one pool. Exclude reserved infrastructure values at readiness. |
| `Domain(fabric,kind,provider,name)` | `physical/vmm/l2_external/l3_external/fc`, provider required only for VMM, pool?, encapsulation type. `AttachableEntityProfile(fabric,name)` (AAEP) has domains[] and infrastructure enablement. Many domains per AAEP, many AAEPs per domain. |
| `InterfacePolicy(fabric,kind,name)` | Discriminated fields: link speed, auto-negotiation and FEC; CDP enabled; LLDP receive/transmit; LACP mode and min/max links; STP guards; MCP enabled; L2 VLAN scope `portGlobal/portLocal`; storm-control unit and thresholds. Reject properties of another kind. |
| `PolicyGroup(fabric,kind,name)` | `access/pc/vpc/breakout/spine`, AAEP?, breakout map?, policies[] unique by kind. Preserve APIC bundle namespace across PC/vPC. LACP only on bundles. |
| `SwitchProfile(fabric,name)` and `SwitchSelector(profile,name)` | `NodeBlock(selector,first,last)` inclusive node ranges. `InterfaceProfile(fabric,name)` linked many-to-many to switch profiles. A selector never implies nodes in another fabric. |
| `PortSelector(interface_profile,name)` and `PortBlock(selector,name)` | Policy group, module/port/subport start and end, FEX?; no inverted coordinate ranges. `DirectPort(node,coordinates)` stores policy group, description, admin state, breakout?, source `explicit/generated`. |
| `AciTenant(fabric,name)` | Business tenant?, IPAM VLAN group?, alias?, kind derived from exact `common/infra/mgmt` else `user`. Special objects can be referenced but not created/deleted by recipe or renderer. |
| `Context(tenant,name)` | VRF?, enforcement `enforced/unenforced`, direction `ingress/egress`, preferred group enabled, BD enforcement?, route targets[], observed VNID and policy tag only in snapshot. Explicitly show unenforced as a risk. |
| `BridgeDomain(tenant,name)` | Context, unicast routing, ARP flooding, unknown unicast `proxy/flood`, L2 multicast and multi-destination flood modes, IP learning, endpoint move detection, MAC?, DHCP relay policies[], multicast enabled. Same-tenant or explicit `common` context. L2-only need not have a gateway. |
| `ApplicationProfile(tenant,name)` and `EndpointGroup(application,name)` | EPG has BD, preferred group membership, intra-EPG isolation, QoS class?, type `standard/micro`, base EPG? for micro. Multiple EPGs may share a BD. Same tenant or supported explicit `common` BD. |
| `GatewaySubnet(owner,address_with_mask)` | Exactly one BD or EPG owner; Prefix?, IPAddress?, scope flags `public/shared` (neither = private), controls `nd/querier/no_default_gateway`, virtual flag. Multiple IPv4/IPv6 subnets allowed. Check membership in the resolved context. Preserve host bits. |
| `EpgDomain(epg,domain)` | Deployment `immediate/lazy`, resolution `pre_provision/immediate/lazy`, optional primary and secondary encapsulation, switching mode. VMM-specific attributes only on VMM domains. |
| `StaticBinding(epg,path)` | Explicit resolving domain, encap VID, optional primary VID and core VLAN, `regular/native/untagged`, deployment immediacy. Domain is evidence for resolution, **not** part of APIC relation identity. |
| `AaepBinding(aaep,epg)` | Domain, encap, mode, deployment. Expand to effective paths for checks, not duplicate static rows. |

**Effective attachment algorithm:** expand selected switches and interface blocks to coordinates, map direct configuration and its generated selectors once, reject conflicting manual assignments. Resolve group -> AAEP -> domain -> pool -> effective block. Intersect with EPG domains; require the selected domain and a compatible static block for explicit static tags. No valid chain = `NO_DOMAIN_PATH`; multiple candidates without a selection = `AMBIGUOUS_DOMAIN`. For VMM dynamic allocation validate a dynamic block but never pick a free VID on the controller's behalf.

Check all leaf members, including both vPC peers. Reject competing EPGs on the same path and tag, or multiple untagged/native mappings on one path. Default `portGlobal` checks reuse across the leaf, not the whole fabric. Permit a reused VLAN for distinct EPGs only on different eligible `portLocal` ports with disjoint domains, distinct pools and the controller profile's additional restrictions. Treat overlaps of different pools reaching the same EPG as a blocking ambiguity until resolved. Re-evaluate dependent bindings on selector, range, AAEP, group, domain or scope changes.

## T08-T09: policy, applications and workloads

| Model and key | Additional data and rules |
| --- | --- |
| `Filter(tenant,name)` and `FilterEntry(filter,name)` | EtherType, IP protocol, source and destination port intervals, ARP opcode, ICMPv4/v6 type, TCP flags, stateful and fragmentation flags. Require 0-65535 ordered ports only on compatible protocols. Wildcard is explicit, not an accidental missing filter. |
| `Contract(tenant,kind,name)` | `standard/taboo/oob`, scope `application/context/tenant/global`, priority?, DSCP?. `Subject(contract,name)` has direction `both/directional`, reverse ports, match criteria and priority. |
| `SubjectFilter(subject,direction,filter)` | `both/in/out`, action `permit/deny`, priority, logging. Disallow both plus directional rows on the same subject. Preserve explicit reverse-port behavior; do not synthesize a second contract. |
| `ContractInterface(tenant,name)` | Source contract, consuming tenants[]. External tenant consumption requires an allowed common contract or explicit export/import interface and compatible scope. A scope value alone does not create reachability. |
| `ContractBinding(target,role,reference)` | One target FK among EPG, ESG, external EPG, management EPG or Context (`vzAny`); one reference FK to contract or interface. `provide/consume/consume_interface/protect/intra`. Taboo uses protect; interface uses consume_interface. Add later target FKs with their owning tasks. |
| `ContractInheritance(epg,source_epg)` | Reject self, cycles and incompatible routing contexts. Trace inheritance, preferred membership and `vzAny` separately from direct bindings. |
| `VmmController(domain,name)` | Vendor, controller?, clusters[], switch type, datacenter identifier, integration?. `WorkloadBinding(epg,vm_interface)` has domain, port group ID? and static/dynamic origin. No hypervisor credentials. |
| `ContainerMapping(fabric,cluster_key,kind,namespace,resource)` | `cluster/namespace/deployment/network_attachment`, explicitly scoped EPG, VMM domain? or AAEP?, orchestrator `kubernetes/openshift`, VLAN?, active-use state. Use empty strings for inapplicable key parts, not wildcards. Track generated port groups and network attachments as references only. Never conflate workload namespace with `ipam.Namespace`. |
| `MicroCriterion(micro_epg,group,sequence)` | Attribute type, comparison, value, group match all/any. Require base EPG and compatible domain; do not conflate micro-EPG with ESG. |
| `SecurityGroup(application,name)` and `SecuritySelector(esg,kind,key)` | ESG references one context, not a BD. Selector `epg/ip_prefix/tag/external_epg/external_prefix` with exactly the typed target, comparison, priority? and inherit-contracts flag. Require same VRF and feature support. Never evaluate controller-supplied regex on the server. |
| `EndpointSample(fabric,epg,mac,path_key)` | Optional bounded operational cache, IPs[], learned source, last seen and expiry. No core IP allocation, no policy authority. Off by default; exclude from intent, samples, change logs and public exports. |

The trace is an explanation of configured relationships, **not** a packet simulator. Show route prerequisites, explicit exclusions, unresolved selectors, direction, inherited policy and service insertion. Report `indeterminate` rather than claiming that an unmodeled hardware rule permits traffic.

## T10: external networks

| Model and key | Additional data and rules |
| --- | --- |
| `L2Out(tenant,name)` | BD, L2 external domain; `L2Attachment(out,node_profile,interface_profile,path)` includes encap, mode, MTU?. Retain profile names, even if two select the same leaf. |
| `L3Out(tenant,name)` | Context, L3 external domain?, purpose `tenant/ipn/remote/isn/b2b/golf`, import/export enforcement flags, protocol set, OSPF area/type?, EIGRP ASN?, BGP policy?. Domain required for tenant handoff. Static routes independent of protocol set. |
| `BdOutside(bd,l3out)` | Advertisement association, route profile?. Require a compatible context or explicit shared-service relation. A public subnet flag alone is not complete routing intent. |
| `LogicalNodeProfile(l3out,name)` and `RoutedNode(profile,node)` | Router ID, use as loopback flag, loopback addresses[]. Border leaf for tenant connectivity; allow supported spine and remote attachments for infrastructure. Validate reuse of router ID on same node/context and conflicting duplicates across peers. |
| `LogicalInterfaceProfile(node_profile,name)` and `RoutedAttachment(profile,path)` | Routed port, subinterface, SVI or floating SVI; tag?, encap scope, MTU, mode, MAC?, BFD policy?, OSPF interface type/cost?, EIGRP policy?. All path members must be selected. Floating uses explicit virtual target/domain instead of physical path; include target in key. |
| `RoutedAddress(attachment,side,address_with_mask)` | Side `single/A/B/virtual`, primary/secondary/link-local, IPAddress?. Per-family primaries per side, distinguish vPC member addresses and shared secondary addressing. Validate tag requirements by attachment type. |
| `BgpPeer(parent,neighbor_prefix)` | One routed node or attachment, remote ASN, local override?, TTL, AFs, BFD, route-control directions, max prefixes?, authentication-required flag only. `StaticRoute(routed_node,prefix)` has preference and tracking; `NextHop(route,address)` has type and preference. Handle discard without fabricated next hop. |
| `ExternalEpg(out,name)` and `ExternalSubnet(external_epg,prefix)` | Exactly one L2Out/L3Out parent. L3 only for subnets: classification, import control, export control, shared route control, shared security, aggregate import/export/shared flags, optional Prefix link. Preserve default routes. |
| `RouteProfile(tenant,name)` and `RouteTerm(profile,sequence)` | Match mode, permit/deny, ordered prefix matches with ge/le, community matches, set metric, preference, tag, communities and AS prepends. `RouteAssignment(target,direction,profile)` targets exactly one L3Out, external EPG, subnet or peer. |
| `SharedService(provider_context,consumer_context,contract)` | Provider subnets[], external EPGs[], direction, explicit leak policy. Validate provider and consumer bindings, permitted scope, shared flags, inter-tenant reference and routing prerequisites independently. |
| `MulticastPolicy(context,family,name)` | ASM/SSM, group ranges, RP addresses, source filters, PIM-enabled L3Outs[], snooping and querier settings per associated BD. Separate from transport multicast. Validate address family, multicast ranges and profile support. |

Do not flatten an external EPG into an application EPG. Classification is not route control. The conservative initial tenant profile permits static only, BGP, OSPF, EIGRP or verified BGP with OSPF underlay. Store other protocol combinations with `UNVERIFIED_FEATURE`; do not render. Do not put BGP/OSPF authentication material in records or export files.

## T11-T14: distributed fabrics and orchestration

| Model and key | Additional data and rules |
| --- | --- |
| `RemoteLocation(fabric,key)` and `ResiliencyGroup(fabric,name)` | Logical parent pod, physical location?, forwarding mode, remote node members; group membership separate from vPC. Validate member eligibility against the selected release. |
| `TepPool(owner,kind,cidr)` and `TepAddress(owner,kind,address)` | Owner pod, remote location or site as appropriate. Distinguish internal, external routable, remote, per-pod unicast, site multicast and EVPN router identities. Prefix?/IPAddress?. Check non-overlap within each communicating routing scope, not across independent fabrics. |
| `Transport(scope,name)` | Fabric scope for IPN, direct spine and remote; orchestrator scope for ISN. Kind, MTU, routing protocol, multicast mode, RP and relay destinations, Circuit? and routing context?. Physical circuits can be shared without merging logical transports. |
| `TransportEnd(transport,node,port,encap)` and `OverlayPeer(transport,local_node,remote_address,af)` | Local IP/mask, peer IP, Interface?, infrastructure L3Out?, ASN, OSPF area?, route-reflector and speaker roles. Validate endpoint fabric membership. ISN references only participating sites. |
| `Orchestrator(key)` and `Site(orchestrator,key)` | Manager `ndo/nd`, version, controller?, integration?. Site records external ID?, numeric site ID?, connectivity enabled, kind `aci/cloud/external`, exactly one Fabric, cloud mapping or external domain. No second active writer for a fabric. Distinguish external UUID, site number, fabric ID and pod ID. |
| `SiteConnection(orchestrator,site_a,site_b)` | Ordered pair, transport?, routing `evpn/ipv4/none`, readiness, source evidence. No implicit full mesh; calculate connectivity for the selected site set. |
| `OrchestratedTenant(orchestrator,key)` and `TenantPlacement(orchestrated_tenant,site)` | Policy name and site-local ACI tenant or cloud mapping. Tenant placement precedes application template placement. |
| `Schema(orchestrator,name)` and `Template(orchestrator,scope_key,name)` | Family `application/tenant_policy/fabric_policy/fabric_resource/monitoring`, application schema and orchestrated tenant required for application only, mode `multi_fabric/autonomous/local`, revision, external ID?. Scope key = schema identity for application, family otherwise. |
| `TemplateDependency(template,requires)` and `Placement(template,site)` | Acyclic prerequisites and subset coverage, desired revision, observed revision and status per site, last result. Never report deployed solely from template existence. |
| `TemplateObject(template,kind,relative_key)` | Canonical vendor-neutral definition using the **same typed field schema** as native records, including parent and named references. Validate per kind and version; do not store arbitrary controller payloads. `SiteOverride(object,site,field)` stores a validated site-scoped value only. |
| `Realization(object,site,local_key)` | Resolve typed local record via the registered kind and scoped key. Role `owned/shadow/reference`, external DN?, deployment revision?. One active owner per site/local key. Projection and its dependencies must be readable together; block orphaning deletes. |
| `CloudSite(orchestrator,key)` and `CloudMapping(cloud_site,region,network_key)` | Provider `aws/azure/gcp/other`, account?, controller?, CloudNetwork?, context reference?, policy references[]. No synthetic pod. Allow cloud-only orchestration. |
| `ExternalDomain(fabric,key)` and `Handoff(fabric,external_domain,name)` | `vxlan_evpn/golf/sda/sr_mpls/legacy_dci/other`, controller?, external identifier, border nodes[], L3Out?, context?, BD?, VNI?, route targets[], external VN/SGT mappings?. Inventory only outside the fabric. For a non-ACI orchestrator site use its external identifier, not a fabricated fabric. |

Application definitions reference other template objects by scoped key, never by the first site's UUID. Project into each site after validating dependencies. Different local VNIDs and security tags are observations, not overrides. A stretched BD explicitly carries `l2_stretch` and `intersite_bum` independently; require stretch before intersite BUM. Autonomous distribution copies definitions but does not join forwarding domains. A site may also be managed without deploying any templates.

## T15: services and fabric operations

| Model and key | Additional data and rules |
| --- | --- |
| `ServiceCluster(tenant,name)` and `ServiceMember(cluster,name)` | Function and deployment mode, managed/unmanaged, physical/virtual, Device? or VM?, Service?; no credentials. `ServiceConnector(cluster,name)` identifies consumer/provider side, BD or L3Out, path/domain and tag. |
| `ServiceGraph(tenant,name)` and `GraphNode(graph,name)` | Function, order, mode `go_to/go_through/redirect/copy`, logical cluster?. `GraphEdge(graph,source,destination)` uses named input/output connectors including consumer and provider terminals. Validate reachability and cycles. |
| `RedirectPolicy(tenant,name)` and `RedirectDestination(policy,address)` | Tracking policy, hashing and failure behavior, next-hop IP, MAC?, health group?, pod?. `GraphBinding(subject,graph,node,side)` maps service connectors and optional redirect policy. Validate context and direction. |
| `VsanBlock(domain,first,last)` and `StorageAttachment(epg,path,vsan)` | FC domain, mode `fc/fcoe`, VLAN for FCoE, F/NP port role, named interface policy and upstream SAN reference. Validate VSAN membership, BD mapping, port role and hardware. Do not infer FC forwarding across spines. |
| `ManagementEpg(tenant,kind,name)` and `ManagementAddress(target,kind,family)` | `mgmt` in-band/out-of-band group, BD where applicable, node or member, address/mask, gateway, IPAddress?, external management prefixes and contract associations. |
| `FabricPolicy(fabric,kind,name)` and `PolicyAssignment(policy,target)` | Typed DNS resolver/search domain, NTP server/timezone, syslog destination/severity, monitoring reference, maintenance window or firmware group. Target fabric/pod/node. `RelayPolicy(tenant,name)` holds DHCP server IP and provider EPG references. Store references only for sensitive AAA, SNMP and authentication dependencies. |

Deliver management, relay and fabric policies as the last T15 substep. Add backward references from earlier models then, not dangling FKs in earlier migrations. Only typed supported inputs participate in rendering. Operational endpoints, faults and health are not long-lived configuration; see [observation retention](aci-automation.md#observation-and-ownership).
