"""Object detail page content for all nautobot_aci_models models."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from django.core.exceptions import FieldDoesNotExist
from django.db.models import Model
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from nautobot.apps.ui import (
    Button,
    ButtonColorChoices,
    KeyValueTablePanel,
    ObjectDetailContent,
    ObjectFieldsPanel,
    ObjectsTablePanel,
    Panel,
    SectionChoices,
)
from nautobot.extras.models import Job

from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.choices import AdapterProfileChoices, DriftStatusChoices, PlanStatusChoices
from nautobot_aci_models.intent.canonical import compute_key_digest
from nautobot_aci_models.intent.paths import describe_access_path
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Artifact,
    Finding,
    Ownership,
    ReviewPlan,
    Source,
    SyncRun,
)
from nautobot_aci_models.permissions import can_manage_source, restrict_queryset
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS
from nautobot_aci_models.tables import TABLES_BY_MODEL

# Large documents can hold thousands of records; the REST API returns the full list.
MAX_OPERATION_ROWS = 500

_INTERNAL_FIELDS = ("canonical_key", "key_digest")
# Export payloads are served only by the artifact download endpoint, which sends no-store headers.
_EXCLUDED_FIELDS: dict[type[Model], tuple[str, ...]] = {Artifact: ("payload",)}


def _local_time(value: Any) -> str | None:
    """Format a datetime in the active timezone, naming that timezone."""
    if value is None:
        return None
    local = timezone.localtime(value)
    return f"{date_format(local, 'DATETIME_FORMAT')} {local.tzname()}"


def _plan_source(plan: ReviewPlan) -> str:
    """Describe where a plan came from."""
    kind, _, recipe = plan.plan_kind.partition(":")
    if kind == "recipe":
        return f"Design recipe: {recipe.replace('_', ' ')}"
    return kind.replace("_", " ").capitalize()


def plan_outcome(plan: ReviewPlan) -> dict[str, str]:
    """Explain in one sentence what happened to a plan.

    A plan keeps its ``preview`` status after the commit window closes unless somebody tries
    to commit it, so expiry is derived from the clock here.

    Args:
        plan: Plan to explain.

    Returns:
        Dictionary with ``label``, ``color`` (Bootstrap contextual name), and ``message``.
    """
    if plan.status == PlanStatusChoices.COMMITTED:
        return {
            "label": "Saved",
            "color": "success",
            "message": f"This plan was saved to Nautobot on {_local_time(plan.committed_at)}.",
        }
    if plan.status == PlanStatusChoices.FAILED:
        reason = (plan.commit_result or {}).get("error", "No reason was recorded.")
        return {"label": "Failed", "color": "danger", "message": f"Nothing was saved. {reason}"}
    if plan.status == PlanStatusChoices.EXPIRED or timezone.now() > plan.expires_at:
        return {
            "label": "Expired",
            "color": "secondary",
            "message": "Nothing was saved, and this plan can no longer be used. Create a new preview to continue.",
        }
    if (plan.counts or {}).get("blocked"):
        return {
            "label": "Blocked",
            "color": "danger",
            "message": "Nothing was saved. This plan cannot be saved while it contains blocked records.",
        }
    if not (plan.counts or {}).get("create") and not (plan.counts or {}).get("update"):
        return {"label": "Nothing to save", "color": "secondary", "message": "Every record already matches this plan."}
    return {
        "label": "Not saved yet",
        "color": "info",
        "message": f"{plan.created_by} can save this plan until {_local_time(plan.expires_at)}.",
    }


def _plan_summary(plan: ReviewPlan, user: Any) -> dict[str, Any]:
    """Return the facts a reader needs to identify a plan."""
    root = plan.fabric or plan.orchestrator
    if root is not None and not restrict_queryset(type(root).objects.filter(pk=root.pk), user, "view").exists():
        root = None
    return {
        "Applies To": root or " ".join(str(part) for part in plan.root_key),
        "Source": _plan_source(plan),
        "Created By": str(plan.created_by),
        "Created": _local_time(plan.created),
        "Save Deadline": _local_time(plan.expires_at),
        "Saved": _local_time(plan.committed_at),
    }


def _plan_technical_details(plan: ReviewPlan, _user: Any) -> dict[str, Any]:
    """Return the identifiers used by the REST API and Jobs."""
    return {
        "Plan ID": str(plan.pk),
        "Plan Digest (SHA-256)": plan.digest,
        "Input Digest (SHA-256)": plan.input_digest,
        "Base Revision": plan.base_revision,
        "Client Request ID": plan.request_id,
        "Commit Request ID": plan.commit_request_id,
        "Deleted After": _local_time(plan.purge_at),
    }


def _format_value(value: Any) -> str:
    """Format one record value, shortening references to the name they point at."""
    if value is None or value in ("", [], {}):
        return "not set"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict) and "alias" in value:
        return str(value["alias"])
    if isinstance(value, list):
        if _is_record_key(value):
            return _key_name(value)
        return ", ".join(_format_value(item) for item in value)
    if isinstance(value, str) and value.startswith("topology/"):
        return describe_access_path(value)
    return str(value)


def _is_record_key(value: Any) -> bool:
    """Return True if ``value`` is a typed record key such as ``["Fabric", "east"]``."""
    return (
        isinstance(value, list) and len(value) > 1 and isinstance(value[0], str) and value[0] in INTENT_MODEL_REGISTRY
    )


def _key_name(key: list[Any]) -> str:
    """Return a readable name built from the parts of a key that follow its parent."""
    parts = key[2:] if _is_record_key(key[1]) else key[1:]
    return " / ".join(_format_value(part) for part in parts if part not in (None, "")) or str(key[-1])


def _key_scope(key: list[Any]) -> str:
    """Return the readable parent chain of a key, without the root the whole plan applies to."""
    names: list[str] = []
    parent = key[1]
    while _is_record_key(parent) and _is_record_key(parent[1]):
        names.append(_key_name(parent))
        parent = parent[1]
    return " / ".join(reversed(names))


def _record_values(operation: dict[str, Any]) -> list[dict[str, str]]:
    """List the values an operation sets: every changed value for updates, non-default values otherwise."""
    model = INTENT_MODEL_REGISTRY[operation["target"]]
    is_update = operation["op"] == "update"
    before_record, after_record = operation["before"] or {}, operation["after"] or {}
    values = []
    for part in ("fields", "refs"):
        before, after = before_record.get(part, {}), after_record.get(part, {})
        for name in dict.fromkeys((*after, *before)):
            try:
                field = model._meta.get_field(name)
            except FieldDoesNotExist:
                field = None
            old, new = before.get(name), after.get(name)
            if is_update and old == new:
                continue
            if not is_update and (new in (None, "", [], {}) or (field is not None and new == field.get_default())):
                continue
            values.append(
                {
                    "field": str(getattr(field, "verbose_name", name.replace("_", " "))),
                    "before": _format_value(old) if is_update else None,
                    "after": _format_value(new),
                }
            )
    return values


def _record_urls(operations: list[dict[str, Any]], user: Any) -> dict[str, str]:
    """Map key digests to detail URLs for the records that exist and ``user`` may view."""
    digests: dict[str, list[str]] = {}
    for operation in operations:
        digests.setdefault(operation["target"], []).append(compute_key_digest(operation["key"]))
    urls = {}
    for target, target_digests in digests.items():
        queryset = INTENT_MODEL_REGISTRY[target].objects.filter(key_digest__in=target_digests)
        for record in restrict_queryset(queryset, user, "view").only("pk", "key_digest"):
            urls[record.key_digest] = record.get_absolute_url()
    return urls


def plan_operation_rows(plan: ReviewPlan, user: Any) -> dict[str, Any]:
    """Describe a plan's records, separating real changes from records that already match.

    Args:
        plan: Plan to describe.
        user: Requesting user; only records they may view are linked.

    Returns:
        Dictionary with ``changes`` and ``unchanged`` rows plus the number of rows omitted from each.
    """
    changes = [operation for operation in plan.operations if operation["op"] != "noop"]
    unchanged = [operation for operation in plan.operations if operation["op"] == "noop"]
    shown_changes, shown_unchanged = changes[:MAX_OPERATION_ROWS], unchanged[:MAX_OPERATION_ROWS]
    urls = _record_urls(shown_changes + shown_unchanged, user)

    def describe(operation: dict[str, Any]) -> dict[str, Any]:
        key = operation["key"]
        return {
            "op": operation["op"],
            "label": INTENT_MODEL_REGISTRY[operation["target"]]._meta.verbose_name,
            "name": _key_name(key),
            "scope": _key_scope(key),
            "url": urls.get(compute_key_digest(key)),
            "values": _record_values(operation) if operation["op"] != "noop" else [],
        }

    return {
        "changes": [describe(operation) for operation in shown_changes],
        "changes_omitted": max(len(changes) - MAX_OPERATION_ROWS, 0),
        "unchanged": [describe(operation) for operation in shown_unchanged],
        "unchanged_total": len(unchanged),
        "unchanged_omitted": max(len(unchanged) - MAX_OPERATION_ROWS, 0),
    }


class _PlanFactsPanel(KeyValueTablePanel):
    """Key/value panel whose rows are computed from the plan and the requesting user."""

    def __init__(self, *, facts: Callable[[ReviewPlan, Any], dict[str, Any]], **kwargs: Any) -> None:
        """Store the function that computes this panel's rows."""
        self.facts = facts
        super().__init__(**kwargs)

    def get_data(self, context: Any) -> dict[str, Any]:
        """Compute rows for the plan being viewed."""
        return self.facts(context["object"], context["request"].user)

    def render_key(self, key: str, value: Any, context: Any) -> str:
        """Return the key unchanged; keys are already display labels."""
        return key


