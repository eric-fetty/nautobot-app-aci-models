"""Write up a change for a ticket, in Markdown that also reads well as plain text."""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from nautobot_aci_models.choices import ChangeStatusChoices
from nautobot_aci_models.intent.describe import record_label, record_scope, sentence
from nautobot_aci_models.models import Change
from nautobot_aci_models.services.describe_change import describe_values, headline
from nautobot_aci_models.services.impact import impact_of_change

MAX_LINES = 100
_VERBS = {"create": "Add", "update": "Change", "delete": "Remove", "withdraw": "Remove from the fabric"}


def render_ticket(user: Any, change: Change) -> str:
    """Return a complete write-up: what, why, impact, steps, checks and rollback.

    Args:
        user: Requesting user; the impact lists only records they may see.
        change: Change to describe.

    Returns:
        Markdown text.
    """
    impact = impact_of_change(user, change)
    lines = [f"# {change}", "", "## Summary", headline(change)]
    if change.reason:
        lines += ["", change.reason]
    lines += ["", f"- Fabric: {change.fabric or change.orchestrator or change.root_key[-1]}"]
    lines += [f"- Requested by: {change.created_by}"]
    if change.ticket_number:
        lines += [f"- Ticket: {change.ticket_number}"]

    lines += ["", "## Impact", impact.headline]
    lines += [f"- EPG {epg.name} (tenant {epg.application.tenant.name})" for epg in impact.epgs]
    if impact.hidden_epgs:
        lines.append(f"- {impact.hidden_epgs} more that {user} doesn't have permission to see")
    if impact.risks:
        lines += ["", "### Risks", *(f"- {risk}" for risk in impact.risks)]

    lines += ["", "## Changes", *_change_lines(change)]
    lines += ["", "## Steps", *_steps(change)]
    lines += ["", "## Checks", *_checks(change)]
    lines += [
        "",
        "## Rollback",
        "1. Open the change in Nautobot and select **Undo**.",
        "2. Review the reverse change, then deploy it.",
        "",
        "The previous values are listed above and stored with the change.",
    ]
    if change.status in (ChangeStatusChoices.DEPLOYED, ChangeStatusChoices.UNDONE) and change.completed_at:
        when = timezone.localtime(change.completed_at)
        lines += ["", "## Result", f"Deployed and confirmed on {when:%Y-%m-%d %H:%M %Z} by {change.deployed_by}."]
    return "\n".join(lines) + "\n"


def _change_lines(change: Change) -> list[str]:
    """List every record change with its old and new values."""
    lines = []
    for op in change.operations:
        if op["op"] not in _VERBS:
            continue
        scope = record_scope(op["key"])
        lines.append(f"- {_VERBS[op['op']]} {record_label(op['key'])}{f' ({scope})' if scope else ''}")
        if op["op"] != "update":
            continue
        for item in describe_values(op):
            lines.append(f"    - {item['field']}: {item['before']} -> {item['after']}")
    if len(lines) > MAX_LINES:
        lines = [*lines[:MAX_LINES], f"- ... and {len(lines) - MAX_LINES} more lines. See the change in Nautobot."]
    return lines or ["- Nothing changes."]


def _steps(change: Change) -> list[str]:
    """Describe how the change is carried out."""
    tenants = sorted({item["dn"].split("/")[1].removeprefix("tn-") for item in change.device_operations})
    if not tenants:
        return ["1. Save the design in Nautobot. The fabric is not changed."]
    listed = ", ".join(tenants)
    return [
        "1. Nautobot reads the affected objects and stops if anything changed since this review.",
        f"2. Nautobot sends one all-or-nothing request per tenant ({listed}).",
        "3. Nautobot reads the objects back and records the result.",
    ]


def _checks(change: Change) -> list[str]:
    """Suggest what to verify afterwards."""
    checks = ["- The change shows **Deployed** in Nautobot, with no new faults."]
    ports = [op for op in change.operations if op["op"] in ("create", "update") and op["key"][0] == "StaticBinding"]
    if ports:
        checks.append(f"- Devices on {len(ports)} port{'' if len(ports) == 1 else 's'} have a link and can be reached.")
    for op in change.operations:
        if op["op"] == "create" and op["key"][0] == "GatewaySubnet":
            checks.append(f"- {sentence(record_label(op['key']))} answers a ping from a connected device.")
    return checks
