"""Forward path-to-L3Out trace, reverse contract-to-endpoint/site trace, and ESG migration gap preview."""

from __future__ import annotations

from typing import Any

from nautobot_aci_models.models import (
    BdOutside,
    Contract,
    ContractBinding,
    ContractInheritance,
    ContractInterface,
    EndpointGroup,
    GatewaySubnet,
    GraphBinding,
    Realization,
    SecurityGroup,
    SecuritySelector,
    StaticBinding,
)
from nautobot_aci_models.permissions import restrict_queryset
from nautobot_aci_models.services.validation import resolve_effective_policy_groups_for_path


def trace_workload_path(user: Any, binding: StaticBinding) -> dict[str, Any]:
    """Trace a StaticBinding end to end: VLAN -> Path -> PolicyGroup -> AAEP -> Domain -> EPG -> BD -> VRF -> Subnets -> L3Outs.

    Strictly scoped to objects visible to ``user``.

    Args:
        user: Requesting user.
        binding: Target ``StaticBinding`` instance.

    Returns:
        Structured trace dictionary.
    """
    pgs, findings = resolve_effective_policy_groups_for_path(binding.path)
    epg = binding.epg
    bd = epg.bridge_domain
    ctx = bd.context
    subnets = list(
        restrict_queryset(GatewaySubnet.objects.filter(bridge_domain_id=bd.pk), user, "view").only(
            "address_with_mask", "scope_public", "scope_shared"
        )
    )
    l3outs = list(
        restrict_queryset(
            BdOutside.objects.filter(bridge_domain_id=bd.pk).select_related("l3out"),
            user,
            "view",
        )
    )

    direct_contracts = list(
        restrict_queryset(
            ContractBinding.objects.filter(epg_id=epg.pk).select_related("contract", "contract_interface"),
            user,
            "view",
        )
    )
    inherited_masters = list(
        restrict_queryset(
            ContractInheritance.objects.filter(epg_id=epg.pk).select_related("source_epg"),
            user,
            "view",
        ).values_list("source_epg__name", flat=True)
    )
    vzany_contracts = list(
        restrict_queryset(
            ContractBinding.objects.filter(context__isnull=False, context=ctx).select_related(
                "contract", "contract_interface"
            ),
            user,
            "view",
        )
    )

    return {
        "fabric": binding.fabric.key,
        "vlan": binding.encap_vid,
        "mode": binding.mode,
        "path": binding.path.path_key,
        "policy_groups": [
            {
                "name": pg.name,
                "kind": pg.kind,
                "aaep": pg.aaep.name if pg.aaep_id else None,
            }
            for pg in pgs
        ],
        "domain": {
            "name": binding.domain.name,
            "kind": binding.domain.kind,
            "vlan_pool": binding.domain.vlan_pool.name if binding.domain.vlan_pool_id else None,
        }
        if binding.domain_id
        else None,
        "epg": {
            "name": epg.name,
            "application": epg.application.name,
            "tenant": epg.application.tenant.name,
            "preferred_group_member": epg.preferred_group_member,
            "intra_epg_isolation": epg.intra_epg_isolation,
        },
        "bridge_domain": {
            "name": bd.name,
            "unicast_routing": bd.unicast_routing,
            "arp_flooding": bd.arp_flooding,
        },
        "context": {
            "name": ctx.name if ctx else "",
            "enforcement": ctx.enforcement if ctx else "",
            "preferred_group_enabled": bool(ctx and ctx.preferred_group_enabled),
        },
        "subnets": [
            {
                "address": subnet.address_with_mask,
                "public": subnet.scope_public,
                "shared": subnet.scope_shared,
                "url": subnet.get_absolute_url(),
            }
            for subnet in subnets
        ],
        "l3outs": [{"name": link.l3out.name, "url": link.l3out.get_absolute_url()} for link in l3outs],
        "contracts": {
            "direct": [
                {"role": cb.role, "target": str(cb.contract or cb.contract_interface)} for cb in direct_contracts
            ],
            "inherited_from": inherited_masters,
            "vzany": [{"role": cb.role, "target": str(cb.contract or cb.contract_interface)} for cb in vzany_contracts],
        },
        "findings": [f.to_dict() for f in findings],
        "note": "Configured relationship trace only (not a hardware forwarding simulator).",
    }


def _links(records: list[Any]) -> list[dict[str, str]]:
    """Return the name and page of each record once, in name order."""
    urls = {str(record): record.get_absolute_url() for record in records}
    return [{"name": name, "url": urls[name]} for name in sorted(urls)]


