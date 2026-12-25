"""An APIC source finds or creates its own fabric on its first connection."""

from __future__ import annotations

import json
from typing import Any
from unittest import TestCase as PlainTestCase
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.urls import reverse
from nautobot.apps.testing import APITestCase, TestCase, TransactionTestCase, run_job_for_testing
from nautobot.apps.utils import refresh_job_model_from_job_class
from nautobot.dcim.models import Controller, DeviceRedundancyGroup, Location, LocationType
from nautobot.extras.models import ExternalIntegration, Job, JobLogEntry, ObjectChange, ObjectMetadata, Status
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.app_settings import set_setting
from nautobot_aci_models.detail_content import source_readiness
from nautobot_aci_models.jobs import AciCollectSourceJob, AciPopulateFabricJob, AciTestSourceJob
from nautobot_aci_models.models import AciTenant, Fabric, Finding, Ownership, Source, SyncRun
from nautobot_aci_models.services import source_fabric
from nautobot_aci_models.services.population import populate_from_run, preview_first_run
from nautobot_aci_models.services.reconciliation import collect_source_snapshot, test_source_connection
from nautobot_aci_models.services.source_fabric import SourceFabricError
from nautobot_aci_models.services.transport import FixtureTransport, TransportError
from nautobot_aci_models.tests.full_apic import full_snapshot
from nautobot_aci_models.tests.test_population import User

DOMAIN = "East DC 1.0"
KEY = "east-dc-1-0"
URL = "plugins:nautobot_aci_models:"


class SourceOnlyMixin(PlainTestCase):
    """An external integration and a source that uses it, and nothing else."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="connector", email="c@example.com", password="pass")
        self.integration = self.add_integration("apic1")
        self.source = self.add_source("East APIC", self.integration)

    @staticmethod
    def add_integration(name: str) -> ExternalIntegration:
        """Create an integration."""
        return ExternalIntegration.objects.create(name=name, remote_url=f"https://{name}.example.com")

    @staticmethod
    def add_source(name: str, integration: ExternalIntegration | None = None, **values: Any) -> Source:
        """Create an APIC source, without a fabric unless one is given."""
        source = Source(name=name, adapter_profile="apic-6.0", primary_integration=integration, **values)
        source.validated_save()
        return source

    @staticmethod
    def add_fabric(key: str, name: str, **values: Any) -> Fabric:
        """Create a fabric by hand."""
        fabric = Fabric(key=key, display_name=name, status=Status.objects.get(name="Planned"), **values)
        fabric.validated_save()
        return fabric

    def add_controller(self, name: str = "East APICs", integration: ExternalIntegration | None = None) -> Controller:
        """Create a controller for a cluster, which has a redundancy group instead of a device."""
        active = Status.objects.get(name="Active")
        site, _ = LocationType.objects.get_or_create(name="Site", defaults={"nestable": False})
        site.content_types.add(ContentType.objects.get_for_model(Controller))
        location, _ = Location.objects.get_or_create(name="East", location_type=site, defaults={"status": active})
        group = DeviceRedundancyGroup.objects.create(name=name, status=active)
        return Controller.objects.create(
            name=name,
            status=active,
            location=location,
            controller_device_redundancy_group=group,
            external_integration=integration or self.integration,
        )

    def grant(self, name: str, *permissions: tuple[type, list[str], dict | None]) -> Any:
        """Create a user who may do only what is listed."""
        user = User.objects.create_user(username=name)
        for index, (model, actions, constraints) in enumerate(permissions):
            permission = ObjectPermission.objects.create(
                name=f"{name} {index}", actions=actions, constraints=constraints
            )
            permission.object_types.set([ContentType.objects.get_for_model(model)])
            permission.users.add(user)
        return user

    def transport(self, **values: Any) -> FixtureTransport:
        """Serve a complete made-up fabric."""
        pages = {
            name: [{"totalCount": str(len(entries)), "imdata": entries}] for name, entries in full_snapshot().items()
        }
        defaults = {"identity": DOMAIN, "version": "6.0(9d)", "fabric_id": 7, "pages_by_dataset": pages}
        return FixtureTransport(**{**defaults, "expected_identity": self.source.expected_remote_identity, **values})

    def connect(self, source: Source | None = None, user: Any = None, **values: Any) -> dict[str, Any]:
        """Test a source's connection."""
        source = source or self.source
        transport = self.transport(**{"expected_identity": source.expected_remote_identity, **values})
        return test_source_connection(source, transport, user=user or self.admin)

    def refuse(self, code: str, source: Source | None = None, user: Any = None, **values: Any) -> SourceFabricError:
        """Test a connection that must be refused without changing anything."""
        before = list(Fabric.objects.order_by("pk").values())
        with self.assertRaises(SourceFabricError) as caught:
            self.connect(source, user, **values)
        self.assertEqual(caught.exception.code, code)
        target = Source.objects.get(pk=(source or self.source).pk)
        self.assertEqual((target.fabric, target.expected_remote_identity), (None, ""))
        self.assertEqual(list(Fabric.objects.order_by("pk").values()), before)
        return caught.exception


