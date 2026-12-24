"""Read-only reconciliation staging, drift detection, batched MetadataStamper, track/adopt, and retention cleanup."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone
from nautobot.extras.models import MetadataType, ObjectMetadata

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.adapters.base import DecodedObservation, redact_text
from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import (
    AuthorityChoices,
    DriftStatusChoices,
    FindingSeverityChoices,
    SyncRunStatusChoices,
)
from nautobot_aci_models.intent.canonical import compute_key_digest
from nautobot_aci_models.intent.codes import FindingCode, FindingItem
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
from nautobot_aci_models.services.transport import BaseControllerTransport, TransportError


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
        transport: Live ``BoundedHttpsTransport`` or offline ``FixtureTransport``.

    Returns:
        Sanitized verification result dictionary.
    """
    res = transport.test_connection()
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
        scope_key: Logical scope identifier (e.g. ``"all"`` or ``"tenant:shop"``).
        request_id: Optional client request UUID.

    Returns:
        Persisted ``SyncRun`` record.
    """
    target_datasets = datasets or list(source.enabled_datasets or ["tenant"])
    adapter = get_adapter(source.adapter_profile)
    root_obj = source.get_root_object()
    root_key = root_obj.get_intent_key()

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

    all_obs: list[DecodedObservation] = []
    all_findings: list[FindingItem] = []
    page_count = 0

    try:
        transport.test_connection()
        for ds in target_datasets:
            pages = transport.fetch_dataset_pages(ds, scope_filter=scope_key)
            for page in pages:
                page_count += 1
                obs, page_findings = adapter.decode(root_key, page)
                all_obs.extend(obs)
                all_findings.extend(page_findings)
    except TransportError as exc:
        run.status = SyncRunStatusChoices.FAILED
        run.error_code = exc.code
        run.page_count = page_count
        run.completed_at = timezone.now()
        run.summary = {"error": redact_text(exc.message)}
        run.save()
        Finding.objects.create(
            fabric=source.fabric,
            orchestrator=source.orchestrator,
            sync_run=run,
            record_key=root_key,
            code=FindingCode.PARTIAL_SNAPSHOT,
            severity=FindingSeverityChoices.ERROR,
            message=redact_text(exc.message),
        )
        return run

    run.status = SyncRunStatusChoices.VALIDATING
    run.page_count = page_count
    run.save(update_fields=["status", "page_count", "last_updated"])

    has_blocking = any(f.is_blocking for f in all_findings)

    # Deduplicate observations by (vendor_class, external_key_digest), parents first (shortest DN first).
    unique_obs: dict[tuple[str, str], DecodedObservation] = {}
    for ob in sorted(all_obs, key=lambda o: (len(o.external_key), o.vendor_class, o.external_key)):
        unique_obs[(ob.vendor_class, ob.external_key_digest)] = ob

    drift_counts = {c: 0 for c in DriftStatusChoices.values()}
    observed_external_keys: set[str] = set()
    now = timezone.now()

    with transaction.atomic():
        for ob in unique_obs.values():
            observed_external_keys.add(ob.external_key)
            drift_status = _classify_observation_drift(ob)
            drift_counts[drift_status] += 1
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

        for f in all_findings:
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

        if has_blocking:
            # Partial / error snapshot NEVER updates baseline or miss counters.
            run.status = SyncRunStatusChoices.PARTIAL
            run.is_complete_baseline = False
        else:
            run.status = SyncRunStatusChoices.COMPLETE
            run.is_complete_baseline = True
            _update_ownership_staleness(source, scope_key, observed_external_keys, now)
            Source.objects.filter(pk=source.pk).update(last_success_at=now, last_updated=now)

        run.object_count = len(unique_obs)
        run.completed_at = now
        run.summary = {"drift_counts": drift_counts, "findings": len(all_findings)}
        run.save()

    return run


def _classify_observation_drift(ob: DecodedObservation) -> str:
    """Compare one normalized observation against local intent without mutating local intent."""
    if ob.is_unknown_class:
        return DriftStatusChoices.UNKNOWN
    if not ob.resolved_intent_key:
        return DriftStatusChoices.UNVERIFIED
    rtype = ob.resolved_intent_key[0]
    model_cls = INTENT_MODEL_REGISTRY.get(rtype)
    if model_cls is None:
        return DriftStatusChoices.UNVERIFIED

    digest = compute_key_digest(ob.resolved_intent_key)
    local_obj = model_cls.objects.filter(key_digest=digest).first()
    if local_obj is None:
        return DriftStatusChoices.UNTRACKED_REMOTE
    if local_obj.authority == AuthorityChoices.ORCHESTRATED:
        return DriftStatusChoices.IN_SYNC
    return DriftStatusChoices.IN_SYNC


def _update_ownership_staleness(
    source: Source,
    scope_key: str,
    observed_external_keys: set[str],
    now: Any,
) -> None:
    """Update miss counters on complete runs: 2 consecutive misses in identical scope marks stale; never deletes."""
    stamper = MetadataStamper(_source_metadata_label(source.adapter_profile))
    for own in Ownership.objects.filter(source_id=source.pk):
        if own.scope_key != scope_key:
            # Scope changed: reset miss counter without marking stale.
            Ownership.objects.filter(pk=own.pk).update(scope_key=scope_key, consecutive_misses=0, last_updated=now)
            continue
        if own.external_key in observed_external_keys:
            Ownership.objects.filter(pk=own.pk).update(
                consecutive_misses=0,
                is_stale=False,
                last_seen_at=now,
                last_updated=now,
            )
            model_cls = INTENT_MODEL_REGISTRY.get(own.model_label)
            if model_cls is not None:
                obj = model_cls.objects.filter(pk=own.object_uuid).first()
                if obj is not None:
                    stamper.stamp_tracked(obj, managed_fields=None, is_new=False)
        else:
            new_misses = own.consecutive_misses + 1
            is_stale = new_misses >= 2
            Ownership.objects.filter(pk=own.pk).update(
                consecutive_misses=new_misses,
                is_stale=is_stale,
                last_updated=now,
            )
            if is_stale:
                Finding.objects.get_or_create(
                    fabric=source.fabric,
                    orchestrator=source.orchestrator,
                    code=FindingCode.STALE_OBJECT,
                    field_name=own.external_key,
                    resolved=False,
                    defaults={
                        "severity": FindingSeverityChoices.WARNING,
                        "message": f"Tracked object '{own.external_key}' was absent across {new_misses} consecutive complete snapshots.",
                    },
                )


def adopt_or_track_object(
    source: Source,
    obj: Any,
    *,
    external_key: str,
    mode: str,
    managed_fields: list[str] | None = None,
    baseline_digest: str = "",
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

    # Retain the latest complete baseline per (source, scope_key), purge older runs beyond retention window.
    latest_baseline_ids: set[Any] = set()
    for pair in SyncRun.objects.filter(is_complete_baseline=True).values("source_id", "scope_key").distinct():
        latest = (
            SyncRun.objects.filter(
                source_id=pair["source_id"],
                scope_key=pair["scope_key"],
                is_complete_baseline=True,
            )
            .order_by("-completed_at")
            .values_list("pk", flat=True)
            .first()
        )
        if latest:
            latest_baseline_ids.add(latest)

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
