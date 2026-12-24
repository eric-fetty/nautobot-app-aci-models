"""Cross-row semantic validation service for ACI Fabrics, Access Paths, VLANs, Multi-Pod, Multi-Site, and L3Out."""

from __future__ import annotations

import ipaddress
from collections import defaultdict
from typing import Any

from nautobot_aci_models.choices import (
    AllocationModeChoices,
    AuthorityChoices,
    InterfacePolicyKindChoices,
    L3OutPurposeChoices,
    PathKindChoices,
    TemplateFamilyChoices,
    TemplateModeChoices,
    TransportKindChoices,
    VlanScopeChoices,
)
from nautobot_aci_models.intent.capabilities import (
    SUPPORTED_TENANT_L3OUT_PROTOCOL_SETS,
    evaluate_back_to_back_multipod,
    evaluate_release_and_form_factor,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import detect_graph_cycles
from nautobot_aci_models.models import (
    AccessPath,
    BridgeDomain,
    ContainerMapping,
    Context,
    ContractBinding,
    DirectPort,
    EpgDomain,
    Fabric,
    FabricNode,
    L3Out,
    Orchestrator,
    PathMember,
    Placement,
    PolicyGroup,
    PortBlock,
    PortSelector,
    SharedService,
    SiteConnection,
    StaticBinding,
    SwitchProfile,
    Template,
    TemplateDependency,
    TepPool,
    Transport,
    VlanBlock,
)


def resolve_effective_policy_groups_for_path(path: AccessPath) -> tuple[list[PolicyGroup], list[FindingItem]]:
    """Resolve effective PolicyGroup(s) for an AccessPath across both Profile Selectors and DirectPort config.

    Deduplicates a DirectPort together with its generated PortSelector so they resolve once,
    and flags conflicting manual assignments with ``PORT_CONFLICT``.

    Args:
        path: Target ``AccessPath`` instance.

    Returns:
        Tuple ``(resolved_policy_groups, findings)``.
    """
    findings: list[FindingItem] = []
    if path.policy_group_id:
        return [path.policy_group], findings

    if path.kind in (PathKindChoices.PC, PathKindChoices.VPC) and path.bundle_name:
        pg = PolicyGroup.objects.filter(fabric_id=path.fabric_id, name=path.bundle_name).first()
        if pg is not None:
            return [pg], findings

    if not path.node_id or path.module is None or path.port is None:
        return [], findings

    node_id = path.node.node_id
    coord = f"eth{path.module}/{path.port}" + (f"/{path.subport}" if path.subport else "")
    manual_groups: dict[Any, PolicyGroup] = {}
    generated_groups: dict[Any, PolicyGroup] = {}

    # 1. DirectPort matches
    for dp in DirectPort.objects.filter(node_id=path.node_id, coordinates=coord).select_related("policy_group"):
        if dp.policy_group_id:
            if dp.source == "generated":
                generated_groups[dp.policy_group_id] = dp.policy_group
            else:
                manual_groups[dp.policy_group_id] = dp.policy_group

    # 2. SwitchProfile -> SwitchSelector -> NodeBlock -> InterfaceProfile -> PortSelector -> PortBlock matches
    matching_sw_profiles = SwitchProfile.objects.filter(
        fabric_id=path.fabric_id,
        selectors__node_blocks__first__lte=node_id,
        selectors__node_blocks__last__gte=node_id,
    ).distinct()
    selectors = (
        PortSelector.objects.filter(
            fabric_id=path.fabric_id,
            interface_profile__switch_profiles__in=matching_sw_profiles,
        )
        .select_related("policy_group")
        .prefetch_related("port_blocks")
        .distinct()
    )
    for sel in selectors:
        if not sel.policy_group_id:
            continue
        for blk in sel.port_blocks.all():
            if _coord_in_port_block(path.module, path.port, path.subport, blk):
                if sel.is_generated:
                    generated_groups[sel.policy_group_id] = sel.policy_group
                else:
                    manual_groups[sel.policy_group_id] = sel.policy_group
                break

    # Deduplicate generated selector + direct config when they agree on the same policy group.
    if len(manual_groups) > 1:
        findings.append(
            FindingItem(
                code=FindingCode.PORT_CONFLICT,
                severity=FindingSeverity.BLOCKING,
                record_key=path.get_intent_key(),
                message=f"Conflicting manual port assignments resolve multiple PolicyGroups on {path.path_key}.",
            )
        )
        return list(manual_groups.values()), findings

    resolved = manual_groups or generated_groups
    return list(resolved.values()), findings


def _coord_in_port_block(module: int, port: int, subport: int | None, blk: PortBlock) -> bool:
    """Return True if ``(module, port, subport)`` falls within ``blk``."""
    if not (blk.from_module, blk.from_port) <= (module, port) <= (blk.to_module, blk.to_port):
        return False
    if blk.from_subport is not None and blk.to_subport is not None:
        if subport is None:
            return False
        return blk.from_subport <= subport <= blk.to_subport
    return True


def _policy_group_has_port_local_vlan(pg: PolicyGroup) -> bool:
    """Return True if ``pg`` attaches an L2 InterfacePolicy with ``vlan_scope='portLocal'``."""
    return pg.policies.filter(
        kind=InterfacePolicyKindChoices.L2,
        vlan_scope=VlanScopeChoices.PORT_LOCAL,
    ).exists()


def _path_leaf_ids(path: AccessPath) -> list[Any]:
    """Return the primary keys of the leaf switches a path lands on."""
    if path.kind == PathKindChoices.VPC and path.protection_group_id:
        return [path.protection_group.node_a_id, path.protection_group.node_b_id]
    return [path.node_id] if path.node_id else []


def validate_fabric(fabric: Fabric) -> list[FindingItem]:
    """Run complete cross-row validation on a Fabric and return structured findings.

    Validates:
    - Form factor & release capability gates
    - StaticBinding -> PolicyGroup -> AAEP -> Domain -> VlanPool -> static VlanBlock chains
    - portGlobal vs portLocal VLAN reuse rules across leaves & vPC peers
    - vPC PathMember completeness (both peers required for readiness)
    - Unenforced VRF Context advisory
    - Multi-Pod TEP overlaps, missing IPN transport, and Back-to-Back 5.2(3)/2-pod/OSPF gates
    - Conservative tenant L3Out protocol allowlist & SharedService completeness
    - Active ContainerMapping VLAN advisories

    Discovered paths and bindings describe what the controller already runs, so they are not checked as
    designs. They still count when a designed binding would reuse their VLAN.

    Args:
        fabric: Target ``Fabric`` instance.

    Returns:
        List of ``FindingItem`` diagnostics.
    """
    findings: list[FindingItem] = []

    # 1. Release, form factor, and legacy topology gates
    members = list(fabric.controllermembers.all())
    phys_cnt = sum(1 for m in members if m.form_factor == "physical")
    virt_cnt = sum(1 for m in members if m.form_factor == "virtual")
    pods = list(fabric.pods.all())
    has_legacy_vpod = any(p.kind == "legacy_virtual" for p in pods)
    findings.extend(
        evaluate_release_and_form_factor(
            fabric_key=fabric.key,
            cluster_kind=fabric.cluster_kind,
            deployment=fabric.deployment,
            raw_release=fabric.raw_release,
            physical_members=phys_cnt,
            virtual_members=virt_cnt,
            has_legacy_virtual_pod=has_legacy_vpod,
        )
    )

    # 2. Unenforced VRF contexts risk advisory
    for ctx in Context.objects.filter(fabric_id=fabric.pk, enforcement="unenforced").select_related("tenant"):
        findings.append(
            FindingItem(
                code=FindingCode.UNENFORCED_CONTEXT,
                severity=FindingSeverity.ADVISORY,
                record_key=ctx.get_intent_key(),
                field_name="enforcement",
                message=f"Context '{ctx.tenant.name}/{ctx.name}' has enforcement='unenforced' (permits all intra-VRF traffic).",
            )
        )

    # 3. AccessPath vPC readiness (members on both peers)
    vpc_paths = (
        AccessPath.objects.filter(fabric_id=fabric.pk, kind=PathKindChoices.VPC)
        .exclude(authority=AuthorityChoices.DISCOVERED)
        .select_related("protection_group__node_a", "protection_group__node_b")
    )
    for vp in vpc_paths:
        member_nodes = set(PathMember.objects.filter(path_id=vp.pk).values_list("node_id", flat=True))
        expected = {vp.protection_group.node_a_id, vp.protection_group.node_b_id}
        if not expected.issubset(member_nodes):
            findings.append(
                FindingItem(
                    code=FindingCode.INCOMPLETE_TOPOLOGY,
                    severity=FindingSeverity.BLOCKING,
                    record_key=vp.get_intent_key(),
                    message=f"vPC AccessPath '{vp.path_key}' is missing PathMembers on one or both vPC peers.",
                )
            )

    # 4. StaticBinding domain/AAEP/VLAN chain + portGlobal vs portLocal conflict checks
    all_bindings = StaticBinding.objects.filter(fabric_id=fabric.pk).select_related(
        "epg__application__tenant",
        "path__node",
        "path__protection_group__node_a",
        "path__protection_group__node_b",
        "domain__vlan_pool",
    )
    bindings = list(all_bindings.exclude(authority=AuthorityChoices.DISCOVERED))
    discovered_bindings = all_bindings.filter(
        authority=AuthorityChoices.DISCOVERED, encap_vid__in={b.encap_vid for b in bindings}
    )
    epg_domains_map: dict[Any, set[Any]] = defaultdict(set)
    for ed in EpgDomain.objects.filter(fabric_id=fabric.pk).values_list("epg_id", "domain_id"):
        epg_domains_map[ed[0]].add(ed[1])

    vlan_blocks_by_pool: dict[Any, list[VlanBlock]] = defaultdict(list)
    for vb in VlanBlock.objects.filter(fabric_id=fabric.pk).select_related("pool"):
        vlan_blocks_by_pool[vb.pool_id].append(vb)

    # Track leaf-wide (node_id, vid) -> list of (binding, is_port_local)
    leaf_vid_usage: dict[tuple[Any, int], list[tuple[StaticBinding, bool]]] = defaultdict(list)

    for b in bindings:
        b_key = b.get_intent_key()
        if fabric.infra_vlan and b.encap_vid == fabric.infra_vlan:
            findings.append(
                FindingItem(
                    code=FindingCode.VLAN_CONFLICT,
                    severity=FindingSeverity.BLOCKING,
                    record_key=b_key,
                    field_name="encap_vid",
                    message=f"VLAN {b.encap_vid} collides with fabric infrastructure VLAN {fabric.infra_vlan}.",
                )
            )

        # EPG must attach the resolving Domain.
        if b.domain_id is None:
            findings.append(
                FindingItem(
                    code=FindingCode.NO_DOMAIN_PATH,
                    severity=FindingSeverity.BLOCKING,
                    record_key=b_key,
                    field_name="domain",
                    message=f"No domain on EPG '{b.epg.name}' supplies VLAN {b.encap_vid}.",
                )
            )
        elif b.domain_id not in epg_domains_map.get(b.epg_id, set()):
            findings.append(
                FindingItem(
                    code=FindingCode.NO_DOMAIN_PATH,
                    severity=FindingSeverity.BLOCKING,
                    record_key=b_key,
                    field_name="domain",
                    message=f"EPG '{b.epg.name}' is not associated with resolving Domain '{b.domain.name}'.",
                )
            )

        # Check PolicyGroup -> AAEP -> Domain chain.
        pgs, pg_findings = resolve_effective_policy_groups_for_path(b.path)
        findings.extend(pg_findings)
        is_port_local = False
        if not pgs:
            findings.append(
                FindingItem(
                    code=FindingCode.NO_DOMAIN_PATH,
                    severity=FindingSeverity.BLOCKING,
                    record_key=b_key,
                    field_name="path",
                    message=f"No effective PolicyGroup resolves for AccessPath '{b.path.path_key}'.",
                )
            )
        else:
            # A binding without a domain is already reported above.
            chain_ok = b.domain_id is None
            for pg in pgs:
                if _policy_group_has_port_local_vlan(pg):
                    is_port_local = True
                if pg.aaep_id and pg.aaep.domains.filter(pk=b.domain_id).exists():
                    chain_ok = True
            if not chain_ok:
                findings.append(
                    FindingItem(
                        code=FindingCode.NO_DOMAIN_PATH,
                        severity=FindingSeverity.BLOCKING,
                        record_key=b_key,
                        field_name="domain",
                        message=(
                            f"Resolving Domain '{b.domain.name}' is not reachable through the AAEP "
                            f"attached to AccessPath '{b.path.path_key}'."
                        ),
                    )
                )

        # Check static VlanBlock coverage for static binding.
        if b.domain_id is not None and not b.domain.vlan_pool_id:
            findings.append(
                FindingItem(
                    code=FindingCode.NO_DOMAIN_PATH,
                    severity=FindingSeverity.BLOCKING,
                    record_key=b_key,
                    field_name="encap_vid",
                    message=f"Domain '{b.domain.name}' has no VLAN Pool assigned.",
                )
            )
        elif b.domain_id is not None:
            blocks = vlan_blocks_by_pool.get(b.domain.vlan_pool_id, [])
            matching_static = [
                blk
                for blk in blocks
                if blk.first <= b.encap_vid <= blk.last and blk.effective_allocation == AllocationModeChoices.STATIC
            ]
            if not matching_static:
                findings.append(
                    FindingItem(
                        code=FindingCode.NO_DOMAIN_PATH,
                        severity=FindingSeverity.BLOCKING,
                        record_key=b_key,
                        field_name="encap_vid",
                        message=(
                            f"Static VLAN {b.encap_vid} is not covered by a static VLAN Block in "
                            f"pool '{b.domain.vlan_pool.name}'."
                        ),
                    )
                )

        # Track leaf member(s) for portGlobal vs portLocal checks.
        for lid in _path_leaf_ids(b.path):
            leaf_vid_usage[(lid, b.encap_vid)].append((b, is_port_local))

    for b in discovered_bindings:
        for lid in _path_leaf_ids(b.path):
            if (lid, b.encap_vid) in leaf_vid_usage:
                pgs, _ = resolve_effective_policy_groups_for_path(b.path)
                leaf_vid_usage[(lid, b.encap_vid)].append((b, any(_policy_group_has_port_local_vlan(pg) for pg in pgs)))

    for (_leaf_id, vid), usages in leaf_vid_usage.items():
        if len(usages) < 2:
            continue
        distinct_epgs = {u[0].epg_id for u in usages}
        if len(distinct_epgs) < 2:
            continue
        # Multiple distinct EPGs use the same VID on the same leaf!
        all_port_local = all(u[1] for u in usages)
        distinct_paths = len({u[0].path_id for u in usages}) == len(usages)
        distinct_domains = len({u[0].domain_id for u in usages}) == len(usages)
        distinct_pools = len({u[0].domain and u[0].domain.vlan_pool_id for u in usages}) == len(usages)
        if not (all_port_local and distinct_paths and distinct_domains and distinct_pools):
            for b in (usage[0] for usage in usages if usage[0].authority != AuthorityChoices.DISCOVERED):
                findings.append(
                    FindingItem(
                        code=FindingCode.VLAN_CONFLICT,
                        severity=FindingSeverity.BLOCKING,
                        record_key=b.get_intent_key(),
                        field_name="encap_vid",
                        message=(
                            f"VLAN {vid} is reused across distinct EPGs on the same leaf without verified "
                            "portLocal scope, distinct paths, disjoint domains, and distinct VLAN pools."
                        ),
                    )
                )

    # 5. Multi-Pod TEP overlap & transport / back-to-back checks
    tep_pools = list(TepPool.objects.filter(fabric_id=fabric.pk))
    nets = [(tp, ipaddress.ip_network(tp.cidr, strict=True)) for tp in tep_pools]
    for i, (tp_a, net_a) in enumerate(nets):
        for tp_b, net_b in nets[i + 1 :]:
            if net_a.version == net_b.version and net_a.overlaps(net_b):
                findings.append(
                    FindingItem(
                        code=FindingCode.TEP_OVERLAP,
                        severity=FindingSeverity.BLOCKING,
                        record_key=tp_a.get_intent_key(),
                        field_name="cidr",
                        message=f"TEP pool {tp_a.cidr} overlaps {tp_b.cidr} within fabric '{fabric.key}'.",
                    )
                )

    if len(pods) > 1:
        transports = list(Transport.objects.filter(fabric_id=fabric.pk))
        if not transports:
            findings.append(
                FindingItem(
                    code=FindingCode.INCOMPLETE_TOPOLOGY,
                    severity=FindingSeverity.BLOCKING,
                    record_key=fabric.get_intent_key(),
                    message=f"Multi-Pod fabric '{fabric.key}' ({len(pods)} pods) has no IPN or back-to-back Transport configured.",
                )
            )
        has_remote = FabricNode.objects.filter(fabric_id=fabric.pk, remote_location__isnull=False).exists()
        for tr in transports:
            if tr.kind == TransportKindChoices.BACK_TO_BACK:
                findings.extend(
                    evaluate_back_to_back_multipod(
                        fabric_key=fabric.key,
                        raw_release=fabric.raw_release,
                        pod_count=len(pods),
                        routing_protocol=tr.routing_protocol,
                        has_remote_leaf=has_remote,
                    )
                )

    # 6. L3Out conservative protocol combination check
    for l3 in L3Out.objects.filter(fabric_id=fabric.pk, purpose=L3OutPurposeChoices.TENANT).select_related("tenant"):
        proto_set = frozenset(l3.protocols or [])
        if proto_set not in SUPPORTED_TENANT_L3OUT_PROTOCOL_SETS:
            findings.append(
                FindingItem(
                    code=FindingCode.UNVERIFIED_FEATURE,
                    severity=FindingSeverity.BLOCKING,
                    record_key=l3.get_intent_key(),
                    field_name="protocols",
                    message=f"L3Out '{l3.name}' protocol combination {sorted(proto_set)} is unverified for rendering.",
                )
            )

    # 7. SharedService gap checks (provider & consumer contract bindings + shared subnet flag)
    for ss in (
        SharedService.objects.filter(fabric_id=fabric.pk)
        .select_related("provider_context__tenant", "consumer_context__tenant", "contract")
        .prefetch_related("provider_subnets")
    ):
        has_prov = ContractBinding.objects.filter(contract_id=ss.contract_id, role="provide").exists()
        has_cons = ContractBinding.objects.filter(
            contract_id=ss.contract_id, role__in=["consume", "consume_interface"]
        ).exists()
        if not (has_prov and has_cons):
            findings.append(
                FindingItem(
                    code=FindingCode.SHARED_SERVICE_GAP,
                    severity=FindingSeverity.BLOCKING,
                    record_key=ss.get_intent_key(),
                    message=f"SharedService contract '{ss.contract.name}' is missing provider or consumer contract bindings.",
                )
            )
        for sub in ss.provider_subnets.all():
            if not sub.scope_shared:
                findings.append(
                    FindingItem(
                        code=FindingCode.SHARED_SERVICE_GAP,
                        severity=FindingSeverity.BLOCKING,
                        record_key=sub.get_intent_key(),
                        field_name="scope_shared",
                        message=f"SharedService provider subnet '{sub.address_with_mask}' must set scope_shared=True.",
                    )
                )

    # 8. Active ContainerMapping VLAN change advisory
    for cm in ContainerMapping.objects.filter(fabric_id=fabric.pk, active_use=True).select_related("epg"):
        if cm.vlan_id is not None:
            epg_vids = set(StaticBinding.objects.filter(epg_id=cm.epg_id).values_list("encap_vid", flat=True))
            if epg_vids and cm.vlan_id not in epg_vids:
                findings.append(
                    FindingItem(
                        code=FindingCode.ACTIVE_WORKLOAD_VLAN_CHANGE,
                        severity=FindingSeverity.WARNING,
                        record_key=cm.get_intent_key(),
                        field_name="vlan_id",
                        message=(
                            f"Active container mapping '{cm.cluster_key}/{cm.namespace}/{cm.resource}' uses VLAN {cm.vlan_id}, "
                            f"which differs from EPG static binding VLAN(s) {sorted(epg_vids)}."
                        ),
                    )
                )

    return findings


def validate_orchestrator(orchestrator: Orchestrator) -> list[FindingItem]:
    """Run complete cross-row validation on an Orchestrator (templates, cycles, prerequisites, EVPN stretch).

    Args:
        orchestrator: Target ``Orchestrator`` instance.

    Returns:
        List of ``FindingItem`` diagnostics.
    """
    findings: list[FindingItem] = []

    # 1. Dependency cycle check
    deps = list(
        TemplateDependency.objects.filter(orchestrator_id=orchestrator.pk).select_related("template", "requires")
    )
    edges = [(str(d.template_id), str(d.requires_id)) for d in deps]
    if detect_graph_cycles(edges):
        findings.append(
            FindingItem(
                code=FindingCode.CYCLE_DETECTED,
                severity=FindingSeverity.BLOCKING,
                record_key=orchestrator.get_intent_key(),
                message=f"Cycle detected in TemplateDependency graph for orchestrator '{orchestrator.key}'.",
            )
        )

    # 2. Placements & EVPN reachability
    placements_by_tmpl: dict[Any, set[Any]] = defaultdict(set)
    for plc in Placement.objects.filter(orchestrator_id=orchestrator.pk).select_related("template", "site"):
        placements_by_tmpl[plc.template_id].add(plc.site_id)

    for d in deps:
        req_sites = placements_by_tmpl.get(d.requires_id, set())
        missing = placements_by_tmpl.get(d.template_id, set()) - req_sites
        if missing:
            findings.append(
                FindingItem(
                    code=FindingCode.MISSING_PREREQUISITE,
                    severity=FindingSeverity.BLOCKING,
                    record_key=d.template.get_intent_key(),
                    message=f"Template '{d.template.name}' requires '{d.requires.name}', which is missing on {len(missing)} site(s).",
                )
            )

    evpn_pairs: set[tuple[Any, Any]] = set()
    for sc in SiteConnection.objects.filter(orchestrator_id=orchestrator.pk, routing="evpn"):
        evpn_pairs.add((sc.site_a_id, sc.site_b_id))
        evpn_pairs.add((sc.site_b_id, sc.site_a_id))

    for tmpl in Template.objects.filter(orchestrator_id=orchestrator.pk, mode=TemplateModeChoices.MULTI_FABRIC):
        site_ids = sorted(placements_by_tmpl.get(tmpl.pk, set()), key=str)
        if len(site_ids) > 1:
            for i, sa in enumerate(site_ids):
                for sb in site_ids[i + 1 :]:
                    if (sa, sb) not in evpn_pairs:
                        findings.append(
                            FindingItem(
                                code=FindingCode.UNREACHABLE_SITE,
                                severity=FindingSeverity.BLOCKING,
                                record_key=tmpl.get_intent_key(),
                                message=f"Stretched template '{tmpl.name}' lacks verified EVPN SiteConnection between all target sites.",
                            )
                        )
                        break

    # 3. Validate non-application templates do not require schemas (already enforced in clean)
    for tmpl in Template.objects.filter(orchestrator_id=orchestrator.pk, family=TemplateFamilyChoices.APPLICATION):
        if not tmpl.schema_id or not tmpl.orchestrated_tenant_id:
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.BLOCKING,
                    record_key=tmpl.get_intent_key(),
                    message=f"Application template '{tmpl.name}' requires both Schema and OrchestratedTenant.",
                )
            )

    return findings


