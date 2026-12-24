"""Transactional preview and digest-gated commit service for intent-v1 documents and recipes."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from nautobot.extras.models import Status

from nautobot_aci_models.choices import AuthorityChoices, PlanStatusChoices
from nautobot_aci_models.intent.canonical import (
    CanonicalCodecError,
    canonical_json_bytes,
    compute_key_digest,
    sha256_canonical,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.intent.recipes import RECIPE_COMPILERS
from nautobot_aci_models.intent.registry import RECORD_SCHEMAS, validate_intent_document
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Fabric,
    Finding,
    Orchestrator,
    ReviewPlan,
)
from nautobot_aci_models.permissions import has_model_perm, user_can_access_object
from nautobot_aci_models.services.exporter import serialize_model_instance

PLAN_COMMIT_TTL_MINUTES = 30
PLAN_RETENTION_HOURS = 24


class PlanConflictError(Exception):
    """Raised on HTTP 409 conflicts (stale base revision, digest mismatch, or request_id payload conflict)."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize plan conflict error with code and sanitized message."""
        self.code = code
        self.message = message
        super().__init__(message)


class PlanPermissionError(Exception):
    """Raised on HTTP 403 authorization failures."""


def _resolve_root(root_key: list[Any]) -> Fabric | Orchestrator | None:
    """Resolve an existing Fabric or Orchestrator from ``[RootType, slug]``."""
    if not isinstance(root_key, list) or len(root_key) != 2:
        return None
    if root_key[0] == "Fabric":
        return Fabric.objects.filter(key=root_key[1]).first()
    if root_key[0] == "Orchestrator":
        return Orchestrator.objects.filter(key=root_key[1]).first()
    return None


def compute_base_revision(root_key: list[Any], record_keys: list[list[Any]]) -> str:
    """Compute a deterministic SHA-256 revision digest over existing affected records and their authority.

    Args:
        root_key: Document root key ``["Fabric", slug]`` or ``["Orchestrator", slug]``.
        record_keys: List of canonical record keys affected by a plan.

    Returns:
        64-character hex SHA-256 revision digest.
    """
    snapshot: list[dict[str, Any]] = []
    root_obj = _resolve_root(root_key)
    if root_obj is not None:
        snapshot.append(
            {
                "key": root_obj.get_intent_key(),
                "authority": root_obj.authority,
                "record": serialize_model_instance(root_obj),
            }
        )
    by_type: dict[str, list[str]] = {}
    for key in record_keys:
        if key[0] in INTENT_MODEL_REGISTRY:
            by_type.setdefault(key[0], []).append(compute_key_digest(key))

    for rtype in sorted(by_type):
        model_cls = INTENT_MODEL_REGISTRY[rtype]
        for obj in model_cls.objects.filter(key_digest__in=by_type[rtype]).order_by("key_digest"):
            snapshot.append(
                {
                    "key": obj.get_intent_key(),
                    "authority": obj.authority,
                    "record": serialize_model_instance(obj),
                }
            )
    return sha256_canonical(snapshot)


def _lookup_existing_by_key(key: list[Any]) -> Any:
    """Look up an existing intent model instance by its canonical key digest."""
    model_cls = INTENT_MODEL_REGISTRY.get(key[0])
    if model_cls is None:
        return None
    digest = compute_key_digest(key)
    return model_cls.objects.filter(key_digest=digest).first()


def _merge_record(existing_rec: dict[str, Any], incoming_rec: dict[str, Any]) -> dict[str, Any]:
    """Apply merge semantics: omitted fields preserve existing values, explicit null clears nullable fields."""
    merged_fields = dict(existing_rec.get("fields", {}))
    for k, v in incoming_rec.get("fields", {}).items():
        if v is None:
            merged_fields.pop(k, None)
        else:
            merged_fields[k] = v

    merged_refs = dict(existing_rec.get("refs", {}))
    for k, v in incoming_rec.get("refs", {}).items():
        if v is None:
            merged_refs.pop(k, None)
        else:
            merged_refs[k] = v

    return {"key": incoming_rec["key"], "fields": merged_fields, "refs": merged_refs}


