"""Object detail page content for all nautobot_aci_models models."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from django.db.models import Model
from django.urls import reverse
from nautobot.apps.ui import (
    Button,
    ButtonColorChoices,
    ObjectDetailContent,
    ObjectFieldsPanel,
    ObjectsTablePanel,
    Panel,
    SectionChoices,
)
from nautobot.extras.models import Job

from nautobot_aci_models.app_settings import get_setting
from nautobot_aci_models.change_content import build_change_content
from nautobot_aci_models.choices import AdapterProfileChoices, DriftStatusChoices
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Change,
    Finding,
    Ownership,
    Source,
    SyncRun,
)
from nautobot_aci_models.permissions import can_manage_source, restrict_queryset
from nautobot_aci_models.record_content import record_buttons, record_panels
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS
from nautobot_aci_models.tables import TABLES_BY_MODEL

_INTERNAL_FIELDS = ("canonical_key", "key_digest")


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
    steps = [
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
            # A complete run proves the same thing.
            "done": source.last_tested_at is not None or source.last_success_at is not None,
            "hint": "Use Test Connection.",
            "url": None,
        },
    ]
    if is_apic:
        steps.append(
            {
                "label": "Fabric found or created",
                "done": not source.awaits_fabric,
                "hint": "The first connection does this for you. There is nothing to fill in.",
                "url": None,
            }
        )
    return steps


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
            "inventory": population.get("inventory"),
        }


def _findings_panel(table_filter: str) -> ObjectsTablePanel:
    """Build the findings table shared by changes and runs."""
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
                    "deploy_integration",
                    "expected_remote_identity",
                    "enabled_datasets",
                    "active",
                    "schedule_preset",
                    "auto_populate",
                    "core_inventory",
                    "core_namespace",
                    "device_location",
                    "leaf_role",
                    "spine_role",
                    "controller_role",
                    "core_components",
                    "last_tested_at",
                    "last_verified_version",
                    "last_success_at",
                ),
                hide_if_unset=(
                    "fabric",
                    "orchestrator",
                    "core_namespace",
                    "device_location",
                    "leaf_role",
                    "spine_role",
                    "controller_role",
                ),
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
        A purpose-built page for changes, sources and runs, or a panel listing every meaningful field for other models.
    """
    builder = {
        Change: lambda: build_change_content(_findings_panel("change")),
        Source: _source_content,
        SyncRun: _sync_run_content,
    }.get(model_cls)
    if builder is not None:
        return builder()
    content = ObjectDetailContent(
        extra_buttons=record_buttons(model_cls),
        panels=(
            ObjectFieldsPanel(
                section=SectionChoices.LEFT_HALF,
                weight=100,
                exclude_fields=_INTERNAL_FIELDS,
            ),
            *record_panels(model_cls),
        ),
    )
    if model_cls in INTENT_MODEL_REGISTRY.values():
        # Saving or deleting a record owned by a controller always fails, so do not offer it.
        for tab in content.tabs:
            if tab.tab_id == "main":
                tab.content_wrapper_template_path = "nautobot_aci_models/inc/managed_record_tab.html"
    return content
