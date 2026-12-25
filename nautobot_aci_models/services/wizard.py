"""Design Wizard helpers: recipe arguments, early design checks, and plain-language change descriptions."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.db.models import Q

from nautobot_aci_models.choices import AllocationModeChoices
from nautobot_aci_models.intent.canonical import compute_key_digest
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.paths import describe_access_path
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    AccessPath,
    AciTenant,
    ApplicationProfile,
    BridgeDomain,
    Change,
    Context,
    Domain,
    EndpointGroup,
    EpgDomain,
    GatewaySubnet,
    StaticBinding,
)
from nautobot_aci_models.permissions import has_model_perm, restrict_queryset
from nautobot_aci_models.services.describe_change import record_urls
from nautobot_aci_models.services.validation import resolve_effective_policy_groups_for_path

# Record type -> (plain-language label, APIC class shown to people who know the object model).
RECORD_LABELS: dict[str, tuple[str, str]] = {
    "AciTenant": ("Tenant", "fvTenant"),
    "Context": ("VRF", "fvCtx"),
    "BridgeDomain": ("Bridge domain", "fvBD"),
    "GatewaySubnet": ("Gateway", "fvSubnet"),
    "ApplicationProfile": ("Application profile", "fvAp"),
    "EndpointGroup": ("EPG", "fvAEPg"),
    "EpgDomain": ("Domain link", "fvRsDomAtt"),
    "StaticBinding": ("Port assignment", "fvRsPathAtt"),
}

_WIZARD_MODELS = (
    AciTenant,
    Context,
    ApplicationProfile,
    BridgeDomain,
    EndpointGroup,
    EpgDomain,
    StaticBinding,
    GatewaySubnet,
)


def user_can_save_design(user: Any) -> bool:
    """Return True if ``user`` may add every record type the wizard can create.

    Args:
        user: Requesting user.

    Returns:
        True when a wizard preview can be saved by this user.
    """
    return all(has_model_perm(user, model, "add") for model in _WIZARD_MODELS)


def build_recipe_args(cleaned: dict[str, Any]) -> dict[str, Any]:
    """Translate validated wizard form data into ``network_segment`` recipe arguments.

    Args:
        cleaned: ``NetworkSegmentWizardForm.cleaned_data``.

    Returns:
        JSON-safe ``recipe_args`` accepted by the planner and the REST preview endpoint.
    """
    args: dict[str, Any] = {
        "fabric": cleaned["fabric"].key,
        "tenant": cleaned["tenant"],
        "context": cleaned["context"],
        "application": cleaned["application"],
        "segment": cleaned["segment"],
        "vid": cleaned["vid"],
        "domain": cleaned["domain"].name,
        "paths": sorted(path.path_key for path in cleaned["paths"]),
        "gateway_mode": cleaned["gateway_mode"],
        "gateways": cleaned["gateways"],
    }
    # Omitted options use the recipe default for new records and leave existing records alone.
    for name in ("bd_name", "epg_name", "mode", "immediacy"):
        if cleaned.get(name):
            args[name] = cleaned[name]
    return args


def _check_vlan_pool(domain: Domain, vid: int) -> FindingItem | None:
    """Warn when ``vid`` is not in a static block of the domain's VLAN pool."""
    pool = domain.vlan_pool
    if pool is None:
        return FindingItem(
            code=FindingCode.NO_DOMAIN_PATH,
            severity=FindingSeverity.WARNING,
            field_name="domain",
            message=f"Domain '{domain.name}' has no VLAN pool, so no VLAN is allowed on its ports yet.",
            remediation="Edit the domain and assign a VLAN pool.",
        )
    static_blocks = [blk for blk in pool.blocks.all() if blk.effective_allocation == AllocationModeChoices.STATIC]
    if any(blk.first <= vid <= blk.last for blk in static_blocks):
        return None
    ranges = ", ".join(f"{blk.first}-{blk.last}" for blk in static_blocks) or "none"
    return FindingItem(
        code=FindingCode.NO_DOMAIN_PATH,
        severity=FindingSeverity.WARNING,
        field_name="vid",
        message=f"VLAN {vid} is not in pool '{pool.name}' (static ranges: {ranges}).",
        remediation="Choose a VLAN in the pool, or add a static block that covers it.",
    )


def _check_port(path: AccessPath, domain: Domain) -> list[FindingItem]:
    """Warn when a port has conflicting policy or cannot use the chosen domain."""
    policy_groups, findings = resolve_effective_policy_groups_for_path(path)
    if findings or any(group.aaep_id and group.aaep.domains.filter(pk=domain.pk).exists() for group in policy_groups):
        return findings
    return [
        FindingItem(
            code=FindingCode.NO_DOMAIN_PATH,
            severity=FindingSeverity.WARNING,
            field_name="paths",
            message=f"{path.port_label} is not set up to use domain '{domain.name}'.",
            remediation="Give the port a policy group whose AAEP includes this domain.",
        )
    ]


