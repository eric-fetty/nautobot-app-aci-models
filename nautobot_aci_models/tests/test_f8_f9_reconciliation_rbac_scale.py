"""F8 (Reconciliation, Drift, Failures, Idempotency, Redaction) and F9 (RBAC, UI, HTMX, Jobs, Query Budgets) tests."""

from __future__ import annotations

import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from nautobot.apps.testing import TestCase, TransactionTestCase, run_job_for_testing
from nautobot.apps.utils import refresh_job_model_from_job_class
from nautobot.extras.models import Job, ObjectMetadata, Status
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.app_settings import reset_all_settings, set_setting
from nautobot_aci_models.choices import AuthorityChoices, SyncRunStatusChoices
from nautobot_aci_models.jobs import AciExportArtifactJob, AciRetentionCleanupJob
from nautobot_aci_models.models import (
    AciTenant,
    EndpointSample,
    Fabric,
    FabricNode,
    Finding,
    Ownership,
    Pod,
    ReviewPlan,
    Source,
)
from nautobot_aci_models.services.csv_export import sanitize_csv_cell
from nautobot_aci_models.services.dashboard import get_dashboard_metrics
from nautobot_aci_models.services.exporter import iter_intent_records_chunked
from nautobot_aci_models.services.planner import PlanConflictError, PlanPermissionError, commit_plan, preview_plan
from nautobot_aci_models.services.reconciliation import (
    adopt_or_track_object,
    collect_source_snapshot,
    test_source_connection,
)
from nautobot_aci_models.services.transport import FixtureTransport, TransportError

User = get_user_model()


