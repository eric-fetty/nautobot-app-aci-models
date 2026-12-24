"""Describe changes in plain language for pages, tickets and jobs."""

from __future__ import annotations

from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.utils import timezone
from django.utils.formats import date_format

from nautobot_aci_models.choices import ChangeStatusChoices
from nautobot_aci_models.intent.canonical import compute_key_digest
from nautobot_aci_models.intent.describe import describe_port, record_name, record_noun, record_scope, sentence
from nautobot_aci_models.models import INTENT_MODEL_REGISTRY, Change
from nautobot_aci_models.permissions import restrict_queryset

# Large documents can hold thousands of records; the REST API returns the full list.
MAX_OPERATION_ROWS = 500

_SOURCES = {
    "intent_import": "JSON design",
    "recipe:network_segment": "Design Wizard",
    "bulk": "Spreadsheet",
    "retire": "Retire an application",
    "copy": "Copy an application",
    "undo": "Undo",
    "put_back": "Put back",
    "accept": "Accept from the APIC",
    "track": "Follow the controller",
    "adopt": "Put Nautobot in charge",
}
_WORDS = {"create": "adds", "update": "changes", "delete": "removes", "withdraw": "removes from the fabric"}


def local_time(value: Any) -> str | None:
    """Format a datetime in the active timezone, naming that timezone.

    Args:
        value: Aware datetime or ``None``.

    Returns:
        Text, or ``None``.
    """
    if value is None:
        return None
    local = timezone.localtime(value)
    return f"{date_format(local, 'DATETIME_FORMAT')} {local.tzname()}"


def change_source(change: Change) -> str:
    """Describe where a change came from.

    Args:
        change: Change to describe.

    Returns:
        Label.
    """
    kind = change.kind
    return _SOURCES.get(kind) or sentence(kind.removeprefix("recipe:").replace("_", " "))


def headline(change: Change) -> str:
    """Sum up a change in one sentence.

    Args:
        change: Change to describe.

    Returns:
        Text such as ``Adds 1 EPG and 40 port assignments. Changes 1 bridge domain.``
    """
    groups: dict[str, dict[str, int]] = {}
    for op in change.operations:
        if op["op"] in _WORDS:
            nouns = groups.setdefault(op["op"], {})
            noun = record_noun(op["key"][0])
            nouns[noun] = nouns.get(noun, 0) + 1
    sentences = []
    for op_name, nouns in groups.items():
        parts = [f"{number} {noun if number == 1 else plural(noun)}" for noun, number in nouns.items()]
        listed = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
        sentences.append(f"{sentence(_WORDS[op_name])} {listed}.")
    return " ".join(sentences) or "Nothing changes."


def plural(noun: str) -> str:
    """Return the plural of a record noun.

    Args:
        noun: Singular noun.

    Returns:
        Plural noun.
    """
    return f"{noun[:-1]}ies" if noun.endswith("y") and noun[-2] not in "aeiou" else f"{noun}s"


def format_value(value: Any) -> str:
    """Format one record value, shortening references to the name they point at.

    Args:
        value: Field value, reference or record key.

    Returns:
        Text.
    """
    if value is None or value in ("", [], {}):
        return "not set"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict) and "alias" in value:
        return str(value["alias"])
    if isinstance(value, list):
        if len(value) > 1 and isinstance(value[0], str) and value[0] in INTENT_MODEL_REGISTRY:
            return record_name(value)
        return ", ".join(format_value(item) for item in value)
    if isinstance(value, str) and value.startswith("topology/"):
        return describe_port(value)
    return str(value)


def field_label(record_type: str, name: str) -> str:
    """Return the label of a record field.

    Args:
        record_type: Intent record type.
        name: Field or reference name.

    Returns:
        Label.
    """
    try:
        return str(INTENT_MODEL_REGISTRY[record_type]._meta.get_field(name).verbose_name)
    except (FieldDoesNotExist, AttributeError, KeyError):
        return sentence(name.replace("_", " "))


def describe_values(operation: dict[str, Any]) -> list[dict[str, Any]]:
    """List the values an operation sets: every changed value for updates, non-default values otherwise.

    Args:
        operation: Record operation.

    Returns:
        Rows with ``field``, ``before`` (``None`` unless it is an update) and ``after``.
    """
    rtype, is_update = operation["key"][0], operation["op"] == "update"
    before_record, after_record = operation["before"] or {}, operation["after"] or {}
    values = []
    for part in ("fields", "refs"):
        before, after = before_record.get(part, {}), after_record.get(part, {})
        for name in dict.fromkeys([*after, *before]):
            old, new = before.get(name), after.get(name)
            if (is_update and old == new) or (not is_update and _is_unremarkable(rtype, name, new)):
                continue
            values.append(
                {
                    "field": field_label(rtype, name),
                    "before": format_value(old) if is_update else None,
                    "after": format_value(new),
                }
            )
    return values


