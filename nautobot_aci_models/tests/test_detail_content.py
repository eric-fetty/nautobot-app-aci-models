"""Object detail page tests: the Review Plan page and the default field listing."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Status
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.choices import AuthorityChoices, ExportFormatChoices, PlanStatusChoices
from nautobot_aci_models.detail_content import plan_operation_rows, plan_outcome
from nautobot_aci_models.models import Artifact, Fabric, Finding, ReviewPlan
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS
from nautobot_aci_models.services.planner import commit_plan, preview_plan

User = get_user_model()


def _document(display_name: str = "East") -> dict:
    fabric = ["Fabric", "east"]
    pool = ["VlanPool", fabric, "servers", "static"]
    return {
        "schema": "nautobot-aci/intent/v1",
        "root": fabric,
        "records": [
            {
                "key": fabric,
                "fields": {"display_name": display_name, "cluster_kind": "physical", "deployment": "standard"},
                "refs": {},
            },
            {"key": pool, "fields": {}, "refs": {}},
            {"key": ["VlanBlock", pool, 100, 199], "fields": {}, "refs": {}},
        ],
    }


class DetailContentTests(TestCase):
    """Verify detail pages tell the reader something useful."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="aci_detail_admin", email="d@example.com", password="pass")
        self.client.force_login(self.admin)

    def _preview(self, **kwargs: str) -> ReviewPlan:
        plan, findings = preview_plan(self.admin, document=_document(**kwargs))
        self.assertIsNotNone(plan, findings)
        return plan

    def test_review_plan_page_lists_records_outcome_and_findings(self) -> None:
        plan = self._preview()
        Finding.objects.create(review_plan=plan, code="TEST_CODE", message="Something to look at")
        response = self.client.get(plan.get_absolute_url())
        self.assertContains(response, "Not saved yet")
        self.assertContains(response, "100 / 199")
        self.assertContains(response, "in servers / static")
        self.assertContains(response, "Something to look at")
        self.assertContains(response, plan.digest)

        commit_plan(self.admin, plan, digest=plan.digest)
        plan.refresh_from_db()
        response = self.client.get(plan.get_absolute_url())
        self.assertContains(response, "This plan was saved to Nautobot")
        fabric_url = Fabric.objects.get(key="east").get_absolute_url()
        self.assertIn(fabric_url, [row["url"] for row in plan_operation_rows(plan, self.admin)["changes"]])

    def test_update_shows_old_and_new_value_and_separates_unchanged_records(self) -> None:
        first = self._preview()
        commit_plan(self.admin, first, digest=first.digest)
        rows = plan_operation_rows(self._preview(display_name="East Coast"), self.admin)
        self.assertEqual(rows["unchanged_total"], 2)
        self.assertEqual(len(rows["changes"]), 1)
        self.assertEqual(
            [(value["before"], value["after"]) for value in rows["changes"][0]["values"]], [("East", "East Coast")]
        )

    def test_outcome_reflects_expiry_failure_and_blocked_records(self) -> None:
        plan = self._preview()
        plan.counts = {"noop": 3}
        self.assertEqual(plan_outcome(plan)["label"], "Nothing to save")
        plan.counts = {"blocked": 1}
        self.assertEqual(plan_outcome(plan)["label"], "Blocked")
        plan.expires_at = timezone.now() - timedelta(minutes=1)
        self.assertEqual(plan_outcome(plan)["label"], "Expired")
        plan.status = PlanStatusChoices.FAILED
        plan.commit_result = {"error": "VLAN overlap"}
        self.assertIn("VLAN overlap", plan_outcome(plan)["message"])

    def test_records_the_user_cannot_view_are_not_linked(self) -> None:
        plan = self._preview()
        commit_plan(self.admin, plan, digest=plan.digest)
        plan.refresh_from_db()
        viewer = User.objects.create_user(username="aci_plan_viewer", password="pass")
        permission = ObjectPermission.objects.create(name="view plans only", actions=["view"])
        permission.object_types.add(ContentType.objects.get_for_model(ReviewPlan))
        permission.users.add(viewer)
        self.client.force_login(viewer)
        response = self.client.get(plan.get_absolute_url())
        self.assertContains(response, "100 / 199")
        self.assertNotContains(response, Fabric.objects.get(key="east").get_absolute_url())

    def test_large_plans_are_truncated_with_a_count(self) -> None:
        plan = self._preview()
        with mock.patch("nautobot_aci_models.detail_content.MAX_OPERATION_ROWS", 1):
            self.assertContains(self.client.get(plan.get_absolute_url()), "2 more not shown")

    def test_other_models_list_fields_but_never_the_artifact_payload(self) -> None:
        fabric = Fabric(key="west", display_name="West Coast", status=Status.objects.get(name="Planned"))
        fabric.validated_save()
        response = self.client.get(fabric.get_absolute_url())
        self.assertContains(response, "Cluster Kind")
        self.assertNotContains(response, "Canonical Key")

        artifact = Artifact.objects.create(
            created_by=self.admin,
            export_format=ExportFormatChoices.INTENT_V1,
            content_digest="d" * 64,
            payload="payload-must-stay-in-download",
            expires_at=timezone.now() + timedelta(days=1),
        )
        response = self.client.get(artifact.get_absolute_url())
        self.assertContains(response, "d" * 64)
        self.assertNotContains(response, "payload-must-stay-in-download")

    def test_workflow_records_cannot_be_edited_or_deleted_in_the_ui(self) -> None:
        for spec in MODEL_ROUTE_SPECS:
            # Findings keep an edit form because that is how they are resolved.
            if not spec.read_only_api or spec.model is Finding:
                continue
            for action in ("edit", "delete"):
                with self.subTest(model=spec.model.__name__, action=action), self.assertRaises(NoReverseMatch):
                    reverse(
                        f"plugins:nautobot_aci_models:{spec.model._meta.model_name}_{action}",
                        kwargs={"pk": self.admin.pk},
                    )
        with self.assertRaises(NoReverseMatch):
            reverse("plugins:nautobot_aci_models:finding_add")
        response = self.client.get(self._preview().get_absolute_url())
        self.assertNotContains(response, 'id="edit-button"')
        self.assertNotContains(response, 'id="delete-button"')

    def test_edit_and_delete_are_offered_only_for_local_records(self) -> None:
        fabric = Fabric(key="west", display_name="West Coast", status=Status.objects.get(name="Planned"))
        fabric.validated_save()
        url = fabric.get_absolute_url()
        list_url = reverse("plugins:nautobot_aci_models:fabric_list")
        for authority, offered in ((AuthorityChoices.LOCAL, True), (AuthorityChoices.DISCOVERED, False)):
            Fabric.objects.filter(pk=fabric.pk).update(authority=authority)
            detail = self.client.get(url).content.decode()
            row = self.client.get(list_url, headers={"HX-Request": "true"}).content.decode()
            self.assertIn(f"{url}changelog/", row)
            with self.subTest(authority=authority):
                self.assertEqual('id="edit-button"' in detail, offered)
                self.assertEqual('id="delete-button"' in detail, offered)
                self.assertEqual("Read-only: " in detail, not offered)
                self.assertEqual(f"{url}edit/" in row, offered)
                self.assertEqual(f"{url}delete/" in row, offered)
