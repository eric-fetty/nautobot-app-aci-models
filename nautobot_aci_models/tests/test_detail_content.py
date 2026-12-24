"""Object detail page tests: the change page and the default field listing."""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.urls import NoReverseMatch, reverse
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Status
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.choices import AuthorityChoices, ChangeStatusChoices
from nautobot_aci_models.models import Change, Fabric, Finding, VlanBlock
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS
from nautobot_aci_models.services.describe_change import change_operation_rows, change_outcome
from nautobot_aci_models.services.planner import draft_change, save_design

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

    def _preview(self, **kwargs: str) -> Change:
        change, findings = draft_change(self.admin, document=_document(**kwargs))
        self.assertIsNotNone(change, findings)
        return change

    def test_change_page_lists_records_outcome_and_findings(self) -> None:
        change = self._preview()
        Finding.objects.create(change=change, code="TEST_CODE", message="Something to look at")
        response = self.client.get(change.get_absolute_url())
        self.assertContains(response, "Nothing has been saved or sent")
        self.assertContains(response, "100-199")
        self.assertContains(response, "in VLAN pool servers")
        self.assertContains(response, "Something to look at")
        self.assertContains(response, change.digest)

        save_design(self.admin, change, digest=change.digest)
        change.refresh_from_db()
        response = self.client.get(change.get_absolute_url())
        self.assertContains(response, "Saved in Nautobot on")
        fabric_url = Fabric.objects.get(key="east").get_absolute_url()
        self.assertIn(fabric_url, [row["url"] for row in change_operation_rows(change, self.admin)["changes"]])

    def test_update_shows_old_and_new_value_and_separates_unchanged_records(self) -> None:
        first = self._preview()
        save_design(self.admin, first, digest=first.digest)
        rows = change_operation_rows(self._preview(display_name="East Coast"), self.admin)
        self.assertEqual(rows["unchanged_total"], 2)
        self.assertEqual(len(rows["changes"]), 1)
        self.assertEqual(
            [(value["before"], value["after"]) for value in rows["changes"][0]["values"]], [("East", "East Coast")]
        )

    def test_outcome_reflects_failure_and_blocked_records(self) -> None:
        change = self._preview()
        change.counts = {"noop": 3}
        self.assertEqual(change_outcome(change)["label"], "Nothing to do")
        change.counts = {"blocked": 1}
        self.assertEqual(change_outcome(change)["label"], "Blocked")
        change.status = ChangeStatusChoices.FAILED
        change.result = {"error": "VLAN overlap"}
        self.assertIn("VLAN overlap", change_outcome(change)["message"])

    def test_records_the_user_cannot_view_are_not_linked(self) -> None:
        change = self._preview()
        save_design(self.admin, change, digest=change.digest)
        change.refresh_from_db()
        viewer = User.objects.create_user(username="aci_plan_viewer", password="pass")
        permission = ObjectPermission.objects.create(name="view changes only", actions=["view"])
        permission.object_types.add(*ContentType.objects.get_for_models(Change, Fabric).values())
        permission.users.add(viewer)
        self.client.force_login(viewer)
        response = self.client.get(change.get_absolute_url())
        self.assertContains(response, "100-199")
        self.assertNotContains(response, VlanBlock.objects.get().get_absolute_url())
        # Without access to its fabric, the change stays hidden.
        permission.object_types.remove(ContentType.objects.get_for_model(Fabric))
        self.assertEqual(self.client.get(change.get_absolute_url()).status_code, 404)

    def test_large_changes_are_truncated_with_a_count(self) -> None:
        change = self._preview()
        with mock.patch("nautobot_aci_models.services.describe_change.MAX_OPERATION_ROWS", 1):
            self.assertContains(self.client.get(change.get_absolute_url()), "2 more not shown")

    def test_other_models_list_their_fields(self) -> None:
        fabric = Fabric(key="west", display_name="West Coast", status=Status.objects.get(name="Planned"))
        fabric.validated_save()
        response = self.client.get(fabric.get_absolute_url())
        self.assertContains(response, "Cluster Kind")
        self.assertNotContains(response, "Canonical Key")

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