def _is_unremarkable(record_type: str, name: str, value: Any) -> bool:
    """Return True for blank values and model defaults."""
    if value in (None, "", [], {}):
        return True
    try:
        field = INTENT_MODEL_REGISTRY[record_type]._meta.get_field(name)
    except FieldDoesNotExist:
        return False
    return hasattr(field, "get_default") and value == field.get_default()


def record_urls(keys: list[list[Any]], user: Any) -> dict[str, str]:
    """Map key digests to detail pages, for records that exist and ``user`` may view.

    Args:
        keys: Record keys.
        user: Requesting user.

    Returns:
        URLs by key digest.
    """
    digests: dict[str, set[str]] = {}
    for key in keys:
        if key and key[0] in INTENT_MODEL_REGISTRY:
            digests.setdefault(key[0], set()).add(compute_key_digest(key))
    urls = {}
    for record_type, wanted in digests.items():
        queryset = INTENT_MODEL_REGISTRY[record_type].objects.filter(key_digest__in=wanted)
        for record in restrict_queryset(queryset, user, "view").only("pk", "key_digest"):
            urls[record.key_digest] = record.get_absolute_url()
    return urls


def change_operation_rows(change: Change, user: Any) -> dict[str, Any]:
    """Describe a change's records, separating real changes from records that already match.

    Args:
        change: Change to describe.
        user: Requesting user; only records they may view are linked.

    Returns:
        Dictionary with ``changes`` and ``unchanged`` rows plus the number of rows omitted from each.
    """
    changes = [operation for operation in change.operations if operation["op"] != "noop"]
    unchanged = [operation for operation in change.operations if operation["op"] == "noop"]
    shown_changes, shown_unchanged = changes[:MAX_OPERATION_ROWS], unchanged[:MAX_OPERATION_ROWS]
    urls = record_urls([operation["key"] for operation in shown_changes + shown_unchanged], user)

    def _describe(operation: dict[str, Any]) -> dict[str, Any]:
        key = operation["key"]
        return {
            "op": operation["op"],
            "label": sentence(record_noun(key[0])),
            "name": record_name(key),
            "scope": record_scope(key),
            "url": urls.get(compute_key_digest(key)),
            "values": describe_values(operation) if operation["op"] not in ("noop", "delete", "withdraw") else [],
        }

    return {
        "changes": [_describe(operation) for operation in shown_changes],
        "changes_omitted": max(len(changes) - MAX_OPERATION_ROWS, 0),
        "unchanged": [_describe(operation) for operation in shown_unchanged],
        "unchanged_total": len(unchanged),
        "unchanged_omitted": max(len(unchanged) - MAX_OPERATION_ROWS, 0),
    }


def change_outcome(change: Change) -> dict[str, str]:
    """Explain in one sentence where a change stands.

    Args:
        change: Change to explain.

    Returns:
        Dictionary with ``label``, ``color`` (Bootstrap contextual name), and ``message``.
    """
    result = change.result or {}
    done = local_time(change.completed_at)
    problem = result.get("error") or "No reason was recorded"
    problem = problem if problem.endswith((".", "!", "?")) else f"{problem}."
    status = ChangeStatusChoices
    messages = {
        status.DESIGN_SAVED: ("success", f"Saved in Nautobot on {done}. The fabric was not changed."),
        status.AWAITING_APPROVAL: ("info", "Waiting for approval. Nothing has been sent to the fabric."),
        status.SCHEDULED: ("info", "The deployment is queued. Refresh this page to see the result."),
        status.DEPLOYING: ("info", "Being sent to the fabric now."),
        status.DEPLOYED: ("success", f"On the fabric and confirmed on {done}, deployed by {change.deployed_by}."),
        status.PARTLY_DEPLOYED: ("warning", f"Only part of this change is on the fabric. {problem}"),
        status.FAILED: ("danger", f"Nothing was changed. {problem} Fix the cause, then compare again."),
        status.UNKNOWN: ("warning", f"Contact was lost, so the result isn't known yet. {problem}"),
        status.DENIED: ("danger", f"Not approved. Nothing was sent to the fabric. {result.get('error', '')}".strip()),
        status.CANCELED: ("secondary", "Canceled before it was deployed. You can deploy it again."),
        status.UNDONE: ("secondary", "This change was deployed, then undone."),
    }
    if change.status in messages:
        color, message = messages[change.status]
        if change.status == status.SCHEDULED and change.scheduled_job:
            message = f"Starts on {local_time(change.scheduled_job.start_time)}."
        return {"label": change.get_status_display(), "color": color, "message": message}
    counts = change.counts or {}
    if counts.get("blocked"):
        return {
            "label": "Blocked",
            "color": "danger",
            "message": "This change can't be used while it contains blocked records. The findings below say why.",
        }
    if not any(counts.get(name) for name in ("create", "update", "delete")) and not change.device_operations:
        return {
            "label": "Nothing to do",
            "color": "secondary",
            "message": "Every record already matches in Nautobot.",
        }
    return {
        "label": "Draft",
        "color": "info",
        "message": "Nothing has been saved or sent. Unused drafts are deleted after 24 hours.",
    }