def preview_plan(
    user: Any,
    *,
    document: dict[str, Any] | None = None,
    recipe: str | None = None,
    recipe_args: dict[str, Any] | None = None,
    request_id: str | None = None,
    expected_base_revision: str | None = None,
) -> tuple[ReviewPlan | None, list[FindingItem]]:
    """Validate and diff an inline ``intent-v1`` document or recipe without writing inventory.

    Persists an immutable short-lived ``ReviewPlan`` (30-min commit window, 24-hour retention)
    together with any findings.

    Args:
        user: Authenticated requesting user.
        document: Optional inline ``nautobot-aci/intent/v1`` document.
        recipe: Optional recipe name (``network_segment``, ``application_tiers``, ``segment_to_esg``, ``place_template``).
        recipe_args: Arguments for ``recipe``.
        request_id: Optional client idempotency UUID.
        expected_base_revision: Optional caller-supplied base revision to verify against drift.

    Returns:
        Tuple ``(ReviewPlan_or_None, findings)``.
    """
    findings: list[FindingItem] = []

    if (document is None and not recipe) or (document is not None and recipe):
        return None, [
            FindingItem(
                code=FindingCode.INVALID_RECORD,
                severity=FindingSeverity.ERROR,
                message="Provide exactly one of 'document' or 'recipe'.",
            )
        ]

    if recipe:
        compiler = RECIPE_COMPILERS.get(recipe)
        if compiler is None:
            return None, [
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.ERROR,
                    message=f"Unknown recipe '{recipe}'.",
                )
            ]
        document, recipe_findings = compiler(recipe_args or {})
        findings.extend(recipe_findings)
        if document is None:
            return None, findings

    normalized_doc, val_findings = validate_intent_document(document)
    findings.extend(val_findings)
    if normalized_doc is None:
        return None, findings

    root_key = normalized_doc["root"]
    existing_root = _resolve_root(root_key)

    # Check existing records so topological sort knows which referenced keys already exist in DB.
    existing_map: dict[bytes, Any] = {}
    external_keys: set[bytes] = set()
    if existing_root is not None:
        external_keys.add(canonical_json_bytes(existing_root.get_intent_key()))
        is_fabric = isinstance(existing_root, Fabric)
        expected_root_type = "Fabric" if is_fabric else "Orchestrator"
        for rtype, model_cls in INTENT_MODEL_REGISTRY.items():
            if rtype in ("Fabric", "Orchestrator"):
                continue
            if RECORD_SCHEMAS[rtype].root_type != expected_root_type and rtype not in (
                "Transport",
                "TepPool",
                "TepAddress",
            ):
                continue
            if is_fabric and not hasattr(model_cls, "fabric_id"):
                continue
            if not is_fabric and not hasattr(model_cls, "orchestrator_id"):
                continue
            fkw = {"fabric_id": existing_root.pk} if is_fabric else {"orchestrator_id": existing_root.pk}
            for ck in model_cls.objects.filter(**fkw).values_list("canonical_key", flat=True):
                if ck:
                    external_keys.add(ck.encode("utf-8"))

    ordered_records, sort_findings = sort_records_topologically(
        normalized_doc["records"],
        external_keys=external_keys,
    )
    findings.extend(sort_findings)
    if any(f.is_blocking for f in findings):
        return None, findings

    normalized_doc["records"] = ordered_records
    input_digest = sha256_canonical(normalized_doc)

    # Check request_id replay / conflict
    parsed_req_id = None
    if request_id:
        parsed_req_id = uuid.UUID(str(request_id))
        prior = ReviewPlan.objects.filter(created_by=user, request_id=parsed_req_id).first()
        if prior is not None:
            if prior.input_digest == input_digest and prior.root_key == root_key:
                return prior, findings
            raise PlanConflictError("REQUEST_ID_CONFLICT", "request_id was already used with different input.")

    record_keys = [r["key"] for r in ordered_records]
    base_revision = compute_base_revision(root_key, record_keys)
    if expected_base_revision and expected_base_revision != base_revision:
        raise PlanConflictError("STALE_REVISION", "Base revision has changed since caller last inspected the root.")

    operations: list[dict[str, Any]] = []
    counts = {"create": 0, "update": 0, "noop": 0, "blocked": 0}

    for rec in ordered_records:
        key = rec["key"]
        rtype = key[0]
        model_cls = INTENT_MODEL_REGISTRY[rtype]
        existing = _lookup_existing_by_key(key)
        existing_map[canonical_json_bytes(key)] = existing

        # Permission check per record type
        action = "change" if existing is not None else "add"
        if not has_model_perm(user, model_cls, action):
            counts["blocked"] += 1
            findings.append(
                FindingItem(
                    code=FindingCode.READ_ONLY_AUTHORITY,
                    severity=FindingSeverity.BLOCKING,
                    record_key=key,
                    message=f"User lacks '{action}' permission for {rtype}.",
                )
            )
            operations.append(
                {"op": "blocked", "key": key, "before": None, "after": rec, "depends_on": [], "target": rtype}
            )
            continue

        if existing is not None:
            if existing.authority != AuthorityChoices.LOCAL:
                counts["blocked"] += 1
                findings.append(
                    FindingItem(
                        code=FindingCode.READ_ONLY_AUTHORITY,
                        severity=FindingSeverity.BLOCKING,
                        record_key=key,
                        message=f"Record {key} has authority='{existing.authority}' and cannot be edited directly.",
                    )
                )
                operations.append(
                    {
                        "op": "blocked",
                        "key": key,
                        "before": serialize_model_instance(existing),
                        "after": rec,
                        "depends_on": [],
                        "target": rtype,
                    }
                )
                continue
            before_rec = serialize_model_instance(existing)
            after_rec = _merge_record(before_rec, rec)
            if canonical_json_bytes(before_rec) == canonical_json_bytes(after_rec):
                counts["noop"] += 1
                operations.append(
                    {
                        "op": "noop",
                        "key": key,
                        "before": before_rec,
                        "after": after_rec,
                        "depends_on": [],
                        "target": rtype,
                    }
                )
            else:
                counts["update"] += 1
                operations.append(
                    {
                        "op": "update",
                        "key": key,
                        "before": before_rec,
                        "after": after_rec,
                        "depends_on": [],
                        "target": rtype,
                    }
                )
        else:
            counts["create"] += 1
            operations.append(
                {"op": "create", "key": key, "before": None, "after": rec, "depends_on": [], "target": rtype}
            )

    digest = sha256_canonical(
        {
            "input_digest": input_digest,
            "root": root_key,
            "user_id": str(user.pk),
            "base_revision": base_revision,
            "operations": operations,
        }
    )
    now = timezone.now()
    plan = ReviewPlan.objects.create(
        fabric=existing_root if isinstance(existing_root, Fabric) else None,
        orchestrator=existing_root if isinstance(existing_root, Orchestrator) else None,
        root_key=root_key,
        created_by=user,
        request_id=parsed_req_id,
        plan_kind=f"recipe:{recipe}" if recipe else "intent_import",
        base_revision=base_revision,
        input_digest=input_digest,
        digest=digest,
        status=PlanStatusChoices.PREVIEW,
        expires_at=now + timedelta(minutes=PLAN_COMMIT_TTL_MINUTES),
        purge_at=now + timedelta(hours=PLAN_RETENTION_HOURS),
        counts=counts,
        operations=operations,
        normalized_document=normalized_doc,
    )

    # Persist findings linked to this plan
    for f in findings:
        Finding.objects.create(
            fabric=plan.fabric,
            orchestrator=plan.orchestrator,
            review_plan=plan,
            record_key=f.record_key,
            field_name=f.field_name,
            code=f.code,
            severity=f.severity,
            message=f.message,
            remediation=f.remediation,
        )

    return plan, findings