def trace_contract(user: Any, contract: Contract) -> dict[str, Any]:
    """Reverse-trace a Contract to subjects, filters, service graphs, providers, consumers, and affected sites.

    Explicitly separates direct bindings, inherited EPGs, ContractInterface consumers,
    preferred group / vzAny context, and L4-L7 service graph connectors.

    Args:
        user: Requesting user.
        contract: Target ``Contract`` instance.

    Returns:
        Structured reverse trace dictionary.
    """
    bindings = list(
        restrict_queryset(
            ContractBinding.objects.filter(contract_id=contract.pk).select_related(
                "epg__application__tenant",
                "esg__application__tenant",
                "external_epg",
                "management_epg",
                "context",
            ),
            user,
            "view",
        )
    )
    ifaces = list(restrict_queryset(ContractInterface.objects.filter(source_contract_id=contract.pk), user, "view"))
    iface_bindings = list(
        restrict_queryset(
            ContractBinding.objects.filter(contract_interface__in=ifaces).select_related(
                "contract_interface", "epg", "esg", "external_epg"
            ),
            user,
            "view",
        )
    )

    providers = [str(b.target) for b in bindings if b.role == "provide"]
    consumers = [str(b.target) for b in bindings if b.role in ("consume", "consume_interface")]
    consumers.extend(f"{b.target} (via interface {b.contract_interface.name})" for b in iface_bindings)
    protected = [str(b.target) for b in bindings if b.role == "protect"]
    intra = [str(b.target) for b in bindings if b.role == "intra"]

    # Inherited EPGs pulling from any bound master EPG
    bound_epg_ids = [b.epg_id for b in bindings if b.epg_id]
    inherited = list(
        restrict_queryset(
            ContractInheritance.objects.filter(source_epg_id__in=bound_epg_ids).select_related("epg", "source_epg"),
            user,
            "view",
        )
    )

    subjects_data = []
    for subj in contract.subjects.prefetch_related("subject_filters__aci_filter__entries").all():
        graph_bindings = list(
            restrict_queryset(
                GraphBinding.objects.filter(subject_id=subj.pk).select_related(
                    "graph", "node", "connector__cluster", "redirect_policy"
                ),
                user,
                "view",
            )
        )
        subjects_data.append(
            {
                "name": subj.name,
                "direction": subj.direction,
                "reverse_ports": subj.reverse_ports,
                "filters": [
                    {
                        "name": sf.aci_filter.name,
                        "direction": sf.direction,
                        "action": sf.action,
                        "entries": [
                            {
                                "name": e.name,
                                "ether_type": e.ether_type,
                                "ip_protocol": e.ip_protocol,
                                "dst_ports": (
                                    f"{e.dst_port_from}-{e.dst_port_to}" if e.dst_port_from is not None else "any"
                                ),
                            }
                            for e in sf.aci_filter.entries.all()
                        ],
                    }
                    for sf in subj.subject_filters.all()
                ],
                "service_graphs": [
                    {
                        "graph": gb.graph.name,
                        "node": gb.node.name,
                        "side": gb.side,
                        "connector": str(gb.connector),
                        "redirect_policy": gb.redirect_policy.name if gb.redirect_policy_id else None,
                    }
                    for gb in graph_bindings
                ],
            }
        )

    realizations = restrict_queryset(
        Realization.objects.filter(local_key=contract.canonical_key).select_related("site"), user, "view"
    )
    sites = {realization.site.key: realization.site for realization in realizations}
    if not sites:
        sites = {contract.fabric.key: contract.fabric}

    return {
        "contract": str(contract),
        "kind": contract.kind,
        "scope": contract.scope,
        "providers": sorted(set(providers)),
        "consumers": sorted(set(consumers)),
        "protected_by_taboo": sorted(set(protected)),
        "intra_epg": sorted(set(intra)),
        "inherited_targets": [f"{i.epg} <- {i.source_epg}" for i in inherited],
        "subjects": subjects_data,
        "affected_sites": sorted(sites),
        "links": {
            "providers": _links([b.target for b in bindings if b.role == "provide"]),
            "consumers": _links([b.target for b in bindings if b.role in ("consume", "consume_interface")]),
            "interface_consumers": [
                {
                    **link,
                    "interface": b.contract_interface.name,
                    "interface_url": b.contract_interface.get_absolute_url(),
                }
                for b in iface_bindings
                for link in _links([b.target])
            ],
            "inherited": [{"epg": _links([i.epg])[0], "source": _links([i.source_epg])[0]} for i in inherited],
            "sites": [{"name": key, "url": sites[key].get_absolute_url()} for key in sorted(sites)],
        },
        "policy_verdict": "configured" if (providers and consumers) else "indeterminate",
    }


def preview_esg_migration(user: Any, esg: SecurityGroup) -> dict[str, Any]:
    """Inspect mixed EPG/ESG migration gaps without modifying any existing EPG attachments or contracts.

    Args:
        user: Requesting user.
        esg: Target ``SecurityGroup`` instance.

    Returns:
        Dictionary showing selected EPGs, uncovered EPGs in the same VRF, contract deltas, and warnings.
    """
    selectors = list(
        restrict_queryset(
            SecuritySelector.objects.filter(esg_id=esg.pk).select_related("epg__bridge_domain"),
            user,
            "view",
        )
    )
    selected_epg_ids = {s.epg_id for s in selectors if s.epg_id}
    vrf_epgs = list(
        restrict_queryset(
            EndpointGroup.objects.filter(bridge_domain__context_id=esg.context_id).select_related("bridge_domain"),
            user,
            "view",
        )
    )
    uncovered = [e.name for e in vrf_epgs if e.pk not in selected_epg_ids]
    esg_contracts = set(ContractBinding.objects.filter(esg_id=esg.pk).values_list("contract__name", "role"))
    epg_contracts = set(
        ContractBinding.objects.filter(epg_id__in=selected_epg_ids).values_list("contract__name", "role")
    )
    return {
        "esg": str(esg),
        "context": str(esg.context),
        "selected_epgs": [e.name for e in vrf_epgs if e.pk in selected_epg_ids],
        "uncovered_vrf_epgs": uncovered,
        "epg_only_contracts": sorted(epg_contracts - esg_contracts),
        "esg_only_contracts": sorted(esg_contracts - epg_contracts),
        "original_attachments_preserved": True,
    }
