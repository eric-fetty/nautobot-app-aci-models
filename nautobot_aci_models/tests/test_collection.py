"""Drift comparison, staleness, run outcomes, adoption changes and schedules."""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from nautobot.apps.testing import TestCase
from nautobot.apps.utils import refresh_job_model_from_job_class
from nautobot.extras.models import Job, ScheduledJob, Status

from nautobot_aci_models.jobs import AciCollectSourceJob
from nautobot_aci_models.models import (
    AciTenant,
    BridgeDomain,
    Context,
    Fabric,
    Finding,
    Ownership,
    Source,
)
from nautobot_aci_models.services.adoption import list_adoption_candidates, preview_adoption
from nautobot_aci_models.services.planner import ChangeConflictError, ChangePermissionError, save_design
from nautobot_aci_models.services.reconciliation import adopt_or_track_object, collect_source_snapshot
from nautobot_aci_models.services.schedules import source_schedules, sync_source_schedule
from nautobot_aci_models.services.transport import FixtureTransport, TransportError

User = get_user_model()


def mo(cls_name: str, dn: str, **attrs: str) -> dict:
    """Build one APIC managed object."""
    return {cls_name: {"attributes": {"dn": dn, **attrs}}}


class CollectionTestCase(TestCase):
    """A fabric with one tenant, VRF and bridge domain, and a source that reads it."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="collector", email="c@example.com", password="pass")
        self.fabric = Fabric(
            key="east", display_name="East", cluster_kind="physical", status=Status.objects.get(name="Planned")
        )
        self.fabric.validated_save()
        self.tenant = AciTenant(fabric=self.fabric, name="shop")
        self.tenant.validated_save()
        self.context_blue = Context(tenant=self.tenant, name="blue")
        self.context_blue.validated_save()
        self.bd = BridgeDomain(tenant=self.tenant, name="web", context=self.context_blue)
        self.bd.validated_save()
        self.source = Source(name="apic", fabric=self.fabric, enabled_datasets=["tenant", "access"])
        self.source.validated_save()

    def collect(self, *entries: dict, dataset: str = "tenant", **kwargs: object) -> object:
        """Collect one dataset from fixture objects."""
        pages = [{"totalCount": str(len(entries)), "imdata": list(entries)}]
        transport = FixtureTransport(identity="east", version="6.1", pages_by_dataset={dataset: pages})
        return collect_source_snapshot(self.source, transport, user=self.admin, datasets=[dataset], **kwargs)

    def bridge_domain(self, **attrs: str) -> dict:
        """Build the matching APIC bridge domain."""
        return mo("fvBD", "uni/tn-shop/BD-web", name="web", mac="00:22:BD:F8:19:FF", **attrs)


class DriftTests(CollectionTestCase):
    """Observed settings are compared with intent."""

    def test_matching_and_vendor_default_values_are_in_sync(self) -> None:
        run = self.collect(self.bridge_domain(unicastRoute="yes", descr=""))
        self.assertEqual(run.observations.get().drift_status, "in_sync")

    def test_difference_opens_one_finding_and_resolves_when_fixed(self) -> None:
        for _ in range(2):
            run = self.collect(self.bridge_domain(unicastRoute="no"))
            self.assertEqual(run.observations.get().drift_status, "changed")
        finding = Finding.objects.get(code="CONFIG_DRIFT")
        self.assertEqual(
            (finding.field_name, finding.desired_value, finding.observed_value), ("unicast_routing", True, False)
        )
        self.assertEqual(finding.sync_run, run)

        self.collect(self.bridge_domain(unicastRoute="yes"))
        finding.refresh_from_db()
        self.assertTrue(finding.resolved)

    def test_relations_are_compared(self) -> None:
        run = self.collect(mo("fvRsCtx", "uni/tn-shop/BD-web/rsctx", tDn="uni/tn-shop/ctx-red"))
        self.assertEqual(run.observations.get().drift_status, "changed")

    def test_unmapped_and_untracked_objects_are_not_called_in_sync(self) -> None:
        run = self.collect(mo("fvTenant", "uni/tn-other", name="other"), mo("vnsAbsGraph", "uni/tn-shop/AbsGraph-g"))
        self.assertEqual(
            {o.vendor_class: o.drift_status for o in run.observations.all()},
            {"fvTenant": "untracked_remote", "vnsAbsGraph": "unverified"},
        )

    def test_another_owner_is_a_conflict(self) -> None:
        BridgeDomain.objects.filter(pk=self.bd.pk).update(authority="orchestrated")
        run = self.collect(self.bridge_domain(unicastRoute="no"))
        self.assertEqual(run.observations.get().drift_status, "conflict")


class StalenessTests(CollectionTestCase):
    """Only a complete read of the right dataset counts as a miss."""

    def setUp(self) -> None:
        super().setUp()
        self.ownership = adopt_or_track_object(self.source, self.tenant, external_key="uni/tn-shop", mode="track")

    def test_other_datasets_do_not_mark_objects_stale(self) -> None:
        for _ in range(3):
            self.collect(dataset="access")
        self.ownership.refresh_from_db()
        self.assertEqual((self.ownership.consecutive_misses, self.ownership.is_stale), (0, False))

    def test_reappearance_clears_stale_and_its_finding(self) -> None:
        for _ in range(2):
            run = self.collect()
        self.assertEqual(run.summary["drift_counts"]["missing_remote"], 1)
        self.assertEqual(Finding.objects.filter(code="STALE_OBJECT", resolved=False).count(), 1)
        self.collect(mo("fvTenant", "uni/tn-shop", name="shop"))
        self.ownership.refresh_from_db()
        self.assertFalse(self.ownership.is_stale)
        self.assertFalse(Finding.objects.filter(code="STALE_OBJECT", resolved=False).exists())


class RunOutcomeTests(CollectionTestCase):
    """Runs always finish, and never splice data from two peers."""

    def test_unexpected_error_fails_the_run_without_leaking_details(self) -> None:
        with mock.patch(
            "nautobot_aci_models.services.reconciliation._stage_snapshot", side_effect=RuntimeError("internal-host")
        ):
            with self.assertLogs("nautobot_aci_models.services.reconciliation", "ERROR"):
                run = self.collect()
        self.assertEqual((run.status, run.error_code), ("failed", "INTERNAL_ERROR"))
        self.assertNotIn("internal-host", str(run.summary))

    def test_invalid_dataset_creates_no_run(self) -> None:
        with self.assertRaises(TransportError):
            self.collect(dataset="routing")
        self.assertFalse(self.source.runs.exists())
        self.source.enabled_datasets = ["fvTenant"]
        with self.assertRaises(ValidationError):
            self.source.validated_save()

    def test_failover_restarts_the_snapshot(self) -> None:
        page = {"totalCount": "1", "imdata": [mo("fvTenant", "uni/tn-shop", name="shop")]}

        class _FlakyTransport(FixtureTransport):
            failed = False

            def fetch_dataset_pages(self, dataset: str, **kwargs: object) -> list[dict]:
                if dataset == "access" and not self.failed:
                    raise TransportError("TIMEOUT", "timed out")
                return super().fetch_dataset_pages(dataset, **kwargs)

            def failover(self) -> bool:
                self.failed = True
                return True

        transport = _FlakyTransport(identity="east", version="6.1", pages_by_dataset={"tenant": [page]})
        run = collect_source_snapshot(self.source, transport, user=self.admin)
        self.assertEqual((run.status, run.page_count, run.object_count), ("complete", 1, 1))


class AdoptionTests(CollectionTestCase):
    """Track and adopt go through a reviewed change."""

    def test_track_then_adopt(self) -> None:
        run = self.collect(self.bridge_domain(unicastRoute="no", arpFlood="yes"))
        key = self.bd.get_intent_key()
        change, _ = preview_adoption(self.admin, run, mode="track", record_keys=[key], fields=["unicast_routing"])
        self.bd.refresh_from_db()
        self.assertEqual((self.bd.authority, self.bd.unicast_routing), ("local", True))

        save_design(self.admin, change, digest=change.digest)
        self.bd.refresh_from_db()
        self.assertEqual(
            (self.bd.authority, self.bd.unicast_routing, self.bd.arp_flooding), ("discovered", False, False)
        )
        self.assertEqual(Ownership.objects.get().managed_fields, ["unicast_routing"])

        change, _ = preview_adoption(self.admin, run, mode="adopt", record_keys=[key])
        save_design(self.admin, change, digest=change.digest)
        self.bd.refresh_from_db()
        self.assertEqual((self.bd.authority, self.bd.arp_flooding), ("local", True))
        self.assertFalse(Ownership.objects.exists())

    def test_track_creates_missing_records_with_their_parents(self) -> None:
        run = self.collect(
            mo("fvTenant", "uni/tn-new", name="new"),
            mo("fvCtx", "uni/tn-new/ctx-v", name="v"),
            mo("fvBD", "uni/tn-new/BD-b", name="b"),
            mo("fvRsCtx", "uni/tn-new/BD-b/rsctx", tDn="uni/tn-new/ctx-v"),
        )
        keys = [c["key"] for c in list_adoption_candidates(run).values()]
        change, findings = preview_adoption(self.admin, run, mode="track", record_keys=keys)
        self.assertEqual(change.counts["blocked"], 0, [f.message for f in findings])
        save_design(self.admin, change, digest=change.digest)
        created = BridgeDomain.objects.get(name="b")
        self.assertEqual((created.context.name, created.authority), ("v", "discovered"))
        self.assertEqual(Ownership.objects.get(object_uuid=created.pk).external_key, "uni/tn-new/BD-b")

    def test_unsafe_requests_are_refused(self) -> None:
        partial = self.collect(mo("error", "x", code="403", text="denied"))
        with self.assertRaises(ChangeConflictError):
            preview_adoption(self.admin, partial, mode="track", record_keys=[self.bd.get_intent_key()])

        run = self.collect(self.bridge_domain())
        change, findings = preview_adoption(
            self.admin, run, mode="track", record_keys=[["AciTenant", ["Fabric", "east"], "no"]]
        )
        self.assertIsNone(change)
        self.assertEqual(findings[0].code, "MISSING_REFERENCE")

        change, _ = preview_adoption(self.admin, run, mode="track", record_keys=[self.bd.get_intent_key()])
        self.admin.is_superuser = False
        self.admin.save()
        with self.assertRaises(ChangePermissionError):
            save_design(User.objects.get(pk=self.admin.pk), change, digest=change.digest)


class ScheduleTests(CollectionTestCase):
    """A schedule follows its source."""

    def setUp(self) -> None:
        super().setUp()
        refresh_job_model_from_job_class(Job, AciCollectSourceJob)
        self.job = Job.objects.get(job_class_name="AciCollectSourceJob")
        self.job.enabled = True
        self.job.validated_save()
        self.source.schedule_preset = "daily"
        self.source.validated_save()

    def test_scheduled_arguments_reach_the_job(self) -> None:
        schedule = sync_source_schedule(self.source, self.admin)
        self.assertEqual(AciCollectSourceJob.deserialize_data(schedule.kwargs)["source"], self.source)

    def test_rename_deactivate_and_delete_leave_no_orphan(self) -> None:
        first = sync_source_schedule(self.source, self.admin)
        self.assertEqual(sync_source_schedule(self.source, self.admin).pk, first.pk)
        self.source.name = "renamed"
        self.source.validated_save()
        sync_source_schedule(self.source, self.admin)
        self.assertEqual(source_schedules(self.source).get().name, "ACI Collect: renamed")
        self.source.active = False
        sync_source_schedule(self.source, self.admin)
        self.assertFalse(source_schedules(self.source).exists())
        self.source.active = True
        sync_source_schedule(self.source, self.admin)
        self.source.delete()
        self.assertFalse(ScheduledJob.objects.filter(name="ACI Collect: renamed").exists())

    def test_disabled_job_is_reported(self) -> None:
        self.job.enabled = False
        self.job.validated_save()
        with self.assertRaises(ValidationError):
            sync_source_schedule(self.source, self.admin)