def build_core_mapping_checklist(fabric: Fabric) -> list[dict[str, Any]]:
    """Build an actionable checklist of unmapped Nautobot core inventory items for a Fabric.

    Args:
        fabric: Target ``Fabric`` instance.

    Returns:
        List of mapping checklist entries with model, count, and native creation guidance.
    """
    unmapped_nodes = FabricNode.objects.filter(fabric_id=fabric.pk, device__isnull=True).count()
    unmapped_contexts = Context.objects.filter(fabric_id=fabric.pk, vrf__isnull=True).count()
    unmapped_bds = BridgeDomain.objects.filter(fabric_id=fabric.pk, unicast_routing=True, subnets__isnull=True).count()
    unmapped_bindings = StaticBinding.objects.filter(fabric_id=fabric.pk, vlan__isnull=True).count()

    return [
        {
            "step": 1,
            "area": "APIC Controller",
            "mapped": fabric.controller_id is not None,
            "outstanding": 0 if fabric.controller_id else 1,
            "hint": "Link an existing dcim.Controller or leave unmapped for offline design.",
        },
        {
            "step": 2,
            "area": "Fabric Switch Nodes (DCIM Devices)",
            "mapped": unmapped_nodes == 0,
            "outstanding": unmapped_nodes,
            "hint": "Map planned leaf/spine nodes to dcim.Device records via confirmed serial/model.",
        },
        {
            "step": 3,
            "area": "VRF Contexts (IPAM VRFs & Namespaces)",
            "mapped": unmapped_contexts == 0,
            "outstanding": unmapped_contexts,
            "hint": f"Map contexts to ipam.VRF (suggested namespace pattern: aci-{fabric.key}-<tenant>-<context>).",
        },
        {
            "step": 4,
            "area": "Routed Bridge Domains (Gateway Subnets)",
            "mapped": unmapped_bds == 0,
            "outstanding": unmapped_bds,
            "hint": "Attach GatewaySubnets and optional IPAM Prefix/IPAddress links.",
        },
        {
            "step": 5,
            "area": "Static Path Bindings (IPAM VLANs)",
            "mapped": unmapped_bindings == 0,
            "outstanding": unmapped_bindings,
            "hint": "Optionally link wire VLAN tags to ipam.VLAN records matching the Domain VLAN Group.",
        },
    ]
