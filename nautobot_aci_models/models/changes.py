"""Changes people make to a fabric, and changes that were seen on it."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models
from nautobot.apps.models import PrimaryModel

from nautobot_aci_models.choices import ChangeStatusChoices, EventActionChoices, EventOriginChoices


class Change(PrimaryModel):
    """One reviewed set of record changes, from draft to deployed.

    The reviewed content never changes after the draft is created. ``digest`` identifies it, and
    ``deploy_digest`` identifies exactly what would be sent to the controller.
    """

    natural_key_field_names = ["pk"]

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="changes",
        verbose_name="Fabric",
    )
    orchestrator = models.ForeignKey(
        to="nautobot_aci_models.Orchestrator",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="changes",
        verbose_name="Orchestrator",
    )
    title = models.CharField(max_length=255, blank=True, default="", verbose_name="Title")
    reason = models.TextField(blank=True, default="", verbose_name="Reason")
    ticket_number = models.CharField(max_length=64, blank=True, default="", verbose_name="Ticket Number")
    root_key = models.JSONField(default=list, verbose_name="Root Key")
    created_by = models.ForeignKey(
        to=settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="aci_changes",
        verbose_name="Created By",
    )
    request_id = models.UUIDField(null=True, blank=True, db_index=True, verbose_name="Client Request ID")
    commit_request_id = models.UUIDField(null=True, blank=True, db_index=True, verbose_name="Save Request ID")
    kind = models.CharField(max_length=32, default="intent_import", verbose_name="Source")
    base_revision = models.CharField(max_length=64, verbose_name="Base Revision Digest")
    input_digest = models.CharField(max_length=64, verbose_name="Input Digest")
    digest = models.CharField(max_length=64, db_index=True, verbose_name="Reviewed Digest")
    status = models.CharField(
        max_length=20,
        choices=ChangeStatusChoices,
        default=ChangeStatusChoices.DRAFT,
        db_index=True,
        verbose_name="Status",
    )
    purge_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Deleted After (UTC)",
        help_text="Unused drafts are deleted after this time. Blank means the change is kept.",
    )
    counts = models.JSONField(default=dict, blank=True, verbose_name="Record Counts")
    operations = models.JSONField(default=list, blank=True, verbose_name="Record Operations")
    normalized_document = models.JSONField(default=dict, blank=True, verbose_name="Normalized Input")
    result = models.JSONField(default=dict, blank=True, verbose_name="Result")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="Completed At (UTC)")
    undoes = models.ForeignKey(
        to="self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="undone_by",
        verbose_name="Undoes",
    )
    # Filled in when the change is compared with the live fabric.
    live_before = models.JSONField(default=dict, blank=True, verbose_name="Fabric Values When Reviewed")
    device_operations = models.JSONField(default=list, blank=True, verbose_name="Fabric Operations")
    deploy_notes = models.JSONField(default=dict, blank=True, verbose_name="Deployment Blockers And Warnings")
    deploy_digest = models.CharField(max_length=64, blank=True, default="", verbose_name="Deployment Digest")
    prepared_at = models.DateTimeField(null=True, blank=True, verbose_name="Compared With Fabric At (UTC)")
    scheduled_job = models.ForeignKey(
        to="extras.ScheduledJob",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Scheduled Job",
    )
    job_result = models.ForeignKey(
        to="extras.JobResult",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="aci_changes",
        verbose_name="Deployment Job",
    )
    deployed_by = models.ForeignKey(
        to=settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="aci_deployed_changes",
        verbose_name="Deployed By",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["-created"]
        verbose_name = "Change"
        verbose_name_plural = "Changes"

    def __str__(self) -> str:
        """Return display representation."""
        return self.title or f"Change {str(self.pk)[:8]}"

    @property
    def is_editable(self) -> bool:
        """Return True while nothing is saved, on the fabric, or on its way there."""
        return self.status in (
            ChangeStatusChoices.DRAFT,
            ChangeStatusChoices.DENIED,
            ChangeStatusChoices.CANCELED,
            ChangeStatusChoices.FAILED,
        )


class FabricEvent(PrimaryModel):
    """One configuration change seen on a fabric, whoever made it."""

    natural_key_field_names = ["pk"]
    is_metadata_associable_model = False

    fabric = models.ForeignKey(
        to="nautobot_aci_models.Fabric",
        on_delete=models.CASCADE,
        related_name="events",
        verbose_name="Fabric",
    )
    source = models.ForeignKey(
        to="nautobot_aci_models.Source",
        on_delete=models.CASCADE,
        related_name="events",
        verbose_name="Discovery Source",
    )
    occurred_at = models.DateTimeField(db_index=True, verbose_name="When (UTC)")
    action = models.CharField(max_length=16, choices=EventActionChoices, verbose_name="Action")
    summary = models.CharField(max_length=512, verbose_name="What Changed")
    person = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="Who",
        help_text="APIC account that made the change. Blank when the audit log did not record it.",
    )
    tenant_name = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="ACI Tenant")
    vendor_class = models.CharField(max_length=128, blank=True, default="", verbose_name="APIC Class")
    external_key = models.CharField(max_length=512, verbose_name="APIC DN")
    external_key_digest = models.CharField(max_length=64, db_index=True, verbose_name="APIC DN Digest")
    record_key = models.JSONField(null=True, blank=True, verbose_name="Record Key")
    record_digest = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="Record Digest")
    differences = models.JSONField(default=list, blank=True, verbose_name="Old And New Values")
    is_detail = models.BooleanField(
        default=False,
        verbose_name="Part Of A Larger Change",
        help_text="Set for objects that were created or removed together with their parent.",
    )
    origin = models.CharField(max_length=16, choices=EventOriginChoices, verbose_name="Learned From")
    audit_id = models.CharField(max_length=32, blank=True, default="", verbose_name="APIC Audit ID")
    transaction_id = models.CharField(max_length=32, blank=True, default="", db_index=True, verbose_name="Transaction")
    change = models.ForeignKey(
        to="nautobot_aci_models.Change",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="events",
        verbose_name="Made By This Change",
    )

    class Meta:
        """Meta attributes."""

        ordering = ["-occurred_at", "external_key"]
        verbose_name = "Fabric Event"
        verbose_name_plural = "Fabric Events"
        indexes = [models.Index(fields=["fabric", "occurred_at"], name="aci_evt_fab_time_idx")]

    def __str__(self) -> str:
        """Return display representation."""
        return self.summary

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Copy the fabric from the source."""
        if self.source_id and not self.fabric_id:
            self.fabric_id = self.source.fabric_id
        super().save(*args, **kwargs)
