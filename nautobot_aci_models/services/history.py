"""Record what changes on a fabric, from the APIC audit log and from comparing snapshots."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from nautobot_aci_models.adapters import APIC_DATASET_CLASSES
from nautobot_aci_models.adapters.apic import APIC_FACT_ATTRIBUTES
from nautobot_aci_models.adapters.apic_deploy import ancestors, class_of
from nautobot_aci_models.adapters.apic_events import (
    AUDIT_ACTIONS,
    CREATED,
    DELETED,
    MODIFIED,
    contract_role,
    hide_secrets,
    is_automatic,
    is_configuration,
    locate_record,
    parse_change_set,
    readable_values,
    relation_field,
    summarize,
)
from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.choices import AdapterProfileChoices, EventOriginChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError, compute_key_digest, sha256_canonical
from nautobot_aci_models.models import Change, Contract, FabricEvent, Observation, Source, SyncRun
from nautobot_aci_models.services.transport import BaseControllerTransport, TransportError, build_source_transport

FIRST_READ_DAYS = 30
EVENT_RETENTION_DAYS = 365
# The audit log and the clock on this server may disagree a little.
OVERLAP = timedelta(minutes=2)
_BATCH = 1000
_DEVICE_ACTIONS = {"create": CREATED, "restore": CREATED, "update": MODIFIED, "delete": DELETED}
# These report status, not configuration, so they differ without anybody changing anything.
_STATUS_CLASSES = frozenset(APIC_DATASET_CLASSES["inventory"]) | {
    "faultInst",
    "healthInst",
    "fvCEp",
    "vnsLDevVip",
    "pcAggrIf",
    "pcRsMbrIfs",
}


def refresh_events(source: Source, *, transport: BaseControllerTransport | None = None) -> int:
    """Read new audit records from an APIC.

    Args:
        source: APIC source.
        transport: Open client to reuse; a new read-only one by default.

    Returns:
        Number of new events.
    """
    if source.fabric is None or source.adapter_profile not in AdapterProfileChoices.APIC_PROFILES:
        return 0
    client = transport or build_source_transport(source)
    try:
        return _store_audit_records(
            source, client.read_audit_log(_read_from(source).isoformat(timespec="milliseconds"))
        )
    finally:
        if transport is None:
            client.close()


def _read_from(source: Source) -> datetime:
    """Return the time to continue reading from."""
    latest = (
        FabricEvent.objects.filter(source=source, origin=EventOriginChoices.AUDIT_LOG)
        .order_by("-occurred_at")
        .values_list("occurred_at", flat=True)
        .first()
    )
    return latest - OVERLAP if latest else timezone.now() - timedelta(days=FIRST_READ_DAYS)


def _store_audit_records(source: Source, records: list[dict[str, str]]) -> int:
    """Convert audit records to events, skipping those already stored."""
    known = set(
        FabricEvent.objects.filter(
            source=source, audit_id__in=[record.get("id", "") for record in records]
        ).values_list("audit_id", flat=True)
    )
    relevant = [
        record
        for record in records
        if record.get("ind") in AUDIT_ACTIONS and is_configuration(record.get("affected", ""))
    ]
    fresh = [record for record in relevant if record.get("id") not in known]
    # Stored records count too: reads overlap, so part of a transaction can come back without its parent.
    together: dict[tuple[str, str], set[str]] = {}
    for record in relevant:
        together.setdefault((record.get("txId", ""), record["ind"]), set()).add(record["affected"])
    removed = [record["affected"] for record in fresh if record["ind"] == "deletion"]
    last_values = _last_known_values(source, removed)
    builder = _EventBuilder(source)
    events = []
    for record in fresh:
        dn, action = record["affected"], AUDIT_ACTIONS[record["ind"]]
        rows = parse_change_set(action, redact_text(record.get("changeSet", "")))
        if action == DELETED:
            rows = [
                {"attr": k, "old": str(v), "new": ""} for k, v in last_values.get(dn, {}).items() if v not in ("", None)
            ]
        if is_automatic(dn, action, rows):
            continue
        siblings = together[(record.get("txId", ""), record["ind"])]
        occurred_at = parse_datetime(record.get("created", ""))
        is_detail = action != MODIFIED and bool(siblings.intersection(ancestors(dn)))
        if occurred_at is None or (is_detail and relation_field(dn.rsplit("/", 1)[-1])):
            # Every new EPG gets a bridge domain, and every bridge domain a VRF; its own entry says enough.
            continue
        events.append(
            builder.build(
                dn,
                action,
                rows,
                occurred_at=occurred_at,
                person=record.get("user", ""),
                origin=EventOriginChoices.AUDIT_LOG,
                audit_id=record.get("id", ""),
                transaction_id=record.get("txId", ""),
                is_detail=is_detail,
                fallback=redact_text(record.get("descr", "")).split(" From IP:")[0],
            )
        )
    FabricEvent.objects.bulk_create(events, batch_size=_BATCH)
    return len(events)


def _last_known_values(source: Source, dns: list[str]) -> dict[str, dict[str, Any]]:
    """Return the attributes of removed objects from the newest snapshot that still had them."""
    values: dict[str, dict[str, Any]] = {}
    for start in range(0, len(dns), _BATCH):
        digests = [sha256_canonical(dn) for dn in dns[start : start + _BATCH]]
        rows = Observation.objects.filter(source=source, external_key_digest__in=digests).order_by("run__created")
        values.update(rows.values_list("external_key", "normalized_fields"))
    return values


class _EventBuilder:
    """Build events for one source, looking up related records once."""

    def __init__(self, source: Source) -> None:
        """Load changes that this app deployed recently, so events can name them."""
        self.source = source
        self.root = source.fabric.get_intent_key()
        self.contracts: dict[tuple[str, str], list[Any] | None] = {}
        self.deployed: list[tuple[datetime, datetime, Change, dict[str, str]]] = []
        recent = Change.objects.filter(fabric=source.fabric, completed_at__isnull=False).exclude(device_operations=[])
        for change in recent.order_by("-completed_at")[:200]:
            started = parse_datetime(str((change.result or {}).get("started_at", "")))
            if started is not None:
                actions = {item["dn"]: _DEVICE_ACTIONS[item["action"]] for item in change.device_operations}
                self.deployed.append((started, change.completed_at, change, actions))

    def _made_by(self, dn: str, action: str, occurred_at: datetime) -> Change | None:
        """Return the change that did this from Nautobot, allowing for clocks that differ a little."""
        best, best_gap = None, OVERLAP
        for start, end, change, actions in self.deployed:
            gap = max(start - occurred_at, occurred_at - end, timedelta(0))
            # Creating or removing an object also creates or removes what is under it.
            is_match = actions.get(dn) == action or any(
                actions.get(parent) == action for parent in ancestors(dn) if action != MODIFIED
            )
            if is_match and gap < best_gap:
                best, best_gap = change, gap
        return best

    def build(
        self, dn: str, action: str, rows: list[dict[str, str]], *, fallback: str = "", **values: Any
    ) -> FabricEvent:
        """Build one unsaved event."""
        dn, fallback, rows = hide_secrets(dn, fallback, rows)
        vendor_class = class_of(dn) if dn.startswith("uni/tn-") else ""
        readable = readable_values(vendor_class, rows)
        key, part = locate_record(self.root, dn)
        record_key = self._relation_key(key, part) if part else key
        occurred_at = values["occurred_at"]
        return FabricEvent(
            source=self.source,
            fabric=self.source.fabric,
            action=action,
            summary=summarize(dn, action, readable, key, part, fallback)[:512],
            tenant_name=dn.split("/")[1].removeprefix("tn-")[:64] if dn.startswith("uni/tn-") else "",
            vendor_class=vendor_class,
            external_key=dn[:512],
            external_key_digest=sha256_canonical(dn),
            record_key=record_key,
            record_digest=_digest(record_key),
            differences=readable,
            change=self._made_by(dn, action, occurred_at),
            **values,
        )

    def _relation_key(self, owner: list[Any] | None, part: str) -> list[Any] | None:
        """Return the record behind a relation, such as an EPG that provides a contract.

        Anything else below a record isn't modeled. It must never pass for its owner, because reversing the event
        would then change or remove the owner.
        """
        if owner is not None and relation_field(part):
            return owner
        role = contract_role(part)
        if role is None or owner is None or owner[0] != "EndpointGroup":
            return None
        tenant = owner[1][1][2]
        lookup = (tenant, role[1])
        if lookup not in self.contracts:
            found = (
                Contract.objects.filter(fabric=self.source.fabric, name=role[1], kind="standard")
                .filter(Q(tenant__name=tenant) | Q(tenant__name="common"))
                .order_by("tenant__name")
            )
            match = next((item for item in found if item.tenant.name == tenant), None) or found.first()
            self.contracts[lookup] = match.get_intent_key() if match else None
        contract = self.contracts[lookup]
        return ["ContractBinding", owner, role[0], contract] if contract else None


def _digest(key: list[Any] | None) -> str:
    """Return a record digest, or an empty string for objects without a record."""
    try:
        return compute_key_digest(key) if key else ""
    except CanonicalCodecError:
        return ""


def record_snapshot_events(run: SyncRun) -> int:
    """Compare a complete snapshot with the one before it, and record what the audit log did not explain.

    Args:
        run: Snapshot that just finished.

    Returns:
        Number of new events.
    """
    if not run.is_complete_baseline or run.source.adapter_profile not in AdapterProfileChoices.APIC_PROFILES:
        return 0
    previous = (
        SyncRun.objects.filter(source=run.source, is_complete_baseline=True, scope_key=run.scope_key)
        .filter(created__lt=run.created)
        .order_by("-created")
        .first()
    )
    if previous is None:
        return 0
    # An upgrade can add classes. Objects of a class that was not read before are not new.
    shared = _classes_read(previous) & _classes_read(run)
    before, after = _snapshot_digests(previous, shared), _snapshot_digests(run, shared)
    changed = {dn for dn in set(before) | set(after) if before.get(dn) != after.get(dn)}
    if not changed:
        return 0
    explained = set(
        FabricEvent.objects.filter(
            source=run.source, occurred_at__gte=(previous.started_at or previous.created) - OVERLAP
        ).values_list("external_key", flat=True)
    )
    unexplained = sorted(dn for dn in changed if dn not in explained and is_configuration(dn))
    if not unexplained:
        return 0
    old_values, new_values = _snapshot_values(previous, unexplained), _snapshot_values(run, unexplained)
    builder, events, seen = _EventBuilder(run.source), [], set(unexplained)
    for dn in unexplained:
        old, new = old_values.get(dn), new_values.get(dn)
        action = CREATED if old is None else DELETED if new is None else MODIFIED
        rows = [
            {"attr": name, "old": str((old or {}).get(name) or ""), "new": str((new or {}).get(name) or "")}
            for name in sorted(set(old or {}) | set(new or {}))
            if (old or {}).get(name) != (new or {}).get(name)
        ]
        if not rows or is_automatic(dn, action, rows):
            continue
        if action != MODIFIED and relation_field(dn.rsplit("/", 1)[-1]):
            # As with audit records, an EPG that is new or gone says enough about its bridge domain.
            other = before if action == CREATED else after
            if ancestors(dn)[-1] not in other:
                continue
        events.append(
            builder.build(
                dn,
                action,
                rows,
                occurred_at=run.completed_at or timezone.now(),
                origin=EventOriginChoices.SNAPSHOT,
                is_detail=action != MODIFIED and bool(seen.intersection(ancestors(dn))),
            )
        )
    FabricEvent.objects.bulk_create(events, batch_size=_BATCH)
    return len(events)


def _classes_read(run: SyncRun) -> set[str]:
    """Return the classes a run read. Runs from before 1.1 only show the classes that had objects."""
    if run.collected_classes:
        return set(run.collected_classes)
    if run.datasets:
        return set(run.observations.order_by().values_list("vendor_class", flat=True).distinct())
    return set()


def _snapshot_digests(run: SyncRun, classes: set[str]) -> dict[str, str]:
    """Return the content digest of every configuration object of some classes in a snapshot."""
    rows = run.observations.filter(vendor_class__in=classes - _STATUS_CLASSES)
    return dict(rows.values_list("external_key", "content_digest").iterator(chunk_size=5000))


def _snapshot_values(run: SyncRun, dns: list[str]) -> dict[str, dict[str, Any]]:
    """Return the attributes of specific objects in a snapshot."""
    values: dict[str, dict[str, Any]] = {}
    for start in range(0, len(dns), _BATCH):
        digests = [sha256_canonical(dn) for dn in dns[start : start + _BATCH]]
        rows = run.observations.filter(external_key_digest__in=digests)
        for vendor_class, dn, attributes in rows.values_list("vendor_class", "external_key", "normalized_fields"):
            facts = APIC_FACT_ATTRIBUTES.get(vendor_class, frozenset())
            values[dn] = {name: value for name, value in attributes.items() if name not in facts}
    return values


def collect_history(run: SyncRun, transport: BaseControllerTransport) -> dict[str, Any]:
    """Update the history after a snapshot, without failing the snapshot.

    Args:
        run: Snapshot that just finished.
        transport: The snapshot's open client.

    Returns:
        Counts, and why the audit log could not be read, if it could not.
    """
    outcome: dict[str, Any] = {}
    try:
        outcome["audit_events"] = refresh_events(run.source, transport=transport)
    except TransportError as exc:
        outcome["audit_error"] = exc.message
    outcome["snapshot_events"] = record_snapshot_events(run)
    return outcome


def group_events(events: Iterable[FabricEvent]) -> list[dict[str, Any]]:
    """Put details under the event they belong to, keeping the newest first.

    Args:
        events: Events, newest first.

    Returns:
        Groups with ``event`` and ``details``.
    """
    items = list(events)
    heads: dict[tuple[str, str, str], dict[str, Any]] = {}
    groups = []
    for event in items:
        if not event.is_detail:
            group = {"event": event, "details": []}
            groups.append(group)
            heads[(event.transaction_id or str(event.occurred_at), event.action, event.external_key)] = group
    for event in items:
        if event.is_detail:
            scope = (event.transaction_id or str(event.occurred_at), event.action)
            head = next((heads[(*scope, dn)] for dn in ancestors(event.external_key) if (*scope, dn) in heads), None)
            if head is None:
                groups.append({"event": event, "details": []})
            else:
                head["details"].append(event)
    groups.sort(key=lambda group: group["event"].occurred_at, reverse=True)
    return groups
