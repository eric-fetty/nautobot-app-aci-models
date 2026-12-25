"""Read-only reconciliation staging, drift detection, batched MetadataStamper, track/adopt, and retention cleanup."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from nautobot.extras.models import MetadataType, ObjectMetadata

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.adapters.base import (
    BaseVendorAdapter,
    DecodedObservation,
    IntentRecord,
    RecordSet,
    redact_text,
)
from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import (
    AuthorityChoices,
    CoreInventoryModeChoices,
    DriftStatusChoices,
    FindingSeverityChoices,
    SyncRunStatusChoices,
)
from nautobot_aci_models.intent.canonical import canonical_json_str, compute_key_digest
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE, FindingCode, FindingItem
from nautobot_aci_models.intent.registry import RECORD_SCHEMAS
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Change,
    EndpointSample,
    FabricEvent,
    Finding,
    Observation,
    Ownership,
    ProtectionGroup,
    Source,
    SyncRun,
)
from nautobot_aci_models.services.exporter import serialize_model_instance
from nautobot_aci_models.services.history import EVENT_RETENTION_DAYS, collect_history
from nautobot_aci_models.services.source_fabric import CREATED, SourceFabricError, bind_source
from nautobot_aci_models.services.transport import (
    FAILOVER_CODES,
    BaseControllerTransport,
    TransportError,
    resolve_datasets,
    validate_scope,
)

logger = logging.getLogger(__name__)
WRITE_BATCH_SIZE = 1000


class MetadataStamper:
    """Preloads Nautobot ``MetadataType`` rows once per run to avoid per-object query storms.

    Always supplies ``scoped_fields=[]`` (or exact managed field list) to satisfy PostgreSQL's
    NOT NULL constraint on ``extras_objectmetadata.scoped_fields``, and skips redundant writes
    so unchanged runs create zero unnecessary ``ObjectChange`` rows.
    """

    def __init__(self, source_label: str) -> None:
        """Preload Nautobot MetadataType rows and allowed ContentType PKs once."""
        self.source_label = source_label
        self.types: dict[str, MetadataType] = {
            mt.name: mt
            for mt in MetadataType.objects.filter(
                name__in=["Discovered By", "Managed By Discovery", "Last Discovered"]
            ).prefetch_related("content_types")
        }
        self.allowed_cts: dict[str, set[int]] = {
            name: set(mt.content_types.values_list("pk", flat=True)) for name, mt in self.types.items()
        }
        self._ct_cache: dict[type, ContentType] = {}

    def _get_ct(self, obj: Any) -> ContentType:
        cls = obj.__class__
        if cls not in self._ct_cache:
            self._ct_cache[cls] = ContentType.objects.get_for_model(cls)
        return self._ct_cache[cls]

    def stamp_tracked(self, obj: Any, managed_fields: list[str] | None = None, *, is_new: bool = False) -> None:
        """Stamp ``Discovered By``, ``Managed By Discovery``, and ``Last Discovered`` efficiently.

        Args:
            obj: Tracked model instance.
            managed_fields: List of field names managed by discovery (empty list means whole-object metadata).
            is_new: True when object was newly created by tracking.
        """
        ct = self._get_ct(obj)
        now_iso = timezone.now().isoformat()

        if is_new and "Discovered By" in self.types and ct.pk in self.allowed_cts["Discovered By"]:
            ObjectMetadata.objects.get_or_create(
                metadata_type=self.types["Discovered By"],
                assigned_object_type=ct,
                assigned_object_id=obj.pk,
                defaults={"_value": self.source_label, "scoped_fields": []},
            )

        if (
            managed_fields is not None
            and "Managed By Discovery" in self.types
            and ct.pk in self.allowed_cts["Managed By Discovery"]
        ):
            existing = ObjectMetadata.objects.filter(
                metadata_type=self.types["Managed By Discovery"],
                assigned_object_type=ct,
                assigned_object_id=obj.pk,
            ).first()
            desired_fields = sorted(set(managed_fields))
            if existing is None:
                ObjectMetadata.objects.create(
                    metadata_type=self.types["Managed By Discovery"],
                    assigned_object_type=ct,
                    assigned_object_id=obj.pk,
                    _value=self.source_label,
                    scoped_fields=desired_fields,
                )
            elif existing.value != self.source_label or list(existing.scoped_fields) != desired_fields:
                ObjectMetadata.objects.filter(pk=existing.pk).update(
                    _value=self.source_label,
                    scoped_fields=desired_fields,
                )

        if "Last Discovered" in self.types and ct.pk in self.allowed_cts["Last Discovered"]:
            existing_ld = ObjectMetadata.objects.filter(
                metadata_type=self.types["Last Discovered"],
                assigned_object_type=ct,
                assigned_object_id=obj.pk,
            ).first()
            if existing_ld is None:
                ObjectMetadata.objects.create(
                    metadata_type=self.types["Last Discovered"],
                    assigned_object_type=ct,
                    assigned_object_id=obj.pk,
                    _value=now_iso,
                    scoped_fields=[],
                )
            else:
                # Direct .update() avoids generating ObjectChange audit noise on unchanged runs.
                ObjectMetadata.objects.filter(pk=existing_ld.pk).update(_value=now_iso)

    def stamp_created(self, tracked: list[tuple[Any, list[str]]], names: tuple[str, ...] = ()) -> None:
        """Stamp many newly tracked objects at once.

        Args:
            tracked: ``(object, managed field names)`` pairs that have no metadata from this source yet.
            names: Metadata types to stamp; all of them when empty.
        """
        now_iso = timezone.now().isoformat()
        by_type: dict[ContentType, list[tuple[Any, list[str]]]] = {}
        for obj, managed_fields in tracked:
            by_type.setdefault(self._get_ct(obj), []).append((obj, managed_fields))
        for name, metadata_type in self.types.items():
            if names and name not in names:
                continue
            rows = []
            for ct, pairs in by_type.items():
                if ct.pk not in self.allowed_cts[name]:
                    continue
                stamped = set(
                    ObjectMetadata.objects.filter(metadata_type=metadata_type, assigned_object_type=ct).values_list(
                        "assigned_object_id", flat=True
                    )
                )
                rows.extend(
                    ObjectMetadata(
                        metadata_type=metadata_type,
                        assigned_object_type=ct,
                        assigned_object_id=obj.pk,
                        _value=now_iso if name == "Last Discovered" else self.source_label,
                        scoped_fields=managed_fields if name == "Managed By Discovery" else [],
                    )
                    for obj, managed_fields in pairs
                    if obj.pk not in stamped
                )
            ObjectMetadata.objects.bulk_create(rows, batch_size=WRITE_BATCH_SIZE)

    def update_managed(self, model_cls: type, object_ids: list[Any], managed_fields: list[str]) -> None:
        """Change the list of managed fields for many objects without creating change-log entries.

        Args:
            model_cls: Model that every ID belongs to.
            object_ids: Primary keys of the objects.
            managed_fields: Field names that discovery manages now.
        """
        if "Managed By Discovery" in self.types:
            ObjectMetadata.objects.filter(
                metadata_type=self.types["Managed By Discovery"],
                assigned_object_type=ContentType.objects.get_for_model(model_cls),
                assigned_object_id__in=object_ids,
                _value=self.source_label,
            ).update(scoped_fields=managed_fields)

    def stamp_seen(self, model_cls: type, object_ids: list[Any]) -> None:
        """Refresh ``Last Discovered`` for many objects without creating change-log entries.

        Args:
            model_cls: Model that every ID belongs to.
            object_ids: Primary keys of objects seen again.
        """
        if "Last Discovered" not in self.types:
            return
        ct = ContentType.objects.get_for_model(model_cls)
        for start in range(0, len(object_ids), WRITE_BATCH_SIZE):
            ObjectMetadata.objects.filter(
                metadata_type=self.types["Last Discovered"],
                assigned_object_type=ct,
                assigned_object_id__in=object_ids[start : start + WRITE_BATCH_SIZE],
            ).update(_value=timezone.now().isoformat())

    def clear_managed_metadata(self, obj: Any) -> None:
        """Remove only this source's ``Managed By Discovery`` metadata upon adoption."""
        if "Managed By Discovery" not in self.types:
            return
        ct = self._get_ct(obj)
        ObjectMetadata.objects.filter(
            metadata_type=self.types["Managed By Discovery"],
            assigned_object_type=ct,
            assigned_object_id=obj.pk,
            _value=self.source_label,
        ).delete()


