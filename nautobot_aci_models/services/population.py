"""Create and refresh intent records from a complete, read-only controller snapshot."""

from __future__ import annotations

import contextlib
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from dataclasses import replace as copy_with
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from nautobot.extras.models import Status

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.adapters.base import IntentRecord, RecordSet, redact_text
from nautobot_aci_models.choices import AuthorityChoices, CoreInventoryModeChoices
from nautobot_aci_models.intent.canonical import canonical_json_bytes, canonical_json_str
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE, FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.intent.registry import DISCOVERED_MAY_LACK, RECORD_SCHEMAS, extract_record_dependencies
from nautobot_aci_models.models import INTENT_MODEL_REGISTRY, Fabric, Finding, Ownership, Source, SyncRun
from nautobot_aci_models.permissions import can_manage_source, has_model_perm, user_can_access_object
from nautobot_aci_models.services.core_inventory import CoreInventory, InventoryOptions
from nautobot_aci_models.services.planner import CoreAliasResolver, apply_record_operation
from nautobot_aci_models.services.reconciliation import (
    MetadataStamper,
    build_snapshot_records,
    choose_datasets,
    compare_record,
    connect_source,
    load_local_objects,
    read_snapshot,
    source_metadata_label,
    start_run,
    store_snapshot,
)
from nautobot_aci_models.services.source_fabric import CREATED
from nautobot_aci_models.services.transport import BaseControllerTransport

PROGRESS_INTERVAL = 500
# Findings that describe why part of a controller configuration could not be imported.
IMPORT_FINDING_CODES = (
    FindingCode.NOT_IMPORTED,
    FindingCode.UNREGISTERED_NODE,
    FindingCode.MISSING_PROTECTION_GROUP,
    FindingCode.UNVERIFIED_FEATURE,
    FindingCode.INVALID_PATH,
    FindingCode.INVALID_RECORD,
    FindingCode.INCOMPLETE_ON_CONTROLLER,
    FindingCode.UNSUPPORTED_CLASS,
    FindingCode.CORE_NOT_LINKED,
)
# These references point back at records that can depend on their owner, so they are set after everything exists.
_LATE_REFS = {"RelayPolicy": frozenset({"provider_epgs"})}
# Links to Nautobot objects that become wrong when one of these names changes. The inventory step sets them again.
_DERIVED_LINKS = {"ManagementAddress": ("ip_address", {"address"}), "StaticBinding": ("vlan", {"encap_vid", "domain"})}


class PopulationError(Exception):
    """Raised when a population cannot start."""


@dataclass
class PopulationResult:
    """What a population did, or would do, per record type."""

    dry_run: bool
    created: Counter[str] = field(default_factory=Counter)
    updated: Counter[str] = field(default_factory=Counter)
    unchanged: Counter[str] = field(default_factory=Counter)
    kept: Counter[str] = field(default_factory=Counter)
    skipped: Counter[str] = field(default_factory=Counter)
    findings: list[FindingItem] = field(default_factory=list)
    # What happened to Nautobot's own objects, such as devices: "Devices linked" -> count.
    inventory: Counter[str] = field(default_factory=Counter)

    def totals(self) -> dict[str, int]:
        """Return one total per outcome."""
        return {name: sum(getattr(self, name).values()) for name in OUTCOMES}

    def summary(self) -> dict[str, Any]:
        """Return a JSON-safe summary for the collection run and the job result."""
        types = sorted({rtype for name in OUTCOMES for rtype in getattr(self, name)})
        return {
            "dry_run": self.dry_run,
            "totals": self.totals(),
            "record_types": {
                rtype: {name: getattr(self, name)[rtype] for name in OUTCOMES if getattr(self, name)[rtype]}
                for rtype in types
            },
            "inventory": dict(sorted(self.inventory.items())),
            "findings": len(self.findings),
        }


OUTCOMES = ("created", "updated", "unchanged", "kept", "skipped")


@dataclass
class _Skip:
    """Every record that could not be imported for one reason."""

    code: str
    record_key: list[Any]
    types: Counter[str] = field(default_factory=Counter)
    dependents: int = 0


class _Rollback(Exception):
    """Undo a preview."""


