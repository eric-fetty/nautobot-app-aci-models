"""Draft changes from documents and recipes, and save them to Nautobot."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import NOT_PROVIDED, ProtectedError
from django.utils import timezone
from nautobot.extras.models import Status

from nautobot_aci_models.choices import AdapterProfileChoices, AuthorityChoices, ChangeStatusChoices
from nautobot_aci_models.intent.canonical import (
    CanonicalCodecError,
    canonical_json_bytes,
    compute_key_digest,
    sha256_canonical,
)
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.describe import record_label
from nautobot_aci_models.intent.graph import sort_records_topologically
from nautobot_aci_models.intent.recipes import compile_recipe, explicit_fields
from nautobot_aci_models.intent.registry import (
    RECORD_SCHEMAS,
    extract_record_dependencies,
    validate_intent_document,
)
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Change,
    CoreAlias,
    Fabric,
    Finding,
    Orchestrator,
    Ownership,
    Source,
)
from nautobot_aci_models.permissions import can_manage_source, has_model_perm, restrict_queryset, user_can_access_object
from nautobot_aci_models.services.describe_change import headline
from nautobot_aci_models.services.exporter import load_core_aliases, serialize_model_instance
from nautobot_aci_models.services.reconciliation import adopt_or_track_object

DRAFT_RETENTION_HOURS = 24
_QUERY_CHUNK = 1000
_LOOK_UP = object()


class ChangeConflictError(Exception):
    """Raised on HTTP 409 conflicts (stale base revision, digest mismatch, or request_id payload conflict)."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize change conflict error with code and sanitized message."""
        self.code = code
        self.message = message
        super().__init__(message)


class ChangePermissionError(Exception):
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
        record_keys: List of canonical record keys affected by a change.

    Returns:
        64-character hex SHA-256 revision digest.
    """
    snapshot: list[dict[str, Any]] = []
    root_obj = _resolve_root(root_key)
    aliases = load_core_aliases(root_obj) if root_obj is not None else {}
    if root_obj is not None:
        snapshot.append(
            {
                "key": root_obj.get_intent_key(),
                "authority": root_obj.authority,
                "record": serialize_model_instance(root_obj, core_aliases=aliases),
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
                    "record": serialize_model_instance(obj, core_aliases=aliases),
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


def _merge_values(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge incoming values over existing ones, keeping ``None`` only where it clears something."""
    merged = dict(existing)
    for name, value in incoming.items():
        if value is None or value == "":
            # Exported records leave blank values out, so clearing a blank field is not a change.
            if name in existing:
                merged[name] = None
        else:
            merged[name] = value
    return merged


def _merge_record(existing_rec: dict[str, Any], incoming_rec: dict[str, Any]) -> dict[str, Any]:
    """Apply merge semantics: omitted fields preserve existing values, explicit null clears nullable fields."""
    return {
        "key": incoming_rec["key"],
        "fields": _merge_values(existing_rec.get("fields", {}), incoming_rec.get("fields", {})),
        "refs": _merge_values(existing_rec.get("refs", {}), incoming_rec.get("refs", {})),
    }


def _load_by_keys(keys: list[list[Any]]) -> dict[bytes, Any]:
    """Load existing intent records for ``keys``, indexed by canonical key bytes."""
    digests: dict[str, dict[str, bytes]] = {}
    for key in keys:
        if key[0] in INTENT_MODEL_REGISTRY:
            digests.setdefault(key[0], {})[compute_key_digest(key)] = canonical_json_bytes(key)
    found: dict[bytes, Any] = {}
    for rtype, wanted in digests.items():
        ordered = sorted(wanted)
        for start in range(0, len(ordered), _QUERY_CHUNK):
            chunk = ordered[start : start + _QUERY_CHUNK]
            for obj in INTENT_MODEL_REGISTRY[rtype].objects.filter(key_digest__in=chunk):
                found[wanted[obj.key_digest]] = obj
    return found


def _permitted_pks(user: Any, objects: Any, action: str) -> set[Any]:
    """Return the primary keys in ``objects`` on which ``user`` may perform ``action``."""
    by_model: dict[type, list[Any]] = {}
    for obj in objects:
        by_model.setdefault(type(obj), []).append(obj.pk)
    permitted: set[Any] = set()
    for model_cls, pks in by_model.items():
        for start in range(0, len(pks), _QUERY_CHUNK):
            chunk = model_cls.objects.filter(pk__in=pks[start : start + _QUERY_CHUNK])
            permitted.update(restrict_queryset(chunk, user, action).values_list("pk", flat=True))
    return permitted