class _PlanOutcomePanel(Panel):
    """Panel stating whether the plan was saved and how many records it affects."""

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add the plan outcome."""
        return {"outcome": plan_outcome(context["object"])}


class _PlanOperationsPanel(Panel):
    """Panel listing every record the plan creates, changes, or leaves alone."""

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add the described operations."""
        plan = context["object"]
        return {
            "plan_rows": plan_operation_rows(plan, context["request"].user),
            "plan_saved": plan.status == PlanStatusChoices.COMMITTED,
        }


def _review_plan_content() -> ObjectDetailContent:
    """Build the Review Plan detail page."""
    return ObjectDetailContent(
        panels=(
            _PlanFactsPanel(
                facts=_plan_summary,
                label="Review Plan",
                section=SectionChoices.LEFT_HALF,
                weight=100,
                hide_if_unset=("Saved",),
            ),
            _PlanOutcomePanel(
                label="Outcome",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                body_content_template_path="nautobot_aci_models/inc/review_plan_outcome.html",
            ),
            _PlanOperationsPanel(
                label="Records in This Plan",
                section=SectionChoices.FULL_WIDTH,
                weight=100,
                body_content_template_path="nautobot_aci_models/inc/review_plan_operations.html",
            ),
            _findings_panel("review_plan"),
            _PlanFactsPanel(
                facts=_plan_technical_details,
                label="Technical Details",
                section=SectionChoices.FULL_WIDTH,
                weight=300,
            ),
        )
    )


