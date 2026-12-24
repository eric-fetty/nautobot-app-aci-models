"""Draft changes that put the fabric back, or accept what somebody did on the APIC."""

from __future__ import annotations

from typing import Any

from django.utils import timezone
from nautobot.extras.models import ObjectMetadata

from nautobot_aci_models.adapters.apic_deploy import design_attributes, record_dn, why_unwritable
from nautobot_aci_models.adapters.apic_events import CREATED, DELETED, MODIFIED, relation_field
from nautobot_aci_models.adapters.apic_mapping import decode_attributes
from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.intent.canonical import canonical_json_bytes, compute_key_digest
from nautobot_aci_models.intent.describe import record_label, sentence, tenant_key
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    AciTenant,
    BridgeDomain,
    Change,
    Context,
    FabricEvent,
    Finding,
    Ownership,
    SyncRun,
)
from nautobot_aci_models.permissions import restrict_queryset, user_can_access_object
from nautobot_aci_models.services.deployer import store_change_for
from nautobot_aci_models.services.exporter import load_core_aliases, serialize_model_instance
from nautobot_aci_models.services.planner import ChangeConflictError, ChangePermissionError

# A tenant this large is not something to remove or copy in one change.
MAX_RECORDS = 5000


def _fabric_models() -> list[Any]:
    """Return every record type that belongs to a fabric."""
    return [
        model
        for model in INTENT_MODEL_REGISTRY.values()
        if any(field.name == "fabric" for field in model._meta.concrete_fields)
    ]


def local_record(user: Any, key: list[Any]) -> Any:
    """Return the Nautobot record for a key.

    Args:
        user: Requesting user.
        key: Record key.

    Returns:
        Record, or ``None`` when it does not exist.
    """
    record = INTENT_MODEL_REGISTRY[key[0]].objects.filter(key_digest=compute_key_digest(key)).first()
    if record is not None and not user_can_access_object(user, record, "view"):
        raise ChangePermissionError("You don't have permission to see this record.")
    return record


def serialize(record: Any) -> dict[str, Any]:
    """Return a record in document form.

    Args:
        record: Fabric-scoped record.

    Returns:
        ``{"key", "fields", "refs"}``.
    """
    return serialize_model_instance(record, core_aliases=load_core_aliases(record.fabric))


def operation(op: str, before: dict[str, Any] | None, after: dict[str, Any] | None, **extra: Any) -> dict[str, Any]:
    """Build one record operation.

    Args:
        op: Operation name.
        before: Record before.
        after: Record after.
        extra: Extra instructions for the deployer.

    Returns:
        Operation.
    """
    key = (after or before or {})["key"]
    return {"op": op, "key": key, "target": key[0], "before": before, "after": after, "depends_on": [], **extra}


def records_under(user: Any, key: list[Any]) -> list[dict[str, Any]]:
    """Return a record and everything it contains, parents first.

    Args:
        user: Requesting user; every record must be visible to them.
        key: Record key.

    Returns:
        Records in document form.
    """
    needle = canonical_json_bytes(key).decode()
    found = []
    top = local_record(user, key)
    if top is None:
        return []
    for model in _fabric_models():
        rows = model.objects.filter(fabric=top.fabric, canonical_key__contains=needle)
        inside = [row for row in rows[:MAX_RECORDS] if _is_inside(row.get_intent_key(), key)]
        if inside:
            visible = restrict_queryset(model.objects.filter(pk__in=[row.pk for row in inside]), user, "view").count()
            if visible != len(inside):
                raise ChangePermissionError("This contains records you don't have permission to see.")
            found.extend(serialize(row) for row in inside)
    ordered, _findings = sort_records_topologically(found, allow_missing_external=True)
    return ordered


def _is_inside(key: list[Any], container: list[Any]) -> bool:
    """Return True when ``container`` is the record itself or one of its parents."""
    node: Any = key
    while isinstance(node, list) and node:
        if node == container:
            return True
        node = node[1] if len(node) > 1 else None
    return False


