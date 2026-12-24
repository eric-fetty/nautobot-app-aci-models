"""Authority protection, workflow record access, and client errors in the UI, REST API, jobs and migrations."""

from __future__ import annotations

import json
from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import ProtectedError
from django.urls import NoReverseMatch, reverse
from nautobot.apps.testing import APITestCase, TestCase
from nautobot.extras.models import Status
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.jobs import AciCommitPlanJob
from nautobot_aci_models.models import AciTenant, Contract, Fabric, Finding, Source
from nautobot_aci_models.services.planner import preview_plan

User = get_user_model()
SEED_MIGRATION = "nautobot_aci_models.migrations.0002_seed_permissions_statuses_metadata"


def build_fabric(key: str = "east") -> tuple[Fabric, AciTenant]:
    """Create a fabric with one discovered tenant."""
    fabric = Fabric(key=key, display_name=key, cluster_kind="physical", status=Status.objects.get(name="Planned"))
    fabric.validated_save()
    tenant = AciTenant(fabric=fabric, name="shop", authority="discovered")
    tenant.validated_save()
    return fabric, tenant


class UiBoundaryTests(TestCase):
    """UI behavior for a superuser, whom permissions alone would not stop."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="ui_admin", email="u@example.com", password="pass")
        self.client.force_login(self.admin)
        self.fabric, self.tenant = build_fabric()

    @staticmethod
    def url(name: str, **kwargs: object) -> str:
        """Reverse an app URL."""
        return reverse(f"plugins:nautobot_aci_models:{name}", kwargs=kwargs or None)

    def test_discovered_record_cannot_be_edited_or_deleted(self) -> None:
        data = {"fabric": self.fabric.pk, "name": "shop", "kind": self.tenant.kind, "description": "edited"}
        response = self.client.post(self.url("acitenant_edit", pk=self.tenant.pk), {**data, "authority": "local"})
        self.assertContains(response, "read-only")
        self.client.post(self.url("acitenant_delete", pk=self.tenant.pk), {"confirm": "true"})
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.authority, self.tenant.description), ("discovered", ""))
        with self.assertRaises(ProtectedError):
            AciTenant.objects.filter(pk=self.tenant.pk).delete()

    def test_operational_records_have_no_write_pages(self) -> None:
        for name in ("reviewplan_edit", "artifact_delete", "syncrun_edit", "finding_delete"):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                self.url(name, pk=self.fabric.pk)
        for name in ("reviewplan_add", "finding_add"):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                self.url(name)
        response = self.client.get(self.url("reviewplan_list"), headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 200)

    def test_finding_can_only_be_closed(self) -> None:
        finding = Finding.objects.create(fabric=self.fabric, code="X", message="original")
        self.client.post(self.url("finding_edit", pk=finding.pk), {"resolved": "on", "message": "changed"})
        finding.refresh_from_db()
        self.assertTrue(finding.resolved and finding.resolved_at)
        self.assertEqual(finding.message, "original")

    def test_malformed_parameters_are_client_errors(self) -> None:
        self.assertEqual(self.client.get(self.url("overview") + "?fabric=abc").status_code, 400)
        self.assertEqual(self.client.get(self.url("csv_export", model_slug="pods") + "?fabric=abc").status_code, 400)
        source = Source(name="s", fabric=self.fabric)
        source.validated_save()
        for preset in ("bogus", "daily"):  # The collection job is not enabled, so "daily" cannot be scheduled.
            data = {"action": "update_schedule", "source_id": source.pk, "schedule_preset": preset}
            response = self.client.post(self.url("settings"), data, follow=True)
            self.assertContains(response, "was not changed")
        source.refresh_from_db()
        self.assertEqual(source.schedule_preset, "disabled")

    def test_contract_page_links_to_its_trace(self) -> None:
        tenant = AciTenant(fabric=self.fabric, name="local")
        tenant.validated_save()
        contract = Contract(tenant=tenant, name="web")
        contract.validated_save()
        self.assertContains(self.client.get(contract.get_absolute_url()), self.url("trace_contract", pk=contract.pk))

    def test_commit_job_explains_a_bad_plan_id(self) -> None:
        for plan_id in ("abc", str(self.fabric.pk)):
            with self.subTest(plan_id=plan_id), self.assertRaisesRegex(ValueError, "ReviewPlan"):
                AciCommitPlanJob().run(plan_id=plan_id, digest="x")

    def test_seed_migration_can_be_reversed(self) -> None:
        with connection.schema_editor() as editor:
            import_module(SEED_MIGRATION).seed_reverse(apps, editor)
        for perm in ObjectPermission.objects.filter(name__startswith="ACI Models - "):
            self.assertFalse(perm.object_types.filter(app_label="nautobot_aci_models").exists())


class ApiBoundaryTests(APITestCase):
    """REST behavior."""

    def setUp(self) -> None:
        super().setUp()
        self.fabric, self.tenant = build_fabric()

    def call(self, method: str, name: str, data: object = None, **kwargs: object) -> object:
        """Send one JSON request."""
        url = reverse(f"plugins-api:nautobot_aci_models-api:{name}", kwargs=kwargs or None)
        body = None if data is None else json.dumps(data)
        return getattr(self.client, method)(url, data=body, content_type="application/json", **self.header)

    def test_discovered_record_returns_conflict(self) -> None:
        self.user.is_superuser = True
        self.user.save()
        self.assertEqual(
            self.call("patch", "acitenant-detail", {"description": "x"}, pk=self.tenant.pk).status_code, 409
        )
        self.assertEqual(self.call("delete", "acitenant-detail", pk=self.tenant.pk).status_code, 409)
        self.call("patch", "fabric-detail", {"authority": "system"}, pk=self.fabric.pk)
        self.fabric.refresh_from_db()
        self.assertEqual(self.fabric.authority, "local")

    def test_operator_can_open_only_their_own_plans_and_exports(self) -> None:
        ObjectPermission.objects.get(name="ACI Models - Operator (Read/Write)").users.add(self.user)
        document = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "east"],
            "records": [{"key": ["Fabric", "east"], "fields": {"display_name": "New"}, "refs": {}}],
        }
        plan_id = self.call("post", "plan-preview", {"document": document}).json()["plan_id"]
        self.assertEqual(self.call("get", "plan-detail", pk=plan_id).status_code, 200)
        artifact_id = self.call("post", "export-create", {"root": ["Fabric", "east"]}).json()["artifact_id"]
        self.assertEqual(self.call("get", "artifact-download", pk=artifact_id).status_code, 200)

        other = User.objects.create_superuser(username="other", email="o@example.com", password="pass")
        others_plan, _ = preview_plan(other, document=document)
        self.assertEqual(self.call("get", "plan-detail", pk=others_plan.pk).status_code, 404)

    def test_invalid_requests_return_400(self) -> None:
        self.user.is_superuser = True
        self.user.save()
        root = ["Fabric", "east"]
        for name, data in (
            ("plan-preview", {"recipe": "application_tiers", "recipe_args": {"tiers": [{}]}}),
            ("export-create", {"root": root, "format": "apic-plan-v1", "adapter_profile": "bogus"}),
            ("export-create", {"root": root, "format": "apic-plan-v1", "adapter_profile": "ndo-4.4"}),
            ("export-create", {"root": root, "scoped_keys": [["Nope", 1]]}),
        ):
            with self.subTest(data=data):
                self.assertEqual(self.call("post", name, data).status_code, 400)
