"""Draft track and adopt changes from a complete collection run."""

from __future__ import annotations

import uuid
from typing import Any

from nautobot_aci_models.choices import AuthorityChoices, DriftStatusChoices
from nautobot_aci_models.intent.canonical import canonical_json_bytes, compute_key_digest, sha256_canonical
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.intent.registry import RECORD_SCHEMAS
from nautobot_aci_models.models import INTENT_MODEL_REGISTRY, Change, Ownership, SyncRun
from nautobot_aci_models.permissions import has_model_perm, user_can_access_object
from nautobot_aci_models.services.exporter import load_core_aliases, serialize_model_instance
from nautobot_aci_models.services.planner import (
    ChangeConflictError,
    compute_base_revision,
    store_change,
    visible_dependency_keys,
)
from nautobot_aci_models.services.reconciliation import build_snapshot_records


def list_adoption_candidates(run: SyncRun) -> dict[bytes, dict[str, Any]]:
    """Merge a run's observations into one candidate per intent record, indexed by canonical key bytes.

    Several controller objects can describe one record (a bridge domain and its VRF relation, for example).

    Args:
        run: Collection run with staged observations.

    Returns:
        Candidates with ``key``, ``fields``, ``refs``, ``external_key``, ``vendor_class`` and ``drift_status``.
    """
    observations = list(
        run.observations.filter(is_unknown_class=False).values_list(
            "vendor_class", "external_key", "normalized_fields", "drift_status"
        )
    )
    record_set = build_snapshot_records(run.source, [row[:3] for row in observations], run.collected_classes)
    drift = {
        record_set.contributions[(vendor_class, external_key)]: drift_status
        for vendor_class, external_key, _attrs, drift_status in observations
        if (vendor_class, external_key) in record_set.contributions
    }
    candidates = {
        record_id: {
            "key": record.key,
            "fields": record.fields,
            "refs": record.refs,
            "external_key": record.external_key,
            "vendor_class": record.vendor_class,
            # Paths and placeholder switches are only mentioned by other objects, so no observation classifies them.
            "drift_status": drift.get(record_id, DriftStatusChoices.UNVERIFIED),
        }
        for record_id, record in record_set.records.items()
        # The fabric belongs to people. Discovery only completes it.
        if not record.fill_blank
    }
    return candidates


def preview_adoption(
    user: Any,
    run: SyncRun,
    *,
    mode: str,
    record_keys: list[list[Any]],
    fields: list[str] | None = None,
    request_id: str | None = None,
) -> tuple[Change | None, list[FindingItem]]:
    """Create a ``Change`` that tracks or adopts selected observed records.

    ``track`` makes discovery the owner of the selected fields. ``adopt`` turns a tracked record into local
    intent, or creates a local record from the observation. Both apply the observed values shown in the change.
    Later collection runs report drift on tracked records; they never overwrite them.

    Args:
        user: Requesting user, who must also commit the change.
        run: Complete collection run.
        mode: ``track`` or ``adopt``.
        record_keys: Canonical keys of the records to include.
        fields: Field and reference names to take from the controller; everything observed when empty.
        request_id: Optional client idempotency UUID.

    Returns:
        Tuple ``(plan_or_None, findings)``.
    """
    if not run.is_complete_baseline:
        raise ChangeConflictError("INCOMPLETE_RUN", "Only a complete collection run can be tracked or adopted.")
    root_obj = run.source.get_root_object()
    if root_obj is None:
        raise ChangeConflictError("NO_FABRIC", "This source has no fabric yet. Test its connection first.")

    candidates = list_adoption_candidates(run)
    findings: list[FindingItem] = []
    selected: list[dict[str, Any]] = []
    for key in record_keys:
        candidate = candidates.get(canonical_json_bytes(key))
        if candidate is None:
            findings.append(
                _finding(key, FindingCode.MISSING_REFERENCE, "This run has no usable observation of the record.")
            )
        elif candidate not in selected:
            selected.append(candidate)
    known_names = {name for c in selected for name in (*c["fields"], *c["refs"])}
    for name in sorted(set(fields or []) - known_names):
        findings.append(_finding(None, FindingCode.INVALID_RECORD, f"Field '{name}' was not observed.", name))
    if findings:
        return None, findings

    operations = [_describe_candidate(user, run, root_obj, c, mode, set(fields or [])) for c in selected]
    operations, sort_findings = _order_operations(user, root_obj, operations)
    findings.extend(sort_findings)
    if any(f.is_blocking for f in findings):
        return None, findings
    for op in operations:
        reason = op.pop("blocked_reason", None)
        if reason:
            findings.append(_finding(op["key"], FindingCode.OWNERSHIP_CONFLICT, reason))

    document = {
        "mode": mode,
        "run_id": str(run.pk),
        "source_id": str(run.source_id),
        "record_keys": [op["key"] for op in operations],
        "fields": sorted(set(fields or [])),
    }
    parsed_request = uuid.UUID(str(request_id)) if request_id else None
    if parsed_request:
        prior = Change.objects.filter(created_by=user, request_id=parsed_request).first()
        if prior is not None:
            if prior.input_digest == sha256_canonical(document):
                return prior, findings
            raise ChangeConflictError("REQUEST_ID_CONFLICT", "request_id was already used with different input.")
    root_key = root_obj.get_intent_key()
    return store_change(
        user,
        root_key=root_key,
        root_obj=root_obj,
        kind=mode,
        request_id=parsed_request,
        base_revision=compute_base_revision(root_key, document["record_keys"]),
        document=document,
        operations=operations,
        findings=findings,
    )


