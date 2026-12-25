# APIC Field Coverage: Gaps and Plan

**Status: Phases 0 to 5 are done. [Phase 6](#phase-6-features-the-lab-does-not-have) is open.**

The tables under [Gaps](#gaps) describe the app *before* this work. They are kept to explain why each change was made. For what discovery does now, see [What is imported](../user/discovery.md#what-is-imported). For what is still missing, see [Still open](#still-open).

Goal: if an APIC states a value and Nautobot has a place for it, discovery fills it in. A blank field in Nautobot must mean that the value is blank on the APIC, not that the app ignored it.

## Result

Measured against the same lab fabric:

| Measure | Before | Now |
| --- | --- | --- |
| Bridge domains imported | 195 of 304 | 304 |
| EPGs imported | 179 of 239 | 239 |
| Gateway subnets imported | 35 of 82 | 82 |
| Static bindings imported | 6,293 of 9,027 | 9,027 |
| Management addresses | 0 of 4 | 4 |
| Route maps, entries, and peer links | 0 of 83 | 83 |
| Fabric release, ID, and infrastructure VLAN | Blank | Filled |
| Records skipped | 760 | 2, which point to a domain that was deleted on the APIC |
| Changes made by a second, identical run | 0 | 0 |

With **Link and fill** turned on, the same fabric also gave Nautobot 4 devices, 151 interfaces, 4 cables, 153 IP addresses, and 100 prefixes.

## Still open

| Item | Why |
| --- | --- |
| Everything in [Phase 6](#phase-6-features-the-lab-does-not-have): 26 record types and 8 fields | No fabric was available to test them on |
| Standby APICs (`infraSnNode`) | The lab has none |
| Releases 6.1 and 6.2 | Classes a release does not have are skipped and reported, but no live fabric was checked |
| Features marked `0` in the **Lab** columns that are now imported | Tested with made-up objects only |

The exact list is in `adapters/apic_coverage.py`. A test fails if a field or class is neither imported nor in that list, so this cannot go out of date silently.

## Summary

Discovery drops data in five different ways. Each needs a different fix.

| # | Problem | Size | Fix in |
| --- | --- | --- | --- |
| 1 | **Fields never set.** The model has the field, but no code path fills it | 66 of 260 fields and references on the 50 record types discovery builds: 46 ACI fields and 20 links to Nautobot core objects | Phases 1, 3, 5 |
| 2 | **Record types never built.** The model exists, but discovery never creates one | 39 of 89 fabric record types, including `Fabric` itself, management addresses, and route maps | Phases 3, 6 |
| 3 | **Records rejected.** The APIC has the object, but a missing VRF or vPC group stops the import | In the lab, 109 of 304 bridge domains and 2,734 of 9,027 static bindings | Phase 2 |
| 4 | **Core objects never touched.** No device, interface, cable, IP address, prefix, VLAN, VRF, or software version is created, updated, or linked | All of them | Phase 5 |
| 5 | **Settings with no field.** The APIC states it, but no model can hold it | About 20 settings worth adding | Phase 4 |

There is also one **accuracy defect**: when a setting is *removed* on the APIC, Nautobot keeps the old value and reports no drift. See [stale values](#stale-values-after-a-removal).

## How this was measured

1. **Schema against code.** Every field and reference in `RECORD_SCHEMAS` was compared with what `build_apic_records()` can set.
2. **Replay of a real snapshot.** A stored read of a lab APIC 6.0(9d), with 14,055 objects, went through the real record builder with instrumented attributes. This shows exactly which attributes are read and which are ignored.
3. **Live class check.** The app's own read-only client asked the same APIC for one small page of 215 classes. This shows which classes the release accepts and which have objects.

Limits of the evidence:

- **Lab** columns give the number of objects in that one fabric. `0` means the APIC accepted the class but had no objects. Those mappings come from Cisco's object model and need made-up fixtures, and later a real fabric, before anyone relies on them.
- The lab has no VMM domains, FEX, ESGs, service graphs, multicast, remote leaves, or OSPF or EIGRP L3Outs.
- Releases 6.1 and 6.2 were not checked.

## Gaps

### Data that is collected and then ignored

These classes are already read on every run. No new APIC requests are needed.

| Class | Lab | What is lost | Where it belongs |
| --- | --- | --- | --- |
| `topSystem` | 4 | Out-of-band and in-band addresses and gateways, fabric ID, TEP pool, controller release, remote leaf flag | `Fabric`, `ManagementAddress`, `TepPool`, `FabricNode.functions` |
| `firmwareRunning` | 3 | Running switch release | `FabricNode.software_version`, `Device.software_version` |
| `fabricNode` | 4 | Model, vendor, release, and state are not read | Core `Device` |
| `fabricNodeIdentP` | 3 | Description. Discovery always writes an empty one | `FabricNode.description` |
| `l1PhysIf` | 142 | Admin state, MTU, description, speed, breakout, usage | Core `Interface`, `PathMember.description` |
| `fabricPathEp` | 150 | Port description | `AccessPath.description` |
| `fabricLink` | 8 | Links to APICs. A `NodeLink` can only join two switches | Core `Cable` |
| `infraRsFuncToEpg` | 1 | EPGs bound through an AAEP, and the infrastructure VLAN | `AaepBinding`, `Fabric.infra_vlan` |
| `infraPortConfig` | 0 | Direct port configuration | `DirectPort` |
| `rtctrlProfile`, `rtctrlCtxP` | 9, 18 | Route maps and their entries | `RouteProfile`, `RouteTerm` |
| `bgpAsP` under `uni/fabric` | 0 | Fabric BGP AS number | `Fabric.fabric_asn` |
| `vnsAbsGraph` and the rest of the `services` dataset | 0 | Everything. Turning the dataset on stores observations but builds no records | Service graph models |
| `fabricSetupP`, `bgpRRNodePEp`, and the rest of the `distribution` dataset | 1, 0 | Everything, as above | `TepPool`, `FabricNode.functions` |

### Fields that are never set

These fields exist today. **Class.attribute** is the source.

| Field | Source | Collected now? | Notes |
| --- | --- | --- | --- |
| `BridgeDomain.l2_multicast_flood` | `fvBD.unkMcastAct` | Yes | Always shows the default. APIC calls this setting *L3 Unknown Multicast Flooding*, so check the field's label and choices first |
| `BridgeDomain.relay_policies` | `fvRsBDToRelayP`, `dhcpLbl` | No | Needs `RelayPolicy` records |
| `Context.route_targets` | `bgpRtTargetP`, `bgpRtTarget` | No | Keep import and export apart |
| `EndpointGroup.epg_type` | `fvAEPg.isAttrBasedEPg` | Yes | Only useful once micro-segmented EPGs are imported |
| `EpgDomain.primary_encap`, `.secondary_encap` | `fvRsDomAtt.primaryEncap`, `.encap` | Yes | `unknown` means unset |
| `EpgDomain.switching_mode` | `fvRsDomAtt.switchingMode` | Yes | **Set it for VMM domains only.** APIC reports `native` for physical domains too, and the model rejects that. A plain mapping would make every EPG domain fail |
| `FilterEntry.icmp_type` | `vzEntry.icmpv4T`, `.icmpv6T` | Yes | Two attributes, one field. Choose by `etherT` and `prot` |
| `Subject.match_criteria` | `vzSubj.provMatchT`, `.consMatchT` | Yes | Two attributes, one field. See [decision 7](#decisions) |
| `SubjectFilter.priority` | `vzRsSubjFiltAtt.priorityOverride` | Yes | `default` means unset |
| `Contract.priority`, `.dscp` for out-of-band contracts | `vzOOBBrCP.prio`, `.targetDscp` | Yes | Already set for standard contracts |
| `ContractInterface.consuming_tenants` | Tenants that own an `fvRsConsIf` | Yes | Derived |
| `SecuritySelector.external_epg` | External EPG selector | No | The class name tried was rejected by 6.0(9d). Find the right one first |
| `PolicyGroup.breakout_map` | `infraBrkoutPortGrp.brkoutMap` | No | Lab: 3 |
| `PortSelector.fex` | `infraRsAccBaseGrp.fexId` | Yes | APIC reports `101` on **every** selector. Set it only when `tDn` points to a FEX profile |
| `FabricExtender.description`, `.upstream_ports` | `eqptExtCh`, FEX uplink relations | No | |
| `FabricNode.remote_location` | `topSystem.remoteNode`, remote location policies | Partly | Needs `RemoteLocation` records |
| `PathMember.description` | `l1PhysIf.descr` | Yes | |
| `RoutedAddress.description` | `l3extMember.descr`, `l3extIp.descr` | Yes | |
| `NextHop.description` | `ipNexthopP.descr` | Yes | |
| `RoutedAttachment.domain`, `.virtual_target` | `l3extVirtualLIfP` | No | Floating SVI |
| `RoutedAttachment.ospf_if_type`, `.ospf_cost` | `ospfIfP`, `ospfRsIfPol`, `ospfIfPol` | No | |
| `RoutedAttachment.eigrp_policy`, `.bfd_policy` | `eigrpRsIfPol`, `bfdRsIfPol` | No | |
| `L3Out.bgp_policy` | `bgpRsBgpNodeCtxPol`, through `bgpProtP` | No | Lab: 1. Set on the node profile in APIC, so it can differ within one L3Out |
| `BgpPeer.max_prefixes` | `bgpRsPeerPfxPol`, `bgpPeerPfxPol` | No | Lab: 112, all on the default policy |
| `BgpPeer.route_control_directions` | `bgpRsPeerToProfile.direction` | No | Lab: 56 |
| `BdOutside.route_profile` | `fvRsBDToProfile` | No | |
| `StaticRoute.track_policy` | `ipRsRouteTrack` | No | |

The APIC does not state the other 14, so they stay blank:

- **No description on the APIC object:** `Pod`, `ControllerMember`, `NodeLink`, `ProtectionGroup`, `Domain`, `EpgDomain`, `SubjectFilter`, `ContractBinding`, `BdOutside`, `RoutedNode`.
- **Not stated:** `Pod.mesh`, `EndpointGroup.base_epg`, and `SecuritySelector.priority`. `BgpPeer.auth_required`, because APIC never returns passwords.

### Values that are assumed instead of read

| Field | Today | Should be |
| --- | --- | --- |
| `L3Out.purpose` | Always `tenant`, even in tenant `infra` | From `fvFabricExtConnP` and `l3extInfraNodeP` when they apply |
| `Domain.encap_type` | Always `vlan` | From `vmmDomP.encapMode`, and `vsan` for Fibre Channel domains |
| `ControllerMember.role` | Always `active` | `infraWiNode` for active members, `infraSnNode` for standby |
| `InterfacePolicy.storm_rate` | Reads only the rate for all traffic. A policy that limits only broadcast shows 100 percent | Read `isUcMcBcStormPktCfgValid`, then the broadcast, multicast, and unicast rates |
| `FabricNode.functions` | Only `remote` | Also `border`, for nodes used by an L3Out, and `route_reflector`, from `bgpRRNodePEp` |
| `Source.last_verified_version` | The release of whichever node APIC lists first. In the lab it shows a **switch** release | The release of a `topSystem` whose role is `controller` |

`BgpPeer.address_families` is taken from the neighbor address, and that is correct. An earlier version of this page suggested `bgpPeerP.addrTCtrl`, but that attribute chooses unicast or multicast, not IPv4 or IPv6.

### Record types that are never built

| Area | Record types | Main classes | Lab |
| --- | --- | --- | --- |
| Fabric | `Fabric` | `topSystem`, `fabricNode`, `infraRsFuncToEpg`, `bgpAsP` | Data present |
| Management | `ManagementEpg`, `ManagementAddress` | `mgmtOoB`, `mgmtInB`, `mgmtRsOoBStNode`, `mgmtRsInBStNode`, `mgmtInstP` | 1 EPG, 4 addresses |
| Route maps | `RouteProfile`, `RouteTerm`, `RouteAssignment` | `rtctrlProfile`, `rtctrlCtxP`, `rtctrlSubjP`, `rtctrlMatchRtDest`, `rtctrlScope`, `rtctrlAttrP` and its set actions, `bgpRsPeerToProfile`, `l3extRsInstPToProfile`, `l3extRsSubnetToProfile` | 9 maps, 18 entries, 9 prefixes, 56 peer links |
| Ports | `AaepBinding`, `DirectPort` | `infraRsFuncToEpg`, `infraPortConfig`, `fabricRsOosPath` | 1, 0 |
| Fabric policies | `FabricPolicy`, `PolicyAssignment` | `datetimePol`, `datetimeNtpProv`, `dnsProfile`, `dnsProv`, `syslogGroup`, `firmwareFwP`, `maintMaintP`, `fabricPodPGrp`, `fabricPodS` | 2 NTP servers, 2 firmware and 2 maintenance policies |
| TEP pools | `TepPool`, `TepAddress` | `fabricSetupP`, `fabricExtRoutablePodSubnet` | 1 pool |
| Policy | `ContractInheritance`, `RelayPolicy`, `MicroCriterion`, `SharedService` | `fvRsSecInherited`, `dhcpRelayP`, `dhcpRsProv`, `fvCrtrn` | 0, apart from 1 default relay policy |
| L2Out | `L2Attachment` | `l2extLNodeP`, `l2extLIfP`, `l2extRsPathL2OutAtt` | 0 |
| Multicast | `MulticastPolicy` | `pimCtxP`, `pimStaticRPEntryPol`, `igmpSnoopPol`, `fvRsIgmpsn` | 3 snooping policies |
| Services | 10 service graph and redirect types | `vnsLDevVip`, `vnsCDev`, `vnsLIf`, `vnsAbsGraph`, `vnsAbsNode`, `vnsLDevCtx`, `vnsSvcRedirectPol`, `vnsRedirectDest`, `vzRsSubjGraphAtt` | 0 |
| Virtual and storage | `VmmController`, `WorkloadBinding`, `ContainerMapping`, `VsanBlock`, `StorageAttachment` | `vmmCtrlrP`, `compVNic`, `fvnsVsanEncapBlk`, `fvRsFcPathAtt` | 0 |
| Distributed fabrics | `RemoteLocation`, `ResiliencyGroup`, `Transport`, `TransportEnd`, `OverlayPeer`, `ExternalDomain`, `Handoff` | Infra L3Outs, `fabricExtSetupP`, `fvFabricExtConnP` | 1 connection policy |

Two effects of the missing `Fabric` record:

- The user guide says "Leave it empty: the job fills in the rest", which was not true.
- `Fabric.raw_release` stays blank, so release-dependent design checks have nothing to work with.

### Records that are rejected

The lab run skipped 760 records and 2,295 more bindings that use unpaired vPC paths.

| Cause | Records lost in the lab |
| --- | --- |
| The bridge domain's VRF does not exist | 109 bridge domains, and through them 60 EPGs, 47 subnets, and most of the 399 dependent bindings |
| Two leaves use vPC paths but have no protection group | 2,295 static bindings on 6 leaf pairs |
| Two EPGs are untagged on one port | 40 static bindings |
| The L3Out's VRF or domain does not exist | 3 L3Outs and everything below them |
| The EPG's domain does not exist | 2 EPG domains |

The APIC accepts all of these. It raises faults on them, but the settings are real, and people need to find them. The app already makes the same allowance for a static binding without a domain ([decision 8](arch_decision.md#8-discovery-creates-records-it-owns-and-invents-nothing)).

### Nautobot core objects

**Discovery did not populate any core object**, and did not link to existing ones either. Discovered records are read-only in the forms, so a person cannot add the link by hand without first [taking the record over](../user/discovery.md#take-over-a-discovered-record).

| Core object | APIC source | Lab |
| --- | --- | --- |
| `Device` for switches and APICs: name, serial, model, vendor, release, status | `fabricNode`, `eqptCh` | 4 |
| Supervisors, line cards, power supplies, fans | `eqptSupC`, `eqptLC`, `eqptPsu`, `eqptFt` | 3, 3, 8, 14 |
| `SoftwareVersion` | `firmwareRunning`, `firmwareCtrlrRunning` | 3, 1 |
| `Interface`: enabled, MTU, description, type, MAC address | `l1PhysIf`, `ethpmPhysIf`, `mgmtMgmtIf`, `cnwPhysIf` | 142, 142, 3, 4 |
| Optics: type, vendor, part, serial | `ethpmFcot` | 142, including empty cages |
| LAG and its members | `pcAggrIf`, `pcRsMbrIfs` | 2, 2 |
| `Cable` | `fabricLink`, `lldpAdjEp` | 8, 8 |
| `IPAddress` | `mgmtRsOoBStNode`, `fvSubnet`, `l3extMember`, `l3extIp`, TEP addresses | 4, 82, 152, 152 |
| `Prefix` | `fvSubnet`, `fabricSetupP`, L3Out networks | 82, 1 |
| `VRF`, `RouteTarget` | `fvCtx`, `bgpRtTarget` | 43, 0 |
| `VLANGroup`, `VLAN` | `fvnsVlanInstP`, and VLANs that bindings use | 4, 174 |

### Settings with no field

Add a field only when the value differs between objects, or explains how traffic behaves.

| Model | New field | Source | Lab |
| --- | --- | --- | --- |
| `ExternalEpg` | QoS class, preferred group member, DSCP | `l3extInstP.prio`, `.prefGrMemb`, `.targetDscp` | 25 of 27 have a QoS class |
| `BridgeDomain` | Host routes, limit IP learning to subnets, ARP multicast drop, IPv6 multicast, virtual MAC | `fvBD.hostBasedRouting`, `.limitIpLearnToSubnets`, `.mcastARPDrop`, `.ipv6McastAllow`, `.vmac` | 22 advertise host routes |
| `EndpointGroup` | Shutdown, flood in encapsulation | `fvAEPg.shutdown`, `.floodOnEncap` | All default |
| `GatewaySubnet` | Preferred, IP data-plane learning | `fvSubnet.preferred`, `.ipDPLearning` | All default |
| `Context` | IP data-plane learning | `fvCtx.ipDataPlaneLearning` | All default |
| `BgpPeer` | Controls such as send-community, allowed own-AS count, weight, enabled | `bgpPeerP.ctrl`, `.allowedSelfAsCnt`, `.weight`, `.adminSt` | 112 send communities |
| `InterfacePolicy` | LACP controls, separate storm-control rates and action | `lacpLagPol.ctrl`, `stormctrlIfPol` | 2 LACP variants |
| `Subject` | DSCP | `vzSubj.targetDscp` | All default |

`nameAlias` is read for tenants only, although 57 of the collected classes have it. It fits one shared `alias` field on the base model.

**Generated identifiers:** the VRF and bridge domain VNIDs (`scope`, `seg`) and the policy tag (`pcTag`) are removed before anything is stored. They matter when troubleshooting with switch commands. They are not design data, so they need separate, read-only fields. See [decision 6](#decisions).

### Stale values after a removal

`build_apic_records()` leaves out a reference when the APIC relation is gone. `compare_record()` checks only what the record contains, so the difference is never seen, and the old value stays. This was confirmed by removing relations from a small snapshot:

| Removed on the APIC | Nautobot keeps | Reported as drift? |
| --- | --- | --- |
| AAEP from a policy group | `PolicyGroup.aaep` | No |
| Policy group from a port selector | `PortSelector.policy_group` | No |
| VLAN pool from a domain | `Domain.vlan_pool` | No |
| L3 domain from an L3Out | `L3Out.domain` | No |
| OSPF from an L3Out | `L3Out.ospf_area`, `.ospf_area_type`. EIGRP and `.eigrp_asn` work the same way | Only `protocols` changes |

The same pattern applies to `FabricNode.tep`, `ProtectionGroup.virtual_tep`, and `AccessPath.policy_group`. A wrong value is worse than a blank one, so this comes first.

## Plan

Phases 0 to 5 are done, except for the items under [Still open](#still-open).

Sizes are relative: S is a few lines and a test, M is one module, L is several modules or a migration.

### Phase 0: Make it safe to add fields

Do this first. Without it, the later phases cause false drift, false history, or failed runs.

| Task | Why | Size |
| --- | --- | --- |
| 0.1 Set every reference and optional field a `read_` method owns, using `None` when the APIC has no value | Fixes the stale values. Do it only when the dataset that carries the relation was read, or a partial read would clear good data | M |
| 0.2 Add a coverage list and a test. Every schema field must be marked *mapped*, *planned*, or *not on the APIC*, and every collected class *used* or *evidence only* | A field can no longer be forgotten silently. This page's tables become the first version of the list | M |
| 0.3 Refresh `Ownership.managed_fields` and the `Managed By Discovery` metadata when a record gains fields | Both are written only when a record is first tracked, so upgraded records would not list the new fields as managed | S |
| 0.4 Store the class list in each collection run, and compare history only for classes that both runs read | `record_snapshot_events()` compares dataset names. A class added to a dataset would log every one of its objects as newly created | S |
| 0.5 Allow a class to be marked optional. If the APIC rejects it, add a finding, continue, and mark nothing stale | Today one unknown class fails the whole run. 3 of the candidate names were rejected by 6.0(9d) | M |
| 0.6 Let a mapping in `APIC_ATTRIBUTE_MAPS` be read-only | The same map builds deployments. A new entry would be sent to the APIC and added to the deployment safety check | S |
| 0.7 Skip and report record types the user cannot write, instead of refusing the run | `_require_permissions()` stops everything when one permission is missing. A new record type would break existing schedules that use custom permissions | S |

For every new field, add the APIC's default to `APIC_DEFAULTS` or `unset`. Otherwise each local record with a blank value starts to report drift.

### Phase 1: Fill fields from data that is already read

No migration and no new requests.

| Task | Fields | Size |
| --- | --- | --- |
| 1.1 Descriptions | `FabricNode`, `AccessPath`, `PathMember`, `RoutedAddress`, `NextHop` | S |
| 1.2 Policy | `FilterEntry.icmp_type`, `Subject.match_criteria`, `SubjectFilter.priority`, out-of-band contract priority and DSCP, `ContractInterface.consuming_tenants` | S |
| 1.3 Bridge domain and EPG domain | `l2_multicast_flood`, `primary_encap`, `secondary_encap`, and `switching_mode` for VMM domains only | S |
| 1.4 Replace assumed values | The [table above](#values-that-are-assumed-instead-of-read), apart from the two rows that need new classes: standby APICs and L3Out purpose | M |
| 1.5 Fabric facts | `raw_release`, `fabric_id`, `infra_vlan`, `fabric_asn`. See [decision 4](#decisions) | M |
| 1.6 Show the controller's release after a connection test | `Source.last_verified_version` | S |

### Phase 2: Keep records the APIC accepts

| Task | Change | Size |
| --- | --- | --- |
| 2.1 Bridge domain or L3Out without a VRF | Allow an empty `context` on **discovered** records only, as `StaticBinding.domain` does. Local designs still require one. Keep the finding. Check code that follows `bridge_domain.context`, such as gateway subnets, contract inheritance, and copying an application | L |
| 2.2 L3Out without a domain | Allow it on discovered records | S |
| 2.3 vPC path without a protection group | Store the two leaves on `AccessPath`, and leave `protection_group` empty. The path name states both leaves, so nothing is invented. Keep the `MISSING_PROTECTION_GROUP` finding | L |
| 2.4 Two untagged EPGs on one port | Report a finding on discovered records instead of rejecting them | S |

In the lab, this could raise imported static bindings from 6,293 to as many as 9,027. Other rules may still reject a few.

### Phase 3: Build missing records that already have a model

| Task | Record types | Watch for | Size |
| --- | --- | --- | --- |
| 3.1 Management | `ManagementEpg`, `ManagementAddress`, out-of-band contract bindings | Use the static address with its gateway first, then `topSystem`. `0.0.0.0` and `::` mean unset | M |
| 3.2 Route maps | `RouteProfile`, `RouteTerm`, `RouteAssignment`, then `BgpPeer.route_control_directions` | APIC order starts at `0`, but `RouteTerm.sequence` must be at least 1. Half of the lab's entries use 0. Two entries may also share an order. L3Out-level maps with the same name collide under the current key. See [decision 5](#decisions) | L |
| 3.3 AAEP bindings and direct ports | `AaepBinding`, `DirectPort` | `AaepBinding.domain` is required, and the APIC does not state it. Infer it as for static bindings, and allow blank | M |
| 3.4 TEP pools and fabric policies | `TepPool`, `FabricPolicy`, `PolicyAssignment` | Never store SNMP communities or other secrets | M |
| 3.5 Breakout policy groups | `PolicyGroup` of kind `breakout` | | S |
| 3.6 Routing policies on interfaces and peers | The OSPF, EIGRP, BFD, prefix limit, and tracking fields listed above | Treat a blank policy name as "default", as policy groups do | M |

### Phase 4: Add fields for settings with no home

One migration that depends only on this app's previous migration. Add the fields under [settings with no field](#settings-with-no-field), then follow [Add a field to a model](extending.md#add-a-field-to-a-model). For models the app can deploy, decide per field whether it is writable or read-only (task 0.6). Size: L.

### Phase 5: Link and fill Nautobot core objects

This changes a design rule: until now, discovery never wrote to core inventory. It therefore needed [decision 1](#decisions), and a setting on each discovery source:

| Setting | What it does |
| --- | --- |
| **Off** (default for existing sources) | Core objects are not read or changed |
| **Link** | Finds existing core objects and fills in the 20 links. Creates and changes nothing in core |
| **Link and fill** | Also creates missing objects, and fills blank fields on linked ones |

Order of work:

| Task | Match rule | Size |
| --- | --- | --- |
| 5.1 Devices | Exact serial, and only one match. Never by name alone | M |
| 5.2 Interfaces and LAGs | The matched device, plus the normalized name (`eth1/7` is `Ethernet1/7`) | M |
| 5.3 IP addresses and prefixes | Exact address and mask, in the namespace chosen for that VRF | L |
| 5.4 VRFs, VLAN groups, VLANs | VRF only by an explicit mapping. VLAN by group and ID. Only VLANs in use, never a whole block | M |
| 5.5 Create devices, software versions, and interfaces | Needs a location for each pod, a role for each node type, and a device type with the exact model number. If one is missing, report it and create nothing | L |
| 5.6 Cables | Only when both ends match one interface each | M |
| 5.7 Modules, power supplies, fans, and optics | Off by default because of the volume | M |

Rules for all of Phase 5:

- Fill blank fields only. If a value differs, report it and leave it alone. Someone else may own it.
- Skip objects that other metadata marks as managed by another discovery tool.
- Never delete.
- Apply the user's own object permissions to every core object.
- Read ports and optics through a separate `hardware` dataset. A fabric with 100 leaves has about 5,000 ports, and each has three objects. Do not store counters or timestamps, or every run looks like a change.

### Phase 6: Features the lab does not have

Do these when somebody can test them on a real fabric: VMM and workloads, service graphs and redirect, micro-segmentation, multicast, FEX, Fibre Channel, L2Out interfaces, floating SVI, remote leaf, and Multi-Pod. Each needs made-up fixtures first. List it as sample-tested in the [Compatibility Matrix](../admin/compatibility_matrix.md) until then.

## Decisions

All seven were agreed as recommended. The design is in [Architecture Decision Records](arch_decision.md).

| # | Question | Decision |
| --- | --- | --- |
| 1 | May discovery write to core inventory? | **Yes, but opt-in per source**, with the three settings in Phase 5. Record it as a new architecture decision |
| 2 | Import a bridge domain or L3Out whose VRF is missing? | **Yes**, with an empty VRF and a finding |
| 3 | Import a vPC path without a protection group? | **Yes**, by storing the two leaves. Do not make up a group ID |
| 4 | The fabric record is local, so discovery may not change it. How do its facts get in? | **Fill blank fields only.** If a filled value differs, report drift |
| 5 | How are L3Out-level route maps told apart from tenant-level ones? | **Add an optional L3Out to `RouteProfile`** and its key. Tenant-level keys stay the same |
| 6 | Store VNIDs and policy tags? | **Yes, as read-only operational fields.** Leave them out of drift, exports, and deployments |
| 7 | `match_criteria` is one field, but the APIC has a provider and a consumer value | **Store the provider value, and add a consumer field in Phase 4** |

Decisions 1 and 4 have one side effect. Discovery never overwrites a value, so after an upgrade the fabric's release and a device's software version keep the old value. The difference is reported, and a person updates it.

## Tests and acceptance

For each phase:

- Add made-up objects to `tests/test_population.py`, and test each field with a set, a default, and a removed value. Never paste output from a real fabric.
- Run population twice. The second run must report no updates and add nothing to the change log.
- Run an upgrade test: read with the old class list, then the new one. Expect no false history events and no new drift on local records.
- Round-trip every field that is both read and deployed, and confirm that a deployment sends the same request as before unless the field was edited.
- Test migrations forwards and backwards with rows present, on PostgreSQL and MySQL.
- Update [What is imported](../user/discovery.md#what-is-imported), the field lists, and the required permissions.