def source_metadata_label(adapter_profile: str) -> str:
    """Map an adapter profile ID to its seeded MetadataChoice label."""
    if adapter_profile.startswith("apic"):
        return "ACI Models: APIC"
    if adapter_profile.startswith("ndo"):
        return "ACI Models: NDO"
    return "ACI Models: ND"


def connect_source(user: Any, source: Source, remote: dict[str, Any], log: Callable[[str], None] | None = None) -> str:
    """Give a source its fabric and identity after a verified connection, and say what happened.

    Args:
        user: User whose permissions apply.
        source: Source that was just connected.
        remote: Verified result of ``test_connection()``.
        log: Optional callback that receives one message when the source got a fabric.

    Returns:
        ``created``, ``linked``, or an empty string when the source already had what it needs.
    """
    action = bind_source(user, source, remote)
    if action == CREATED:
        MetadataStamper(source_metadata_label(source.adapter_profile)).stamp_created(
            [(source.fabric, [])], names=("Discovered By",)
        )
    if action and log:
        if action == CREATED:
            log(f"Created fabric {source.fabric} from what the APIC reports.")
        else:
            log(f"This APIC's fabric is already in Nautobot: {source.fabric}. The source now uses it.")
    return action


def test_source_connection(
    source: Source,
    transport: BaseControllerTransport,
    *,
    user: Any = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run a read-only connection and identity verification test against ``source``.

    Does not import any inventory. The first test of an APIC source also finds or creates its fabric.

    Args:
        source: Target ``Source`` instance.
        transport: Live transport from ``build_source_transport`` or offline ``FixtureTransport``.
        user: User whose permissions apply to the fabric.
        log: Optional callback that receives a message when the source got a fabric.

    Returns:
        Sanitized verification result dictionary.
    """
    try:
        res = transport.test_connection()
    finally:
        transport.close()
    action = connect_source(user, source, res, log)
    if source.fabric is not None:
        res = {**res, "fabric": source.fabric.key, "fabric_action": action}
    now = timezone.now()
    Source.objects.filter(pk=source.pk).update(
        last_tested_at=now,
        last_verified_version=str(res.get("version", ""))[:64],
        last_updated=now,
    )
    return res


@dataclass
class Snapshot:
    """Everything one run read from a controller, before any of it is stored."""

    observations: list[DecodedObservation]
    findings: list[FindingItem]
    page_count: int
    collected_classes: list[str]


def choose_datasets(source: Source, requested: list[str] | None = None, scope_key: str = "all") -> list[str]:
    """Return the datasets that a run reads.

    Args:
        source: Source to read.
        requested: Dataset names; those enabled on the source when empty.
        scope_key: ``"all"`` or ``"tenant:<name>"``.

    Returns:
        Dataset names.

    Raises:
        TransportError: When a dataset or scope is not valid for this source.
    """
    adapter = get_adapter(source.adapter_profile)
    datasets = resolve_datasets(adapter, list(source.enabled_datasets or []), requested)
    if source.core_inventory == CoreInventoryModeChoices.FILL and scope_key == "all" and not requested:
        # Interfaces, modules and optics are only read when something will use them.
        datasets = [*datasets, *({"hardware"} - set(datasets))]
    validate_scope(adapter, datasets, scope_key)
    return datasets


def collect_source_snapshot(
    source: Source,
    transport: BaseControllerTransport,
    *,
    user: Any = None,
    datasets: list[str] | None = None,
    scope_key: str = "all",
    request_id: str | None = None,
    connect: bool = True,
    log: Callable[[str], None] | None = None,
) -> SyncRun:
    """Execute a staged, read-only controller collection and drift comparison.

    Guarantees:
    - Never modifies local intent records, apart from the source's own fabric on its first connection
    - Incomplete / failed / unauthorized runs never replace the last complete baseline or mark stale
    - Two identical complete reads produce zero inventory ``ObjectChange`` rows
    - Two consecutive complete misses in the identical ``scope_key`` mark tracked records stale (never prune)
    - Scope changes reset consecutive miss counters

    Args:
        source: Target ``Source``.
        transport: ``BaseControllerTransport`` instance.
        user: Initiating user (optional).
        datasets: Dataset names to read (defaults to ``source.enabled_datasets``).
        scope_key: ``"all"`` or ``"tenant:<name>"``.
        request_id: Optional client request UUID.
        connect: Settle the source's fabric and expected identity on its first connection. Previews leave them alone.
        log: Optional callback that receives a message when the source got a fabric.

    Returns:
        Persisted ``SyncRun`` record, always in a final state.

    Raises:
        TransportError: Before any run is created, when a dataset or scope is not valid for this source.
        SourceFabricError: After the run was recorded as failed, when the source cannot be given a fabric.
    """
    target_datasets = choose_datasets(source, datasets, scope_key)
    run = start_run(source, target_datasets, scope_key, user=user, request_id=request_id)

    def _connected(remote: dict[str, Any]) -> None:
        if connect:
            connect_source(user, source, remote, log)

    try:
        store_snapshot(run, read_snapshot(source, transport, target_datasets, scope_key, on_connect=_connected))
        if run.is_complete_baseline:
            run.summary["history"] = collect_history(run, transport)
            run.save(update_fields=["summary", "last_updated"])
    except SourceFabricError as exc:
        # The full message can name fabrics that other people who can open this run may not view.
        _fail_run(run, exc.code, exc.public_message)
        raise
    except TransportError as exc:
        _fail_run(run, exc.code, exc.message)
    except Exception:  # pylint: disable=broad-exception-caught
        # The run must not stay in "collecting"; details go to the server log because they may name internals.
        logger.exception("ACI collection run %s failed unexpectedly", run.pk)
        _fail_run(run, "INTERNAL_ERROR", "Collection stopped on an unexpected error; see the Nautobot server log.")
    finally:
        transport.close()
    return run


def start_run(
    source: Source, datasets: list[str], scope_key: str, *, user: Any = None, request_id: str | None = None
) -> SyncRun:
    """Record that a collection started.

    Args:
        source: Source to read.
        datasets: Datasets that the run reads.
        scope_key: ``"all"`` or ``"tenant:<name>"``.
        user: Initiating user.
        request_id: Optional client request UUID.

    Returns:
        New run.
    """
    return SyncRun.objects.create(
        source=source,
        fabric=source.fabric,
        orchestrator=source.orchestrator,
        initiating_user=user,
        request_id=request_id,
        scope_key=scope_key,
        datasets=datasets,
        status=SyncRunStatusChoices.COLLECTING,
        adapter_version=source.adapter_profile,
        started_at=timezone.now(),
    )


def store_snapshot(run: SyncRun, snapshot: Snapshot) -> None:
    """Store what a run read, and compare it with Nautobot.

    Args:
        run: Started run.
        snapshot: Everything the run read.
    """
    run.status = SyncRunStatusChoices.VALIDATING
    run.page_count = snapshot.page_count
    run.collected_classes = snapshot.collected_classes
    run.save(update_fields=["status", "page_count", "collected_classes", "last_updated"])
    _stage_snapshot(run, get_adapter(run.source.adapter_profile), snapshot.observations, snapshot.findings)


def _fail_run(run: SyncRun, code: str, message: str) -> None:
    """Record a failed run without touching the previous baseline or any miss counter."""
    run.status = SyncRunStatusChoices.FAILED
    run.error_code = code
    run.is_complete_baseline = False
    run.completed_at = timezone.now()
    run.summary = {"error": redact_text(message)}
    run.save()
    root = run.source.get_root_object()
    Finding.objects.create(
        fabric=run.fabric,
        orchestrator=run.orchestrator,
        sync_run=run,
        record_key=root.get_intent_key() if root is not None else None,
        code=FindingCode.PARTIAL_SNAPSHOT,
        severity=FindingSeverityChoices.ERROR,
        message=redact_text(message),
        remediation=REMEDIATION_GUIDE[FindingCode.PARTIAL_SNAPSHOT],
    )


def read_snapshot(
    source: Source,
    transport: BaseControllerTransport,
    datasets: list[str],
    scope_key: str,
    *,
    on_connect: Callable[[dict[str, Any]], None],
) -> Snapshot:
    """Read and decode every dataset from one peer, starting over on the next peer if it becomes unreachable.

    Args:
        source: Source to read.
        transport: Client for its controller.
        datasets: Datasets to read.
        scope_key: ``"all"`` or ``"tenant:<name>"``.
        on_connect: Receives the verified connection result. It must leave the source with a fabric or orchestrator.

    Returns:
        Everything that was read. Nothing is stored.
    """
    adapter = get_adapter(source.adapter_profile)
    while True:
        observations: list[DecodedObservation] = []
        findings: list[FindingItem] = []
        page_count = 0
        try:
            remote = transport.test_connection()
            # A peer that takes over must belong to the same cluster, even before the source has an identity.
            transport.expected_identity = transport.expected_identity or str(remote.get("identity") or "")
            on_connect(remote)
            root_key = source.get_root_object().get_intent_key()
            for dataset in datasets:
                for page in transport.fetch_dataset_pages(dataset, scope_filter=scope_key):
                    page_count += 1
                    page_observations, page_findings = adapter.decode(root_key, page)
                    observations.extend(page_observations)
                    findings.extend(page_findings)
            expected = adapter.expected_classes(datasets, scope_key)
            return Snapshot(
                observations=observations,
                findings=findings,
                page_count=page_count,
                collected_classes=sorted(set(expected) - transport.unsupported_classes),
            )
        except TransportError as exc:
            if exc.code not in FAILOVER_CODES or not transport.failover():
                raise


def _stage_snapshot(
    run: SyncRun,
    adapter: BaseVendorAdapter,
    observations: list[DecodedObservation],
    findings: list[FindingItem],
) -> None:
    """Persist observations and findings, then update the baseline when the snapshot is complete."""
    source = run.source
    now = timezone.now()

    # Deduplicate observations by (vendor_class, external_key_digest), parents first (shortest DN first).
    unique_obs: dict[tuple[str, str], DecodedObservation] = {}
    for ob in sorted(observations, key=lambda o: (len(o.external_key), o.vendor_class, o.external_key)):
        unique_obs[(ob.vendor_class, ob.external_key_digest)] = ob

    record_set = build_snapshot_records(
        source,
        [(ob.vendor_class, ob.external_key, ob.normalized_fields) for ob in unique_obs.values()],
        run.collected_classes,
    )
    keys = [ob.resolved_intent_key for ob in unique_obs.values()] + [r.key for r in record_set.records.values()]
    local_objects = load_local_objects(keys)
    outcomes, differences, compared = _compare_records(source, adapter, record_set, local_objects)
    drift_counts = Counter({c: 0 for c in DriftStatusChoices.values()})
    rows: list[Observation] = []
    for ob in unique_obs.values():
        record_id = record_set.contributions.get((ob.vendor_class, ob.external_key))
        drift_status = outcomes[record_id] if record_id else _classify_unmapped(ob, local_objects)
        drift_counts[drift_status] += 1
        rows.append(
            Observation(
                run=run,
                source=source,
                fabric=source.fabric,
                orchestrator=source.orchestrator,
                vendor_class=ob.vendor_class,
                external_key=ob.external_key,
                external_key_digest=ob.external_key_digest,
                parent_key=ob.parent_key,
                resolved_intent_key=record_set.records[record_id].key if record_id else ob.resolved_intent_key,
                normalized_fields=ob.normalized_fields,
                content_digest=ob.content_digest,
                drift_status=drift_status,
                is_unknown_class=ob.is_unknown_class,
            )
        )

    with transaction.atomic():
        # Snapshots are working data, not inventory, so they are written in bulk without change-log entries.
        Observation.objects.bulk_create(rows, batch_size=WRITE_BATCH_SIZE)
        for f in findings:
            Finding.objects.create(
                fabric=source.fabric,
                orchestrator=source.orchestrator,
                sync_run=run,
                record_key=f.record_key,
                field_name=f.field_name,
                code=f.code,
                severity=f.severity,
                message=redact_text(f.message),
                remediation=f.remediation,
            )

        if any(f.is_blocking for f in findings):
            # Partial / error snapshot NEVER updates baseline or miss counters.
            run.status = SyncRunStatusChoices.PARTIAL
            run.is_complete_baseline = False
        else:
            run.status = SyncRunStatusChoices.COMPLETE
            run.is_complete_baseline = True
            observed_external_keys = {ob.external_key for ob in unique_obs.values()}
            observed_external_keys.update(record.external_key for record in record_set.records.values())
            drift_counts[DriftStatusChoices.MISSING_REMOTE] = _update_ownership_staleness(
                source, run.scope_key, observed_external_keys, _covered_record_types(adapter, run), now
            )
            _sync_drift_findings(run, differences, compared, now)
            Source.objects.filter(pk=source.pk).update(last_success_at=now, last_updated=now)

        run.object_count = len(unique_obs)
        run.completed_at = now
        run.summary = {"drift_counts": dict(drift_counts), "findings": len(findings)}
        run.save()


def build_snapshot_records(
    source: Source,
    observations: list[tuple[str, str, dict[str, Any]]],
    collected_classes: list[str] | None = None,
) -> RecordSet:
    """Translate a snapshot into intent records, using vPC pairs already modeled for the fabric.

    Args:
        source: Discovery source that was read.
        observations: ``(vendor class, external key, attributes)`` for every collected object.
        collected_classes: Classes the run read completely. Runs from before 1.1 did not record them.

    Returns:
        Records, contributions and findings.
    """
    pairs = {
        (low, high): group_id
        for low, high, group_id in ProtectionGroup.objects.filter(fabric_id=source.fabric_id).values_list(
            "node_a__node_id", "node_b__node_id", "group_id"
        )
    }
    return get_adapter(source.adapter_profile).build_records(
        source.get_root_object().get_intent_key(),
        observations,
        known_vpc_pairs=pairs,
        collected_classes=collected_classes or None,
    )


def load_local_objects(keys: list[list[Any] | None], chunk_size: int = 1000) -> dict[str, Any]:
    """Load the local records matching observed keys, indexed by key digest."""
    digests: dict[str, set[str]] = {}
    for key in keys:
        if key and key[0] in INTENT_MODEL_REGISTRY:
            digests.setdefault(key[0], set()).add(compute_key_digest(key))
    found: dict[str, Any] = {}
    for rtype, wanted in digests.items():
        ordered = sorted(wanted)
        for start in range(0, len(ordered), chunk_size):
            chunk = ordered[start : start + chunk_size]
            queryset = with_key_relations(INTENT_MODEL_REGISTRY[rtype].objects.filter(key_digest__in=chunk), rtype)
            found.update({obj.key_digest: obj for obj in queryset})
    return found


def with_key_relations(queryset: Any, record_type: str) -> Any:
    """Join and prefetch the relations needed to serialize records, so comparison does not query per record."""
    refs = RECORD_SCHEMAS[record_type].refs
    model = queryset.model
    joins: list[str] = []

    def _walk(model_cls: Any, prefix: str) -> None:
        for model_field in model_cls._meta.concrete_fields:
            related = model_field.related_model
            name = model_field.name
            is_key = related is not None and not model_field.null and getattr(related, "intent_type", "")
            if is_key and prefix.count("__") < 6:
                joins.append(f"{prefix}{name}")
                _walk(related, f"{prefix}{name}__")

    _walk(model, "")
    for name, spec in refs.items():
        if spec.startswith("ref:") and f"{name}" not in joins and hasattr(model, name):
            joins.append(name)
            _walk(model._meta.get_field(name).related_model, f"{name}__")
    prefetch = [name for name, spec in refs.items() if "_set" in spec.split(":")[0] and hasattr(model, name)]
    return queryset.select_related(*joins).prefetch_related(*prefetch)


def compare_record(local_obj: Any, record: IntentRecord, adapter: BaseVendorAdapter) -> list[tuple[str, Any, Any]]:
    """Return ``(name, desired, observed)`` for each field or reference the controller reports differently.

    A blank value in a design accepts the controller's default. Discovered records show what the controller has,
    so there a blank value is a difference. Records that people own but discovery completes, such as the fabric,
    differ only where somebody entered something else.

    Args:
        local_obj: Record in Nautobot.
        record: The same record as described by the controller.
        adapter: Adapter that knows the controller's defaults.

    Returns:
        Differences; empty when everything the controller reported matches.
    """
    local = serialize_model_instance(local_obj)
    changes = []
    for section, observed_values in (("fields", record.fields), ("refs", record.refs)):
        for name, observed in observed_values.items():
            desired = local[section].get(name)
            desired = None if desired in ("", []) else desired
            observed = None if observed in ("", []) else observed
            if desired is None and record.fill_blank:
                continue
            is_default = observed == adapter.vendor_defaults.get((record.key[0], name))
            if desired is None and is_default and local_obj.authority != AuthorityChoices.DISCOVERED:
                continue
            if desired != observed:
                changes.append((name, desired, observed))
    return changes


def _compare_records(
    source: Source, adapter: BaseVendorAdapter, record_set: RecordSet, local_objects: dict[str, Any]
) -> tuple[dict[bytes, str], dict[tuple[str, str], dict[str, Any]], set[tuple[str, str]]]:
    """Compare every observed record with Nautobot without changing anything.

    Returns:
        Drift status per record, differences per field, and the fields that were compared.
    """
    owned_elsewhere = set(Ownership.objects.exclude(source_id=source.pk).values_list("model_label", "object_uuid"))
    outcomes: dict[bytes, str] = {}
    differences: dict[tuple[str, str], dict[str, Any]] = {}
    compared: set[tuple[str, str]] = set()
    for record_id, record in record_set.records.items():
        local_obj = local_objects.get(compute_key_digest(record.key))
        if local_obj is None:
            outcomes[record_id] = DriftStatusChoices.UNTRACKED_REMOTE
            continue
        # A switch that is only mentioned has stand-in values, which say nothing about the modeled switch.
        changes = [] if record.is_placeholder else compare_record(local_obj, record, adapter)
        identity = record_id.decode()
        compared.update((identity, name) for name in (*record.fields, *record.refs))
        for name, desired, observed in changes:
            differences[(identity, name)] = {
                "record_key": record.key,
                "desired_value": desired,
                "observed_value": observed,
            }
        if not changes:
            outcomes[record_id] = DriftStatusChoices.IN_SYNC
        elif (
            local_obj.authority == AuthorityChoices.ORCHESTRATED
            or (local_obj.intent_type, local_obj.pk) in owned_elsewhere
        ):
            outcomes[record_id] = DriftStatusChoices.CONFLICT
        else:
            outcomes[record_id] = DriftStatusChoices.CHANGED
    return outcomes, differences, compared


def _classify_unmapped(ob: DecodedObservation, local_objects: dict[str, Any]) -> str:
    """Classify an object that no intent record describes, so nothing can be claimed about its settings."""
    if ob.is_unknown_class:
        return DriftStatusChoices.UNKNOWN
    key = ob.resolved_intent_key
    if key and key[0] in INTENT_MODEL_REGISTRY and compute_key_digest(key) not in local_objects:
        return DriftStatusChoices.UNTRACKED_REMOTE
    return DriftStatusChoices.UNVERIFIED


def _covered_record_types(adapter: BaseVendorAdapter, run: SyncRun) -> set[str]:
    """Return the record types whose absence is proven by what a run read completely."""
    datasets, classes = set(run.datasets), set(run.collected_classes)
    return {
        rtype
        for rtype, names in adapter.record_type_datasets.items()
        if names <= datasets and adapter.record_type_classes.get(rtype, frozenset()) <= classes
    }


def _sync_drift_findings(
    run: SyncRun,
    differences: dict[tuple[str, str], dict[str, Any]],
    compared: set[tuple[str, str]],
    now: Any,
) -> None:
    """Keep one open finding per drifted field, and resolve findings whose field matches again."""
    open_findings: dict[tuple[str, str], Finding] = {}
    for finding in Finding.objects.filter(
        fabric=run.fabric, orchestrator=run.orchestrator, code=FindingCode.CONFIG_DRIFT, resolved=False
    ):
        open_findings[(canonical_json_str(finding.record_key), finding.field_name)] = finding

    for identity, values in differences.items():
        finding = open_findings.get(identity) or Finding(
            fabric=run.fabric,
            orchestrator=run.orchestrator,
            code=FindingCode.CONFIG_DRIFT,
            severity=FindingSeverityChoices.WARNING,
            record_key=values["record_key"],
            field_name=identity[1],
            remediation=REMEDIATION_GUIDE[FindingCode.CONFIG_DRIFT],
        )
        # Follow the newest run so retention cleanup of older runs does not delete an open finding.
        finding.sync_run = run
        finding.desired_value = values["desired_value"]
        finding.observed_value = values["observed_value"]
        finding.message = f"{values['record_key'][0]} '{values['record_key'][-1]}' differs on '{identity[1]}'."
        finding.save()

    matched = [f.pk for identity, f in open_findings.items() if identity in compared and identity not in differences]
    Finding.objects.filter(pk__in=matched).update(resolved=True, resolved_at=now, last_updated=now)


def _stale_findings(source: Source, own: Ownership, record_key: list[Any]) -> Any:
    """Return open stale findings for a tracked object, including those keyed by DN before 1.0.1."""
    return Finding.objects.filter(
        Q(record_key=record_key) | Q(field_name=own.external_key),
        fabric=source.fabric,
        orchestrator=source.orchestrator,
        code=FindingCode.STALE_OBJECT,
        resolved=False,
    )


def _update_ownership_staleness(
    source: Source,
    scope_key: str,
    observed_external_keys: set[str],
    covered_types: set[str],
    now: Any,
) -> int:
    """Update miss counters on complete runs and return how many tracked objects were missing.

    Two consecutive misses in the same scope mark an object stale; nothing is ever deleted. Record types
    outside the datasets that were read are left alone, because their absence proves nothing.
    """
    stamper = MetadataStamper(source_metadata_label(source.adapter_profile))
    seen: dict[str, list[Ownership]] = {}
    missing: list[Ownership] = []
    for own in Ownership.objects.filter(source_id=source.pk, model_label__in=covered_types):
        if own.external_key in observed_external_keys:
            seen.setdefault(own.model_label, []).append(own)
        else:
            missing.append(own)

    for label, owned in seen.items():
        for start in range(0, len(owned), WRITE_BATCH_SIZE):
            Ownership.objects.filter(pk__in=[own.pk for own in owned[start : start + WRITE_BATCH_SIZE]]).update(
                scope_key=scope_key, consecutive_misses=0, is_stale=False, last_seen_at=now, last_updated=now
            )
        stamper.stamp_seen(INTENT_MODEL_REGISTRY[label], [own.object_uuid for own in owned])
        for own in owned:
            if own.is_stale:
                _stale_findings(source, own, _owned_record_key(own)).update(
                    resolved=True, resolved_at=now, last_updated=now
                )

    # A different scope says nothing about these objects, so their counters start over.
    other_scope = [own.pk for own in missing if own.scope_key != scope_key]
    Ownership.objects.filter(pk__in=other_scope).update(scope_key=scope_key, consecutive_misses=0, last_updated=now)
    absent = [own for own in missing if own.scope_key == scope_key]
    for own in absent:
        misses = own.consecutive_misses + 1
        Ownership.objects.filter(pk=own.pk).update(consecutive_misses=misses, is_stale=misses >= 2, last_updated=now)
        if misses < 2:
            continue
        record_key = _owned_record_key(own)
        if not _stale_findings(source, own, record_key).exists():
            Finding.objects.create(
                fabric=source.fabric,
                orchestrator=source.orchestrator,
                code=FindingCode.STALE_OBJECT,
                record_key=record_key,
                severity=FindingSeverityChoices.WARNING,
                message=f"Tracked object '{own.external_key}' was absent across {misses} consecutive complete snapshots.",
                remediation=REMEDIATION_GUIDE[FindingCode.STALE_OBJECT],
            )
    return len(absent)


def _owned_record_key(own: Ownership) -> list[Any]:
    """Return the record key of a tracked object, falling back to its controller identity."""
    obj = INTENT_MODEL_REGISTRY[own.model_label].objects.filter(pk=own.object_uuid).first()
    return obj.get_intent_key() if obj is not None else [own.model_label, own.external_key]


def adopt_or_track_object(
    source: Source,
    obj: Any,
    *,
    external_key: str,
    mode: str,
    managed_fields: list[str] | None = None,
    baseline_digest: str = "",
    scope_key: str = "all",
) -> Ownership | None:
    """Apply explicit ``track`` or ``adopt`` authority transition for a reviewed object.

    - ``track`` sets ``authority='discovered'``, creates/updates ``Ownership`` with ``managed_fields``,
      and stamps ``Discovered By`` + ``Managed By Discovery`` + ``Last Discovered``.
    - ``adopt`` transitions eligible rows to ``authority='local'``, removes the corresponding managed
      field mask, and clears this source's ``Managed By Discovery`` metadata.

    Args:
        source: Owning ``Source``.
        obj: Target intent model instance.
        external_key: Controller DN or immutable ID.
        mode: ``"track"`` or ``"adopt"``.
        managed_fields: Field mask for ``track`` mode.
        baseline_digest: Approved baseline SHA-256 digest.
        scope_key: Collection scope in which the object was observed.

    Returns:
        Updated ``Ownership`` instance (or None after full adoption removes mask).
    """
    stamper = MetadataStamper(source_metadata_label(source.adapter_profile))
    now = timezone.now()

    if mode == "track":
        fields_mask = sorted(set(managed_fields or []))
        if obj.authority != AuthorityChoices.DISCOVERED:
            obj.__class__.objects.filter(pk=obj.pk).update(authority=AuthorityChoices.DISCOVERED, last_updated=now)
            obj.authority = AuthorityChoices.DISCOVERED
        own, created = Ownership.objects.update_or_create(
            model_label=obj.intent_type,
            object_uuid=obj.pk,
            source=source,
            defaults={
                "fabric": source.fabric,
                "orchestrator": source.orchestrator,
                "external_key": external_key,
                "managed_fields": fields_mask,
                "baseline_digest": baseline_digest,
                "scope_key": scope_key,
                "consecutive_misses": 0,
                "is_stale": False,
                "last_seen_at": now,
            },
        )
        stamper.stamp_tracked(obj, managed_fields=fields_mask, is_new=created)
        return own

    if mode == "adopt":
        if obj.authority == AuthorityChoices.SYSTEM:
            raise ValueError("System objects cannot be adopted into local intent.")
        obj.__class__.objects.filter(pk=obj.pk).update(authority=AuthorityChoices.LOCAL, last_updated=now)
        obj.authority = AuthorityChoices.LOCAL
        Ownership.objects.filter(model_label=obj.intent_type, object_uuid=obj.pk, source=source).delete()
        stamper.clear_managed_metadata(obj)
        return None

    raise ValueError(f"Unsupported mode '{mode}'; expected 'track' or 'adopt'.")


def purge_expired_data() -> dict[str, int]:
    """Enforce retention policy for superseded snapshots, closed findings, unused drafts, and endpoint samples.

    Never modifies intent records or Nautobot core inventory.

    Returns:
        Dictionary of deleted record counts per category.
    """
    now = timezone.now()
    snapshot_days = get_setting("snapshot_retention_days")
    cutoff = now - timedelta(days=snapshot_days)

    # Keep the latest complete baseline for each source, scope and dataset set; purge older runs past retention.
    latest_baselines: dict[tuple[Any, str, str], Any] = {}
    for pk, source_id, scope_key, datasets in (
        SyncRun.objects.filter(is_complete_baseline=True)
        .order_by("-completed_at")
        .values_list("pk", "source_id", "scope_key", "datasets")
    ):
        latest_baselines.setdefault((source_id, scope_key, canonical_json_str(sorted(datasets or []))), pk)
    latest_baseline_ids = set(latest_baselines.values())

    deleted_runs, _ = SyncRun.objects.filter(created__lt=cutoff).exclude(pk__in=latest_baseline_ids).delete()
    deleted_runs += _thin_snapshots(now, latest_baseline_ids)
    deleted_events, _ = FabricEvent.objects.filter(occurred_at__lt=now - timedelta(days=EVENT_RETENTION_DAYS)).delete()
    deleted_findings, _ = Finding.objects.filter(resolved=True, resolved_at__lt=cutoff).delete()
    deleted_drafts, _ = Change.objects.filter(purge_at__lt=now).delete()
    deleted_samples, _ = EndpointSample.objects.filter(expires_at__lt=now).delete()

    return {
        "sync_runs": deleted_runs,
        "fabric_events": deleted_events,
        "closed_findings": deleted_findings,
        "unused_drafts": deleted_drafts,
        "endpoint_samples": deleted_samples,
    }


def _thin_snapshots(now: Any, keep: set[Any]) -> int:
    """Keep one complete snapshot per day once they are older than the full-detail window."""
    cutoff = now - timedelta(hours=get_setting("snapshot_full_hours"))
    seen: set[tuple[Any, str, str, Any]] = set()
    extra = []
    rows = SyncRun.objects.filter(is_complete_baseline=True, created__lt=cutoff).order_by("-created")
    for pk, source_id, scope_key, datasets, created in rows.values_list(
        "pk", "source_id", "scope_key", "datasets", "created"
    ):
        day = (source_id, scope_key, canonical_json_str(sorted(datasets or [])), timezone.localtime(created).date())
        if day in seen and pk not in keep:
            extra.append(pk)
        seen.add(day)
    # Open findings point at the newest run, which is never thinned.
    SyncRun.objects.filter(pk__in=extra).delete()
    return len(extra)
