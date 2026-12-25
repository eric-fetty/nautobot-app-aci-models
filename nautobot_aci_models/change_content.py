"""Detail page of a change: what it does, what it affects, and what to do next."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nautobot.apps.ui import KeyValueTablePanel, ObjectDetailContent, Panel, SectionChoices

from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import ChangeStatusChoices
from nautobot_aci_models.intent.canonical import compute_key_digest
from nautobot_aci_models.intent.describe import record_label, record_scope, sentence
from nautobot_aci_models.models import Change
from nautobot_aci_models.permissions import restrict_queryset
from nautobot_aci_models.services.deployer import apic_source, can_check_outcome, can_work_on, deploy_obstacle
from nautobot_aci_models.services.describe_change import (
    change_operation_rows,
    change_outcome,
    change_source,
    headline,
    local_time,
    record_urls,
)
from nautobot_aci_models.services.impact import impact_of_change

MAX_DEVICE_ROWS = 200


class FactsPanel(KeyValueTablePanel):
    """Key/value panel whose rows are computed from the object and the requesting user."""

    def __init__(self, *, facts: Callable[[Any, Any], dict[str, Any]], **kwargs: Any) -> None:
        """Store the function that computes this panel's rows."""
        self.facts = facts
        super().__init__(**kwargs)

    def get_data(self, context: Any) -> dict[str, Any]:
        """Compute rows for the object being viewed."""
        return self.facts(context["object"], context["request"].user)

    def render_key(self, key: str, value: Any, context: Any) -> str:
        """Return the key unchanged; keys are already display labels."""
        return key


def _summary(change: Change, user: Any) -> dict[str, Any]:
    """Return the facts a reader needs to recognize a change."""
    root = change.fabric or change.orchestrator
    if root is not None and not restrict_queryset(type(root).objects.filter(pk=root.pk), user, "view").exists():
        root = None
    return {
        "What It Does": headline(change),
        "Reason": change.reason or None,
        "Ticket": change.ticket_number or None,
        "Fabric": root or " ".join(str(part) for part in change.root_key),
        "Made With": change_source(change),
        "Created By": f"{change.created_by}, {local_time(change.created)}",
        "Undoes": change.undoes,
        "Undone By": change.undone_by.exclude(status=ChangeStatusChoices.DRAFT).first(),
    }


def _technical_details(change: Change, _user: Any) -> dict[str, Any]:
    """Return the identifiers used by the REST API and Jobs."""
    return {
        "Change ID": str(change.pk),
        "Reviewed Digest (SHA-256)": change.digest,
        "Deployment Digest (SHA-256)": change.deploy_digest or None,
        "Compared With Fabric": local_time(change.prepared_at),
        "Base Revision": change.base_revision,
        "Client Request ID": change.request_id,
        "Deleted After": local_time(change.purge_at),
    }


def available_actions(change: Change, user: Any) -> dict[str, Any]:
    """Work out which buttons to show, and why the others are missing.

    Args:
        change: Change being viewed.
        user: Requesting user.

    Returns:
        Flags and messages for the template.
    """
    is_author = change.created_by_id == user.pk
    is_blocked = bool((change.counts or {}).get("blocked"))
    # Accepting what is on the fabric only changes Nautobot.
    source = apic_source(change.fabric) if change.kind != "accept" else None
    obstacle = deploy_obstacle(user, change) if source else ""
    notes = change.deploy_notes or {}
    is_open = change.is_editable and not is_blocked
    is_prepared = change.prepared_at is not None
    waiting = change.status in (ChangeStatusChoices.AWAITING_APPROVAL, ChangeStatusChoices.SCHEDULED)
    workflow = change.scheduled_job.associated_approval_workflows.first() if change.scheduled_job else None
    return {
        "can_edit": change.is_editable and is_author,
        "can_save_design": is_open
        and is_author
        and change.kind not in ("put_back", "undo")
        and not any(op.get("mirrored") or (op["op"] == "delete" and source) for op in change.operations)
        and any((change.counts or {}).get(name) for name in ("create", "update", "delete")),
        "can_prepare": is_open and source is not None and can_work_on(user, change),
        "can_deploy": is_open
        and is_prepared
        and change.device_operations
        and not notes.get("blockers")
        and not obstacle,
        "is_prepared": is_prepared,
        "nothing_to_send": is_prepared and not change.device_operations and not notes.get("blockers"),
        "obstacle": obstacle if is_open and is_prepared else "",
        "is_connected": source is not None,
        "needs_approval": get_setting("require_approval"),
        "can_withdraw": waiting and (is_author or not obstacle),
        "approval": workflow,
        "can_check": can_check_outcome(change),
        "can_undo": change.status in (ChangeStatusChoices.DEPLOYED, ChangeStatusChoices.PARTLY_DEPLOYED)
        and not deploy_obstacle(user, change),
    }