class SourceOnlyTestCase(SourceOnlyMixin, TestCase):
    """The setup for tests that do not run a job."""


class FirstConnectionTests(SourceOnlyTestCase):
    """What the first verified connection settles."""

    def test_fabric_is_created_from_what_the_apic_states(self) -> None:
        result = self.connect()
        self.assertEqual((result["fabric"], result["fabric_action"]), (KEY, "created"))
        fabric = Fabric.objects.get()
        self.assertEqual(
            (fabric.key, fabric.display_name, fabric.status.name, fabric.raw_release, fabric.fabric_id),
            (KEY, DOMAIN, "Active", "6.0(9d)", 7),
        )
        self.assertEqual((fabric.authority, fabric.controller), ("local", None))
        self.assertTrue(ObjectMetadata.objects.filter(assigned_object_id=fabric.pk).exists())
        self.source.refresh_from_db()
        self.assertEqual((self.source.fabric, self.source.expected_remote_identity), (fabric, DOMAIN))

    def test_a_second_run_changes_nothing(self) -> None:
        populate_from_run(self.admin, collect_source_snapshot(self.source, self.transport(), user=self.admin))
        fabric, source = Fabric.objects.values().get(), Source.objects.get()
        run = collect_source_snapshot(source, self.transport(), user=self.admin)
        result = populate_from_run(self.admin, run)
        self.assertEqual((result.totals()["created"], result.totals()["updated"]), (0, 0))
        self.assertEqual(self.connect(source)["fabric_action"], "")
        self.assertEqual(Fabric.objects.values().get(), fabric)

    def test_same_fabric_is_linked_and_keeps_its_values(self) -> None:
        for key, name in ((KEY, "Main site"), ("main", DOMAIN.lower())):
            with self.subTest(key=key):
                fabric = self.add_fabric(key, name)
                source = self.add_source(f"source {key}", self.add_integration(key))
                result = self.connect(source)
                self.assertEqual((result["fabric"], result["fabric_action"]), (key, "linked"))
                fabric.refresh_from_db()
                self.assertEqual((fabric.display_name, fabric.status.name), (name, "Planned"))
                Source.objects.filter(pk=source.pk).delete()
                fabric.delete()

    def test_fabric_of_the_same_controller_is_linked_under_any_name(self) -> None:
        fabric = self.add_fabric("main", "Main site", controller=self.add_controller())
        self.connect()
        self.source.refresh_from_db()
        self.assertEqual(self.source.fabric, fabric)

    def test_two_candidates_are_named_and_never_guessed(self) -> None:
        self.add_fabric(KEY, "First")
        self.add_fabric("second", "Second", controller=self.add_controller())
        message = self.refuse("FABRIC_AMBIGUOUS").message
        self.assertIn("First (east-dc-1-0)", message)
        self.assertIn("Second (second)", message)

    def test_fabric_of_another_source_is_never_taken(self) -> None:
        self.add_source("Original", fabric=self.add_fabric(KEY, DOMAIN))
        self.assertIn("'Original'", self.refuse("FABRIC_IN_USE").message)
        viewer = self.grant("connector2", (Source, ["change"], None), (Fabric, ["add", "view"], None))
        self.assertNotIn("Original", self.refuse("FABRIC_IN_USE", user=viewer).message)

    def test_same_name_with_contradicting_facts_is_refused(self) -> None:
        fabric = self.add_fabric(KEY, DOMAIN, fabric_id=3)
        self.assertIn("fabric ID 3", self.refuse("FABRIC_MISMATCH").message)
        Fabric.objects.filter(pk=fabric.pk).update(
            fabric_id=7, controller=self.add_controller("Other", self.add_integration("other"))
        )
        self.add_controller()
        self.refuse("FABRIC_MISMATCH")

    def test_unusable_fabric_name_is_refused(self) -> None:
        for identity in ("", "???"):
            with self.subTest(identity=identity):
                self.refuse("FABRIC_UNKNOWN", identity=identity)

    def test_wrong_cluster_creates_nothing(self) -> None:
        Source.objects.update(expected_remote_identity="West")
        self.source.refresh_from_db()
        run = collect_source_snapshot(self.source, self.transport(), user=self.admin)
        self.assertEqual((run.status, run.error_code, run.fabric), ("failed", "IDENTITY_MISMATCH", None))
        self.assertFalse(Fabric.objects.exists())

    def test_source_cannot_drift_to_another_cluster(self) -> None:
        self.source.fabric = self.add_fabric("by-hand", "By hand")
        self.source.validated_save()
        self.connect()
        self.source.refresh_from_db()
        self.assertEqual((self.source.fabric.key, self.source.expected_remote_identity), ("by-hand", DOMAIN))
        with self.assertRaises(TransportError) as caught:
            self.connect(identity="West")
        self.assertEqual(caught.exception.code, "IDENTITY_MISMATCH")

    def test_a_peer_of_another_cluster_cannot_finish_the_first_run(self) -> None:
        class _MixedPeers(FixtureTransport):
            def fetch_dataset_pages(self, dataset: str, **kwargs: Any) -> list[dict]:
                if self.identity == DOMAIN:
                    raise TransportError("TIMEOUT", "timed out")
                return super().fetch_dataset_pages(dataset, **kwargs)

            def failover(self) -> bool:
                self.identity = "West"
                return True

        run = collect_source_snapshot(self.source, _MixedPeers(identity=DOMAIN, version="6.0"), user=self.admin)
        self.assertEqual((run.status, run.error_code, run.object_count), ("failed", "IDENTITY_MISMATCH", 0))