_DRIFT_EXPLANATIONS = {
    DriftStatusChoices.IN_SYNC: "Nautobot and the controller agree",
    DriftStatusChoices.CHANGED: "Settings differ",
    DriftStatusChoices.CONFLICT: "Settings differ on a record that an orchestrator or another source owns",
    DriftStatusChoices.UNTRACKED_REMOTE: "On the controller, not in Nautobot",
    DriftStatusChoices.MISSING_REMOTE: "Discovered earlier, no longer on the controller",
    DriftStatusChoices.UNVERIFIED: "Read, but not compared",
    DriftStatusChoices.UNKNOWN: "Class not recognized",
}


def _format_datasets(names: list[str]) -> str:
    """Format dataset names; an empty list means every configuration dataset."""
    return ", ".join(names or []) or "All configuration"


def _list_url(model_name: str, **filters: Any) -> str:
    """Return a filtered list page URL."""
    return f"{reverse(f'plugins:nautobot_aci_models:{model_name}_list')}?{urlencode(filters)}"


def _collection_job(job_class_name: str) -> Job | None:
    """Return the installed Nautobot job for one of this app's job classes."""
    return Job.objects.filter(
        module_name="nautobot_aci_models.jobs", job_class_name=job_class_name, installed=True
    ).first()


def source_readiness(source: Source) -> list[dict[str, Any]]:
    """List what a source needs before it can be read, in the order an administrator would do it.

    Args:
        source: Discovery source to check.

    Returns:
        Steps with ``label``, ``done``, ``hint`` and an optional ``url``.
    """
    integration = source.primary_integration
    populate = _collection_job("AciPopulateFabricJob")
    is_apic = source.adapter_profile in AdapterProfileChoices.APIC_PROFILES
    job = populate if is_apic else _collection_job("AciCollectSourceJob")
    return [
        {
            "label": "External integration with a secrets group",
            "done": bool(integration and integration.secrets_group_id),
            "hint": "Set the controller address and credentials.",
            "url": integration.get_absolute_url() if integration else reverse("extras:externalintegration_add"),
        },
        {
            "label": "Controller collection turned on",
            "done": bool(get_setting("collection_enabled")),
            "hint": "Turn on Enable Read-Only Controller Collection in Settings.",
            "url": reverse("plugins:nautobot_aci_models:settings"),
        },
        {
            "label": f"Job enabled: {job.name}" if job else "Collection job enabled",
            "done": bool(job and job.enabled),
            "hint": "Edit the job and select Enabled.",
            "url": reverse("extras:job_edit", kwargs={"pk": job.pk}) if job else reverse("extras:job_list"),
        },
        {
            "label": "Connection tested",
            "done": source.last_tested_at is not None,
            "hint": "Use Test Connection.",
            "url": None,
        },
    ]


