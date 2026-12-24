"""Canonical native intent-v1 exporter, chunked streaming exporter, and vendor plan artifact builder."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Iterator

from django.db.models import Model
from django.utils import timezone

from nautobot_aci_models.adapters import get_adapter
from nautobot_aci_models.choices import AdapterProfileChoices, AuthorityChoices, ExportFormatChoices
from nautobot_aci_models.intent.canonical import canonical_json_bytes, compute_key_digest, sha256_canonical
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.graph import resolve_dependency_closure, sort_records_topologically
from nautobot_aci_models.intent.registry import INTENT_SCHEMA_URI, RECORD_SCHEMAS, extract_record_dependencies
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Artifact,
    CoreAlias,
    Fabric,
    Orchestrator,
    Realization,
)
from nautobot_aci_models.permissions import restrict_queryset, user_can_access_object
from nautobot_aci_models.services.validation import validate_fabric, validate_orchestrator

# Mapping from intent ref_name to Django model field name when they differ.
_REF_FIELD_OVERRIDES: dict[tuple[str, str], str] = {}

# Mapping from intent field_name to Django model field name when they differ.
_DATA_FIELD_OVERRIDES: dict[tuple[str, str], str] = {
    ("FilterEntry", "filter"): "aci_filter",
    ("SubjectFilter", "filter"): "aci_filter",
}

DEFAULT_CHUNK_SIZE = 1000


def serialize_model_instance(
    obj: Model,
    *,
    core_aliases: dict[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    """Serialize one ACI intent model instance into a canonical ``intent-v1`` record dict.

    Excludes lifecycle, authority, local UUIDs, external IDs, and timestamps.
    Encodes linked Nautobot core objects as portable ``{"core": ..., "alias": ...}`` objects.

    Args:
        obj: Concrete ``AciIntentModel`` instance.
        core_aliases: Optional map ``(core_model_label, target_uuid_str) -> alias``.

    Returns:
        Normalized record dict ``{"key": [...], "fields": {...}, "refs": {...}}``.
    """
    rtype = obj.intent_type
    schema = RECORD_SCHEMAS[rtype]
    alias_lookup = core_aliases or {}

    fields_out: dict[str, Any] = {}
    for fname, spec in schema.fields.items():
        attr_name = _DATA_FIELD_OVERRIDES.get((rtype, fname), fname)
        if not hasattr(obj, attr_name):
            continue
        val = getattr(obj, attr_name)
        optional = spec.endswith("?")
        if val is None or (optional and val == "" and fname != "description"):
            if optional:
                continue
        if fname == "description" and val == "":
            continue
        if isinstance(val, list):
            if spec.endswith("_set"):
                fields_out[fname] = sorted(set(val), key=canonical_json_bytes)
            else:
                fields_out[fname] = list(val)
        elif isinstance(val, dict):
            fields_out[fname] = dict(val)
        else:
            fields_out[fname] = val

    refs_out: dict[str, Any] = {}
    for rname, spec in schema.refs.items():
        attr_name = _REF_FIELD_OVERRIDES.get((rtype, rname), rname)
        if not hasattr(obj, attr_name):
            continue
        optional = spec.endswith("?")
        base = spec[:-1] if optional else spec

        if base == "core":
            rel = getattr(obj, attr_name)
            if rel is not None:
                core_label = f"{rel._meta.app_label}.{rel._meta.model_name}"
                alias = alias_lookup.get((core_label, str(rel.pk))) or f"{rel._meta.model_name}-{str(rel.pk)[:8]}"
                refs_out[rname] = {"core": core_label, "alias": alias}
        elif base == "core_set":
            rels = list(getattr(obj, attr_name).all())
            items = []
            for rel in rels:
                core_label = f"{rel._meta.app_label}.{rel._meta.model_name}"
                alias = alias_lookup.get((core_label, str(rel.pk))) or f"{rel._meta.model_name}-{str(rel.pk)[:8]}"
                items.append({"core": core_label, "alias": alias})
            if items or not optional:
                refs_out[rname] = sorted(items, key=canonical_json_bytes)
        elif base.startswith("ref:"):
            rel = getattr(obj, attr_name)
            if rel is not None:
                refs_out[rname] = rel.get_intent_key()
        elif base.startswith("ref_set:"):
            rels = list(getattr(obj, attr_name).all())
            keys = [rel.get_intent_key() for rel in rels]
            refs_out[rname] = sorted(keys, key=canonical_json_bytes)

    return {
        "key": obj.get_intent_key(),
        "fields": fields_out,
        "refs": refs_out,
    }


def load_core_aliases(root: Fabric | Orchestrator) -> dict[tuple[str, str], str]:
    """Load persisted ``CoreAlias`` mappings for a Fabric or Orchestrator."""
    if isinstance(root, Fabric):
        qs = CoreAlias.objects.filter(fabric_id=root.pk, target_uuid__isnull=False)
    else:
        qs = CoreAlias.objects.filter(orchestrator_id=root.pk, target_uuid__isnull=False)
    return {(a.core_model, str(a.target_uuid)): a.alias for a in qs}


def iter_intent_records_chunked(
    user: Any,
    root: Fabric | Orchestrator,
    *,
    include_discovered: bool = False,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> Iterator[list[dict[str, Any]]]:
    """Yield canonical intent records for ``root`` in bounded memory chunks (<= 1,000 rows/chunk).

    Excludes ``discovered`` rows unless ``include_discovered=True`` (explicit design-copy),
    and always restricts every queryset to ``user``.

    Args:
        user: Requesting user.
        root: Target ``Fabric`` or ``Orchestrator`` instance.
        include_discovered: Whether to include discovery-authority rows.
        chunk_size: Maximum rows per yielded chunk (clamped to ``[1, 1000]``).

    Yields:
        Lists of serialized intent record dicts.
    """
    bounded_chunk = max(1, min(DEFAULT_CHUNK_SIZE, chunk_size))
    if not user_can_access_object(user, root, "view"):
        return

    core_aliases = load_core_aliases(root)
    is_fabric = isinstance(root, Fabric)
    allowed_authorities = (
        [AuthorityChoices.LOCAL, AuthorityChoices.ORCHESTRATED, AuthorityChoices.DISCOVERED]
        if include_discovered
        else [AuthorityChoices.LOCAL, AuthorityChoices.ORCHESTRATED]
    )

    yield [serialize_model_instance(root, core_aliases=core_aliases)]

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

        filter_kwargs = {"fabric_id": root.pk} if is_fabric else {"orchestrator_id": root.pk}
        qs = restrict_queryset(
            model_cls.objects.filter(**filter_kwargs, authority__in=allowed_authorities).order_by("key_digest"),
            user,
            "view",
        )
        batch: list[dict[str, Any]] = []
        for obj in qs.iterator(chunk_size=bounded_chunk):
            batch.append(serialize_model_instance(obj, core_aliases=core_aliases))
            if len(batch) >= bounded_chunk:
                yield batch
                batch = []
        if batch:
            yield batch


def _discovered_dependencies(user: Any, root: Fabric, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Load the discovered records that a design refers to, such as the tenant and ports it builds on."""
    aliases = load_core_aliases(root)
    known = {canonical_json_bytes(record["key"]) for record in records}
    found: list[dict[str, Any]] = []
    pending = records
    while pending:
        wanted: dict[str, set[str]] = {}
        for record in pending:
            for key in extract_record_dependencies(record):
                if canonical_json_bytes(key) not in known:
                    wanted.setdefault(key[0], set()).add(compute_key_digest(key))
        pending = []
        for rtype, digests in wanted.items():
            queryset = INTENT_MODEL_REGISTRY[rtype].objects.filter(
                key_digest__in=digests, authority=AuthorityChoices.DISCOVERED
            )
            for obj in restrict_queryset(queryset, user, "view"):
                record = serialize_model_instance(obj, core_aliases=aliases)
                known.add(canonical_json_bytes(record["key"]))
                pending.append(record)
        found.extend(pending)
    return found