def _apply_record_operation(
    op: dict[str, Any],
    resolved_cache: dict[bytes, Any],
    default_status: Status | None,
) -> Any:
    """Create or update one Django model instance from a normalized intent record dict."""
    rec = op["after"]
    key = rec["key"]
    rtype = key[0]
    model_cls = INTENT_MODEL_REGISTRY[rtype]
    schema = RECORD_SCHEMAS[rtype]
    fields_data = rec.get("fields", {})
    refs_data = rec.get("refs", {})

    def _get_ref(ref_key: list[Any]) -> Any:
        kb = canonical_json_bytes(ref_key)
        if kb in resolved_cache:
            return resolved_cache[kb]
        obj = _lookup_existing_by_key(ref_key)
        if obj is None:
            raise ValidationError(f"Referenced record {ref_key} does not exist.")
        resolved_cache[kb] = obj
        return obj

    existing = _lookup_existing_by_key(key)
    obj = existing if existing is not None else model_cls()

    # Populate key fields from structured key tuple
    _assign_key_parts_to_model(obj, rtype, key[1:], _get_ref)

    # Populate scalar / JSON fields
    for fname, val in fields_data.items():
        if fname in ("filter",) and rtype in ("FilterEntry", "SubjectFilter"):
            setattr(obj, "aci_filter", val)
        elif hasattr(obj, fname):
            setattr(obj, fname, val)

    # Populate single FK refs (non-M2M)
    m2m_pending: dict[str, list[Any]] = {}
    for rname, rval in refs_data.items():
        spec = schema.refs.get(rname, "")
        base = spec[:-1] if spec.endswith("?") else spec
        if base.startswith("ref:"):
            if rval is not None:
                setattr(obj, rname, _get_ref(rval))
            else:
                setattr(obj, rname, None)
        elif base.startswith("ref_set:"):
            m2m_pending[rname] = [_get_ref(item) for item in (rval or [])]

    if existing is None and rtype in ("Fabric", "Orchestrator") and default_status is not None and not obj.status_id:
        obj.status = default_status

    obj.validated_save()

    for m2m_name, target_objs in m2m_pending.items():
        getattr(obj, m2m_name).set(target_objs)

    resolved_cache[canonical_json_bytes(key)] = obj
    return obj