def population_rows(run: SyncRun, user: Any) -> list[dict[str, Any]]:
    """Describe the last population of a run, one row per record type.

    Args:
        run: Collection run.
        user: Requesting user; only record types they may view are linked.

    Returns:
        Rows with ``label``, ``url`` and one count per outcome.
    """
    counts = (run.summary or {}).get("population", {}).get("record_types", {})
    rows = []
    for spec in MODEL_ROUTE_SPECS:
        record_type = getattr(spec.model, "intent_type", "")
        if record_type not in counts:
            continue
        can_view = user.has_perm(f"nautobot_aci_models.view_{spec.model._meta.model_name}")
        rows.append(
            {
                "label": spec.model._meta.verbose_name_plural,
                "url": _list_url(spec.model._meta.model_name, fabric=run.fabric_id, authority="discovered")
                if can_view
                else None,
                **{name: counts[record_type].get(name, 0) for name in _POPULATION_OUTCOMES},
            }
        )
    return rows


_POPULATION_OUTCOMES = ("created", "updated", "unchanged", "kept", "skipped")


class _RunJobButton(Button):
    """Button that opens a job's run form with this source filled in, so Nautobot's job permissions apply."""

    def __init__(self, *, job_class_name: str, apic_only: bool = False, **kwargs: Any) -> None:
        """Store the job to run."""
        self.job_class_name = job_class_name
        self.apic_only = apic_only
        super().__init__(**kwargs)

    def should_render(self, context: Any) -> bool:
        """Offer the action only to users who can complete it."""
        source, user = context["object"], context["request"].user
        if self.apic_only and source.adapter_profile not in AdapterProfileChoices.APIC_PROFILES:
            return False
        return source.active and user.has_perm("extras.run_job") and can_manage_source(user, source)

    def get_link(self, context: Any) -> str | None:
        """Return the job run form with the source selected."""
        job = _collection_job(self.job_class_name)
        if job is None:
            return None
        return f"{reverse('extras:job_run', kwargs={'pk': job.pk})}?{urlencode({'source': context['object'].pk})}"


class _SourceStatusPanel(Panel):
    """Panel that shows what is still missing, then what the source has provided."""

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add setup steps and the records this source manages."""
        source, user = context["object"], context["request"].user
        # Setup steps are only useful to someone who can complete them.
        can_manage = can_manage_source(user, source)
        steps = source_readiness(source) if can_manage else []
        owned = restrict_queryset(Ownership.objects.filter(source_id=source.pk), user, "view")
        return {
            "steps": steps,
            "is_ready": all(step["done"] for step in steps),
            "can_manage": can_manage,
            "last_run": restrict_queryset(source.runs.all(), user, "view").order_by("-created").first(),
            "managed_count": owned.count(),
            "managed_url": _list_url("ownership", source=source.pk),
            "stale_count": owned.filter(is_stale=True).count(),
            "stale_url": _list_url("ownership", source=source.pk, is_stale="true"),
        }


class _RunComparisonPanel(Panel):
    """Panel that explains the comparison counts of one run and links to the objects behind them."""

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add one row per comparison outcome."""
        run = context["object"]
        counts = (run.summary or {}).get("drift_counts", {})
        return {
            "rows": [
                {
                    "label": dict(DriftStatusChoices.CHOICES)[status],
                    "meaning": meaning,
                    "count": counts[status],
                    # Missing objects were not read, so no observation represents them.
                    "url": _list_url("ownership", source=run.source_id, consecutive_misses__gte=1)
                    if status == DriftStatusChoices.MISSING_REMOTE
                    else _list_url("observation", run=run.pk, drift_status=status),
                }
                for status, meaning in _DRIFT_EXPLANATIONS.items()
                if counts.get(status)
            ],
            "error": (run.summary or {}).get("error"),
            "is_populated": bool((run.summary or {}).get("population")),
        }


class _RunPopulationPanel(Panel):
    """Panel that shows what a run created or refreshed in Nautobot."""

    def should_render(self, context: Any) -> bool:
        """Hide the panel for runs that only compared."""
        return super().should_render(context) and bool((context["object"].summary or {}).get("population"))

    def get_extra_context(self, context: Any) -> dict[str, Any]:
        """Add population counts per record type."""
        run = context["object"]
        population = run.summary["population"]
        return {
            "rows": population_rows(run, context["request"].user),
            "totals": population["totals"],
            "tenants": population.get("tenants"),
        }