def _check_vlan_reuse(user: Any, cleaned: dict[str, Any], epg_name: str) -> FindingItem | None:
    """Warn when another EPG already uses the VLAN on one of the chosen leaves."""
    leaf_ids = {leaf_id for path in cleaned["paths"] for leaf_id in path.leaf_ids}
    vid = cleaned["vid"]
    conflicts = (
        StaticBinding.objects.filter(fabric=cleaned["fabric"], encap_vid=vid)
        .filter(
            Q(path__node_id__in=leaf_ids)
            | Q(path__peer_node_id__in=leaf_ids)
            | Q(path__protection_group__node_a_id__in=leaf_ids)
            | Q(path__protection_group__node_b_id__in=leaf_ids)
        )
        .exclude(
            epg__name=epg_name,
            epg__application__name=cleaned["application"],
            epg__application__tenant__name=cleaned["tenant"],
        )
    )
    if not conflicts.exists():
        return None
    # Name the other EPG only if this user is allowed to see it.
    visible = restrict_queryset(conflicts, user, "view").select_related("epg", "path").first()
    other = f"EPG '{visible.epg.name}' on {visible.path.port_label}" if visible else "another EPG on the same leaf"
    return FindingItem(
        code=FindingCode.VLAN_CONFLICT,
        severity=FindingSeverity.WARNING,
        field_name="vid",
        message=f"VLAN {vid} is already used by {other}.",
        remediation="Two EPGs on one leaf need different VLANs, unless their ports use port-local VLAN scope.",
    )


def _check_existing_routing(cleaned: dict[str, Any]) -> FindingItem | None:
    """Warn when the gateway is said to be outside ACI but the reused bridge domain is routed by ACI."""
    name = cleaned.get("bd_name") or f"bd-{cleaned['segment']}"
    routed = BridgeDomain.objects.filter(
        fabric=cleaned["fabric"], tenant__name=cleaned["tenant"], name=name, unicast_routing=True
    )
    if cleaned["gateway_mode"] != "external" or not routed.exists():
        return None
    return FindingItem(
        code=FindingCode.GATEWAY_CUTOVER_REQUIRED,
        severity=FindingSeverity.WARNING,
        field_name="gateway_mode",
        message=f"Bridge domain '{name}' is already routed by ACI, and this design leaves it that way.",
        remediation="Choose On ACI, or use a different network name. To turn routing off, edit the bridge domain.",
    )


def check_segment_design(user: Any, cleaned: dict[str, Any]) -> list[FindingItem]:
    """Report problems that would stop the design working even though its records are valid.

    These never block saving, because an offline design may be completed later. The Mapping
    Checklist remains the full validation.

    Args:
        user: Requesting user, used to avoid naming records they cannot view.
        cleaned: ``NetworkSegmentWizardForm.cleaned_data``.

    Returns:
        Warnings in display order.
    """
    findings: list[FindingItem] = []
    vid, infra_vlan = cleaned["vid"], cleaned["fabric"].infra_vlan
    if infra_vlan and vid == infra_vlan:
        findings.append(
            FindingItem(
                code=FindingCode.VLAN_CONFLICT,
                severity=FindingSeverity.WARNING,
                field_name="vid",
                message=f"VLAN {vid} is reserved as this fabric's infrastructure VLAN.",
                remediation="Choose a different VLAN.",
            )
        )
    pool_finding = _check_vlan_pool(cleaned["domain"], vid)
    if pool_finding:
        findings.append(pool_finding)
    epg_name = cleaned.get("epg_name") or f"epg-{cleaned['segment']}"
    for finding in (_check_vlan_reuse(user, cleaned, epg_name), _check_existing_routing(cleaned)):
        if finding:
            findings.append(finding)
    for path in cleaned["paths"]:
        findings.extend(_check_port(path, cleaned["domain"]))
    return findings


def _scope(key: list[Any]) -> str:
    """Return the readable parent chain of a record key, without the fabric."""
    names: list[str] = []
    parent = key[1] if len(key) > 1 else None
    while isinstance(parent, list) and parent[0] != "Fabric":
        names.append(str(parent[-1]))
        parent = parent[1]
    return " / ".join(reversed(names))


def _record_name(key: list[Any]) -> str:
    """Return the readable name of a record key."""
    if key[0] == "StaticBinding":
        return describe_access_path(key[2][2])
    return str(key[-1][-1]) if isinstance(key[-1], list) else str(key[-1])


def _apic_dn(key: list[Any]) -> str:
    """Return the APIC distinguished name of a record the wizard can create."""
    record_type, parent, name = key[0], key[1], key[-1]
    if record_type == "AciTenant":
        return f"uni/tn-{name}"
    if record_type == "EpgDomain":
        return f"{_apic_dn(parent)}/rsdomAtt-[uni/phys-{name[-1]}]"
    if record_type == "StaticBinding":
        return f"{_apic_dn(parent)}/rspathAtt-[{name[-1]}]"
    if record_type == "GatewaySubnet":
        return f"{_apic_dn(parent)}/subnet-[{name}]"
    prefix = {"Context": "ctx", "BridgeDomain": "BD", "ApplicationProfile": "ap", "EndpointGroup": "epg"}[record_type]
    return f"{_apic_dn(parent)}/{prefix}-{name}"