def tenant_of(key: list[Any]) -> str | None:
    """Return the tenant that contains a record, or ``None`` for shared infrastructure.

    Args:
        key: Record key.

    Returns:
        Tenant name or ``None``.
    """
    if key[0] == "AciTenant":
        return key[2]
    return next((tenant for part in key[1:] if isinstance(part, list) and (tenant := tenant_of(part))), None)


def populate_from_run(
    user: Any,
    run: SyncRun,
    *,
    dry_run: bool = False,
    tenants: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> PopulationResult:
    """Create missing records and refresh discovered ones from a complete collection run.

    - Records created here belong to discovery and are read-only in Nautobot until adopted.
    - Records that a person or an orchestrator owns are never changed. The run reports drift on them instead.
    - Nothing is deleted. Objects that disappear from the controller are marked stale by later runs.
    - A preview performs the same writes and rolls them back, so its counts include validation failures.

    Args:
        user: User whose permissions apply to every record.
        run: Complete run collected from an APIC source.
        dry_run: Report the outcome without saving anything.
        tenants: Limit tenant records to these tenants and ``common``; all tenants when empty.
        progress: Optional callback that receives progress messages.

    Returns:
        Counts per record type, and findings that explain what was not imported.

    Raises:
        PopulationError: When the run or the user's permissions do not allow a population.
    """
    source = run.source
    if not run.is_complete_baseline:
        raise PopulationError("Only a complete collection run can populate Nautobot.")
    if source.fabric is None:
        raise PopulationError("Population is available for APIC sources that belong to a fabric.")
    if not can_manage_source(user, source):
        raise PopulationError("You do not have permission to manage this discovery source.")

    observations = run.observations.filter(is_unknown_class=False).order_by("vendor_class", "external_key")
    snapshot = list(observations.values_list("vendor_class", "external_key", "normalized_fields"))
    record_set = build_snapshot_records(source, snapshot, run.collected_classes)
    records = _select(record_set, set(tenants or []))
    if tenants:
        found = {record.key[2] for record in records if record.key[0] == "AciTenant"}
        missing = sorted(set(tenants) - found)
        if missing:
            raise PopulationError(f"Tenant(s) not found on the controller: {', '.join(missing)}.")
    writable = _writable_types(user, records)

    try:
        with transaction.atomic():
            # Two populations of one fabric must not interleave. Other edits to the fabric stay possible.
            no_key = connection.features.has_select_for_no_key_update
            Fabric.objects.select_for_update(no_key=no_key).get(pk=source.fabric_id)
            writer = _Writer(user, run, record_set, writable, dry_run=dry_run, progress=progress)
            result = writer.write(records)
            _report_unsupported_classes(run, result)
            if source.core_inventory != CoreInventoryModeChoices.OFF:
                inventory = CoreInventory(
                    user,
                    source.fabric,
                    InventoryOptions.from_source(source),
                    snapshot,
                    label=source_metadata_label(source.adapter_profile),
                )
                result.inventory = inventory.update()
                result.findings.extend(inventory.findings)
            if dry_run:
                raise _Rollback
            _save_findings(run, result.findings, replace=not tenants)
            run.summary = {**run.summary, "population": {**result.summary(), "tenants": sorted(tenants or [])}}
            run.save(update_fields=["summary", "last_updated"])
    except _Rollback:
        pass
    return result


def preview_first_run(
    user: Any,
    source: Source,
    transport: BaseControllerTransport,
    *,
    tenants: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> PopulationResult:
    """Say what the first population of a source without a fabric would create, and save nothing at all.

    The controller is read first, so the transaction that is rolled back does not wait for the network.

    Args:
        user: User whose permissions apply.
        source: APIC source that has no fabric yet.
        transport: Client for its controller.
        tenants: Limit tenant records to these tenants and ``common``; all tenants when empty.
        progress: Optional callback that receives progress messages.

    Returns:
        The same counts and findings that a real run would give.

    Raises:
        TransportError: When the controller cannot be read, or the source cannot be given a fabric.
        PopulationError: When the snapshot or the user's permissions do not allow a population.
    """
    remote: dict[str, Any] = {}
    # Work on copies, because the fabric they refer to is gone after the rollback.
    draft = Source.objects.get(pk=source.pk)
    datasets = choose_datasets(draft)

    def _connected(connection_result: dict[str, Any]) -> None:
        remote.update(connection_result)
        if draft.fabric is None:
            with contextlib.suppress(_Rollback), transaction.atomic():
                connect_source(user, draft, remote)
                raise _Rollback

    try:
        snapshot = read_snapshot(draft, transport, datasets, "all", on_connect=_connected)
    finally:
        transport.close()
    if progress:
        progress(f"Read {len(snapshot.observations)} objects in {snapshot.page_count} pages.")
    with contextlib.suppress(_Rollback), transaction.atomic():
        draft = Source.objects.get(pk=source.pk)
        action = connect_source(user, draft, remote)
        if progress:
            verb = "create" if action == CREATED else "use the existing"
            progress(f"A real run would {verb} fabric {draft.fabric}.")
        run = start_run(draft, datasets, "all", user=user)
        store_snapshot(run, snapshot)
        result = populate_from_run(user, run, dry_run=True, tenants=tenants, progress=progress)
        raise _Rollback
    return result


def _select(record_set: RecordSet, tenants: set[str]) -> list[IntentRecord]:
    """Return the records to write, in dependency order."""
    records = record_set.records
    if tenants:
        chosen = {None, "common", *tenants}
        records = {
            rid: copy_with(rec, refs=_refs_within(rec, chosen))
            for rid, rec in records.items()
            if tenant_of(rec.key) in chosen
        }
    documents = [
        {
            "key": rec.key,
            "fields": rec.fields,
            "refs": {name: ref for name, ref in rec.refs.items() if name not in _LATE_REFS.get(rec.key[0], ())},
        }
        for rec in records.values()
    ]
    ordered, findings = sort_records_topologically(documents, allow_missing_external=True)
    if findings:
        raise PopulationError(findings[0].message)
    return [records[canonical_json_bytes(document["key"])] for document in ordered]


def _refs_within(record: IntentRecord, tenants: set[str | None]) -> dict[str, Any]:
    """Leave out optional references into tenants that are not being imported, so they stay as they are."""
    specs = RECORD_SCHEMAS[record.key[0]].refs

    def _is_kept(name: str, value: Any) -> bool:
        if specs[name].startswith("ref_set:"):
            return all(tenant_of(key) in tenants for key in value or [])
        return not (value and specs[name].endswith("?") and tenant_of(value) not in tenants)

    return {name: value for name, value in record.refs.items() if _is_kept(name, value)}


def _writable_types(user: Any, records: list[IntentRecord]) -> set[str]:
    """Return the record types this user may write, refusing users who could import nothing useful."""
    types = {record.key[0] for record in records}
    writable = {
        rtype
        for rtype in types
        if has_model_perm(user, INTENT_MODEL_REGISTRY[rtype], "change")
        # The source's first connection settled the fabric.
        and (rtype == "Fabric" or has_model_perm(user, INTENT_MODEL_REGISTRY[rtype], "add"))
    }
    if types and not writable - {"Fabric"}:
        raise PopulationError("You need permission to add and change ACI records to populate them.")
    return writable


def _report_unsupported_classes(run: SyncRun, result: PopulationResult) -> None:
    """Say which data this controller release cannot provide."""
    if not run.collected_classes:
        return
    expected = get_adapter(run.source.adapter_profile).expected_classes(run.datasets, run.scope_key)
    missing = sorted(set(expected) - set(run.collected_classes))
    if missing:
        result.findings.append(
            FindingItem(
                code=FindingCode.UNSUPPORTED_CLASS,
                severity=FindingSeverity.INFO,
                record_key=run.source.get_root_object().get_intent_key(),
                message=f"The controller does not have these object classes: {', '.join(missing)}.",
            )
        )


class _Writer:
    """Writes records one by one, remembering why any of them could not be saved."""

    def __init__(
        self,
        user: Any,
        run: SyncRun,
        record_set: RecordSet,
        writable: set[str],
        *,
        dry_run: bool,
        progress: Callable[[str], None] | None,
    ) -> None:
        self.user = user
        self.run = run
        self.source = run.source
        self.record_set = record_set
        self.writable = writable
        self.progress = progress
        self.adapter = get_adapter(self.source.adapter_profile)
        self.resolver = CoreAliasResolver(user, self.source.fabric)
        self.result = PopulationResult(dry_run=dry_run, findings=list(record_set.findings))
        self.status = Status.objects.filter(name="Active").first()
        # Canonical key bytes -> saved object, or the reason text for records that were skipped.
        self.objects: dict[bytes, Any] = {}
        self.blocked: dict[bytes, str] = {}
        self.skips: dict[str, _Skip] = {}
        self.tracked: list[tuple[Any, IntentRecord]] = []
        self.refreshed: list[list[Any]] = []
        self.foreign_owned = set(
            Ownership.objects.exclude(source_id=self.source.pk).values_list("model_label", "object_uuid")
        )
        # (record type, object) -> the names this source managed until now.
        self.owned: dict[tuple[str, Any], list[str]] = {
            (rtype, pk): names
            for rtype, pk, names in Ownership.objects.filter(source_id=self.source.pk).values_list(
                "model_label", "object_uuid", "managed_fields"
            )
        }
        self.masks: dict[tuple[str, tuple[str, ...]], list[Any]] = defaultdict(list)
        self.facts: list[tuple[Any, dict[str, Any]]] = []

    def write(self, records: list[IntentRecord]) -> PopulationResult:
        """Write every record, then record ownership and summarize what was skipped."""
        dependencies = {
            id(record): extract_record_dependencies({"key": record.key, "refs": self._early_refs(record)})
            for record in records
        }
        keys = [record.key for record in records] + [key for deps in dependencies.values() for key in deps]
        local = load_local_objects(keys)
        self.objects = {canonical_json_bytes(obj.get_intent_key()): obj for obj in local.values()}
        for index, record in enumerate(records, start=1):
            if record.fill_blank:
                self._complete(record)
            else:
                self._write_one(record, dependencies[id(record)])
            if self.progress and index % PROGRESS_INTERVAL == 0:
                self.progress(f"Processed {index} of {len(records)} records.")
        self._set_late_refs(records)
        self._track()
        self._refresh_masks()
        self._save_facts()
        self._close_drift()
        self._summarize_skips()
        return self.result

    @staticmethod
    def _early_refs(record: IntentRecord) -> dict[str, Any]:
        """Return the references that can be set while records are created."""
        late = _LATE_REFS.get(record.key[0], ())
        return {name: value for name, value in record.refs.items() if name not in late}

    def _complete(self, record: IntentRecord) -> None:
        """Fill in blank fields of a record that people own. What somebody entered is never changed."""
        rtype = record.key[0]
        existing = self.objects.get(canonical_json_bytes(record.key))
        blanks = {name: value for name, value in record.fields.items() if getattr(existing, name) in (None, "")}
        if not blanks:
            self.result.unchanged[rtype] += 1
            return
        if rtype not in self.writable or not user_can_access_object(self.user, existing, "change"):
            self.result.kept[rtype] += 1
            return
        for name, value in blanks.items():
            setattr(existing, name, value)
        existing.allow_managed_write = True
        try:
            with transaction.atomic():
                existing.validated_save()
        except ValidationError as exc:
            self._skip(record, canonical_json_bytes(record.key), redact_text(" ".join(exc.messages)))
        else:
            self.result.updated[rtype] += 1

    def _set_late_refs(self, records: list[IntentRecord]) -> None:
        """Set references that were left out because they can point back at their owner."""
        for record in records:
            obj = self.objects.get(canonical_json_bytes(record.key))
            if obj is None or not self._is_managed(obj):
                continue
            for name in _LATE_REFS.get(record.key[0], ()):
                keys = [canonical_json_bytes(key) for key in record.refs.get(name) or []]
                targets = {self.objects[key].pk for key in keys if key in self.objects}
                relation = getattr(obj, name)
                if name in record.refs and targets != set(relation.values_list("pk", flat=True)):
                    relation.set(targets)

    def _is_managed(self, obj: Any) -> bool:
        """Return True for records that this source created or already manages."""
        owner = (obj.intent_type, obj.pk)
        return obj.authority == AuthorityChoices.DISCOVERED and owner not in self.foreign_owned

    def _write_one(self, record: IntentRecord, dependencies: list[list[Any]]) -> None:
        """Create or refresh one record, unless somebody else owns it."""
        identity = canonical_json_bytes(record.key)
        rtype = record.key[0]
        existing = self.objects.get(identity)
        changed: set[str] = set()
        if existing is not None:
            owner = (rtype, existing.pk)
            if existing.authority != AuthorityChoices.DISCOVERED or owner in self.foreign_owned:
                self.result.kept[rtype] += 1
                return
            if owner not in self.owned:
                self.tracked.append((existing, record))
            elif not record.is_placeholder:
                self._note_mask(owner, record)
            if record.facts:
                self.facts.append((existing, record.facts))
            early = copy_with(record, refs=self._early_refs(record))
            changed = (
                set() if record.is_placeholder else {name for name, *_ in compare_record(existing, early, self.adapter)}
            )
            if not changed:
                self.result.unchanged[rtype] += 1
                return

        reason = self._blocking_reason(record, identity, dependencies)
        if reason is None:
            link, deciding = _DERIVED_LINKS.get(rtype, ("", set()))
            if changed & deciding:
                setattr(existing, link, None)
            try:
                with transaction.atomic():
                    obj = apply_record_operation(
                        {
                            "op": "track",
                            "before": None,
                            "after": {
                                "key": record.key,
                                "fields": record.fields,
                                "refs": self._early_refs(record),
                            },
                        },
                        self.objects,
                        self.status,
                        user=self.user,
                        resolver=self.resolver,
                        authority=AuthorityChoices.DISCOVERED,
                        existing=existing,
                    )
            except ValidationError as exc:
                reason = " ".join(exc.messages)
            except (IntegrityError, ValueError) as exc:
                reason = str(exc).splitlines()[0]
            else:
                (self.result.created if existing is None else self.result.updated)[rtype] += 1
                if existing is None:
                    self.tracked.append((obj, record))
                    if record.facts:
                        self.facts.append((obj, record.facts))
                else:
                    self.refreshed.append(record.key)
                return
        self._skip(record, identity, redact_text(reason))

    def _blocking_reason(self, record: IntentRecord, identity: bytes, dependencies: list[list[Any]]) -> str | None:
        """Explain why a record cannot be saved, or return ``None``."""
        rtype = record.key[0]
        if rtype not in self.writable:
            return (
                f"you don't have permission to add and change {INTENT_MODEL_REGISTRY[rtype]._meta.verbose_name_plural}"
            )
        for key in dependencies:
            dependency = canonical_json_bytes(key)
            if dependency in self.objects:
                continue
            if dependency in self.blocked:
                self.blocked[identity] = self.blocked[dependency]
                return self.blocked[dependency]
            label = INTENT_MODEL_REGISTRY[key[0]]._meta.verbose_name
            return f"{label} '{key[-1]}' is not on the controller or in Nautobot"
        # Some references may be blank, but only when the controller was asked and has none.
        known_blank = {name for name in DISCOVERED_MAY_LACK.get(rtype, ()) if name in record.refs}
        missing = [
            name
            for name in RECORD_SCHEMAS[rtype].required_refs
            if not record.refs.get(name) and name not in known_blank
        ]
        if missing:
            return self.record_set.incomplete.get(identity) or f"the controller does not state its {missing[0]}"
        return None

    def _skip(self, record: IntentRecord, identity: bytes, reason: str) -> None:
        """Count a skipped record under its root cause, so one problem produces one finding."""
        self.result.skipped[record.key[0]] += 1
        if identity in self.blocked:
            self.skips[reason].dependents += 1
            return
        self.blocked[identity] = reason
        skip = self.skips.setdefault(reason, _Skip(FindingCode.NOT_IMPORTED, record.key))
        skip.types[record.key[0]] += 1

    def _summarize_skips(self) -> None:
        for reason, skip in self.skips.items():
            meta = {rtype: INTENT_MODEL_REGISTRY[rtype]._meta for rtype in skip.types}
            what = ", ".join(
                f"{count} {meta[rtype].verbose_name if count == 1 else meta[rtype].verbose_name_plural}"
                for rtype, count in sorted(skip.types.items())
            )
            message = f"Not imported: {what}. Reason: {reason.rstrip('.')}."
            if skip.dependents:
                message += f" {skip.dependents} record(s) that depend on them were also skipped."
            self.result.findings.append(
                FindingItem(
                    code=skip.code,
                    severity=FindingSeverity.WARNING,
                    record_key=skip.record_key,
                    message=message,
                    remediation=REMEDIATION_GUIDE[skip.code],
                )
            )

    def _track(self) -> None:
        """Mark new records as owned by this source, so later runs can refresh them or call them stale."""
        now = timezone.now()
        Ownership.objects.bulk_create(
            [
                Ownership(
                    fabric=self.source.fabric,
                    model_label=record.key[0],
                    object_uuid=obj.pk,
                    source=self.source,
                    external_key=record.external_key,
                    managed_fields=sorted([*record.fields, *record.refs]),
                    scope_key=self.run.scope_key,
                    last_seen_at=now,
                )
                for obj, record in self.tracked
            ],
            batch_size=1000,
        )
        stamper = MetadataStamper(source_metadata_label(self.source.adapter_profile))
        stamper.stamp_created([(obj, sorted([*record.fields, *record.refs])) for obj, record in self.tracked])

    def _note_mask(self, owner: tuple[str, Any], record: IntentRecord) -> None:
        """Remember records that gained managed names, for example because the app was upgraded."""
        schema = RECORD_SCHEMAS[owner[0]]
        known = {name for name in self.owned[owner] if name in schema.fields or name in schema.refs}
        names = tuple(sorted({*known, *record.fields, *record.refs}))
        if names != tuple(self.owned[owner]):
            self.masks[(owner[0], names)].append(owner[1])

    def _refresh_masks(self) -> None:
        """Update the list of managed names on ownership rows and in Nautobot's object metadata."""
        stamper = MetadataStamper(source_metadata_label(self.source.adapter_profile))
        now = timezone.now()
        for (rtype, names), pks in self.masks.items():
            for start in range(0, len(pks), 1000):
                chunk = pks[start : start + 1000]
                Ownership.objects.filter(source_id=self.source.pk, model_label=rtype, object_uuid__in=chunk).update(
                    managed_fields=list(names), last_updated=now
                )
                stamper.update_managed(INTENT_MODEL_REGISTRY[rtype], chunk, list(names))

    def _save_facts(self) -> None:
        """Store generated identifiers and hardware facts. They are not edits, so they add no change-log entries."""
        now = timezone.now()
        changed: dict[type, tuple[list[Any], set[str]]] = {}
        for obj, facts in self.facts:
            if all(getattr(obj, name) == value for name, value in facts.items()):
                continue
            for name, value in facts.items():
                setattr(obj, name, value)
            obj.last_updated = now
            objects, names = changed.setdefault(type(obj), ([], {"last_updated"}))
            objects.append(obj)
            names.update(facts)
        for model, (objects, names) in changed.items():
            model.objects.bulk_update(objects, sorted(names), batch_size=500)

    def _close_drift(self) -> None:
        """Resolve drift that the collection reported on records this population just refreshed."""
        now = timezone.now()
        closed = [finding.pk for finding in Finding.open_drift(self.source.fabric_id, self.refreshed)]
        Finding.objects.filter(pk__in=closed).update(resolved=True, resolved_at=now, last_updated=now)


def _save_findings(run: SyncRun, findings: list[FindingItem], *, replace: bool) -> None:
    """Keep one open finding per import problem, and resolve those that no longer apply."""
    now = timezone.now()
    open_findings = {
        (finding.code, canonical_json_str(finding.record_key), finding.message): finding.pk
        for finding in Finding.objects.filter(
            fabric_id=run.fabric_id, code__in=IMPORT_FINDING_CODES, resolved=False, change__isnull=True
        )
    }
    current: set[tuple[str, str, str]] = set()
    for item in findings:
        message = redact_text(item.message)
        identity = (item.code, canonical_json_str(item.record_key), message)
        if identity in current:
            continue
        current.add(identity)
        if identity in open_findings:
            # Follow the newest run so retention cleanup of older runs keeps the finding.
            Finding.objects.filter(pk=open_findings[identity]).update(sync_run=run, last_updated=now)
            continue
        Finding.objects.create(
            fabric=run.fabric,
            sync_run=run,
            record_key=item.record_key,
            code=item.code,
            severity=item.severity,
            message=message,
            remediation=item.remediation or REMEDIATION_GUIDE.get(item.code, ""),
        )
    if replace:
        fixed = [pk for identity, pk in open_findings.items() if identity not in current]
        Finding.objects.filter(pk__in=fixed).update(resolved=True, resolved_at=now, last_updated=now)


def latest_complete_run(source: Any) -> SyncRun | None:
    """Return the newest complete whole-fabric run of a source.

    Args:
        source: Discovery source.

    Returns:
        Newest usable run, or ``None``.
    """
    return source.runs.filter(is_complete_baseline=True, scope_key="all").order_by("-completed_at").first()