def _findings_panel(table_filter: str) -> ObjectsTablePanel:
    """Build the findings table shared by plans and runs."""
    return ObjectsTablePanel(
        table_class=TABLES_BY_MODEL[Finding],
        table_filter=table_filter,
        table_title="Findings",
        exclude_columns=["fabric", "orchestrator", "resolved"],
        select_related_fields=["fabric", "orchestrator"],
        add_button_route=None,
        section=SectionChoices.FULL_WIDTH,
        weight=200,
    )


def _source_content() -> ObjectDetailContent:
    """Build the Discovery Source detail page."""
    return ObjectDetailContent(
        extra_buttons=(
            _RunJobButton(
                job_class_name="AciPopulateFabricJob",
                apic_only=True,
                label="Populate Fabric",
                icon="mdi-database-import",
                color=ButtonColorChoices.BLUE,
                weight=100,
            ),
            _RunJobButton(
                job_class_name="AciCollectSourceJob",
                label="Compare Only",
                icon="mdi-compare-horizontal",
                color="outline-primary",
                weight=200,
            ),
            _RunJobButton(
                job_class_name="AciTestSourceJob",
                label="Test Connection",
                icon="mdi-connection",
                color="outline-primary",
                weight=300,
            ),
        ),
        panels=(
            ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=(
                    "name",
                    "root_kind",
                    "fabric",
                    "orchestrator",
                    "adapter_profile",
                    "primary_integration",
                    "expected_remote_identity",
                    "enabled_datasets",
                    "active",
                    "schedule_preset",
                    "auto_populate",
                    "last_tested_at",
                    "last_verified_version",
                    "last_success_at",
                ),
                hide_if_unset=("fabric", "orchestrator"),
                value_transforms={"enabled_datasets": [_format_datasets]},
            ),
            _SourceStatusPanel(
                label="Status",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                body_content_template_path="nautobot_aci_models/inc/source_status.html",
            ),
            ObjectsTablePanel(
                table_class=TABLES_BY_MODEL[SyncRun],
                table_filter="source",
                table_title="Collection Runs",
                exclude_columns=["source"],
                order_by_fields=["-created"],
                select_related_fields=["source"],
                add_button_route=None,
                section=SectionChoices.FULL_WIDTH,
                weight=100,
            ),
        ),
    )


def _sync_run_content() -> ObjectDetailContent:
    """Build the Collection Sync Run detail page."""
    return ObjectDetailContent(
        panels=(
            ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                fields=(
                    "source",
                    "fabric",
                    "orchestrator",
                    "status",
                    "scope_key",
                    "datasets",
                    "object_count",
                    "page_count",
                    "is_complete_baseline",
                    "started_at",
                    "completed_at",
                    "initiating_user",
                    "job_result",
                ),
                hide_if_unset=("fabric", "orchestrator", "job_result"),
                value_transforms={"datasets": [_format_datasets]},
            ),
            _RunComparisonPanel(
                label="Compared With Nautobot",
                section=SectionChoices.RIGHT_HALF,
                weight=100,
                body_content_template_path="nautobot_aci_models/inc/run_comparison.html",
            ),
            _RunPopulationPanel(
                label="Populated Records",
                section=SectionChoices.FULL_WIDTH,
                weight=100,
                body_content_template_path="nautobot_aci_models/inc/run_population.html",
            ),
            _findings_panel("sync_run"),
        )
    )


def build_detail_content(model_cls: type[Model]) -> ObjectDetailContent:
    """Build detail page content for a model.

    Args:
        model_cls: Model whose detail page is being built.

    Returns:
        A purpose-built page for plans, sources and runs, or a panel listing every meaningful field for other models.
    """
    builder = {ReviewPlan: _review_plan_content, Source: _source_content, SyncRun: _sync_run_content}.get(model_cls)
    if builder is not None:
        return builder()
    content = ObjectDetailContent(
        panels=(
            ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                exclude_fields=(*_INTERNAL_FIELDS, *_EXCLUDED_FIELDS.get(model_cls, ())),
            ),
        )
    )
    if model_cls in INTENT_MODEL_REGISTRY.values():
        # Saving or deleting a record owned by a controller always fails, so do not offer it.
        for tab in content.tabs:
            if tab.tab_id == "main":
                tab.content_wrapper_template_path = "nautobot_aci_models/inc/managed_record_tab.html"
    return content