class ControllerTests(SourceOnlyTestCase):
    """The integration's controller is linked only when that is certain and free."""

    def test_only_controller_is_linked_to_new_and_existing_fabrics(self) -> None:
        controller = self.add_controller()
        self.connect()
        self.assertEqual(Fabric.objects.get().controller, controller)

        integration = self.add_integration("west")
        west = self.add_controller("West APICs", integration)
        fabric = self.add_fabric("west", "West")
        self.connect(self.add_source("West", integration, fabric=fabric), identity="West", fabric_id=2)
        fabric.refresh_from_db()
        self.assertEqual(fabric.controller, west)

    def test_unclear_taken_or_hidden_controllers_are_left_alone(self) -> None:
        self.add_controller()
        user = self.grant("no-controllers", (Source, ["change"], None), (Fabric, ["add", "view"], None))
        self.connect(user=user)
        self.assertIsNone(Fabric.objects.get().controller)

        integration = self.add_integration("west")
        for name in ("West A", "West B"):
            self.add_controller(name, integration)
        self.connect(self.add_source("West", integration), identity="West")
        self.assertIsNone(Fabric.objects.get(key="west").controller)

        integration = self.add_integration("north")
        self.add_fabric("old", "Old", controller=self.add_controller("North", integration))
        fabric = self.add_fabric("north", "North")
        self.connect(self.add_source("North", integration, fabric=fabric), identity="North")
        fabric.refresh_from_db()
        self.assertIsNone(fabric.controller)