class _OutcomePanel(Panel):
    """Panel stating where the change stands, with the next steps as buttons."""

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add the outcome and the actions this user can take."""
        change, user = context["object"], context["request"].user
        return {
            "outcome": change_outcome(change),
            "actions": available_actions(change, user),
            "result": change.result or {},
        }


class _ImpactPanel(Panel):
    """Panel listing the EPGs, ports and devices the change reaches."""

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add the impact."""
        return {"impact": impact_of_change(context["request"].user, context["object"])}


class _FabricPanel(Panel):
    """Panel showing exactly what is sent to the controller, and what came of it."""

    def should_render(self, context: Any) -> bool:
        """Hide the panel until the change was compared with the fabric."""
        return super().should_render(context) and context["object"].prepared_at is not None

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add device operations, blockers and warnings."""
        change = context["object"]
        outcome = (change.result or {}).get("outcome", {})
        shown = change.device_operations[:MAX_DEVICE_ROWS]
        urls = record_urls([item["key"] for item in shown], context["request"].user)
        rows = [
            {
                "action": item["action"],
                "name": sentence(record_label(item["key"])),
                "scope": record_scope(item["key"]),
                "url": urls.get(compute_key_digest(item["key"])),
                "dn": item["dn"],
                "values": [
                    {"name": name, "before": item["was"].get(name), "after": value}
                    for name, value in item["set"].items()
                    if item["action"] == "update" or value
                ],
                "outcome": outcome.get(item["dn"]),
            }
            for item in shown
        ]
        return {
            "device_rows": rows,
            "omitted": max(len(change.device_operations) - MAX_DEVICE_ROWS, 0),
            "blockers": change.deploy_notes.get("blockers", []),
            "warnings": change.deploy_notes.get("warnings", []),
            "prepared_at": local_time(change.prepared_at),
        }


class _OperationsPanel(Panel):
    """Panel listing every record the change creates, changes, removes, or leaves alone."""

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add the described operations."""
        change = context["object"]
        return {
            "change_rows": change_operation_rows(change, context["request"].user),
            "is_saved": change.status in (ChangeStatusChoices.DESIGN_SAVED, ChangeStatusChoices.DEPLOYED),
        }


def build_change_content(findings_panel: Panel) -> ObjectDetailContent:
    """Build the change detail page.

    Args:
        findings_panel: Shared findings table.

    Returns:
        Detail page content.
    """
    template = "nautobot_aci_models/inc/{}.html".format
    return ObjectDetailContent(
        panels=(
            FactsPanel(
                facts=_summary,
                label="Change",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                hide_if_unset=("Reason", "Ticket", "Undoes", "Undone By"),
            ),
            _OutcomePanel(
                label="Status",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                body_content_template_path=template("change_outcome"),
            ),
            _ImpactPanel(
                label="What This Affects",
                section=SectionChoices.RIGHT_HALF,
                weight=200,
                body_content_template_path=template("impact"),
            ),
            _FabricPanel(
                label="What Is Sent To The APIC",
                section=SectionChoices.FULL_WIDTH,
                weight=50,
                body_content_template_path=template("change_fabric"),
            ),
            _OperationsPanel(
                label="Records In This Change",
                section=SectionChoices.FULL_WIDTH,
                weight=100,
                body_content_template_path=template("change_operations"),
            ),
            findings_panel,
            FactsPanel(
                facts=_technical_details,
                label="Technical Details",
                section=SectionChoices.FULL_WIDTH,
                weight=300,
                hide_if_unset=(
                    "Deployment Digest (SHA-256)",
                    "Compared With Fabric",
                    "Client Request ID",
                    "Deleted After",
                ),
            ),
        )
    )