def _key_root(key: list[Any]) -> list[Any]:
    """Return the Fabric or Orchestrator key at the top of a record key's parent chain."""
    if key[0] in ("Fabric", "Orchestrator"):
        return key
    parent = next((part for part in key[1:] if isinstance(part, list)), None)
    return _key_root(parent) if parent else key


def _is_core_ref(spec: str) -> bool:
    """Return True for schema specs that point at Nautobot core objects."""
    return spec.rstrip("?") in ("core", "core_set")


class CoreReferenceError(ValueError):
    """Raised when a portable core alias cannot be resolved to an object the user can view."""


class CoreAliasResolver:
    """Resolve portable ``{"core": ..., "alias": ...}`` references through the document root's ``CoreAlias`` rows."""

    def __init__(self, user: Any, root_obj: Fabric | Orchestrator | None) -> None:
        """Load the aliases mapped for ``root_obj`` (none exist until the root itself does)."""
        self.user = user
        self._targets: dict[tuple[str, str], Any] = {}
        if root_obj is not None:
            scope = {"fabric_id" if isinstance(root_obj, Fabric) else "orchestrator_id": root_obj.pk}
            self._targets = {
                (row.core_model.lower(), row.alias): row.target_uuid
                for row in CoreAlias.objects.filter(**scope, target_uuid__isnull=False)
            }

    def resolve(self, model_cls: type, ref_name: str, value: Any) -> Any:
        """Return the target object, or a list of targets for a ``core_set`` reference.

        Args:
            model_cls: Intent model that holds the reference.
            ref_name: Reference name, which is also the model field name.
            value: One portable reference, or a list of them.

        Returns:
            Core model instance or list of instances.
        """
        if isinstance(value, list):
            return [self.resolve(model_cls, ref_name, item) for item in value]
        label, alias = value["core"].lower(), value["alias"]
        target_uuid = self._targets.get((label, alias))
        if target_uuid is None:
            raise CoreReferenceError(f"Core alias '{label}:{alias}' for '{ref_name}' is not mapped on this root.")
        related_model = model_cls._meta.get_field(ref_name).related_model
        try:
            target_model = apps.get_model(label)
        except (LookupError, ValueError) as exc:
            raise CoreReferenceError(f"'{label}' is not a Nautobot model.") from exc
        if target_model is not related_model:
            raise CoreReferenceError(f"'{ref_name}' expects a {related_model._meta.label_lower} object, not '{label}'.")
        target = restrict_queryset(related_model.objects.filter(pk=target_uuid), self.user, "view").first()
        if target is None:
            raise CoreReferenceError(f"Core alias '{label}:{alias}' does not point to an object you can view.")
        return target

    def resolve_changed(self, model_cls: type, before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
        """Return ``{ref_name: [uuid, ...]}`` for core references that ``after`` sets or changes."""
        specs = RECORD_SCHEMAS[after["key"][0]].refs
        previous = (before or {}).get("refs", {})
        targets: dict[str, Any] = {}
        for name, value in after["refs"].items():
            if _is_core_ref(specs[name]) and value and value != previous.get(name):
                resolved = self.resolve(model_cls, name, value)
                targets[name] = sorted(str(obj.pk) for obj in (resolved if isinstance(resolved, list) else [resolved]))
        return targets


def _validate_field_values(rec: dict[str, Any]) -> list[FindingItem]:
    """Check supplied values against model choices and validators, so preview reports what commit would reject."""
    model_cls = INTENT_MODEL_REGISTRY[rec["key"][0]]
    findings = []
    for fname, value in rec["fields"].items():
        if value in (None, ""):
            continue
        try:
            model_cls._meta.get_field(fname).clean(value, None)
        except FieldDoesNotExist:
            continue
        except ValidationError as exc:
            findings.append(
                FindingItem(
                    code=FindingCode.INVALID_RECORD,
                    severity=FindingSeverity.ERROR,
                    record_key=rec["key"],
                    field_name=fname,
                    message=" ".join(exc.messages),
                )
            )
    return findings


def compute_change_digest(
    *, input_digest: str, root_key: list[Any], user_id: Any, base_revision: str, operations: list[dict[str, Any]]
) -> str:
    """Return the digest that identifies exactly what a user reviewed."""
    return sha256_canonical(
        {
            "input_digest": input_digest,
            "root": root_key,
            "user_id": str(user_id),
            "base_revision": base_revision,
            "operations": operations,
        }
    )


def draft_change(
    user: Any,
    *,
    document: dict[str, Any] | None = None,
    recipe: str | None = None,
    recipe_args: dict[str, Any] | None = None,
    request_id: str | None = None,
    expected_base_revision: str | None = None,
    explicit: Callable[[dict[str, Any]], set[str]] | None = None,
    kind: str = "",
) -> tuple[Change | None, list[FindingItem]]:
    """Validate and diff an inline ``intent-v1`` document or recipe without writing inventory.

    Persists a draft ``Change``, kept for 24 hours unless it is used, together with any findings.

    Args:
        user: Authenticated requesting user.
        document: Optional inline ``nautobot-aci/intent/v1`` document.
        recipe: Optional recipe name (``network_segment``, ``application_tiers``, ``segment_to_esg``, ``place_template``).
        recipe_args: Arguments for ``recipe``.
        request_id: Optional client idempotency UUID.
        expected_base_revision: Optional caller-supplied base revision to verify against drift.
        explicit: For generated documents, returns the fields of a record that were asked for. Other fields only
            shape new records, so existing ones keep their settings.
        kind: Where a generated document came from.

    Returns:
        Tuple ``(Change_or_None, findings)``.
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
        document, recipe_findings = compile_recipe(recipe, recipe_args or {})
        findings.extend(recipe_findings)
        if document is None:
            return None, findings

    normalized_doc, val_findings = validate_intent_document(document)
    findings.extend(val_findings)
    if normalized_doc is None:
        return None, findings

    root_key = normalized_doc["root"]
    existing_root = _resolve_root(root_key)
    if existing_root is not None and not user_can_access_object(user, existing_root, "view"):
        findings.append(_not_visible_finding(root_key))
        return None, findings
    for rec in normalized_doc["records"]:
        if _key_root(rec["key"]) != root_key:
            findings.append(
                FindingItem(
                    code=FindingCode.CROSS_SCOPE,
                    severity=FindingSeverity.ERROR,
                    record_key=rec["key"],
                    message=f"Record {rec['key']} does not belong to document root {root_key}.",
                )
            )
        findings.extend(_validate_field_values(rec))

    ordered_records, sort_findings = sort_records_topologically(
        normalized_doc["records"],
        external_keys=visible_dependency_keys(user, normalized_doc["records"], existing_root, root_key),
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
        prior = Change.objects.filter(created_by=user, request_id=parsed_req_id).first()
        if prior is not None:
            if prior.input_digest == input_digest and prior.root_key == root_key:
                return prior, findings
            raise ChangeConflictError("REQUEST_ID_CONFLICT", "request_id was already used with different input.")

    record_keys = [r["key"] for r in ordered_records]
    base_revision = compute_base_revision(root_key, record_keys)
    if expected_base_revision and expected_base_revision != base_revision:
        raise ChangeConflictError("STALE_REVISION", "Base revision has changed since caller last inspected the root.")

    if recipe:
        explicit = partial(explicit_fields, recipe, recipe_args or {})
    operations, op_findings = _build_operations(user, ordered_records, existing_root, explicit)
    findings.extend(op_findings)
    return store_change(
        user,
        root_key=root_key,
        root_obj=existing_root,
        kind=f"recipe:{recipe}" if recipe else kind or "intent_import",
        request_id=parsed_req_id,
        base_revision=base_revision,
        document=normalized_doc,
        operations=operations,
        findings=findings,
    )


def _not_visible_finding(key: list[Any]) -> FindingItem:
    """Describe a record the user may not see without revealing anything else about it."""
    return FindingItem(
        code=FindingCode.MISSING_REFERENCE,
        severity=FindingSeverity.BLOCKING,
        record_key=key,
        message=f"Record {key} does not exist or is not visible to you.",
    )


def visible_dependency_keys(user: Any, records: list[dict[str, Any]], root_obj: Any, root_key: list[Any]) -> set[bytes]:
    """Return the keys that ``records`` depend on, are not in the document, and the user can view."""
    included = {canonical_json_bytes(rec["key"]) for rec in records}
    wanted: dict[bytes, list[Any]] = {}
    for rec in records:
        for key in extract_record_dependencies(rec):
            key_bytes = canonical_json_bytes(key)
            if key_bytes not in included:
                wanted[key_bytes] = key
    found = _load_by_keys(list(wanted.values()))
    visible = _permitted_pks(user, found.values(), "view")

    def _in_scope(obj: Any) -> bool:
        if root_key[0] == "Fabric":
            return root_obj is not None and root_obj.pk in (obj.pk, getattr(obj, "fabric_id", None))
        # Orchestrator records may also point at the fabrics and tenants they manage.
        orchestrator_id = obj.pk if isinstance(obj, Orchestrator) else getattr(obj, "orchestrator_id", None)
        return orchestrator_id is None or (root_obj is not None and orchestrator_id == root_obj.pk)

    return {key_bytes for key_bytes, obj in found.items() if obj.pk in visible and _in_scope(obj)}


def _build_operations(
    user: Any,
    records: list[dict[str, Any]],
    root_obj: Any,
    explicit: Callable[[dict[str, Any]], set[str]] | None,
) -> tuple[list[dict[str, Any]], list[FindingItem]]:
    """Diff ordered records against Nautobot and return one operation per record."""
    existing_by_key = _load_by_keys([rec["key"] for rec in records])
    viewable = _permitted_pks(user, existing_by_key.values(), "view")
    changeable = _permitted_pks(user, existing_by_key.values(), "change")
    aliases = load_core_aliases(root_obj) if root_obj is not None else {}
    resolver = CoreAliasResolver(user, root_obj)
    operations: list[dict[str, Any]] = []
    findings: list[FindingItem] = []

    def _add(op: str, rec: dict[str, Any], before: Any = None, blocked_by: FindingItem | None = None) -> None:
        if blocked_by is not None:
            findings.append(blocked_by)
        operations.append(
            {
                "op": op,
                "key": rec["key"],
                "before": before,
                "after": rec,
                "depends_on": [],
                "target": rec["key"][0],
            }
        )

    def _denied(key: list[Any], message: str, code: str = FindingCode.READ_ONLY_AUTHORITY) -> FindingItem:
        return FindingItem(code=code, severity=FindingSeverity.BLOCKING, record_key=key, message=message)

    for rec in records:
        key, rtype = rec["key"], rec["key"][0]
        model_cls = INTENT_MODEL_REGISTRY[rtype]
        existing = existing_by_key.get(canonical_json_bytes(key))
        before = None
        after = rec

        if existing is None:
            if not has_model_perm(user, model_cls, "add"):
                _add("blocked", rec, blocked_by=_denied(key, f"User lacks 'add' permission for {rtype}."))
                continue
        else:
            if existing.pk not in viewable:
                _add("blocked", rec, blocked_by=_not_visible_finding(key))
                continue
            before = serialize_model_instance(existing, core_aliases=aliases)
            incoming = rec
            if explicit is not None:
                requested = explicit(rec)
                incoming = {**rec, "fields": {k: v for k, v in rec["fields"].items() if k in requested}}
                moved = [name for name, value in rec["refs"].items() if before["refs"].get(name) != value]
                if moved:
                    message = f"{rtype} {key} already exists with a different {', '.join(moved)}; choose another name."
                    _add("blocked", rec, before, _denied(key, message, FindingCode.INVALID_RECORD))
                    continue
            after = _merge_record(before, incoming)
            if canonical_json_bytes(before) == canonical_json_bytes(after):
                _add("noop", after, before)
                continue
            if existing.pk not in changeable:
                message = f"User lacks 'change' permission for {rtype} {key}."
                _add("blocked", rec, before, _denied(key, message))
                continue
            if existing.authority not in (AuthorityChoices.LOCAL, AuthorityChoices.DISCOVERED):
                message = f"Record {key} has authority='{existing.authority}' and cannot be edited directly."
                _add("blocked", rec, before, _denied(key, message))
                continue

        try:
            core_targets = resolver.resolve_changed(model_cls, before, after)
        except CoreReferenceError as exc:
            _add("blocked", rec, before, _denied(key, str(exc), FindingCode.UNRESOLVED_ALIAS))
            continue
        _add("create" if existing is None else "update", after, before)
        if existing is not None and existing.authority == AuthorityChoices.DISCOVERED:
            # Nautobot mirrors these from the controller, so they only change by deploying.
            operations[-1]["mirrored"] = True
        if core_targets:
            # Part of the reviewed digest, so remapping an alias after review invalidates the change.
            operations[-1]["core_targets"] = core_targets
    return operations, findings


def store_change(
    user: Any,
    *,
    root_key: list[Any],
    root_obj: Any,
    kind: str,
    request_id: uuid.UUID | None,
    base_revision: str,
    document: dict[str, Any],
    operations: list[dict[str, Any]],
    findings: list[FindingItem],
) -> tuple[Change, list[FindingItem]]:
    """Persist a draft ``Change`` together with its findings.

    Args:
        user: User who will review and commit the change.
        root_key: Document root key.
        root_obj: Existing root object, or ``None`` when the change creates it.
        kind: Origin of the change (``intent_import``, ``recipe:<name>``, ``track`` or ``adopt``).
        request_id: Optional client idempotency UUID.
        base_revision: Revision digest of the affected records.
        document: Normalized input that produced the operations.
        operations: Ordered operations.
        findings: Findings to attach.

    Returns:
        Tuple ``(change, findings)``.
    """
    _remember_core_links(operations)
    counts = {"create": 0, "update": 0, "delete": 0, "noop": 0, "blocked": 0}
    for op in operations:
        counts[op["op"]] = counts.get(op["op"], 0) + 1
    input_digest = sha256_canonical(document)
    # Clean up here too, so previews never pile up on sites that don't schedule the cleanup job.
    Change.objects.filter(created_by=user, purge_at__lt=timezone.now()).delete()
    change = Change(
        fabric=root_obj if isinstance(root_obj, Fabric) else None,
        orchestrator=root_obj if isinstance(root_obj, Orchestrator) else None,
        root_key=root_key,
        created_by=user,
        request_id=request_id,
        kind=kind,
        base_revision=base_revision,
        input_digest=input_digest,
        digest=compute_change_digest(
            input_digest=input_digest,
            root_key=root_key,
            user_id=user.pk,
            base_revision=base_revision,
            operations=operations,
        ),
        status=ChangeStatusChoices.DRAFT,
        purge_at=timezone.now() + timedelta(hours=DRAFT_RETENTION_HOURS),
        counts=counts,
        operations=operations,
        normalized_document=document,
    )
    # Callers that know the purpose replace this with something more specific.
    change.title = headline(change)[:255]
    change.save()

    # Persist findings linked to this change
    for f in findings:
        Finding.objects.create(
            fabric=change.fabric,
            orchestrator=change.orchestrator,
            change=change,
            record_key=f.record_key,
            field_name=f.field_name,
            code=f.code,
            severity=f.severity,
            message=f.message,
            remediation=f.remediation,
        )

    return change, findings


def _blank_value(model_cls: type, field_name: str) -> Any:
    """Return the stored value that represents a cleared field."""
    model_field = model_cls._meta.get_field(field_name)
    if model_field.null:
        return None
    return "" if model_field.default is NOT_PROVIDED else model_field.get_default()


def apply_record_operation(
    op: dict[str, Any],
    resolved_cache: dict[bytes, Any],
    default_status: Status | None,
    *,
    user: Any,
    resolver: CoreAliasResolver,
    authority: str = AuthorityChoices.LOCAL,
    existing: Any = _LOOK_UP,
) -> Any:
    """Create or update one record, enforcing the user's object permissions before and after saving.

    Args:
        op: Operation with ``op``, ``before``, ``after`` and optional ``core_targets``.
        resolved_cache: Saved records by canonical key bytes; the saved record is added.
        default_status: Status for a new root without one.
        user: User whose permissions apply.
        resolver: Resolver for links to Nautobot core objects.
        authority: Authority given to a new record.
        existing: Current record, or ``None`` when the caller already knows there is none.

    Returns:
        Saved model instance.
    """
    rec = op["after"]
    key = rec["key"]
    rtype = key[0]
    model_cls = INTENT_MODEL_REGISTRY[rtype]
    schema = RECORD_SCHEMAS[rtype]

    def _get_ref(ref_key: list[Any]) -> Any:
        kb = canonical_json_bytes(ref_key)
        if kb not in resolved_cache:
            obj = _lookup_existing_by_key(ref_key)
            if obj is None or not user_can_access_object(user, obj, "view"):
                raise ValidationError(f"Referenced record {ref_key} does not exist or is not visible to you.")
            resolved_cache[kb] = obj
        return resolved_cache[kb]

    if existing is _LOOK_UP:
        existing = _lookup_existing_by_key(key)
    action = "add" if existing is None else "change"
    if existing is not None and not user_can_access_object(user, existing, "change"):
        raise ChangePermissionError(f"You don't have permission to change {record_label(key)}.")
    obj = existing if existing is not None else model_cls(authority=authority)

    # Populate key fields from structured key tuple
    _assign_key_parts_to_model(obj, rtype, key[1:], _get_ref)

    for fname, val in rec.get("fields", {}).items():
        if hasattr(obj, fname):
            setattr(obj, fname, _blank_value(model_cls, fname) if val is None else val)

    if resolver.resolve_changed(model_cls, op["before"], rec) != op.get("core_targets", {}):
        raise ChangeConflictError("STALE_REVISION", "A core object mapping changed after preview; preview again.")

    m2m_pending: dict[str, list[Any]] = {}
    for rname, rval in rec.get("refs", {}).items():
        spec = schema.refs.get(rname, "")
        base = spec.rstrip("?")
        if _is_core_ref(spec):
            if rname in op.get("core_targets", {}) or rval is None:
                target = resolver.resolve(model_cls, rname, rval) if rval else None
                if base == "core_set":
                    m2m_pending[rname] = target or []
                else:
                    setattr(obj, rname, target)
        elif base.startswith("ref:"):
            setattr(obj, rname, _get_ref(rval) if rval is not None else None)
        elif base.startswith("ref_set:"):
            m2m_pending[rname] = [_get_ref(item) for item in (rval or [])]

    for rname, pks in op.get("core_links", {}).items():
        model_field = model_cls._meta.get_field(rname)
        targets = list(restrict_queryset(model_field.related_model.objects.filter(pk__in=pks), user, "view"))
        if model_field.many_to_many:
            m2m_pending[rname] = targets
        else:
            setattr(obj, rname, targets[0] if targets else None)

    if existing is None and rtype in ("Fabric", "Orchestrator") and default_status is not None and not obj.status_id:
        obj.status = default_status

    obj.allow_managed_write = authority != AuthorityChoices.LOCAL or op["op"] in ("track", "adopt")
    obj.validated_save()

    for m2m_name, target_objs in m2m_pending.items():
        getattr(obj, m2m_name).set(target_objs)

    # The saved object must still satisfy the constraints on the user's permission, as in Nautobot's own views.
    if not user_can_access_object(user, obj, action):
        raise ChangePermissionError(f"User's '{action}' permission does not cover {rtype} {key}.")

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


def apply_operations(
    user: Any,
    operations: list[dict[str, Any]],
    *,
    root_obj: Fabric | Orchestrator | None,
    authority_for: Callable[[dict[str, Any]], str],
    after_write: Callable[[dict[str, Any], Any], None] | None = None,
    removal: str = "delete",
) -> dict[str, int]:
    """Write record operations to Nautobot. The caller provides the transaction.

    Args:
        user: User whose permissions apply.
        operations: Record operations in dependency order.
        root_obj: Existing fabric or orchestrator, or ``None`` when the operations create it.
        authority_for: Returns the authority for a record that an operation creates.
        after_write: Called with each operation and the record it created or updated.
        removal: Permission needed to delete a record; see :func:`removal_action`.

    Returns:
        Number of records created, updated, deleted and left alone.
    """
    counts = {"created": 0, "updated": 0, "deleted": 0, "noop": 0}
    default_status = Status.objects.filter(name="Planned").first()
    resolver = CoreAliasResolver(user, root_obj)
    saved: dict[bytes, Any] = {}
    for op in operations:
        if op["op"] == "noop":
            counts["noop"] += 1
        elif op["op"] != "delete":
            obj = apply_record_operation(
                op, saved, default_status, user=user, resolver=resolver, authority=authority_for(op)
            )
            counts["created" if op["before"] is None else "updated"] += 1
            if after_write is not None:
                after_write(op, obj)
    # Children were listed after their parents, so removing in reverse order never leaves an orphan.
    for op in reversed(operations):
        if op["op"] == "delete":
            counts["deleted"] += _delete_record(user, op["before"]["key"], removal)
    return counts


def existing_keys(keys: list[list[Any]]) -> set[bytes]:
    """Return which records exist in Nautobot.

    Args:
        keys: Record keys.

    Returns:
        Canonical bytes of the keys that were found.
    """
    return set(_load_by_keys(keys))


def _remember_core_links(operations: list[dict[str, Any]]) -> None:
    """Note the links to Nautobot records that an operation removes or replaces, so that an undo can restore them.

    Documents name such links by an alias, which only works when somebody has mapped it.
    """
    records = _load_by_keys([op["key"] for op in operations if op["op"] in ("delete", "update")])
    for op in operations:
        record = records.get(canonical_json_bytes(op["key"])) if op["op"] in ("delete", "update") else None
        if record is None:
            continue
        links: dict[str, list[str]] = {}
        kept: dict[str, list[str]] = {}
        for name, spec in RECORD_SCHEMAS[op["key"][0]].refs.items():
            if not _is_core_ref(spec):
                continue
            is_kept = op["op"] == "update" and op["before"]["refs"].get(name) == op["after"]["refs"].get(name)
            if record._meta.get_field(name).many_to_many:
                pks = [str(pk) for pk in getattr(record, name).values_list("pk", flat=True)]
            else:
                pks = [str(getattr(record, f"{name}_id"))] if getattr(record, f"{name}_id") else []
            if is_kept and pks:
                kept[name] = pks
            elif not is_kept and (pks or op["op"] == "update"):
                links[name] = pks
        if kept:
            # Only needed when somebody deletes the record before this is deployed.
            op["kept_links"] = kept
        if links:
            op["previous_links"] = links


def _delete_record(user: Any, key: list[Any], action: str) -> int:
    """Delete one record and the tracking data that belongs to it."""
    obj = _lookup_existing_by_key(key)
    if obj is None:
        return 0
    if not user_can_access_object(user, obj, action):
        raise ChangePermissionError(f"You don't have permission to delete {record_label(key)}.")
    Ownership.objects.filter(model_label=obj.intent_type, object_uuid=obj.pk).delete()
    obj.allow_managed_write = True
    try:
        obj.delete()
    except ProtectedError as exc:
        users = ", ".join(sorted({str(item) for item in exc.protected_objects})[:5])
        raise ValidationError(f"{record_label(key)} is still used by: {users}.") from exc
    return 1


def check_permissions(user: Any, change: Change) -> None:
    """Confirm that a user may still make every record change, and may still see what it applies to.

    Args:
        user: User saving or deploying the change.
        change: Reviewed change.
    """
    actions = {"create": "add", "delete": removal_action(change)}
    keys_by_action: dict[str, list[list[Any]]] = {}
    for op in change.operations:
        if op["op"] != "noop":
            keys_by_action.setdefault(actions.get(op["op"], "change"), []).append(op["key"])
    for action, keys in keys_by_action.items():
        for rtype in {key[0] for key in keys}:
            model = INTENT_MODEL_REGISTRY[rtype]
            if not has_model_perm(user, model, action):
                raise ChangePermissionError(f"You don't have permission to {action} {model._meta.verbose_name_plural}.")
        # Find out now, not after the fabric was changed. Records that don't exist yet have nothing to check.
        records = _load_by_keys(keys)
        permitted = _permitted_pks(user, records.values(), action)
        for record in records.values():
            if record.pk not in permitted:
                label = record_label(record.get_intent_key())
                raise ChangePermissionError(f"You don't have permission to {action} {label}.")
    for root in (change.fabric, change.orchestrator):
        if root is not None and not user_can_access_object(user, root, "view"):
            raise ChangePermissionError(f"You don't have permission to see {root}.")


def removal_action(change: Change) -> str:
    """Return the permission needed to delete the records of a change.

    Whoever could add records can also take them back, so an undo doesn't need the delete permission.

    Args:
        change: Change that deletes records.

    Returns:
        Permission action.
    """
    return "add" if change.undoes_id else "delete"


def check_unaltered(change: Change) -> None:
    """Confirm that the stored operations are the ones that were reviewed.

    Args:
        change: Reviewed change.
    """
    actual = compute_change_digest(
        input_digest=change.input_digest,
        root_key=change.root_key,
        user_id=change.created_by_id,
        base_revision=change.base_revision,
        operations=change.operations,
    )
    if actual != change.digest:
        raise ChangeConflictError("CHANGE_ALTERED", "The change was altered after review. Start a new one.")
    if any(op["op"] == "blocked" for op in change.operations):
        raise ChangeConflictError("CHANGE_BLOCKED", "This change contains blocked records and cannot be used.")


def _adoption_source(user: Any, change: Change) -> Source | None:
    """Return the source behind a track/adopt change, or ``None`` for other changes."""
    if change.kind not in ("track", "adopt"):
        return None
    source = Source.objects.filter(pk=change.normalized_document.get("source_id")).first()
    if source is None or not can_manage_source(user, source):
        raise ChangePermissionError("User no longer has permission to manage the discovery source for this change.")
    return source


def save_design(
    user: Any,
    change: Change,
    *,
    digest: str,
    request_id: str | None = None,
) -> Change:
    """Save a draft to Nautobot only, all or nothing. Nothing is sent to a controller.

    The draft must belong to the user, match the reviewed digest, and still fit the current records.

    Args:
        user: Authenticated user saving the change.
        change: Draft to save.
        digest: Reviewed SHA-256 digest presented by the caller.
        request_id: Client idempotency UUID.

    Returns:
        Updated ``Change`` instance.
    """
    if change.created_by_id != user.pk:
        raise ChangePermissionError("Only the person who created a draft can save it.")
    parsed_req = uuid.UUID(str(request_id)) if request_id else None
    if _is_replay(change, parsed_req, digest):
        return change
    if change.digest != digest:
        raise ChangeConflictError("DIGEST_MISMATCH", "Submitted digest does not match the reviewed change.")
    check_unaltered(change)
    if any(op.get("mirrored") for op in change.operations):
        raise ChangeConflictError(
            "DEPLOY_REQUIRED",
            "This change edits records that follow the APIC, so it can only be made by deploying it.",
        )
    _check_savable(change)
    check_permissions(user, change)
    adoption_source = _adoption_source(user, change)

    try:
        with transaction.atomic():
            # Lock the draft and its root in a fixed order.
            locked = Change.objects.select_for_update().get(pk=change.pk)
            if _is_replay(locked, parsed_req, digest):
                return locked
            if locked.fabric_id:
                Fabric.objects.select_for_update().filter(pk=locked.fabric_id).first()
            elif locked.orchestrator_id:
                Orchestrator.objects.select_for_update().filter(pk=locked.orchestrator_id).first()
            if compute_base_revision(locked.root_key, [op["key"] for op in locked.operations]) != locked.base_revision:
                raise ChangeConflictError(
                    "STALE_REVISION", "Records changed in Nautobot after this draft was created. Start a new one."
                )
            if locked.digest != change.digest or locked.operations != change.operations:
                raise ChangeConflictError("CHANGE_ALTERED", "The change was altered after review. Start a new one.")

            _check_savable(locked)

            def _after_write(op: dict[str, Any], obj: Any) -> None:
                if adoption_source is not None:
                    adopt_or_track_object(
                        adoption_source,
                        obj,
                        external_key=op["external_key"],
                        mode=op["op"],
                        managed_fields=op["managed_fields"],
                        baseline_digest=op["baseline_digest"],
                        scope_key=op["scope_key"],
                    )
                if op["target"] == "Fabric" and not locked.fabric_id:
                    locked.fabric = obj
                elif op["target"] == "Orchestrator" and not locked.orchestrator_id:
                    locked.orchestrator = obj

            counts = apply_operations(
                user,
                locked.operations,
                root_obj=locked.fabric or locked.orchestrator,
                authority_for=lambda op: AuthorityChoices.DISCOVERED if op["op"] == "track" else AuthorityChoices.LOCAL,
                after_write=_after_write,
            )
            locked.status = ChangeStatusChoices.DESIGN_SAVED
            locked.commit_request_id = parsed_req
            locked.completed_at = timezone.now()
            locked.purge_at = None
            locked.result = {"counts": counts}
            locked.save()
            close_drift(locked, _is_accepted)
            return locked

    except (ValidationError, CanonicalCodecError, IntegrityError, ValueError) as exc:
        # Record the failure outside the rolled-back transaction.
        reason = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        Change.objects.filter(pk=change.pk).update(
            status=ChangeStatusChoices.FAILED,
            result={"error": reason},
            last_updated=timezone.now(),
        )
        raise ValidationError(f"Nothing was saved: {reason}") from exc


def apic_source(fabric: Fabric | None) -> Source | None:
    """Return the active APIC source of a fabric.

    Args:
        fabric: Target fabric.

    Returns:
        Source, or ``None`` when the fabric is not connected to an APIC.
    """
    if fabric is None:
        return None
    return Source.objects.filter(
        fabric=fabric,
        active=True,
        adapter_profile__in=AdapterProfileChoices.APIC_PROFILES,
        primary_integration__isnull=False,
    ).first()


def _check_savable(change: Change) -> None:
    """Refuse to save something that only makes sense on the fabric, or that would hide what is still there."""
    error = ChangeConflictError(
        "DEPLOY_REQUIRED", "This change affects what is on the fabric, so it can only be made by deploying it."
    )
    if change.kind in ("undo", "put_back") or any(op["op"] == "withdraw" for op in change.operations):
        raise error
    removed = [op["key"] for op in change.operations if op["op"] == "delete"]
    if removed:
        is_mirrored = any(row.authority != AuthorityChoices.LOCAL for row in _load_by_keys(removed).values())
        if is_mirrored or apic_source(change.fabric) is not None:
            raise error


def _is_accepted(finding: Finding, record: dict[str, Any]) -> bool:
    """Return True when the design now says what the fabric already had."""
    values = {**record["fields"], **record["refs"]}
    return values.get(finding.field_name) == finding.observed_value


def close_drift(change: Change, is_gone: Callable[[Finding, dict[str, Any]], bool]) -> None:
    """Close the open differences on the records of a change that no longer exist.

    Args:
        change: Change that was just saved or deployed.
        is_gone: Decides, from the finding and the record's current design, whether the difference is gone.
    """
    keys = [op["key"] for op in change.operations if op["op"] in ("create", "update", "noop")]
    findings = Finding.objects.filter(fabric=change.fabric, code=FindingCode.CONFIG_DRIFT, resolved=False)
    now = timezone.now()
    for start in range(0, len(keys), 500):
        batch = list(findings.filter(record_key__in=keys[start : start + 500]))
        records = _load_by_keys([finding.record_key for finding in batch])
        for finding in batch:
            record = records.get(canonical_json_bytes(finding.record_key))
            if record is not None and is_gone(finding, serialize_model_instance(record)):
                finding.resolved, finding.resolved_at = True, now
                finding.save()


def _is_replay(change: Change, request_id: uuid.UUID | None, digest: str) -> bool:
    """Return True for a repeated request, and refuse anything else that is no longer a draft."""
    if change.is_editable:
        return False
    if request_id and change.commit_request_id == request_id and change.digest == digest:
        return True
    raise ChangeConflictError("ALREADY_SAVED", "This change has already been used.")
