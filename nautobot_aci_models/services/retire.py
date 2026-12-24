"""Work out what can be removed with an application, and what has to stay."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.db.models import Q

from nautobot_aci_models.adapters.apic_deploy import SYSTEM_TENANTS, record_dn, why_unwritable
from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.intent.canonical import canonical_json_bytes
from nautobot_aci_models.intent.describe import record_label, sentence
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.models import (
    ApplicationProfile,
    BdOutside,
    BridgeDomain,
    Change,
    Contract,
    ContractBinding,
    EndpointGroup,
    Filter,
    SubjectFilter,
)
from nautobot_aci_models.permissions import restrict_queryset
from nautobot_aci_models.services.deployer import apic_source, store_change_for
from nautobot_aci_models.services.impact import other_users
from nautobot_aci_models.services.reversal import operation, records_under
from nautobot_aci_models.services.transport import TransportError, build_source_transport

MAX_ENDPOINTS = 100


@dataclass
class Retirement:
    """What happens when an application goes away."""

    target: ApplicationProfile | EndpointGroup
    records: list[dict[str, Any]] = field(default_factory=list)
    kept: list[dict[str, str]] = field(default_factory=list)
    obstacles: list[str] = field(default_factory=list)
    endpoints: list[dict[str, str]] = field(default_factory=list)
    endpoint_error: str = ""

    @property
    def removed(self) -> list[str]:
        """Return what is removed, in plain words."""
        return [sentence(record_label(record["key"])) for record in self.records]


def plan_retirement(user: Any, target: ApplicationProfile | EndpointGroup) -> Retirement:
    """Find everything only this application uses.

    Args:
        user: Requesting user.
        target: Application or single EPG to remove.

    Returns:
        What is removed, what stays and why, and what prevents it.
    """
    result = Retirement(target)
    epgs = list(
        EndpointGroup.objects.filter(pk=target.pk)
        if isinstance(target, EndpointGroup)
        else EndpointGroup.objects.filter(application=target)
    )
    epg_ids = {epg.pk for epg in epgs}
    found = {canonical_json_bytes(record["key"]): record for record in records_under(user, target.get_intent_key())}

    def _take(record: Any, users: list[str]) -> bool:
        """Remove a record with the application, or keep it and say who needs it."""
        label = sentence(record_label(record.get_intent_key()))
        if record.tenant.name in SYSTEM_TENANTS:
            users = ["every tenant, because it is in a system tenant"]
        if users:
            result.kept.append({"name": label, "reason": f"Also used by {', '.join(users)}."})
            return False
        found.update((canonical_json_bytes(item["key"]), item) for item in records_under(user, record.get_intent_key()))
        return True

    for bridge_domain in BridgeDomain.objects.filter(epgs__in=epgs).distinct().select_related("tenant", "context"):
        users = other_users(bridge_domain, epg_ids)
        users += [
            f"L3Out {name}"
            for name in BdOutside.objects.filter(bridge_domain=bridge_domain).values_list("l3out__name", flat=True)
        ]
        _take(bridge_domain, users)
        note = {
            "name": sentence(record_label(bridge_domain.context.get_intent_key())),
            "reason": "VRFs always stay. Remove an empty one on the APIC if you no longer need it.",
        }
        if note not in result.kept:
            result.kept.append(note)
    contracts = Contract.objects.filter(bindings__epg__in=epgs).distinct().select_related("tenant")
    removed_contracts = [item for item in contracts if _take(item, _contract_users(item, epg_ids))]
    filters = Filter.objects.filter(subject_attachments__subject__contract__in=removed_contracts).distinct()
    for item in filters.select_related("tenant"):
        elsewhere = SubjectFilter.objects.filter(aci_filter=item).exclude(subject__contract__in=removed_contracts)
        _take(
            item,
            sorted(
                {f"contract {row.subject.contract.name}" for row in elsewhere.select_related("subject__contract")[:10]}
            ),
        )

    ordered, _findings = sort_records_topologically(list(found.values()), allow_missing_external=True)
    result.records = ordered
    result.obstacles = list(
        dict.fromkeys(reason for record in ordered if (reason := why_unwritable(record["key"], record["fields"])))
    )
    return result


def _contract_users(contract: Contract, excluded_epgs: set[Any]) -> list[str]:
    """Return what else provides or consumes a contract."""
    others = ContractBinding.objects.filter(contract=contract).exclude(epg__in=excluded_epgs)
    users = [str(item.target) for item in others[:10]]
    exported = contract.exported_interfaces.values_list("name", flat=True)[:5]
    return users + [f"contract interface {name}" for name in exported]


def add_live_endpoints(result: Retirement) -> None:
    """Look for devices the APIC sees on these EPGs right now.

    Args:
        result: Retirement to complete.
    """
    source = apic_source(result.target.fabric)
    if source is None:
        result.endpoint_error = "This fabric isn't connected to an APIC, so active devices can't be checked."
        return
    epgs = [record["key"] for record in result.records if record["key"][0] == "EndpointGroup"]
    client = build_source_transport(source)
    try:
        for key in epgs:
            rows = client.read_related(record_dn(key), "query-target=children&target-subtree-class=fvCEp")
            for row in rows:
                seen = row.get("fvCEp", {}).get("attributes", {})
                result.endpoints.append(
                    {"epg": key[2], "mac": seen.get("mac", ""), "ip": seen.get("ip", ""), "vlan": seen.get("encap", "")}
                )
    except TransportError as exc:
        result.endpoint_error = f"Active devices can't be checked: {redact_text(exc.message)}"
    finally:
        client.close()


def draft_retirement(user: Any, result: Retirement) -> Change:
    """Create the change that removes the application.

    Args:
        user: Author.
        result: Reviewed retirement.

    Returns:
        New draft.
    """
    label = record_label(result.target.get_intent_key())
    reason = f"Removes {label} and everything only it uses."
    if result.endpoints:
        reason += f" The author confirmed that {len(result.endpoints)} active devices may lose their connection."
    return store_change_for(
        user,
        result.target.fabric,
        [operation("delete", record, None) for record in result.records],
        kind="retire",
        title=f"Retire {label}",
        reason=reason,
    )


def retirable(user: Any, fabric: Any = None) -> tuple[Any, Any]:
    """Return the applications and EPGs a user can choose from.

    Args:
        user: Requesting user.
        fabric: Limit to one fabric.

    Returns:
        Querysets of applications and EPGs.
    """
    condition = Q(fabric=fabric) if fabric else Q()
    return (
        restrict_queryset(ApplicationProfile.objects.filter(condition), user),
        restrict_queryset(EndpointGroup.objects.filter(condition), user),
    )