def draft_put_back(user: Any, event: FabricEvent) -> Change:
    """Draft a change that reverses one event on the fabric.

    Args:
        user: Author.
        event: What happened.

    Returns:
        New draft.
    """
    key = event.record_key
    reason = why_irreversible(event)
    if reason:
        raise ChangeConflictError("NOT_SUPPORTED", reason)
    if event.action == CREATED:
        contained = records_under(user, key) or [{"key": key, "fields": {}, "refs": {}}]
        operations = [operation("delete", record, None) for record in contained]
    elif event.action == DELETED:
        operations = _restore_operations(user, event)
    else:
        operations = [_revert_operation(user, event)]
    who = f" by {event.person}" if event.person else ""
    return store_change_for(
        user,
        event.fabric,
        operations,
        kind="put_back",
        title=f"Put back: {event.summary}",
        reason=f"Reverses what was done on the APIC{who} on {timezone.localtime(event.occurred_at):%Y-%m-%d %H:%M}.",
    )


def _revert_operation(user: Any, event: FabricEvent) -> dict[str, Any]:
    """Set the changed attributes back to their old values."""
    key, dn = event.record_key, event.external_key
    record = local_record(user, key)
    before = serialize(record) if record else {"key": key, "fields": {}, "refs": {}}
    old = {row["attr"]: row["old"] for row in event.differences}
    new = {row["attr"]: row["new"] for row in event.differences}
    after = {"key": key, "fields": dict(before["fields"]), "refs": dict(before["refs"])}
    relation = relation_field(dn.rsplit("/", 1)[-1])
    if relation:
        target = _named_target(event, relation[0], old.get(relation[1], ""))
        if target:
            after["refs"][relation[0]] = target
    else:
        for name, value in decode_attributes(event.vendor_class, old).items():
            after["fields"][name] = value
    if record is None:
        raise ChangeConflictError(
            "NOT_IN_NAUTOBOT", f"{sentence(record_label(key))} isn't in Nautobot yet. Read the fabric first."
        )
    return operation("update", before, after, attributes={dn: old}, expect={dn: new})


def _named_target(event: FabricEvent, reference: str, name: str) -> list[Any] | None:
    """Find the bridge domain or VRF a relation pointed at."""
    model = {"bridge_domain": BridgeDomain, "context": Context}[reference]
    found = model.objects.filter(fabric=event.fabric, name=name, tenant__name__in=(event.tenant_name, "common"))
    match = next((item for item in found if item.tenant.name == event.tenant_name), None) or found.first()
    return match.get_intent_key() if match else None


def _restore_operations(user: Any, event: FabricEvent) -> list[dict[str, Any]]:
    """Rebuild a removed object, and what was under it, from the last snapshot that had it."""
    run = (
        SyncRun.objects.filter(source=event.source, is_complete_baseline=True, started_at__lt=event.occurred_at)
        .order_by("-started_at")
        .first()
    )
    rows = (
        list(run.observations.values_list("vendor_class", "external_key", "normalized_fields"))
        if run is not None
        else []
    )
    # Imported here because the discovery service imports the history service.
    from nautobot_aci_models.services.reconciliation import (  # pylint: disable=import-outside-toplevel
        build_snapshot_records,
    )

    record_set = build_snapshot_records(event.source, rows) if rows else None
    found = [
        {"key": item.key, "fields": item.fields, "refs": item.refs}
        for item in (record_set.records.values() if record_set else ())
        if _is_inside(item.key, event.record_key) and not why_unwritable(item.key, item.fields)
    ]
    # Nautobot may know the object from a deployment even though no snapshot had it.
    found = found or [item for item in records_under(user, event.record_key) if not why_unwritable(item["key"])]
    if not found:
        raise ChangeConflictError(
            "NO_SNAPSHOT",
            "Nautobot never read this before it was removed, so its settings aren't known. Add it again by hand.",
        )
    ordered, _findings = sort_records_topologically(found, allow_missing_external=True)
    operations = []
    for record in ordered:
        existing = local_record(user, record["key"])
        # Nautobot keeps records of objects that disappear, so only the fabric needs them again.
        operations.append(
            operation("noop", serialize(existing), serialize(existing))
            if existing
            else operation("create", None, record)
        )
    return operations


def draft_enforce(user: Any, finding: Finding) -> Change:
    """Draft a change that sets one drifted field on the fabric back to the design in Nautobot.

    Args:
        user: Author.
        finding: Open drift finding.

    Returns:
        New draft.
    """
    record = _drifted_record(user, finding)
    design = serialize(record)
    reason = why_unwritable(design["key"], design["fields"])
    attributes = {} if reason else design_attributes(design, finding.field_name)
    if not attributes:
        raise ChangeConflictError("NOT_SUPPORTED", reason or "This app can't change this setting on the APIC.")
    return store_change_for(
        user,
        record.fabric,
        [operation("update", design, design, attributes=attributes)],
        kind="put_back",
        title=f"Put back: {record_label(design['key'])}, {finding.field_name.replace('_', ' ')}",
        reason="Restores the design in Nautobot after it was changed on the APIC.",
    )