def _without_discovered(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop records the controller already has, because posting them again could overwrite its settings."""
    digests: dict[str, dict[str, bytes]] = {}
    for record in records:
        digests.setdefault(record["key"][0], {})[compute_key_digest(record["key"])] = canonical_json_bytes(
            record["key"]
        )
    discovered: set[bytes] = set()
    for rtype, by_digest in digests.items():
        rows = INTENT_MODEL_REGISTRY[rtype].objects.filter(
            key_digest__in=list(by_digest), authority=AuthorityChoices.DISCOVERED
        )
        discovered.update(by_digest[digest] for digest in rows.values_list("key_digest", flat=True))
    return [record for record in records if canonical_json_bytes(record["key"]) not in discovered]


def export_intent_document(
    user: Any,
    root: Fabric | Orchestrator,
    *,
    scoped_keys: list[list[Any]] | None = None,
    include_discovered: bool = False,
) -> tuple[dict[str, Any] | None, list[FindingItem]]:
    """Export a deterministic, topologically ordered ``nautobot-aci/intent/v1`` document.

    Enforces complete visibility of every dependency in the closure. Discovered records are left out, except
    those a design refers to.

    Args:
        user: Requesting user.
        root: Target ``Fabric`` or ``Orchestrator``.
        scoped_keys: Optional subset of record keys to export with transitive closure.
        include_discovered: Include discovered rows when explicitly copying into design.

    Returns:
        Tuple ``(document_or_None, findings)``.
    """
    if not user_can_access_object(user, root, "view"):
        return None, [
            FindingItem(
                code=FindingCode.MISSING_REFERENCE,
                severity=FindingSeverity.BLOCKING,
                record_key=root.get_intent_key(),
                message="Root object is not visible to the requesting user.",
            )
        ]

    all_records: list[dict[str, Any]] = []
    for chunk in iter_intent_records_chunked(user, root, include_discovered=include_discovered):
        all_records.extend(chunk)
    if not include_discovered and isinstance(root, Fabric):
        all_records.extend(_discovered_dependencies(user, root, all_records))

    external_keys: set[bytes] = set()
    if isinstance(root, Orchestrator):
        # Cross-root links from Orchestrator Sites / TenantPlacements point to visible Fabric / AciTenant roots.
        from nautobot_aci_models.models import AciTenant  # pylint: disable=import-outside-toplevel

        for fab in restrict_queryset(Fabric.objects.filter(orchestrator_site__orchestrator_id=root.pk), user, "view"):
            external_keys.add(canonical_json_bytes(fab.get_intent_key()))
            for tn in restrict_queryset(AciTenant.objects.filter(fabric_id=fab.pk), user, "view"):
                external_keys.add(canonical_json_bytes(tn.get_intent_key()))

    if scoped_keys is None:
        ordered, findings = sort_records_topologically(all_records, external_keys=external_keys)
    else:
        ordered, findings = resolve_dependency_closure(all_records, target_keys=scoped_keys)
    if any(f.is_blocking for f in findings):
        return None, findings

    return {
        "schema": INTENT_SCHEMA_URI,
        "root": root.get_intent_key(),
        "records": ordered,
    }, findings


def create_export_artifact(
    user: Any,
    root: Fabric | Orchestrator,
    *,
    export_format: str = ExportFormatChoices.INTENT_V1,
    scoped_keys: list[list[Any]] | None = None,
    request_id: str | None = None,
    adapter_profile: str | None = None,
) -> tuple[Artifact | None, list[FindingItem]]:
    """Generate and persist a protected ``Artifact`` in native or vendor-plan format.

    Args:
        user: Requesting user.
        root: Target ``Fabric`` or ``Orchestrator``.
        export_format: One of ``intent-v1``, ``apic-plan-v1``, ``ndo-plan-v1``, ``nd-plan-v1``.
        scoped_keys: Optional scoped key subset.
        request_id: Optional client idempotency UUID.
        adapter_profile: Optional explicit adapter profile override.

    Returns:
        Tuple ``(Artifact_or_None, findings)``.
    """
    doc, findings = export_intent_document(user, root, scoped_keys=scoped_keys)
    if doc is None or any(f.is_blocking for f in findings):
        return None, findings

    payload_obj: dict[str, Any]
    if export_format == ExportFormatChoices.INTENT_V1:
        payload_obj = doc
    else:
        # Validate root semantics before vendor rendering.
        sem_findings = validate_fabric(root) if isinstance(root, Fabric) else validate_orchestrator(root)
        findings.extend(sem_findings)

        profile = adapter_profile
        if not profile:
            if export_format == ExportFormatChoices.APIC_PLAN_V1:
                profile = AdapterProfileChoices.APIC_6_1
            elif export_format == ExportFormatChoices.NDO_PLAN_V1:
                profile = AdapterProfileChoices.NDO_4_4
            elif export_format == ExportFormatChoices.ND_PLAN_V1:
                profile = AdapterProfileChoices.ND_4_2
            else:
                return None, [
                    FindingItem(
                        code=FindingCode.UNSUPPORTED_PROFILE,
                        severity=FindingSeverity.BLOCKING,
                        message=f"Unsupported export format '{export_format}'.",
                    )
                ]

        orchestrated_keys: set[bytes] = set()
        if isinstance(root, Fabric):
            owned_keys = Realization.objects.filter(site__fabric_id=root.pk, role="owned").values_list(
                "local_key", flat=True
            )
            orchestrated_keys = {k.encode("utf-8") for k in owned_keys}

        adapter = get_adapter(profile)
        render_res = adapter.render(
            root.get_intent_key(),
            _without_discovered(doc["records"]),
            orchestrated_keys=orchestrated_keys,
        )
        findings.extend(render_res.findings)
        if render_res.artifact is None or any(f.is_blocking for f in findings):
            return None, findings
        payload_obj = render_res.artifact

    raw_bytes = canonical_json_bytes(payload_obj)
    digest = sha256_canonical(payload_obj)
    now = timezone.now()
    artifact = Artifact.objects.create(
        fabric=root if isinstance(root, Fabric) else None,
        orchestrator=root if isinstance(root, Orchestrator) else None,
        root_key=root.get_intent_key(),
        created_by=user,
        request_id=request_id,
        export_format=export_format,
        content_digest=digest,
        byte_length=len(raw_bytes),
        payload=raw_bytes.decode("utf-8"),
        expires_at=now + timedelta(hours=24),
    )
    return artifact, findings
