"""Create and refresh intent records from a complete, read-only controller snapshot."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from nautobot.extras.models import Status

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.adapters.base import IntentRecord, RecordSet, redact_text
from nautobot_aci_models.choices import AuthorityChoices
from nautobot_aci_models.intent.canonical import canonical_json_bytes, canonical_json_str
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE, FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.intent.registry import RECORD_SCHEMAS, extract_record_dependencies
from nautobot_aci_models.models import INTENT_MODEL_REGISTRY, Fabric, Finding, Ownership, SyncRun
from nautobot_aci_models.permissions import can_manage_source, has_model_perm
from nautobot_aci_models.services.planner import CoreAliasResolver, apply_record_operation
from nautobot_aci_models.services.reconciliation import (
    MetadataStamper,
    build_snapshot_records,
    compare_record,
    load_local_objects,
    source_metadata_label,
)

PROGRESS_INTERVAL = 500
# Findings that describe why part of a controller configuration could not be imported.
IMPORT_FINDING_CODES = (
    FindingCode.NOT_IMPORTED,
    FindingCode.UNREGISTERED_NODE,
    FindingCode.MISSING_PROTECTION_GROUP,
    FindingCode.UNVERIFIED_FEATURE,
    FindingCode.INVALID_PATH,
    FindingCode.INVALID_RECORD,
)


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
    parent = key[1] if len(key) > 1 and isinstance(key[1], list) else None
    return tenant_of(parent) if parent else None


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
    record_set = build_snapshot_records(
        source, list(observations.values_list("vendor_class", "external_key", "normalized_fields"))
    )
    records = _select(record_set, set(tenants or []))
    if tenants:
        found = {record.key[2] for record in records if record.key[0] == "AciTenant"}
        missing = sorted(set(tenants) - found)
        if missing:
            raise PopulationError(f"Tenant(s) not found on the controller: {', '.join(missing)}.")
    _require_permissions(user, records)

    try:
        with transaction.atomic():
            # Two populations of one fabric must not interleave. Other edits to the fabric stay possible.
            no_key = connection.features.has_select_for_no_key_update
            Fabric.objects.select_for_update(no_key=no_key).get(pk=source.fabric_id)
            writer = _Writer(user, run, record_set, dry_run=dry_run, progress=progress)
            result = writer.write(records)
            if dry_run:
                raise _Rollback
            _save_findings(run, result.findings, replace=not tenants)
            run.summary = {**run.summary, "population": {**result.summary(), "tenants": sorted(tenants or [])}}
            run.save(update_fields=["summary", "last_updated"])
    except _Rollback:
        pass
    return result


def _select(record_set: RecordSet, tenants: set[str]) -> list[IntentRecord]:
    """Return the records to write, in dependency order."""
    records = record_set.records
    if tenants:
        tenants = tenants | {"common"}
        records = {rid: rec for rid, rec in records.items() if tenant_of(rec.key) in {None, *tenants}}
    documents = [{"key": rec.key, "fields": rec.fields, "refs": rec.refs} for rec in records.values()]
    ordered, findings = sort_records_topologically(documents, allow_missing_external=True)
    if findings:
        raise PopulationError(findings[0].message)
    return [records[canonical_json_bytes(document["key"])] for document in ordered]


def _require_permissions(user: Any, records: list[IntentRecord]) -> None:
    """Fail before any write when the user could not finish the population."""
    lacking = sorted(
        {
            f"{action} {INTENT_MODEL_REGISTRY[rtype]._meta.verbose_name}"
            for rtype in {record.key[0] for record in records}
            for action in ("add", "change")
            if not has_model_perm(user, INTENT_MODEL_REGISTRY[rtype], action)
        }
    )
    if lacking:
        raise PopulationError(f"You need these permissions to populate: {', '.join(lacking)}.")


class _Writer:
    """Writes records one by one, remembering why any of them could not be saved."""

    def __init__(
        self,
        user: Any,
        run: SyncRun,
        record_set: RecordSet,
        *,
        dry_run: bool,
        progress: Callable[[str], None] | None,
    ) -> None:
        self.user = user
        self.run = run
        self.source = run.source
        self.record_set = record_set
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
        self.owned = set(Ownership.objects.filter(source_id=self.source.pk).values_list("model_label", "object_uuid"))

    def write(self, records: list[IntentRecord]) -> PopulationResult:
        """Write every record, then record ownership and summarize what was skipped."""
        dependencies = {
            id(record): extract_record_dependencies({"key": record.key, "refs": record.refs}) for record in records
        }
        keys = [record.key for record in records] + [key for deps in dependencies.values() for key in deps]
        local = load_local_objects(keys)
        self.objects = {canonical_json_bytes(obj.get_intent_key()): obj for obj in local.values()}
        for index, record in enumerate(records, start=1):
            self._write_one(record, dependencies[id(record)])
            if self.progress and index % PROGRESS_INTERVAL == 0:
                self.progress(f"Processed {index} of {len(records)} records.")
        self._track()
        self._close_drift()
        self._summarize_skips()
        return self.result

    def _write_one(self, record: IntentRecord, dependencies: list[list[Any]]) -> None:
        """Create or refresh one record, unless somebody else owns it."""
        identity = canonical_json_bytes(record.key)
        rtype = record.key[0]
        existing = self.objects.get(identity)
        if existing is not None:
            owner = (rtype, existing.pk)
            if existing.authority != AuthorityChoices.DISCOVERED or owner in self.foreign_owned:
                self.result.kept[rtype] += 1
                return
            if owner not in self.owned:
                self.tracked.append((existing, record))
            if record.is_placeholder or not compare_record(existing, record, self.adapter):
                self.result.unchanged[rtype] += 1
                return

        reason = self._blocking_reason(record, identity, dependencies)
        if reason is None:
            try:
                with transaction.atomic():
                    obj = apply_record_operation(
                        {"op": "track", "before": None, "after": _as_document(record)},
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
                else:
                    self.refreshed.append(record.key)
                return
        self._skip(record, identity, redact_text(reason))

    def _blocking_reason(self, record: IntentRecord, identity: bytes, dependencies: list[list[Any]]) -> str | None:
        """Explain why a record cannot be saved, or return ``None``."""
        for key in dependencies:
            dependency = canonical_json_bytes(key)
            if dependency in self.objects:
                continue
            if dependency in self.blocked:
                self.blocked[identity] = self.blocked[dependency]
                return self.blocked[dependency]
            label = INTENT_MODEL_REGISTRY[key[0]]._meta.verbose_name
            return f"{label} '{key[-1]}' is not on the controller or in Nautobot"
        missing = [name for name in RECORD_SCHEMAS[record.key[0]].required_refs if not record.refs.get(name)]
        if missing and record.key[0] != "StaticBinding":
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

    def _close_drift(self) -> None:
        """Resolve drift that the collection reported on records this population just refreshed."""
        now = timezone.now()
        for start in range(0, len(self.refreshed), 500):
            Finding.objects.filter(
                fabric_id=self.source.fabric_id,
                code=FindingCode.CONFIG_DRIFT,
                resolved=False,
                record_key__in=self.refreshed[start : start + 500],
            ).update(resolved=True, resolved_at=now, last_updated=now)


def _as_document(record: IntentRecord) -> dict[str, Any]:
    return {"key": record.key, "fields": record.fields, "refs": record.refs}


def _save_findings(run: SyncRun, findings: list[FindingItem], *, replace: bool) -> None:
    """Keep one open finding per import problem, and resolve those that no longer apply."""
    now = timezone.now()
    open_findings = {
        (finding.code, canonical_json_str(finding.record_key), finding.message): finding.pk
        for finding in Finding.objects.filter(
            fabric_id=run.fabric_id, code__in=IMPORT_FINDING_CODES, resolved=False, review_plan__isnull=True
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