def draft_accept(user: Any, finding: Finding) -> Change:
    """Draft a change that updates the design in Nautobot to match the fabric.

    Args:
        user: Author.
        finding: Open drift finding.

    Returns:
        New draft that only needs to be saved in Nautobot.
    """
    record = _drifted_record(user, finding)
    before = serialize(record)
    after = {"key": before["key"], "fields": dict(before["fields"]), "refs": dict(before["refs"])}
    part = "refs" if finding.field_name in before["refs"] or isinstance(finding.observed_value, list) else "fields"
    after[part][finding.field_name] = finding.observed_value
    if finding.observed_value is None and finding.field_name not in before[part]:
        raise ChangeConflictError("ALREADY_MATCHES", "Nautobot already matches the fabric.")
    return store_change_for(
        user,
        record.fabric,
        [operation("update", before, after)],
        kind="accept",
        title=f"Accept from the APIC: {record_label(before['key'])}, {finding.field_name.replace('_', ' ')}",
        reason="Updates the design in Nautobot to match what is on the fabric.",
    )


def _drifted_record(user: Any, finding: Finding) -> Any:
    """Return the local record a drift finding is about."""
    record = local_record(user, finding.record_key) if finding.record_key else None
    if record is None or finding.resolved:
        raise ChangeConflictError("ALREADY_RESOLVED", "This difference no longer exists.")
    if record.authority != AuthorityChoices.LOCAL:
        raise ChangeConflictError("FOLLOWS_APIC", "This record follows the APIC, so Nautobot updates it by itself.")
    return record


def set_control(user: Any, tenant: AciTenant, *, in_nautobot: bool) -> int:
    """Choose who is in charge of a tenant: Nautobot, or the APIC.

    Args:
        user: Requesting user.
        tenant: ACI tenant.
        in_nautobot: True to make the design in Nautobot the standard; False to follow the APIC.

    Returns:
        Number of records that changed hands.
    """
    if not user_can_access_object(user, tenant, "change"):
        raise ChangePermissionError("You don't have permission to change this tenant.")
    if tenant.authority not in (AuthorityChoices.LOCAL, AuthorityChoices.DISCOVERED):
        raise ChangeConflictError("NOT_SUPPORTED", "An orchestrator manages this tenant.")
    old, new = AuthorityChoices.DISCOVERED, AuthorityChoices.LOCAL
    if not in_nautobot:
        old, new = new, old
    needle = tenant.canonical_key
    count = 0
    for model in _fabric_models():
        rows = model.objects.filter(fabric=tenant.fabric, authority=old, canonical_key__contains=needle)
        owned = [row.pk for row in rows if tenant_key(row.get_intent_key()) == tenant.get_intent_key()]
        for start in range(0, len(owned), 1000):
            chunk = owned[start : start + 1000]
            count += model.objects.filter(pk__in=chunk).update(authority=new, last_updated=timezone.now())
            if in_nautobot:
                Ownership.objects.filter(model_label=model.intent_type, object_uuid__in=chunk).delete()
                ObjectMetadata.objects.filter(
                    metadata_type__name="Managed By Discovery", assigned_object_id__in=chunk
                ).delete()
    return count


def can_put_back(event: FabricEvent) -> bool:
    """Return True when an event can be reversed from Nautobot.

    Args:
        event: What happened.

    Returns:
        True for tenant policy this app can write.
    """
    return event.change_id is None and not why_irreversible(event)


def why_irreversible(event: FabricEvent) -> str:
    """Explain why an event can't be reversed, or return an empty string.

    Args:
        event: What happened.

    Returns:
        Reason in plain language.
    """
    unknown = "This app doesn't model this setting, so it can't put it back."
    if not event.record_key:
        return unknown
    reason = why_unwritable(event.record_key)
    if reason:
        return reason
    dn = record_dn(event.record_key)
    # Only the record itself counts, or a change of its bridge domain or VRF. For anything else below the record,
    # "putting it back" would act on the record.
    is_relation = event.action == MODIFIED and event.external_key in (f"{dn}/rsbd", f"{dn}/rsctx")
    return "" if event.external_key == dn or is_relation else unknown