def _assign_key_parts_to_model(obj: Any, rtype: str, parts: list[Any], get_ref: Any) -> None:
    """Assign positional canonical key parts onto concrete Django model fields."""
    if rtype == "Fabric":
        obj.key = parts[0]
    elif rtype == "Orchestrator":
        obj.key = parts[0]
    elif rtype == "Pod":
        obj.fabric = get_ref(parts[0])
        obj.number = parts[1]
    elif rtype == "ControllerMember":
        obj.fabric = get_ref(parts[0])
        obj.member_id = parts[1]
    elif rtype == "FabricNode":
        obj.fabric = get_ref(parts[0])
        obj.node_id = parts[1]
    elif rtype == "NodeLink":
        obj.fabric = get_ref(parts[0])
        _, obj.port_a = parts[1].split(":", 1)
        _, obj.port_b = parts[2].split(":", 1)
    elif rtype == "ProtectionGroup":
        obj.fabric = get_ref(parts[0])
        obj.group_id = parts[1]
    elif rtype == "FabricExtender":
        obj.leaf = get_ref(parts[0])
        obj.fex_id = parts[1]
    elif rtype == "AccessPath":
        obj.fabric = get_ref(parts[0])
        obj.path_key = parts[1]
    elif rtype == "PathMember":
        obj.path = get_ref(parts[0])
        obj.node = get_ref(parts[1])
        obj.fex_id, obj.module, obj.port, obj.subport = parts[2], parts[3], parts[4], parts[5]
    elif rtype == "VlanPool":
        obj.fabric, obj.name, obj.allocation = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "VlanBlock":
        obj.pool, obj.first, obj.last = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "Domain":
        obj.fabric, obj.kind, obj.provider, obj.name = get_ref(parts[0]), parts[1], parts[2], parts[3]
    elif rtype in ("AttachableEntityProfile", "InterfaceProfile", "SwitchProfile", "AciTenant", "ResiliencyGroup"):
        obj.fabric, obj.name = get_ref(parts[0]), parts[1]
    elif rtype in ("InterfacePolicy", "PolicyGroup", "FabricPolicy"):
        obj.fabric, obj.kind, obj.name = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "SwitchSelector":
        obj.profile, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "NodeBlock":
        obj.selector, obj.first, obj.last = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "PortSelector":
        obj.interface_profile, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "PortBlock":
        obj.selector, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "DirectPort":
        obj.node, obj.coordinates = get_ref(parts[0]), parts[1]
    elif rtype in (
        "Context",
        "BridgeDomain",
        "ApplicationProfile",
        "Filter",
        "ContractInterface",
        "L2Out",
        "L3Out",
        "RouteProfile",
        "ServiceCluster",
        "ServiceGraph",
        "RedirectPolicy",
        "RelayPolicy",
    ):
        obj.tenant, obj.name = get_ref(parts[0]), parts[1]
    elif rtype in ("EndpointGroup", "SecurityGroup"):
        obj.application, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "GatewaySubnet":
        owner = get_ref(parts[0])
        if parts[0][0] == "BridgeDomain":
            obj.bridge_domain = owner
        else:
            obj.epg = owner
        obj.address_with_mask = parts[1]
    elif rtype == "EpgDomain":
        obj.epg, obj.domain = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "StaticBinding":
        obj.epg, obj.path = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "AaepBinding":
        obj.aaep, obj.epg = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "FilterEntry":
        obj.aci_filter, obj.name = get_ref(parts[0]), parts[1]
    elif rtype in ("Contract", "ManagementEpg"):
        obj.tenant, obj.kind, obj.name = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "Subject":
        obj.contract, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "SubjectFilter":
        obj.subject, obj.direction, obj.aci_filter = get_ref(parts[0]), parts[1], get_ref(parts[2])
    elif rtype == "ContractBinding":
        tgt = get_ref(parts[0])
        tgt_field = {
            "EndpointGroup": "epg",
            "SecurityGroup": "esg",
            "ExternalEpg": "external_epg",
            "ManagementEpg": "management_epg",
            "Context": "context",
        }[parts[0][0]]
        setattr(obj, tgt_field, tgt)
        obj.role = parts[1]
        ref = get_ref(parts[2])
        if parts[2][0] == "Contract":
            obj.contract = ref
        else:
            obj.contract_interface = ref
    elif rtype == "ContractInheritance":
        obj.epg, obj.source_epg = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "VmmController":
        obj.domain, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "WorkloadBinding":
        obj.epg, obj.interface_key = get_ref(parts[0]), parts[1]
    elif rtype == "ContainerMapping":
        obj.fabric, obj.cluster_key, obj.kind, obj.namespace, obj.resource = (
            get_ref(parts[0]),
            parts[1],
            parts[2],
            parts[3],
            parts[4],
        )
    elif rtype == "MicroCriterion":
        obj.micro_epg, obj.group, obj.sequence = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "SecuritySelector":
        obj.esg, obj.kind, obj.selector_key = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "L2Attachment":
        obj.l2out, obj.node_profile, obj.interface_profile, obj.path = (
            get_ref(parts[0]),
            parts[1],
            parts[2],
            get_ref(parts[3]),
        )
    elif rtype == "BdOutside":
        obj.bridge_domain, obj.l3out = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "LogicalNodeProfile":
        obj.l3out, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "RoutedNode":
        obj.profile, obj.node = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "LogicalInterfaceProfile":
        obj.node_profile, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "RoutedAttachment":
        obj.profile = get_ref(parts[0])
    elif rtype == "RoutedAddress":
        obj.attachment, obj.side, obj.address_with_mask = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "BgpPeer":
        parent = get_ref(parts[0])
        if parts[0][0] == "RoutedNode":
            obj.routed_node = parent
        else:
            obj.routed_attachment = parent
        obj.neighbor_prefix = parts[1]
    elif rtype == "StaticRoute":
        obj.routed_node, obj.prefix = get_ref(parts[0]), parts[1]
    elif rtype == "NextHop":
        obj.route, obj.address = get_ref(parts[0]), parts[1]
    elif rtype == "ExternalEpg":
        parent = get_ref(parts[0])
        if parts[0][0] == "L2Out":
            obj.l2out = parent
        else:
            obj.l3out = parent
        obj.name = parts[1]
    elif rtype == "ExternalSubnet":
        obj.external_epg, obj.prefix = get_ref(parts[0]), parts[1]
    elif rtype == "RouteTerm":
        obj.profile, obj.sequence = get_ref(parts[0]), parts[1]
    elif rtype == "RouteAssignment":
        tgt = get_ref(parts[0])
        tgt_field = {
            "L3Out": "l3out",
            "ExternalEpg": "external_epg",
            "ExternalSubnet": "external_subnet",
            "BgpPeer": "bgp_peer",
        }[parts[0][0]]
        setattr(obj, tgt_field, tgt)
        obj.direction, obj.profile = parts[1], get_ref(parts[2])
    elif rtype == "SharedService":
        obj.provider_context, obj.consumer_context, obj.contract = (
            get_ref(parts[0]),
            get_ref(parts[1]),
            get_ref(parts[2]),
        )
    elif rtype == "MulticastPolicy":
        obj.context, obj.family, obj.name = get_ref(parts[0]), parts[1], parts[2]
    elif rtype in ("RemoteLocation", "ExternalDomain"):
        obj.fabric, obj.key = get_ref(parts[0]), parts[1]
    elif rtype in ("TepPool", "TepAddress"):
        owner = get_ref(parts[0])
        owner_field = {"Pod": "pod", "RemoteLocation": "remote_location", "Site": "site"}[parts[0][0]]
        setattr(obj, owner_field, owner)
        obj.kind = parts[1]
        if rtype == "TepPool":
            obj.cidr = parts[2]
        else:
            obj.address = parts[2]
    elif rtype == "Transport":
        root = get_ref(parts[0])
        if parts[0][0] == "Fabric":
            obj.fabric = root
        else:
            obj.orchestrator = root
        obj.name = parts[1]
    elif rtype == "TransportEnd":
        obj.transport, obj.node, obj.port, obj.encap_vid = get_ref(parts[0]), get_ref(parts[1]), parts[2], parts[3]
    elif rtype == "OverlayPeer":
        obj.transport, obj.local_node, obj.remote_address, obj.af = (
            get_ref(parts[0]),
            get_ref(parts[1]),
            parts[2],
            parts[3],
        )
    elif rtype in ("Site", "OrchestratedTenant", "CloudSite"):
        obj.orchestrator, obj.key = get_ref(parts[0]), parts[1]
    elif rtype == "SiteConnection":
        obj.orchestrator, obj.site_a, obj.site_b = get_ref(parts[0]), get_ref(parts[1]), get_ref(parts[2])
    elif rtype == "TenantPlacement":
        obj.orchestrated_tenant, obj.site = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "Schema":
        obj.orchestrator, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "Template":
        obj.orchestrator, obj.scope_key, obj.name = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "TemplateDependency":
        obj.template, obj.requires = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "Placement":
        obj.template, obj.site = get_ref(parts[0]), get_ref(parts[1])
    elif rtype == "TemplateObject":
        obj.template, obj.kind, obj.relative_key = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "SiteOverride":
        obj.template_object, obj.site, obj.field = get_ref(parts[0]), get_ref(parts[1]), parts[2]
    elif rtype == "Realization":
        obj.template_object, obj.site, obj.local_key = get_ref(parts[0]), get_ref(parts[1]), parts[2]
    elif rtype == "CloudMapping":
        obj.cloud_site, obj.region, obj.network_key = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "Handoff":
        obj.fabric, obj.external_domain, obj.name = get_ref(parts[0]), get_ref(parts[1]), parts[2]
    elif rtype in ("ServiceMember", "ServiceConnector"):
        obj.cluster, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "GraphNode":
        obj.graph, obj.name = get_ref(parts[0]), parts[1]
    elif rtype == "GraphEdge":
        obj.graph, obj.source, obj.destination = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "RedirectDestination":
        obj.policy, obj.address = get_ref(parts[0]), parts[1]
    elif rtype == "GraphBinding":
        obj.subject, obj.graph, obj.node, obj.side = get_ref(parts[0]), get_ref(parts[1]), get_ref(parts[2]), parts[3]
    elif rtype == "VsanBlock":
        obj.domain, obj.first, obj.last = get_ref(parts[0]), parts[1], parts[2]
    elif rtype == "StorageAttachment":
        obj.epg, obj.path, obj.vsan = get_ref(parts[0]), get_ref(parts[1]), parts[2]
    elif rtype == "ManagementAddress":
        tgt = get_ref(parts[0])
        if parts[0][0] == "FabricNode":
            obj.node = tgt
        else:
            obj.controller_member = tgt
        obj.kind, obj.family = parts[1], parts[2]
    elif rtype == "PolicyAssignment":
        obj.policy = get_ref(parts[0])
        tgt = get_ref(parts[1])
        tgt_field = {"Fabric": "target_fabric", "Pod": "target_pod", "FabricNode": "target_node"}[parts[1][0]]
        setattr(obj, tgt_field, tgt)