class PermissionTests(SourceOnlyTestCase):
    """The first connection uses the permissions of whoever runs it, and reveals nothing beyond them."""

    def test_adding_a_fabric_needs_permission_for_that_fabric(self) -> None:
        change = (Source, ["change"], None)
        for name, *extra in (
            ("nothing",),
            ("viewer", (Fabric, ["view"], None)),
            ("other-only", (Fabric, ["view"], None), (Fabric, ["add"], {"key": "west"})),
            ("cannot-see", (Fabric, ["add"], None)),
        ):
            with self.subTest(name=name):
                self.refuse("FABRIC_FORBIDDEN", user=self.grant(name, change, *extra))
        allowed = self.grant("allowed", change, (Fabric, ["add", "view"], {"key": KEY}))
        self.assertEqual(self.connect(user=allowed)["fabric_action"], "created")

    def test_a_hidden_match_looks_like_a_missing_one(self) -> None:
        user = self.grant("limited", (Source, ["change"], None), (Fabric, ["view"], {"key": "west"}))
        missing = self.refuse("FABRIC_FORBIDDEN", user=user).message
        self.add_fabric(KEY, "Secret name")
        self.assertEqual(self.refuse("FABRIC_FORBIDDEN", user=user).message, missing)

    def test_stored_run_names_no_fabrics(self) -> None:
        self.add_fabric(KEY, "First")
        self.add_fabric("second", DOMAIN)
        with self.assertRaises(SourceFabricError):
            collect_source_snapshot(self.source, self.transport(), user=self.admin)
        run = SyncRun.objects.get()
        self.assertEqual((run.status, run.error_code), ("failed", "FABRIC_AMBIGUOUS"))
        self.assertNotIn("First", f"{run.summary} {Finding.objects.get().message}")

        # Once the source has a fabric, that fabric's permissions cover its earlier runs too.
        Fabric.objects.get(key="second").delete()
        self.connect()
        self.assertEqual(SyncRun.objects.get().fabric.key, KEY)
        self.assertEqual(Finding.objects.get().fabric.key, KEY)


class ParallelTests(SourceOnlyTestCase):
    """Two first runs at the same time end with one fabric."""

    def test_two_runs_of_one_source(self) -> None:
        queued = Source.objects.get(pk=self.source.pk)
        self.connect()
        self.assertEqual(self.connect(queued)["fabric_action"], "")
        self.assertEqual(Fabric.objects.count(), 1)
        self.assertEqual(queued.fabric, Fabric.objects.get())

    def test_two_sources_of_one_apic(self) -> None:
        other = self.add_source("Same APIC", self.add_integration("apic2"))
        self.connect(other)
        search, results = source_fabric.matching_fabrics, [[]]
        # The other source's fabric is saved right after this one searched.
        with mock.patch.object(
            source_fabric, "matching_fabrics", side_effect=lambda *args: results.pop() if results else search(*args)
        ):
            self.refuse("FABRIC_IN_USE")


class PreviewTests(SourceOnlyTestCase):
    """A dry run of a source without a fabric."""

    def test_preview_predicts_the_first_run_and_saves_nothing(self) -> None:
        messages: list[str] = []
        before = Source.objects.values().get()
        changes = ObjectChange.objects.count()
        preview = preview_first_run(self.admin, self.source, self.transport(), progress=messages.append)
        self.assertTrue(any(f"would create fabric {DOMAIN} ({KEY})" in message for message in messages), messages)
        for model in (Fabric, SyncRun, AciTenant, Ownership, Finding):
            self.assertFalse(model.objects.exists(), model)
        self.assertEqual((Source.objects.values().get(), ObjectChange.objects.count()), (before, changes))
        self.assertIsNone(self.source.fabric)

        real = populate_from_run(self.admin, collect_source_snapshot(self.source, self.transport(), user=self.admin))
        self.assertEqual(preview.totals(), real.totals())
        self.assertGreater(real.totals()["created"], 50)

    def test_preview_is_refused_for_the_same_reasons(self) -> None:
        user = self.grant("no-add", (Source, ["change"], None))
        with self.assertRaises(SourceFabricError):
            preview_first_run(user, self.source, self.transport())


