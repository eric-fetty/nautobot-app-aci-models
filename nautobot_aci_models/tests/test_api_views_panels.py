"""REST API workflow endpoints, TemplateExtension panels, UI acronym casing, and test-data command tests."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from nautobot.apps.testing import APITestCase, TestCase
from nautobot.extras.models import Status
from nautobot.ipam.models import VRF, Namespace

from nautobot_aci_models.choices import ExportFormatChoices
from nautobot_aci_models.models import (
    ALL_MODELS,
    AciTenant,
    Artifact,
    Context,
    CoreAlias,
    Fabric,
    Finding,
    Observation,
    Pod,
    ReviewPlan,
    Source,
    SyncRun,
)
from nautobot_aci_models.template_content import VrfAciExtension

User = get_user_model()


class RestWorkflowAndApiTests(APITestCase):
    """Verify REST CRUD, read-only operational endpoints, and workflow routes."""

    def setUp(self) -> None:
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def test_rest_intent_schema_plan_preview_commit_and_export_artifact(self) -> None:
        # 1. Intent schema endpoint
        resp_schema = self.client.get(reverse("plugins-api:nautobot_aci_models-api:intent-schema"), **self.header)
        self.assertEqual(resp_schema.status_code, 200)
        self.assertEqual(resp_schema.json()["properties"]["schema"]["const"], "nautobot-aci/intent/v1")

        # 2. Preview minimal document via REST
        doc = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "api-fab"],
            "records": [
                {
                    "key": ["Fabric", "api-fab"],
                    "fields": {
                        "display_name": "API Fabric",
                        "cluster_kind": "physical",
                        "deployment": "standard",
                        "raw_release": "6.1(1f)",
                    },
                    "refs": {},
                },
                {
                    "key": ["Pod", ["Fabric", "api-fab"], 1],
                    "fields": {"name": "Pod 1", "kind": "physical", "mesh": "full"},
                    "refs": {},
                },
            ],
        }
        resp_prev = self.client.post(
            reverse("plugins-api:nautobot_aci_models-api:plan-preview"),
            data=json.dumps({"document": doc, "request_id": str(uuid.uuid4())}),
            content_type="application/json",
            **self.header,
        )
        self.assertEqual(resp_prev.status_code, 200, resp_prev.content)
        self.assertEqual(resp_prev["Cache-Control"], "private, no-store")
        pdata = resp_prev.json()
        self.assertEqual(pdata["counts"]["create"], 2)
        self.assertFalse(Fabric.objects.filter(key="api-fab").exists())

        # 3. Commit via REST with exact reviewed digest
        resp_commit = self.client.post(
            reverse("plugins-api:nautobot_aci_models-api:plan-commit", kwargs={"pk": pdata["plan_id"]}),
            data=json.dumps({"digest": pdata["digest"], "request_id": str(uuid.uuid4())}),
            content_type="application/json",
            **self.header,
        )
        self.assertEqual(resp_commit.status_code, 200, resp_commit.content)
        self.assertTrue(Fabric.objects.filter(key="api-fab").exists())

        # 4. Export intent-v1 artifact and download with private, no-store + X-Content-SHA256
        resp_exp = self.client.post(
            reverse("plugins-api:nautobot_aci_models-api:export-create"),
            data=json.dumps({"root": ["Fabric", "api-fab"], "format": "intent-v1"}),
            content_type="application/json",
            **self.header,
        )
        self.assertEqual(resp_exp.status_code, 201, resp_exp.content)
        art_id = resp_exp.json()["artifact_id"]

        resp_dl = self.client.get(
            reverse("plugins-api:nautobot_aci_models-api:artifact-download", kwargs={"pk": art_id}),
            **self.header,
        )
        self.assertEqual(resp_dl.status_code, 200)
        self.assertEqual(resp_dl["Cache-Control"], "private, no-store")
        self.assertEqual(resp_dl["X-Content-SHA256"], resp_exp.json()["content_digest"])

        # 5. Read-only operational endpoints reject direct POST
        resp_ro = self.client.post(
            reverse("plugins-api:nautobot_aci_models-api:finding-list"),
            data=json.dumps({"code": "X", "message": "nope"}),
            content_type="application/json",
            **self.header,
        )
        self.assertEqual(resp_ro.status_code, 405)


class UiPanelsAcronymsAndCommandTests(TestCase):
    """Verify TemplateExtension panels, properly cased acronyms, warning badge safety, and test-data command."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="aci_ui_admin", email="ui@example.com", password="pass")
        self.client.force_login(self.admin)

    def test_vrf_template_extension_panel_hidden_when_empty_and_rendered_when_linked(self) -> None:
        ns, _ = Namespace.objects.get_or_create(name="ns-panel-test")
        vrf = VRF.objects.create(name="vrf-panel-test", namespace=ns)
        panel = VrfAciExtension.object_detail_panels[0]

        class _Req:
            user = self.admin

        self.assertFalse(panel.should_render({"request": _Req(), "object": vrf}))

        fab = Fabric(key="panel-fab", display_name="Panel Fab", status=Status.objects.get(name="Planned"))
        fab.validated_save()
        tn = AciTenant(fabric=fab, name="shop")
        tn.validated_save()
        ctx = Context(fabric=fab, tenant=tn, name="blue", vrf=vrf)
        ctx.validated_save()

        self.assertTrue(panel.should_render({"request": _Req(), "object": vrf}))
        extra = panel.get_extra_context({"request": _Req(), "object": vrf})
        self.assertEqual(len(extra["aci_rows"]), 1)

    def test_all_models_resolve_natural_key(self) -> None:
        for model in ALL_MODELS:
            with self.subTest(model=model.__name__):
                self.assertTrue(model.natural_key_field_lookups)

    def test_models_without_natural_uniqueness_render_in_ui_and_api(self) -> None:
        fab = Fabric(key="detail-fab", display_name="Detail Fab", status=Status.objects.get(name="Planned"))
        fab.validated_save()
        expires = timezone.now() + timedelta(days=1)
        source = Source.objects.create(name="detail-source", fabric=fab)
        run = SyncRun.objects.create(source=source)
        objects = [
            CoreAlias.objects.create(fabric=fab, core_model="ipam.vrf", alias="blue"),
            run,
            Observation.objects.create(
                run=run, source=source, fabric=fab, vendor_class="fvTenant", external_key="uni/tn-shop"
            ),
            ReviewPlan.objects.create(
                fabric=fab,
                created_by=self.admin,
                base_revision="a" * 64,
                input_digest="b" * 64,
                digest="c" * 64,
                expires_at=expires,
                purge_at=expires,
            ),
            Artifact.objects.create(
                fabric=fab,
                created_by=self.admin,
                export_format=ExportFormatChoices.INTENT_V1,
                content_digest="d" * 64,
                payload="{}",
                expires_at=expires,
            ),
            Finding.objects.create(fabric=fab, code="TEST", message="Detail page finding"),
        ]
        for obj in objects:
            model_name = obj._meta.model_name
            with self.subTest(model=model_name):
                self.assertEqual(self.client.get(obj.get_absolute_url()).status_code, 200)
                api_url = reverse(f"plugins-api:nautobot_aci_models-api:{model_name}-list")
                self.assertEqual(self.client.get(api_url).status_code, 200)

    def test_ui_acronyms_and_no_text_dark_on_warning_badges(self) -> None:
        resp_zero = self.client.get(reverse("plugins:nautobot_aci_models:overview"))
        self.assertEqual(resp_zero.status_code, 200)
        html = resp_zero.content.decode("utf-8")
        self.assertIn("Cisco ACI Overview", html)
        self.assertNotIn("badge bg-warning text-dark", html)
        self.assertNotIn("text-dark bg-warning", html)

    def test_overview_header_links_to_settings_and_docs_with_and_without_fabrics(self) -> None:
        def assert_icon_links() -> None:
            response = self.client.get(reverse("plugins:nautobot_aci_models:overview"))
            for route, label in (("settings", "Settings"), ("docs", "Documentation")):
                url = reverse(f"plugins:nautobot_aci_models:{route}")
                self.assertContains(
                    response, f'<a href="{url}" class="btn btn-outline-primary" title="{label}">', count=1
                )
                self.assertContains(response, f'<span class="visually-hidden">{label}</span>', count=1)

        assert_icon_links()
        Fabric(key="icon-fab", display_name="Icon Fab", status=Status.objects.get(name="Planned")).validated_save()
        assert_icon_links()

    def test_generate_test_data_command_and_flush(self) -> None:
        call_command("generate_nautobot_aci_models_test_data")
        self.assertTrue(Fabric.objects.filter(key="east").exists())
        self.assertTrue(Pod.objects.filter(fabric__key="east", number=1).exists())
        # Re-run with --flush is idempotent
        call_command("generate_nautobot_aci_models_test_data", flush=True)
        self.assertEqual(Fabric.objects.filter(key="east").count(), 1)