def commit_plan(
    user: Any,
    plan: ReviewPlan,
    *,
    digest: str,
    request_id: str | None = None,
) -> ReviewPlan:
    """Commit an approved ``ReviewPlan`` transactionally to Nautobot with full rollback on any error.

    Enforces:
    - Same-user ownership (different users cannot replay or commit another user's plan)
    - Exact reviewed digest match
    - 30-minute expiry check
    - Idempotent replay for the same ``commit_request_id``
    - Locking existing root in ``transaction.atomic()`` and rechecking ``base_revision`` (409 on drift)
    - Re-checking current permissions on execution
    - Persisting failure status outside the rolled-back transaction

    Args:
        user: Authenticated user committing the plan.
        plan: Target ``ReviewPlan`` instance.
        digest: Reviewed SHA-256 digest presented by caller.
        request_id: Client idempotency UUID.

    Returns:
        Updated ``ReviewPlan`` instance.
    """
    if plan.created_by_id != user.pk:
        raise PlanPermissionError("A ReviewPlan can only be committed by the user who created it.")

    parsed_req = uuid.UUID(str(request_id)) if request_id else None

    if plan.status == PlanStatusChoices.COMMITTED:
        if parsed_req and plan.commit_request_id == parsed_req and plan.digest == digest:
            return plan
        raise PlanConflictError("ALREADY_COMMITTED", "ReviewPlan has already been committed.")

    if plan.digest != digest:
        raise PlanConflictError("DIGEST_MISMATCH", "Submitted digest does not match the reviewed plan digest.")

    if timezone.now() > plan.expires_at:
        plan.status = PlanStatusChoices.EXPIRED
        plan.save(update_fields=["status", "last_updated"])
        raise PlanConflictError(
            "PLAN_EXPIRED", "ReviewPlan commit window (30 minutes) has expired; generate a new preview."
        )

    if any(op["op"] == "blocked" for op in plan.operations):
        raise PlanConflictError("PLAN_BLOCKED", "ReviewPlan contains blocked operations and cannot be committed.")

    # Recheck permissions right before commit (handles permission revocation between preview & commit).
    for op in plan.operations:
        if op["op"] in ("create", "update"):
            model_cls = INTENT_MODEL_REGISTRY[op["target"]]
            action = "add" if op["op"] == "create" else "change"
            if not has_model_perm(user, model_cls, action):
                raise PlanPermissionError(f"User no longer holds '{action}' permission for {op['target']}.")

    if plan.fabric_id and not user_can_access_object(user, plan.fabric, "view"):
        raise PlanPermissionError("User no longer has access to the target Fabric.")
    if plan.orchestrator_id and not user_can_access_object(user, plan.orchestrator, "view"):
        raise PlanPermissionError("User no longer has access to the target Orchestrator.")

    default_status = Status.objects.filter(name="Planned").first()
    applied_counts = {"created": 0, "updated": 0, "noop": 0}
    resolved_cache: dict[bytes, Any] = {}

    try:
        with transaction.atomic():
            # Lock the plan row and root row(s) in deterministic order.
            locked_plan = ReviewPlan.objects.select_for_update().get(pk=plan.pk)
            if locked_plan.status == PlanStatusChoices.COMMITTED:
                if parsed_req and locked_plan.commit_request_id == parsed_req:
                    return locked_plan
                raise PlanConflictError("ALREADY_COMMITTED", "ReviewPlan was concurrently committed.")

            if locked_plan.fabric_id:
                Fabric.objects.select_for_update().filter(pk=locked_plan.fabric_id).first()
            elif locked_plan.orchestrator_id:
                Orchestrator.objects.select_for_update().filter(pk=locked_plan.orchestrator_id).first()

            record_keys = [op["key"] for op in locked_plan.operations]
            current_rev = compute_base_revision(locked_plan.root_key, record_keys)
            if current_rev != locked_plan.base_revision:
                raise PlanConflictError(
                    "STALE_REVISION",
                    "Local records changed after preview; re-run preview before committing.",
                )

            for op in locked_plan.operations:
                if op["op"] == "noop":
                    applied_counts["noop"] += 1
                    continue
                created_or_updated = _apply_record_operation(op, resolved_cache, default_status)
                if op["op"] == "create":
                    applied_counts["created"] += 1
                else:
                    applied_counts["updated"] += 1
                if op["target"] == "Fabric" and not locked_plan.fabric_id:
                    locked_plan.fabric = created_or_updated
                elif op["target"] == "Orchestrator" and not locked_plan.orchestrator_id:
                    locked_plan.orchestrator = created_or_updated

            locked_plan.status = PlanStatusChoices.COMMITTED
            locked_plan.commit_request_id = parsed_req
            locked_plan.committed_at = timezone.now()
            locked_plan.commit_result = {"counts": applied_counts}
            locked_plan.save()
            return locked_plan

    except (ValidationError, CanonicalCodecError, ValueError) as exc:
        # Persist failure status outside the rolled-back atomic block.
        ReviewPlan.objects.filter(pk=plan.pk).update(
            status=PlanStatusChoices.FAILED,
            commit_result={"error": str(exc)},
            last_updated=timezone.now(),
        )
        raise ValidationError(f"Plan commit rolled back due to validation failure: {exc}") from exc
