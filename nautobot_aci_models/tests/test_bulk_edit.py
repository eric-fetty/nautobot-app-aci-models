"""Bulk edit: every record type can use it, and only locally owned records are changed."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import SimpleTestCase, override_settings
from django.urls import NoReverseMatch, reverse
from nautobot.apps.testing import TestCase, TransactionTestCase
from nautobot.core.jobs import BulkEditObjects
from nautobot.extras.models import Job, JobResult, Status, Tag
from nautobot.extras.utils import refresh_job_model_from_job_class

from nautobot_aci_models.models import Fabric, Pod, Source
from nautobot_aci_models.registry_meta import MODEL_ROUTE_SPECS

User = get_user_model()


class BulkEditFixture(SimpleTestCase):
    """A fabric with two local pods and two that follow a controller."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="bulk_admin", email="b@example.com", password="pass")
        self.client.force_login(self.admin)
        planned = Status.objects.get(name="Planned")
        self.fabric = Fabric(key="east", display_name="East", cluster_kind="physical", status=planned)
        self.fabric.validated_save()
        self.pods = [self.add_pod(number, "local" if number < 3 else "discovered") for number in range(1, 5)]
        self.local, self.mirrored = self.pods[:2], self.pods[2:]
        self.url = self.page(Pod)

    def add_pod(self, number: int, authority: str) -> Pod:
        """Create a pod."""
        pod = Pod(fabric=self.fabric, number=number, name=f"pod-{number}", authority=authority)
        pod.validated_save()
        return pod

    @staticmethod
    def page(model: type, action: str = "bulk_edit") -> str:
        """Return the URL of a model's page."""
        return reverse(f"plugins:nautobot_aci_models:{model._meta.model_name}_{action}")

    def descriptions(self) -> list[str]:
        """Return the description of each pod."""
        return list(Pod.objects.order_by("number").values_list("description", flat=True))


class BulkEditPageTests(BulkEditFixture, TestCase):
    """What the list and the bulk edit form offer."""

    def test_form_opens_for_every_record_type(self) -> None:
        for spec in MODEL_ROUTE_SPECS:
            if spec.read_only_api:
                with self.assertRaises(NoReverseMatch):
                    self.page(spec.model)
                continue
            with self.subTest(model=spec.model.__name__):
                response = self.client.post(self.page(spec.model), {"_edit": "", "_all": "on"})
                self.assertContains(response, 'name="add_tags"')

    def test_bulk_actions_are_offered_only_when_a_listed_record_can_be_changed(self) -> None:
        url = self.page(Pod, "list")
        for query, offered in (({}, True), ({"authority": "local"}, True), ({"authority": "discovered"}, False)):
            with self.subTest(query=query):
                check = self.assertContains if offered else self.assertNotContains
                page = self.client.get(url, query)
                check(page, "Edit Selected")
                check(page, "Delete Selected")
                rows = self.client.get(url, query, headers={"HX-Request": "true"})
                self.assertContains(rows, (self.local if offered else self.mirrored)[0].get_absolute_url())
                check(rows, 'name="pk"')

    def test_read_only_records_are_left_out_of_the_form(self) -> None:
        response = self.client.post(self.url, {"_edit": "", "pk": [pod.pk for pod in self.pods]})
        self.assertContains(response, "Editing 2 ACI Pods")
        self.assertContains(response, "2 selected record(s) follow a controller")
        self.assertContains(response, self.local[0].pk)
        self.assertNotContains(response, self.mirrored[0].pk)

    def test_selecting_only_read_only_records_returns_to_the_list(self) -> None:
        list_url = self.page(Pod, "list")
        for step in ("_edit", "_apply"):
            with self.subTest(step=step):
                data = {step: "", "pk": [pod.pk for pod in self.mirrored], "description": "changed"}
                self.assertRedirects(self.client.post(self.url, data), list_url, fetch_redirect_response=False)
                # Lists show messages when they load their rows.
                response = self.client.get(list_url, headers={"HX-Request": "true"})
                self.assertContains(response, "None of the selected ACI Pods can be edited")
        self.assertFalse(JobResult.objects.exists())

    def test_fields_match_the_record_type(self) -> None:
        fabrics = self.client.post(self.page(Fabric), {"_edit": "", "pk": self.fabric.pk})
        self.assertContains(fabrics, 'name="status"')
        self.assertContains(fabrics, 'name="description"')
        source = Source(name="apic", fabric=self.fabric)
        source.validated_save()
        sources = self.client.post(self.page(Source), {"_edit": "", "pk": source.pk})
        self.assertContains(sources, 'name="add_tags"')
        self.assertNotContains(sources, 'name="description"')


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
class BulkEditJobTests(BulkEditFixture, TransactionTestCase):
    """Apply the form through Nautobot's job, which cannot write its log inside the transaction of a TestCase."""

    serialized_rollback = True

    def setUp(self) -> None:
        super().setUp()
        refresh_job_model_from_job_class(Job, BulkEditObjects)
        Job.objects.filter(job_class_name="BulkEditObjects").update(enabled=True)

    def apply(self, query: str = "", **data: object) -> list[str]:
        """Submit the form, let the job run, and return the description of each pod."""
        response = self.client.post(f"{self.url}{query}", {"_apply": "", **data})
        # Celery does not store the outcome of a job that runs in the same process, so look at the records instead.
        self.assertRedirects(
            response, JobResult.objects.latest("date_created").get_absolute_url(), fetch_redirect_response=False
        )
        return self.descriptions()

    def test_selection_is_edited_without_its_read_only_records(self) -> None:
        tag = Tag.objects.create(name="Bulk")
        tag.content_types.add(ContentType.objects.get_for_model(Pod))
        selection = [pod.pk for pod in self.pods[1:]]
        self.assertEqual(self.apply(pk=selection, description="new", add_tags=[tag.pk]), ["", "new", "", ""])
        self.assertEqual([pod.tags.count() for pod in self.pods], [0, 1, 0, 0])
        self.assertEqual(self.apply(pk=[self.local[1].pk], _nullify=["description"]), [""] * 4)

    def test_edit_all_respects_filters_and_leaves_out_read_only_records(self) -> None:
        self.assertEqual(self.apply(_all="on", description="all"), ["all", "all", "", ""])
        filtered = self.apply("?name=pod-2&name=pod-3", _all="on", description="some")
        self.assertEqual(filtered, ["all", "some", "", ""])