class SourceFormTests(SourceOnlyTestCase):
    """Saving and showing a source without a fabric."""

    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.admin)

    def test_only_apic_sources_may_leave_the_fabric_blank(self) -> None:
        for values in (
            {"adapter_profile": "nd-4.2.1"},
            {"root_kind": "Orchestrator"},
            {"root_kind": "Orchestrator", "adapter_profile": "ndo-4.4"},
        ):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                Source(name="x", **values).validated_save()

    def test_sources_without_a_fabric_do_not_compete_unless_they_share_a_controller(self) -> None:
        self.add_source("West", self.add_integration("west"))
        with self.assertRaisesMessage(ValidationError, "'East APIC' already covers"):
            self.add_source("Again", self.integration)

    def test_fabric_cannot_be_cleared_once_records_depend_on_it(self) -> None:
        self.connect()
        source = Source.objects.get()
        source.fabric = None
        source.clean()
        Ownership.objects.create(source=source, model_label="AciTenant", object_uuid=source.pk, external_key="x")
        with self.assertRaisesMessage(ValidationError, "cannot be blank"):
            source.clean()

    def test_form_explains_and_accepts_a_blank_fabric(self) -> None:
        url = reverse(f"{URL}source_add")
        self.assertContains(self.client.get(url), "The first connection finds its fabric in Nautobot, or creates it")
        data = {
            "name": "West APIC",
            "root_kind": "Fabric",
            "adapter_profile": "apic-6.0",
            "primary_integration": self.add_integration("west").pk,
            "active": "on",
            "schedule_preset": "disabled",
            "core_inventory": "off",
        }
        self.client.post(url, data)
        self.assertTrue(Source.objects.get(name="West APIC").awaits_fabric)

    def test_pages_work_before_the_first_connection(self) -> None:
        SyncRun.objects.create(source=self.source, status="failed", summary={"error": "timed out"})
        for url in (
            self.source.get_absolute_url(),
            self.source.runs.get().get_absolute_url(),
            reverse(f"{URL}source_edit", kwargs={"pk": self.source.pk}),
            reverse(f"{URL}source_list"),
            reverse(f"{URL}syncrun_list"),
            reverse(f"{URL}settings"),
            reverse(f"{URL}what_changed"),
            reverse(f"{URL}csv_export", kwargs={"model_slug": "sources"}),
            reverse(f"{URL}csv_export", kwargs={"model_slug": "sync-runs"}),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, headers={"HX-Request": "true"}).status_code, 200)
        self.assertContains(self.client.get(self.source.get_absolute_url()), "Fabric found or created")

    def test_first_run_finishes_the_setup_steps(self) -> None:
        def _open_steps() -> list[str]:
            return [step["label"] for step in source_readiness(Source.objects.get()) if not step["done"]]

        self.assertLessEqual({"Connection tested", "Fabric found or created"}, set(_open_steps()))
        collect_source_snapshot(self.source, self.transport(), user=self.admin)
        self.assertFalse({"Connection tested", "Fabric found or created"} & set(_open_steps()))

    def test_overview_leads_with_a_source_and_hides_those_of_others(self) -> None:
        url = reverse(f"{URL}overview")
        page = self.client.get(url).content.decode()
        self.assertLess(page.index(reverse(f"{URL}source_add")), page.index(reverse(f"{URL}fabric_add")))
        self.assertIn(self.source.get_absolute_url(), page)
        self.client.force_login(self.grant("stranger", (Fabric, ["view"], None)))
        self.assertNotContains(self.client.get(url), self.source.name)