def _record_note(record_type: str, record: dict[str, Any]) -> str:
    """Return the one fact about a record a reviewer most needs to see."""
    fields, refs = record.get("fields", {}), record.get("refs", {})
    if record_type == "StaticBinding":
        tagging = {"regular": "tagged", "native": "native VLAN", "untagged": "untagged"}
        return f"VLAN {fields.get('encap_vid')}, {tagging.get(fields.get('mode'), fields.get('mode'))}"
    if record_type == "BridgeDomain":
        routing = "Routed by ACI" if fields.get("unicast_routing") else "Layer 2 only"
        return f"{routing}, in VRF {_record_name(refs['context'])}" if refs.get("context") else routing
    if record_type == "EndpointGroup" and refs.get("bridge_domain"):
        return f"Uses {_record_name(refs['bridge_domain'])}"
    return ""


def _display_value(value: Any) -> str:
    """Format one before/after value for a reviewer."""
    if value is None or value in ("", []):
        return "not set"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list) and isinstance(value[0], str) and value[0] in INTENT_MODEL_REGISTRY:
        return _record_name(value)
    return str(value)


def _changes(operation: dict[str, Any]) -> list[dict[str, str]]:
    """List the fields an update would change, with old and new values."""
    model = INTENT_MODEL_REGISTRY[operation["target"]]
    changes: list[dict[str, str]] = []
    for part in ("fields", "refs"):
        before, after = operation["before"].get(part, {}), operation["after"].get(part, {})
        for name in sorted(set(before) | set(after)):
            if before.get(name) == after.get(name):
                continue
            try:
                label = str(model._meta.get_field(name).verbose_name)
            except (FieldDoesNotExist, AttributeError):
                label = name.replace("_", " ")
            changes.append(
                {"field": label, "before": _display_value(before.get(name)), "after": _display_value(after.get(name))}
            )
    return changes


def describe_operations(change: Change, user: Any) -> list[dict[str, Any]]:
    """Describe each wizard change operation in plain language, with its APIC DN for experts.

    Args:
        change: Previewed or committed ``Change``.
        user: Requesting user; only records they may view are linked.

    Returns:
        Rows with ``op``, ``label``, ``apic_class``, ``name``, ``scope``, ``note``, ``changes``, ``dn``, and ``url``.
    """
    urls = record_urls([operation["key"] for operation in change.operations], user)
    rows = []
    for operation in change.operations:
        record_type, key = operation["target"], operation["key"]
        label, apic_class = RECORD_LABELS[record_type]
        rows.append(
            {
                "op": operation["op"],
                "label": label,
                "apic_class": apic_class,
                "name": _record_name(key),
                "scope": _scope(key),
                "note": _record_note(record_type, operation["after"]),
                "changes": _changes(operation) if operation["op"] == "update" else [],
                "dn": _apic_dn(key),
                "url": urls.get(compute_key_digest(key)),
            }
        )
    return rows


def _readable_message(finding: FindingItem) -> str:
    """Replace the record key a planner message quotes with the record's name."""
    key = finding.record_key
    if not key:
        return finding.message
    message = finding.message.replace(str(key), f"'{_record_name(key)}'")
    return message.replace(key[0], RECORD_LABELS.get(key[0], (key[0], ""))[0])


def visible_findings(findings: list[FindingItem]) -> list[dict[str, Any]]:
    """Serialize findings, replacing one-per-record permission findings with a single explanation.

    Args:
        findings: Planner findings followed by design warnings.

    Returns:
        Finding dictionaries in display order.
    """
    denied = [
        item
        for item in findings
        if item.code == FindingCode.READ_ONLY_AUTHORITY and item.message.startswith("User lacks")
    ]
    shown = [{**item.to_dict(), "message": _readable_message(item)} for item in findings if item not in denied]
    if denied:
        shown.insert(
            0,
            {
                "severity": FindingSeverity.BLOCKING,
                "code": FindingCode.READ_ONLY_AUTHORITY,
                "message": "Your account can preview this design but cannot save it.",
                "remediation": "Ask an administrator for the ACI Models Operator permission.",
            },
        )
    return shown


def saved_design_links(user: Any, change: Change) -> dict[str, Any]:
    """Find the saved EPG and port assignments a user may open next.

    Args:
        user: Requesting user.
        change: Committed ``Change``.

    Returns:
        Dictionary with ``epg`` (or None) and ``bindings``.
    """
    digests: dict[str, list[str]] = {"EndpointGroup": [], "StaticBinding": []}
    for operation in change.operations:
        if operation["target"] in digests:
            digests[operation["target"]].append(compute_key_digest(operation["key"]))
    epgs = EndpointGroup.objects.filter(key_digest__in=digests["EndpointGroup"])
    bindings = StaticBinding.objects.filter(key_digest__in=digests["StaticBinding"]).select_related("path")
    return {
        "epg": restrict_queryset(epgs, user, "view").first(),
        "bindings": list(restrict_queryset(bindings, user, "view").order_by("path__path_key")),
    }
