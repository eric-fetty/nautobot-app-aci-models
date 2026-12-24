"""Read-only reconciliation staging, drift detection, batched MetadataStamper, track/adopt, and retention cleanup."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import timedelta
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from nautobot.extras.models import MetadataType, ObjectMetadata

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.adapters.base import BaseVendorAdapter, DecodedObservation, IntentProjection, redact_text
from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import (
    AuthorityChoices,
    DriftStatusChoices,
    FindingSeverityChoices,
    SyncRunStatusChoices,
)
from nautobot_aci_models.intent.canonical import canonical_json_str, compute_key_digest
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE, FindingCode, FindingItem
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Artifact,
    EndpointSample,
    Finding,
    Observation,
    Ownership,
    ReviewPlan,
    Source,
    SyncRun,
)
from nautobot_aci_models.services.exporter import serialize_model_instance
from nautobot_aci_models.services.transport import (
    FAILOVER_CODES,
    BaseControllerTransport,
    TransportError,
    resolve_datasets,
    validate_scope,
)

logger = logging.getLogger(__name__)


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


def _source_metadata_label(adapter_profile: str) -> str:
    """Map an adapter profile ID to its seeded MetadataChoice label."""
    if adapter_profile.startswith("apic"):
        return "ACI Models: APIC"
    if adapter_profile.startswith("ndo"):
        return "ACI Models: NDO"
    return "ACI Models: ND"


def test_source_connection(source: Source, transport: BaseControllerTransport) -> dict[str, Any]:
    """Run a read-only connection and identity verification test against ``source``.

    Does not import any inventory or alter any intent records.

    Args:
        source: Target ``Source`` instance.
        transport: Live transport from ``build_source_transport`` or offline ``FixtureTransport``.

    Returns:
        Sanitized verification result dictionary.
    """
    try:
        res = transport.test_connection()
    finally:
        transport.close()
    now = timezone.now()
    Source.objects.filter(pk=source.pk).update(
        last_tested_at=now,
        last_verified_version=str(res.get("version", ""))[:64],
        last_updated=now,
    )
    return res


def collect_source_snapshot(
    source: Source,
    transport: BaseControllerTransport,
    *,
    user: Any = None,
    datasets: list[str] | None = None,
    scope_key: str = "all",
    request_id: str | None = None,
) -> SyncRun:
    """Execute a staged, read-only controller collection and drift comparison.

    Guarantees:
    - Never modifies local intent records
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

    Returns:
        Persisted ``SyncRun`` record, always in a final state.

    Raises:
        TransportError: Before any run is created, when a dataset or scope is not valid for this source.
    """
    adapter = get_adapter(source.adapter_profile)
    target_datasets = resolve_datasets(adapter, list(source.enabled_datasets or []), datasets)
    validate_scope(adapter, target_datasets, scope_key)

    run = SyncRun.objects.create(
        source=source,
        fabric=source.fabric,
        orchestrator=source.orchestrator,
        initiating_user=user,
        request_id=request_id,
        scope_key=scope_key,
        datasets=target_datasets,
        status=SyncRunStatusChoices.COLLECTING,
        adapter_version=source.adapter_profile,
        started_at=timezone.now(),
    )
    try:
        observations, findings, page_count = _read_snapshot(adapter, source, transport, target_datasets, scope_key)
        run.status = SyncRunStatusChoices.VALIDATING
        run.page_count = page_count
        run.save(update_fields=["status", "page_count", "last_updated"])
        _stage_snapshot(run, adapter, observations, findings)
    except TransportError as exc:
        _fail_run(run, exc.code, exc.message)
    except Exception:
        # The run must not stay in "collecting"; details go to the server log because they may name internals.
        logger.exception("ACI collection run %s failed unexpectedly", run.pk)
        _fail_run(run, "INTERNAL_ERROR", "Collection stopped on an unexpected error; see the Nautobot server log.")
    finally:
        transport.close()
    return run


def _fail_run(run: SyncRun, code: str, message: str) -> None:
    """Record a failed run without touching the previous baseline or any miss counter."""
    run.status = SyncRunStatusChoices.FAILED
    run.error_code = code
    run.is_complete_baseline = False
    run.completed_at = timezone.now()
    run.summary = {"error": redact_text(message)}
    run.save()
    Finding.objects.create(
        fabric=run.fabric,
        orchestrator=run.orchestrator,
        sync_run=run,
        record_key=run.source.get_root_object().get_intent_key(),
        code=FindingCode.PARTIAL_SNAPSHOT,
        severity=FindingSeverityChoices.ERROR,
        message=redact_text(message),
        remediation=REMEDIATION_GUIDE[FindingCode.PARTIAL_SNAPSHOT],
    )


def _read_snapshot(
    adapter: BaseVendorAdapter,
    source: Source,
    transport: BaseControllerTransport,
    datasets: list[str],
    scope_key: str,
) -> tuple[list[DecodedObservation], list[FindingItem], int]:
    """Read and decode every dataset from one peer, starting over on the next peer if it becomes unreachable."""
    root_key = source.get_root_object().get_intent_key()
    while True:
        observations: list[DecodedObservation] = []
        findings: list[FindingItem] = []
        page_count = 0
        try:
            transport.test_connection()
            for dataset in datasets:
                for page in transport.fetch_dataset_pages(dataset, scope_filter=scope_key):
                    page_count += 1
                    page_observations, page_findings = adapter.decode(root_key, page)
                    observations.extend(page_observations)
                    findings.extend(page_findings)
            return observations, findings, page_count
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
    root_key = source.get_root_object().get_intent_key()
    now = timezone.now()

    # Deduplicate observations by (vendor_class, external_key_digest), parents first (shortest DN first).
    unique_obs: dict[tuple[str, str], DecodedObservation] = {}
    for ob in sorted(observations, key=lambda o: (len(o.external_key), o.vendor_class, o.external_key)):
        unique_obs[(ob.vendor_class, ob.external_key_digest)] = ob

    local_objects = _load_local_objects([ob.resolved_intent_key for ob in unique_obs.values()])
    owned_elsewhere = {
        (label, uuid)
        for label, uuid in Ownership.objects.exclude(source_id=source.pk).values_list("model_label", "object_uuid")
    }
    drift_counts = Counter({c: 0 for c in DriftStatusChoices.values()})
    differences: dict[tuple[str, str], dict[str, Any]] = {}
    compared: set[tuple[str, str]] = set()

    with transaction.atomic():
        for ob in unique_obs.values():
            projection = adapter.project(root_key, ob.vendor_class, ob.external_key, ob.normalized_fields)
            local_obj = (
                local_objects.get(compute_key_digest(ob.resolved_intent_key)) if ob.resolved_intent_key else None
            )
            drift_status, changes = _classify_observation_drift(ob, local_obj, projection, adapter, owned_elsewhere)
            drift_counts[drift_status] += 1
            if projection is not None and local_obj is not None:
                record = canonical_json_str(projection.key)
                compared.update((record, name) for name in (*projection.fields, *projection.refs))
                for name, desired, observed in changes:
                    differences[(record, name)] = {
                        "record_key": projection.key,
                        "desired_value": desired,
                        "observed_value": observed,
                    }
            Observation.objects.create(
                run=run,
                source=source,
                fabric=source.fabric,
                orchestrator=source.orchestrator,
                vendor_class=ob.vendor_class,
                external_key=ob.external_key,
                external_key_digest=ob.external_key_digest,
                parent_key=ob.parent_key,
                resolved_intent_key=ob.resolved_intent_key,
                normalized_fields=ob.normalized_fields,
                content_digest=ob.content_digest,
                drift_status=drift_status,
                is_unknown_class=ob.is_unknown_class,
            )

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
            drift_counts[DriftStatusChoices.MISSING_REMOTE] = _update_ownership_staleness(
                source, run.scope_key, observed_external_keys, _covered_record_types(adapter, run.datasets), now
            )
            _sync_drift_findings(run, differences, compared, now)
            Source.objects.filter(pk=source.pk).update(last_success_at=now, last_updated=now)

        run.object_count = len(unique_obs)
        run.completed_at = now
        run.summary = {"drift_counts": dict(drift_counts), "findings": len(findings)}
        run.save()


def _load_local_objects(keys: list[list[Any] | None], chunk_size: int = 1000) -> dict[str, Any]:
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
            found.update(
                {obj.key_digest: obj for obj in INTENT_MODEL_REGISTRY[rtype].objects.filter(key_digest__in=chunk)}
            )
    return found


def _compare_projection(
    local_obj: Any, projection: IntentProjection, adapter: BaseVendorAdapter
) -> list[tuple[str, Any, Any]]:
    """Return ``(name, desired, observed)`` for each field or reference the controller reports differently."""
    record = serialize_model_instance(local_obj)
    changes = []
    for section, observed_values in (("fields", projection.fields), ("refs", projection.refs)):
        for name, observed in observed_values.items():
            desired = record[section].get(name)
            desired = None if desired in ("", []) else desired
            observed = None if observed in ("", []) else observed
            if desired is None and observed == adapter.vendor_defaults.get((projection.key[0], name)):
                continue
            if desired != observed:
                changes.append((name, desired, observed))
    return changes


def _classify_observation_drift(
    ob: DecodedObservation,
    local_obj: Any,
    projection: IntentProjection | None,
    adapter: BaseVendorAdapter,
    owned_elsewhere: set[tuple[str, Any]],
) -> tuple[str, list[tuple[str, Any, Any]]]:
    """Compare one normalized observation against local intent without mutating local intent."""
    if ob.is_unknown_class:
        return DriftStatusChoices.UNKNOWN, []
    if not ob.resolved_intent_key or ob.resolved_intent_key[0] not in INTENT_MODEL_REGISTRY:
        return DriftStatusChoices.UNVERIFIED, []
    if local_obj is None:
        return DriftStatusChoices.UNTRACKED_REMOTE, []
    if projection is None:
        # The object exists, but this class has no field mapping, so nothing can be claimed about its settings.
        return DriftStatusChoices.UNVERIFIED, []
    changes = _compare_projection(local_obj, projection, adapter)
    if not changes:
        return DriftStatusChoices.IN_SYNC, []
    if local_obj.authority == AuthorityChoices.ORCHESTRATED or (local_obj.intent_type, local_obj.pk) in owned_elsewhere:
        return DriftStatusChoices.CONFLICT, changes
    return DriftStatusChoices.CHANGED, changes


def _covered_record_types(adapter: BaseVendorAdapter, datasets: list[str]) -> set[str]:
    """Return the record types a complete read of ``datasets`` would have returned."""
    return {rtype for rtype, names in adapter.record_type_datasets.items() if names & set(datasets)}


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
    stamper = MetadataStamper(_source_metadata_label(source.adapter_profile))
    missing = 0
    for own in Ownership.objects.filter(source_id=source.pk, model_label__in=covered_types):
        obj = INTENT_MODEL_REGISTRY[own.model_label].objects.filter(pk=own.object_uuid).first()
        record_key = obj.get_intent_key() if obj is not None else [own.model_label, own.external_key]
        if own.external_key in observed_external_keys:
            Ownership.objects.filter(pk=own.pk).update(
                scope_key=scope_key,
                consecutive_misses=0,
                is_stale=False,
                last_seen_at=now,
                last_updated=now,
            )
            _stale_findings(source, own, record_key).update(resolved=True, resolved_at=now, last_updated=now)
            if obj is not None:
                stamper.stamp_tracked(obj, managed_fields=None, is_new=False)
            continue
        if own.scope_key != scope_key:
            # Scope changed: reset miss counter without marking stale.
            Ownership.objects.filter(pk=own.pk).update(scope_key=scope_key, consecutive_misses=0, last_updated=now)
            continue
        missing += 1
        new_misses = own.consecutive_misses + 1
        is_stale = new_misses >= 2
        Ownership.objects.filter(pk=own.pk).update(
            consecutive_misses=new_misses,
            is_stale=is_stale,
            last_updated=now,
        )
        if is_stale and not _stale_findings(source, own, record_key).exists():
            Finding.objects.create(
                fabric=source.fabric,
                orchestrator=source.orchestrator,
                code=FindingCode.STALE_OBJECT,
                record_key=record_key,
                severity=FindingSeverityChoices.WARNING,
                message=f"Tracked object '{own.external_key}' was absent across {new_misses} consecutive complete snapshots.",
                remediation=REMEDIATION_GUIDE[FindingCode.STALE_OBJECT],
            )
    return missing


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
    stamper = MetadataStamper(_source_metadata_label(source.adapter_profile))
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
    """Enforce retention policy for superseded snapshots, closed findings, expired plans/artifacts, and endpoint samples.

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
    deleted_findings, _ = Finding.objects.filter(resolved=True, resolved_at__lt=cutoff).delete()
    deleted_plans, _ = ReviewPlan.objects.filter(purge_at__lt=now).delete()
    deleted_artifacts, _ = Artifact.objects.filter(expires_at__lt=now).delete()
    deleted_samples, _ = EndpointSample.objects.filter(expires_at__lt=now).delete()

    return {
        "sync_runs": deleted_runs,
        "closed_findings": deleted_findings,
        "review_plans": deleted_plans,
        "artifacts": deleted_artifacts,
        "endpoint_samples": deleted_samples,
    }