def _finding(key: list[Any] | None, code: str, message: str, field_name: str = "") -> FindingItem:
    """Build a blocking adoption finding."""
    return FindingItem(
        code=code, severity=FindingSeverity.BLOCKING, record_key=key, message=message, field_name=field_name
    )


def _describe_candidate(
    user: Any, run: SyncRun, root_obj: Any, candidate: dict[str, Any], mode: str, mask: set[str]
) -> dict[str, Any]:
    """Build the operation for one candidate, with ``blocked_reason`` set when it cannot be committed."""
    key = candidate["key"]
    model_cls = INTENT_MODEL_REGISTRY[key[0]]
    schema = RECORD_SCHEMAS[key[0]]
    existing = model_cls.objects.filter(key_digest=compute_key_digest(key)).first()
    visible = existing is None or user_can_access_object(user, existing, "view")
    before = None
    if existing is not None and visible:
        before = serialize_model_instance(existing, core_aliases=load_core_aliases(root_obj))

    observed = {
        section: {name: value for name, value in candidate[section].items() if not mask or name in mask}
        for section in ("fields", "refs")
    }
    after: dict[str, Any] = {"key": key}
    for section, values in observed.items():
        after[section] = dict(before[section]) if before else {}
        for name, value in values.items():
            if value is not None:
                after[section][name] = value
            elif name in after[section]:
                after[section][name] = None

    owners = Ownership.objects.filter(model_label=key[0], object_uuid=existing.pk) if existing is not None else None
    reason = ""
    if not visible:
        reason = "The record exists but is not visible to you."
    elif existing is None and not has_model_perm(user, model_cls, "add"):
        reason = f"User lacks 'add' permission for {key[0]}."
    elif existing is not None and not user_can_access_object(user, existing, "change"):
        reason = f"User lacks 'change' permission for {key[0]} {key}."
    elif existing is not None and existing.authority in (AuthorityChoices.SYSTEM, AuthorityChoices.ORCHESTRATED):
        reason = f"Records with authority='{existing.authority}' cannot be tracked or adopted."
    elif owners is not None and owners.exclude(source_id=run.source_id).exists():
        reason = "Another discovery source already manages this record."
    elif existing is None and set(schema.required_refs) - set(after["refs"]):
        missing = ", ".join(sorted(set(schema.required_refs) - set(after["refs"])))
        reason = f"The controller data does not identify the required {missing}; create the record first."

    already_local = mode == "adopt" and existing is not None and existing.authority == AuthorityChoices.LOCAL
    return {
        "op": "blocked" if reason else "noop" if already_local else mode,
        "key": key,
        "before": before,
        "after": after,
        "depends_on": [],
        "target": key[0],
        "external_key": candidate["external_key"],
        "managed_fields": sorted([*observed["fields"], *observed["refs"]]),
        "baseline_digest": sha256_canonical(candidate),
        "scope_key": run.scope_key,
        "blocked_reason": reason,
    }


def _order_operations(
    user: Any, root_obj: Any, operations: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[FindingItem]]:
    """Order operations so parents are created first, and report parents the user cannot reference."""
    by_key = {canonical_json_bytes(op["key"]): op for op in operations}
    records = [op["after"] for op in operations]
    external = visible_dependency_keys(user, records, root_obj, root_obj.get_intent_key())
    ordered, findings = sort_records_topologically(records, external_keys=external)
    return [by_key[canonical_json_bytes(record["key"])] for record in ordered], findings
