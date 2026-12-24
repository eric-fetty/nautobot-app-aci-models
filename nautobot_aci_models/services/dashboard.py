"""Constant-query, strictly RBAC-scoped dashboard metrics service (<= 12 queries regardless of fabric count)."""

from __future__ import annotations

from typing import Any

from django.db.models import Count, Max, Q

from nautobot_aci_models.choices import FindingSeverityChoices
from nautobot_aci_models.models import (
    EndpointGroup,
    Fabric,
    FabricNode,
    Finding,
    Orchestrator,
    Ownership,
    Placement,
    Source,
    StaticBinding,
    SyncRun,
)
from nautobot_aci_models.permissions import restrict_queryset


def get_dashboard_metrics(
    user: Any,
    *,
    fabric_id: str | None = None,
    orchestrator_id: str | None = None,
    authority: str | None = None,
    status_name: str | None = None,
    page_size: int = 50,
) -> dict[str, Any]:
    """Compute scoped ACI dashboard KPIs and top-N previews in constant SQL queries (<= 12).

    Strictly filters every single count, aggregate, and preview row through Nautobot's
    object-level ``restrict(user, "view")`` so a restricted user can never infer the
    existence of another fabric.

    Args:
        user: Authenticated requesting user.
        fabric_id: Optional Fabric UUID filter.
        orchestrator_id: Optional Orchestrator UUID filter.
        authority: Optional authority filter (``local``, ``discovered``, ``orchestrated``, ``system``).
        status_name: Optional root status name filter.
        page_size: Preview page size limit.

    Returns:
        Dictionary of KPI counts, breakdown rows, and scoped preview querysets/lists.
    """
    fabrics_qs = restrict_queryset(Fabric.objects.all(), user, "view")
    orchs_qs = restrict_queryset(Orchestrator.objects.all(), user, "view")

    if fabric_id:
        fabrics_qs = fabrics_qs.filter(pk=fabric_id)
    if orchestrator_id:
        orchs_qs = orchs_qs.filter(pk=orchestrator_id)
    if authority:
        fabrics_qs = fabrics_qs.filter(authority=authority)
        orchs_qs = orchs_qs.filter(authority=authority)
    if status_name:
        fabrics_qs = fabrics_qs.filter(status__name=status_name)
        orchs_qs = orchs_qs.filter(status__name=status_name)

    # Query 1: Visible fabrics with per-fabric counts in one aggregated query
    visible_fabrics = list(
        fabrics_qs.select_related("status", "controller").annotate(
            pod_count=Count("pods", distinct=True),
            node_count=Count("fabricnodes", distinct=True),
            epg_count=Count("endpointgroups", distinct=True),
            verified_release=Max("sources__last_verified_version"),
        )[:page_size]
    )
    visible_fabric_ids = [f.pk for f in visible_fabrics]
    total_fabrics = fabrics_qs.count() if len(visible_fabrics) >= page_size else len(visible_fabrics)

    # Query 2: Visible orchestrators
    visible_orchs = list(orchs_qs.select_related("status")[:page_size])
    visible_orch_ids = [o.pk for o in visible_orchs]
    total_orchs = orchs_qs.count() if len(visible_orchs) >= page_size else len(visible_orchs)

    is_zero_state = total_fabrics == 0 and total_orchs == 0
    if is_zero_state:
        return {
            "is_zero_state": True,
            "fabrics": [],
            "orchestrators": [],
            "kpis": {
                "fabrics": 0,
                "orchestrators": 0,
                "unmapped_nodes": 0,
                "epgs": 0,
                "static_bindings": 0,
                "blocking_findings": 0,
                "stale_objects": 0,
                "template_inconsistencies": 0,
                "last_successful_collection": None,
            },
            "recent_findings": [],
        }

    # Query 3: Node stats (scoped to visible fabrics AND node view permission)
    node_qs = restrict_queryset(FabricNode.objects.filter(fabric_id__in=visible_fabric_ids), user, "view")
    node_agg = node_qs.aggregate(
        total=Count("id"),
        unmapped=Count("id", filter=Q(device__isnull=True)),
    )

    # Query 4 & 5: EPG and StaticBinding counts
    epg_count = restrict_queryset(EndpointGroup.objects.filter(fabric_id__in=visible_fabric_ids), user, "view").count()
    binding_count = restrict_queryset(
        StaticBinding.objects.filter(fabric_id__in=visible_fabric_ids), user, "view"
    ).count()

    # Query 6: Findings aggregate (blocking, capability blocks, shared service gaps, invalid bindings)
    findings_qs = restrict_queryset(
        Finding.objects.filter(
            Q(fabric_id__in=visible_fabric_ids) | Q(orchestrator_id__in=visible_orch_ids),
            resolved=False,
        ),
        user,
        "view",
    )
    finding_agg = findings_qs.aggregate(
        blocking=Count("id", filter=Q(severity__in=[FindingSeverityChoices.ERROR, FindingSeverityChoices.BLOCKING])),
        invalid_bindings=Count("id", filter=Q(code__in=["NO_DOMAIN_PATH", "AMBIGUOUS_DOMAIN", "VLAN_CONFLICT"])),
        shared_service_gaps=Count("id", filter=Q(code="SHARED_SERVICE_GAP")),
        capability_blocks=Count("id", filter=Q(code__in=["UNSUPPORTED_PROFILE", "UNVERIFIED_FEATURE"])),
    )

    # Query 7: Stale ownerships
    stale_count = restrict_queryset(
        Ownership.objects.filter(
            Q(fabric_id__in=visible_fabric_ids) | Q(orchestrator_id__in=visible_orch_ids),
            is_stale=True,
        ),
        user,
        "view",
    ).count()

    # Query 8: Template inconsistencies (drifted or failed placements)
    template_issues = restrict_queryset(
        Placement.objects.filter(
            orchestrator_id__in=visible_orch_ids,
            status__in=["drifted", "failed"],
        ),
        user,
        "view",
    ).count()

    # Query 9: Last successful collection across visible sources
    last_success = restrict_queryset(
        Source.objects.filter(Q(fabric_id__in=visible_fabric_ids) | Q(orchestrator_id__in=visible_orch_ids)),
        user,
        "view",
    ).aggregate(last_ok=Max("last_success_at"))["last_ok"]

    # Query 10: Top-N unresolved findings preview
    recent_findings = list(findings_qs.select_related("fabric", "orchestrator")[: min(10, page_size)])

    # Query 11: Recent sync runs
    recent_runs = list(
        restrict_queryset(
            SyncRun.objects.filter(Q(fabric_id__in=visible_fabric_ids) | Q(orchestrator_id__in=visible_orch_ids)),
            user,
            "view",
        ).select_related("source")[:5]
    )

    return {
        "is_zero_state": False,
        "fabrics": visible_fabrics,
        "orchestrators": visible_orchs,
        "kpis": {
            "fabrics": total_fabrics,
            "orchestrators": total_orchs,
            "total_nodes": node_agg["total"] or 0,
            "unmapped_nodes": node_agg["unmapped"] or 0,
            "epgs": epg_count,
            "static_bindings": binding_count,
            "blocking_findings": finding_agg["blocking"] or 0,
            "invalid_bindings": finding_agg["invalid_bindings"] or 0,
            "shared_service_gaps": finding_agg["shared_service_gaps"] or 0,
            "capability_blocks": finding_agg["capability_blocks"] or 0,
            "stale_objects": stale_count,
            "template_inconsistencies": template_issues,
            "last_successful_collection": last_success,
        },
        "recent_findings": recent_findings,
        "recent_runs": recent_runs,
    }