class SourceApiTests(SourceOnlyMixin, APITestCase):
    """REST clients get the same result, and a status code that tells why not."""

    def setUp(self) -> None:
        super().setUp()
        permission = ObjectPermission.objects.create(name="sources", actions=["view", "add", "change"])
        permission.object_types.set([ContentType.objects.get_for_model(Source)])
        permission.users.add(self.user)

    def post(self, name: str, data: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        """Send one JSON request against fixture data."""
        with mock.patch("nautobot_aci_models.api.views.build_source_transport", return_value=self.transport()):
            return self.client.post(
                reverse(f"plugins-api:nautobot_aci_models-api:{name}", kwargs=kwargs or None),
                data=json.dumps(data or {}),
                content_type="application/json",
                **self.header,
            )

    def allow_fabrics(self) -> None:
        """Let the user add fabrics."""
        permission = ObjectPermission.objects.create(name="fabrics", actions=["view", "add"])
        permission.object_types.set([ContentType.objects.get_for_model(Fabric)])
        permission.users.add(self.user)

    def test_source_without_a_fabric_can_be_created_and_connected(self) -> None:
        created = self.post("source-list", {"name": "West", "adapter_profile": "apic-6.0"})
        self.assertEqual((created.status_code, created.json()["fabric"]), (201, None))
        self.assertEqual(self.post("source-test", pk=self.source.pk).status_code, 403)
        self.allow_fabrics()
        response = self.post("source-test", pk=self.source.pk)
        self.assertEqual((response.status_code, response.json()["fabric"]), (200, KEY))

    def test_unclear_fabric_is_a_conflict(self) -> None:
        self.allow_fabrics()
        self.add_source("Original", fabric=self.add_fabric(KEY, DOMAIN))
        set_setting("collection_enabled", True)
        self.addCleanup(set_setting, "collection_enabled", False)
        for name in ("source-test", "source-collect"):
            with self.subTest(name=name):
                response = self.post(name, pk=self.source.pk)
                self.assertEqual((response.status_code, response.json()["code"]), (409, "FABRIC_IN_USE"))


class SourceJobTests(SourceOnlyMixin, TransactionTestCase):
    """The jobs. Nautobot cannot write job logs inside the transaction a TestCase holds open."""

    serialized_rollback = True

    def setUp(self) -> None:
        super().setUp()
        set_setting("collection_enabled", True)
        self.addCleanup(set_setting, "collection_enabled", False)
        for job_class in (AciPopulateFabricJob, AciCollectSourceJob, AciTestSourceJob):
            refresh_job_model_from_job_class(Job, job_class)
        Job.objects.filter(module_name="nautobot_aci_models.jobs").update(enabled=True)

    def run_job(self, name: str, status: str = "SUCCESS", **kwargs: Any) -> tuple[Any, str]:
        """Run a job against fixture data and return its result and log."""
        job = Job.objects.get(job_class_name=name)
        with mock.patch("nautobot_aci_models.jobs.build_source_transport", return_value=self.transport()):
            result = run_job_for_testing(job, username=self.admin.username, source=str(self.source.pk), **kwargs)
        self.assertJobResultStatus(result, status)
        return result, " ".join(JobLogEntry.objects.filter(job_result=result).values_list("message", flat=True))

    def test_one_run_turns_a_source_into_a_populated_fabric(self) -> None:
        result, log = self.run_job("AciPopulateFabricJob")
        self.assertIn(f"would create fabric {DOMAIN} ({KEY})", log)
        self.assertEqual((result.result["run_id"], Fabric.objects.count()), (None, 0))

        result, log = self.run_job("AciPopulateFabricJob", dryrun=False)
        self.assertIn(f"Created fabric {DOMAIN} ({KEY})", log)
        fabric = Fabric.objects.get()
        self.assertEqual(
            (
                fabric.display_name,
                fabric.key,
                fabric.raw_release,
                fabric.fabric_id,
                fabric.infra_vlan,
                fabric.fabric_asn,
            ),
            (DOMAIN, KEY, "6.0(9d)", 7, 3967, 65001),
        )
        self.assertTrue(fabric.fabricnodes.exists() and fabric.endpointgroups.exists())
        self.assertEqual(SyncRun.objects.get().fabric, fabric)
        self.assertEqual(result.result["run_id"], str(SyncRun.objects.get().pk))

    def test_refusal_reaches_the_person_who_ran_the_job(self) -> None:
        self.add_source("Original", fabric=self.add_fabric(KEY, DOMAIN))
        for name, kwargs in (
            ("AciTestSourceJob", {}),
            ("AciCollectSourceJob", {}),
            ("AciPopulateFabricJob", {"dryrun": True}),
        ):
            with self.subTest(name=name):
                self.assertIn("'Original'", self.run_job(name, status="FAILURE", **kwargs)[1])

    def test_dry_run_leaves_a_fabric_chosen_by_hand_alone(self) -> None:
        self.add_controller()
        self.source.fabric = self.add_fabric("by-hand", "By hand")
        self.source.validated_save()
        self.run_job("AciPopulateFabricJob")
        self.source.refresh_from_db()
        self.assertEqual((self.source.expected_remote_identity, self.source.fabric.controller), ("", None))