class F8F9ReconciliationAndRbacTests(TestCase):
    """Acceptance tests for F8 reconciliation failures/idempotency and F9 RBAC/UI/Jobs/scale."""

    databases = ("default", "job_logs")

    def setUp(self) -> None:
        super().setUp()
        reset_all_settings()
        self.planned = Status.objects.get(name="Planned")
        self.admin = User.objects.create_superuser(username="aci_admin_f8", email="a8@example.com", password="pass")
        self.viewer = User.objects.create_user(username="aci_viewer", email="v@example.com", password="pass")
        self.staff_only = User.objects.create_user(
            username="aci_staff_no_perm", email="s@example.com", password="pass", is_staff=True
        )
        self.east_only = User.objects.create_user(username="aci_east_user", email="e@example.com", password="pass")

        self.east = Fabric(
            key="east", display_name="East", raw_release="6.1(1f)", cluster_kind="physical", status=self.planned
        )
        self.east.validated_save()
        self.west = Fabric(
            key="west", display_name="West", raw_release="6.1(1f)", cluster_kind="physical", status=self.planned
        )
        self.west.validated_save()
        Pod(fabric=self.east, number=1, name="Pod 1").validated_save()
        Pod(fabric=self.west, number=1, name="Pod 1").validated_save()

        # Bind east-only ObjectPermission strictly to Fabric(key='east') and its child objects
        fab_ct = ContentType.objects.get_for_model(Fabric)
        node_ct = ContentType.objects.get_for_model(FabricNode)
        perm_east = ObjectPermission.objects.create(
            name="East Only View",
            actions=["view"],
            constraints={"key": "east"},
        )
        perm_east.object_types.add(fab_ct)
        perm_east.users.add(self.east_only)

        perm_east_nodes = ObjectPermission.objects.create(
            name="East Nodes View",
            actions=["view"],
            constraints={"fabric__key": "east"},
        )
        perm_east_nodes.object_types.add(node_ct)
        perm_east_nodes.users.add(self.east_only)

        # Grant standard viewer permission to self.viewer
        viewer_perm = ObjectPermission.objects.get(name="ACI Models - Read Only (Viewer)")
        viewer_perm.users.add(self.viewer)

    def test_f8_reconciliation_failures_staleness_track_adopt_and_redaction(self) -> None:
        src = Source(
            name="apic-east-src",
            root_kind="Fabric",
            fabric=self.east,
            adapter_profile="apic-6.1",
            expected_remote_identity="east-apic-cluster",
            enabled_datasets=["tenant"],
        )
        src.validated_save()

        # 1. Wrong cluster identity fails cleanly
        bad_id = FixtureTransport(identity="wrong-cluster", version="6.1(1f)", expected_identity="east-apic-cluster")
        with self.assertRaises(TransportError):
            test_source_connection(src, bad_id)

        # 2. HTTP 200 with imdata.error + sensitive sentinel redaction produces PARTIAL run without corrupting baseline
        sentinel = "SUPER_SECRET_TOKEN_98765"
        err_transport = FixtureTransport(
            identity="east-apic-cluster",
            version="6.1(1f)",
            expected_identity="east-apic-cluster",
            pages_by_dataset={
                "tenant": [
                    {
                        "totalCount": "1",
                        "imdata": [
                            {"error": {"attributes": {"code": "403", "text": f"Denied with Bearer {sentinel}"}}}
                        ],
                    }
                ]
            },
        )
        err_run = collect_source_snapshot(src, err_transport, user=self.admin)
        self.assertEqual(err_run.status, SyncRunStatusChoices.PARTIAL)
        self.assertFalse(err_run.is_complete_baseline)
        for f in Finding.objects.filter(sync_run=err_run):
            self.assertNotIn(sentinel, f.message)

        # 3. Duplicate page and count drift fail cleanly
        dup_transport = FixtureTransport(
            identity="east-apic-cluster",
            version="6.1(1f)",
            pages_by_dataset={"tenant": [{"totalCount": "1", "imdata": []}, {"totalCount": "1", "imdata": []}]},
        )
        dup_run = collect_source_snapshot(src, dup_transport, user=self.admin)
        self.assertEqual(dup_run.status, SyncRunStatusChoices.FAILED)
        self.assertEqual(dup_run.error_code, "DUPLICATE_PAGE")

        # 4. Complete snapshot with unknown class preserved + track -> 2 misses mark stale -> adopt clears metadata
        tn = AciTenant(fabric=self.east, name="shop")
        tn.validated_save()
        own = adopt_or_track_object(src, tn, external_key="uni/tn-shop", mode="track", managed_fields=["description"])
        self.assertIsNotNone(own)
        tn.refresh_from_db()
        self.assertEqual(tn.authority, AuthorityChoices.DISCOVERED)
        self.assertTrue(ObjectMetadata.objects.filter(assigned_object_id=tn.pk).exists())

        good_transport = FixtureTransport(
            identity="east-apic-cluster",
            version="6.1(1f)",
            pages_by_dataset={
                "tenant": [
                    {
                        "totalCount": "2",
                        "imdata": [
                            {"fvTenant": {"attributes": {"dn": "uni/tn-shop", "name": "shop", "pwd": sentinel}}},
                            {"mysteryVendorMo": {"attributes": {"dn": "uni/mystery-1"}}},
                        ],
                    }
                ]
            },
        )
        run1 = collect_source_snapshot(src, good_transport, user=self.admin)
        self.assertEqual(run1.status, SyncRunStatusChoices.COMPLETE)
        self.assertTrue(run1.is_complete_baseline)
        self.assertEqual(run1.observations.filter(is_unknown_class=True).count(), 1)
        # Sentinel scrubbed from stored observation
        for obs in run1.observations.all():
            self.assertNotIn(sentinel, str(obs.normalized_fields))

        # Two consecutive complete misses in same scope mark stale (never delete!)
        empty_transport = FixtureTransport(
            identity="east-apic-cluster",
            version="6.1(1f)",
            pages_by_dataset={"tenant": [{"totalCount": "0", "imdata": []}]},
        )
        collect_source_snapshot(src, empty_transport, user=self.admin, scope_key="all")
        own.refresh_from_db()
        self.assertEqual(own.consecutive_misses, 1)
        self.assertFalse(own.is_stale)

        collect_source_snapshot(src, empty_transport, user=self.admin, scope_key="all")
        own.refresh_from_db()
        self.assertEqual(own.consecutive_misses, 2)
        self.assertTrue(own.is_stale)
        self.assertTrue(AciTenant.objects.filter(pk=tn.pk).exists())

        # Scope change resets consecutive misses
        collect_source_snapshot(src, empty_transport, user=self.admin, scope_key="tenant:other")
        own.refresh_from_db()
        self.assertEqual(own.consecutive_misses, 0)

        # Adopt transitions back to local intent and removes managed metadata
        adopt_or_track_object(src, tn, external_key="uni/tn-shop", mode="adopt")
        tn.refresh_from_db()
        self.assertEqual(tn.authority, AuthorityChoices.LOCAL)
        self.assertFalse(Ownership.objects.filter(object_uuid=tn.pk, source=src).exists())

    def test_f8_plan_stale_revision_conflict_replay_and_other_user_rejection(self) -> None:
        doc = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "east"],
            "records": [
                {
                    "key": ["Fabric", "east"],
                    "fields": {"display_name": "East Updated", "cluster_kind": "physical", "deployment": "standard"},
                    "refs": {},
                }
            ],
        }
        req_id = str(uuid.uuid4())
        plan, _ = preview_plan(self.admin, document=doc, request_id=req_id)
        self.assertIsNotNone(plan)

        # Replaying same request_id with identical input returns same plan
        plan_same, _ = preview_plan(self.admin, document=doc, request_id=req_id)
        self.assertEqual(plan.pk, plan_same.pk)

        # Replaying same request_id with different input raises 409 conflict
        doc_diff = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "east"],
            "records": [
                {
                    "key": ["Fabric", "east"],
                    "fields": {"display_name": "East Different", "cluster_kind": "physical", "deployment": "standard"},
                    "refs": {},
                }
            ],
        }
        with self.assertRaises(PlanConflictError):
            preview_plan(self.admin, document=doc_diff, request_id=req_id)

        # Different user cannot commit admin's plan
        with self.assertRaises(PlanPermissionError):
            commit_plan(self.viewer, plan, digest=plan.digest)

        # Edit local field after preview -> commit raises STALE_REVISION (409)
        self.east.display_name = "East Mutated"
        self.east.validated_save()
        with self.assertRaises(PlanConflictError) as cm:
            commit_plan(self.admin, plan, digest=plan.digest)
        self.assertEqual(cm.exception.code, "STALE_REVISION")

        # Fresh preview -> commit -> idempotent replay with same commit_request_id succeeds
        plan2, _ = preview_plan(self.admin, document=doc)
        c_req = str(uuid.uuid4())
        c1 = commit_plan(self.admin, plan2, digest=plan2.digest, request_id=c_req)
        c2 = commit_plan(self.admin, plan2, digest=plan2.digest, request_id=c_req)
        self.assertEqual(c1.pk, c2.pk)
        self.east.refresh_from_db()
        self.assertEqual(self.east.display_name, "East Updated")

    def test_f9_rbac_isolation_settings_htmx_csv_query_budget_and_jobs(self) -> None:
        # 1. Anonymous user redirected to login (Nautobot TestCase auto-logs in self.user)
        self.client.logout()
        resp_anon = self.client.get(reverse("plugins:nautobot_aci_models:overview"))
        self.assertEqual(resp_anon.status_code, 302)

        # 2. Settings GET read-only for viewer; POST returns 403 for viewer AND staff-without-perm!
        self.client.force_login(self.viewer)
        resp_get = self.client.get(reverse("plugins:nautobot_aci_models:settings"))
        self.assertEqual(resp_get.status_code, 200)
        self.assertContains(resp_get, "Read-only mode")
        resp_post_viewer = self.client.post(
            reverse("plugins:nautobot_aci_models:settings"), {"collection_enabled": "on"}
        )
        self.assertEqual(resp_post_viewer.status_code, 403)

        self.client.force_login(self.staff_only)
        resp_post_staff = self.client.post(
            reverse("plugins:nautobot_aci_models:settings"), {"collection_enabled": "on"}
        )
        self.assertEqual(resp_post_staff.status_code, 403)

        # 3. Restricted user on 'east' cannot see 'west' anywhere (dashboard, HTMX list, CSV)
        self.client.force_login(self.east_only)
        resp_dash = self.client.get(reverse("plugins:nautobot_aci_models:overview"))
        self.assertEqual(resp_dash.status_code, 200)
        self.assertContains(resp_dash, "east")
        self.assertNotContains(resp_dash, "west")

        resp_htmx = self.client.get(
            reverse("plugins:nautobot_aci_models:fabric_list"),
            headers={"HX-Request": "true"},
        )
        self.assertEqual(resp_htmx.status_code, 200)
        self.assertContains(resp_htmx, "east")
        self.assertNotContains(resp_htmx, "west")

        resp_csv = self.client.get(reverse("plugins:nautobot_aci_models:csv_export", kwargs={"model_slug": "fabrics"}))
        self.assertEqual(resp_csv.status_code, 200)
        csv_text = resp_csv.content.decode("utf-8")
        self.assertIn("east", csv_text)
        self.assertNotIn("west", csv_text)

        # 4. CSV formula injection protection
        self.assertEqual(sanitize_csv_cell("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(sanitize_csv_cell("+cmd"), "'+cmd")
        self.assertEqual(sanitize_csv_cell("@SUM(A1)"), "'@SUM(A1)")

        # 5. Dashboard query budget <= 12 queries!
        with CaptureQueriesContext(connection) as ctx_queries:
            metrics = get_dashboard_metrics(self.admin)
        self.assertLessEqual(len(ctx_queries), 12)
        self.assertEqual(metrics["kpis"]["fabrics"], 2)

        # 6. Chunked streaming exporter respects chunk_size
        chunks = list(iter_intent_records_chunked(self.admin, self.east, chunk_size=1))
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(len(c) <= 1 for c in chunks))
        set_setting("dashboard_page_size", 50)


class AciJobsExecutionTests(TransactionTestCase):
    """Run registered Nautobot Jobs outside atomic TestCase blocks so job_logs DB writes succeed."""

    databases = ("default", "job_logs")
    serialized_rollback = True

    def setUp(self) -> None:
        super().setUp()
        reset_all_settings()
        self.admin, _ = User.objects.get_or_create(
            username="aci_job_admin", defaults={"email": "j@example.com", "is_superuser": True, "is_staff": True}
        )
        self.admin.is_superuser = True
        self.admin.save()
        self.planned, _ = Status.objects.get_or_create(name="Planned")
        self.east, _ = Fabric.objects.get_or_create(
            key="job-east",
            defaults={
                "display_name": "Job East",
                "raw_release": "6.1(1f)",
                "cluster_kind": "physical",
                "status": self.planned,
            },
        )

    def test_export_and_retention_cleanup_jobs(self) -> None:
        refresh_job_model_from_job_class(Job, AciExportArtifactJob)
        export_job = Job.objects.get(job_class_name="AciExportArtifactJob")
        export_job.enabled = True
        export_job.validated_save()
        job_res = run_job_for_testing(
            export_job,
            username=self.admin.username,
            fabric=self.east.pk,
            export_format="intent-v1",
        )
        self.assertEqual(job_res.status, "SUCCESS", job_res.traceback)

        # A blocked export must not look like a successful job.
        AciTenant(fabric=self.east, name="job-tenant").validated_save()
        Fabric.objects.filter(pk=self.east.pk).update(cluster_kind="lab")
        blocked = run_job_for_testing(
            export_job, username=self.admin.username, fabric=self.east.pk, export_format="apic-plan-v1"
        )
        self.assertEqual(blocked.status, "FAILURE")
        self.assertIsNone(blocked.result["artifact_id"])

        past = timezone.now() - timedelta(days=60)
        ReviewPlan.objects.create(
            fabric=self.east,
            root_key=["Fabric", "job-east"],
            created_by=self.admin,
            base_revision="a" * 64,
            input_digest="b" * 64,
            digest="c" * 64,
            expires_at=past,
            purge_at=past,
        )
        refresh_job_model_from_job_class(Job, AciRetentionCleanupJob)
        clean_job = Job.objects.get(job_class_name="AciRetentionCleanupJob")
        clean_job.enabled = True
        clean_job.validated_save()
        res_clean = run_job_for_testing(clean_job, username=self.admin.username, dry_run=False)
        self.assertEqual(res_clean.status, "SUCCESS", res_clean.traceback)
        self.assertTrue(Fabric.objects.filter(pk=self.east.pk).exists())
        self.assertEqual(EndpointSample.objects.count(), 0)
