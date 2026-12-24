"""Deploying, checking, undoing and approving changes against a fake APIC."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from nautobot.apps.testing import TestCase, TransactionTestCase, run_job_for_testing
from nautobot.extras.choices import ApprovalWorkflowStateChoices
from nautobot.extras.models import (
    ApprovalWorkflowDefinition,
    ApprovalWorkflowStageResponse,
    ExternalIntegration,
    Job,
    JobResult,
    ScheduledJob,
    Status,
)
from nautobot.extras.utils import refresh_job_model_from_job_class
from nautobot.ipam.models import VLAN, VLANGroup
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.app_settings import set_setting
from nautobot_aci_models.jobs import AciDeployChangeJob
from nautobot_aci_models.models import (
    AccessPath,
    AciTenant,
    ApplicationProfile,
    BridgeDomain,
    Change,
    Context,
    Contract,
    ContractBinding,
    CoreAlias,
    Domain,
    EndpointGroup,
    Fabric,
    FabricEvent,
    FabricNode,
    GatewaySubnet,
    Ownership,
    Pod,
    Source,
    StaticBinding,
    VlanBlock,
    VlanPool,
)
from nautobot_aci_models.services import deployer
from nautobot_aci_models.services.approvals import (
    APPROVER_GROUP,
    DEFINITION_NAME,
    approval_obstacle,
    request_deployment,
    withdraw_request,
)
from nautobot_aci_models.services.deployer import check_outcome, deploy_change, draft_undo, prepare_change
from nautobot_aci_models.services.impact import impact_of_change, impact_of_record
from nautobot_aci_models.services.planner import (
    ChangeConflictError,
    ChangePermissionError,
    draft_change,
    save_design,
)
from nautobot_aci_models.services.retire import draft_retirement, plan_retirement
from nautobot_aci_models.services.reversal import set_control
from nautobot_aci_models.services.schedules import job_arguments
from nautobot_aci_models.services.ticket import render_ticket
from nautobot_aci_models.tests.fake_apic import FakeApic

User = get_user_model()
PORT = "topology/pod-1/paths-101/pathep-[eth1/{}]"


class ChangeFixture(SimpleTestCase):
    """One fabric that follows an APIC with a tenant, a VRF, and an existing web network."""

    def setUp(self) -> None:
        super().setUp()
        for name in ("deploy_enabled", "require_approval"):
            set_setting(name, False)
            self.addCleanup(set_setting, name, False)
        set_setting("deploy_enabled", True)
        for name in ("FAULT_WAIT_SECONDS", "TURN_WAIT_SECONDS", "SETTLE_WAIT_SECONDS"):
            patcher = mock.patch.object(deployer, name, 0)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.admin = User.objects.create_superuser(username="aci_changer", email="c@example.com", password="pass")
        self.client.force_login(self.admin)
        self.fabric = self._save(Fabric(key="east", display_name="East", status=Status.objects.get(name="Active")))
        integration = ExternalIntegration.objects.create(name="apic", remote_url="https://apic.example.com")
        self.source = Source(
            name="east-apic", fabric=self.fabric, primary_integration=integration, deploy_integration=integration
        )
        self.source.validated_save()
        pod = self._save(Pod(fabric=self.fabric, number=1, name="Pod 1"))
        self.leaf = self._save(FabricNode(fabric=self.fabric, pod=pod, node_id=101, name="leaf-101", role="leaf"))
        self.ports = [
            self._save(AccessPath(fabric=self.fabric, pod=pod, node=self.leaf, kind="port", module=1, port=number))
            for number in (7, 8, 9)
        ]
        pool = self._save(VlanPool(fabric=self.fabric, name="pool", allocation="static"))
        self._save(VlanBlock(pool=pool, first=100, last=199))
        self.domain = self._save(Domain(fabric=self.fabric, kind="physical", name="phys", vlan_pool=pool))
        self.tenant = self._save(AciTenant(fabric=self.fabric, name="shop"))
        self.vrf = self._save(Context(tenant=self.tenant, name="blue"))
        self.bd = self._save(BridgeDomain(tenant=self.tenant, name="bd-web", context=self.vrf, unicast_routing=True))
        self.app = self._save(ApplicationProfile(tenant=self.tenant, name="store"))
        self.epg = self._save(EndpointGroup(application=self.app, name="epg-web", bridge_domain=self.bd))
        self.binding = self._save(StaticBinding(epg=self.epg, path=self.ports[0], domain=self.domain, encap_vid=120))
        set_control(self.admin, self.tenant, in_nautobot=False)
        for record in (self.tenant, self.vrf, self.bd, self.app, self.epg, self.binding):
            record.refresh_from_db()
        self.apic = FakeApic(
            {
                "uni/phys-phys": {"name": "phys"},
                "uni/tn-shop": {"name": "shop"},
                "uni/tn-shop/ctx-blue": {"name": "blue"},
                "uni/tn-shop/BD-bd-web": {"name": "bd-web", "unicastRoute": "yes", "arpFlood": "no"},
                "uni/tn-shop/BD-bd-web/rsctx": {"tnFvCtxName": "blue"},
                "uni/tn-shop/ap-store": {"name": "store"},
                "uni/tn-shop/ap-store/epg-epg-web": {"name": "epg-web", "floodOnEncap": "enabled"},
                "uni/tn-shop/ap-store/epg-epg-web/rsbd": {"tnFvBDName": "bd-web"},
                self.dn(7): {"tDn": PORT.format(7), "encap": "vlan-120", "mode": "regular", "instrImedcy": "immediate"},
            }
        )

    @staticmethod
    def dn(port: int, epg: str = "epg-web") -> str:
        """Return the DN of a port assignment."""
        return f"uni/tn-shop/ap-store/epg-{epg}/rspathAtt-[{PORT.format(port)}]"

    @staticmethod
    def _save(record: object) -> object:
        record.validated_save()
        return record

    def draft(self, user: object = None, **changes: object) -> Change:
        """Draft a wizard network."""
        args = {
            "fabric": "east",
            "tenant": "shop",
            "context": "blue",
            "application": "store",
            "segment": "db",
            "vid": 130,
            "domain": "phys",
            "paths": [PORT.format(8)],
            **changes,
        }
        change, findings = draft_change(user or self.admin, recipe="network_segment", recipe_args=args)
        self.assertIsNotNone(change, [item.message for item in findings])
        return change

    def edit(self, record: object, **fields: object) -> Change:
        """Draft an edit to one record."""
        document = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "east"],
            "records": [{"key": record.get_intent_key(), "fields": fields, "refs": {}}],
        }
        change, findings = draft_change(self.admin, document=document)
        self.assertIsNotNone(change, [item.message for item in findings])
        return change

    def deploy(self, change: Change) -> Change:
        """Prepare and deploy."""
        prepare_change(change, transport=self.apic)
        self.assertEqual(change.deploy_notes["blockers"], [])
        return deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)


class ChangeTestCase(ChangeFixture, TestCase):
    """The fixture for tests that do not run a job."""


class DeployTests(ChangeTestCase):  # pylint: disable=too-many-public-methods
    """The fabric and Nautobot after a deployment."""

    def test_network_is_deployed_confirmed_and_recorded_then_undone_exactly(self) -> None:
        before = {dn: dict(values) for dn, values in self.apic.objects.items()}
        change = self.deploy(self.draft())
        self.assertEqual(change.status, "deployed", change.result)
        self.assertEqual(self.apic.objects[self.dn(8, "epg-db")]["encap"], "vlan-130")
        epg = EndpointGroup.objects.get(name="epg-db")
        # The tenant follows the APIC, so new records do too, and discovery keeps track of them.
        self.assertEqual(epg.authority, "discovered")
        self.assertTrue(Ownership.objects.filter(object_uuid=epg.pk, source=self.source).exists())

        undo = self.deploy(draft_undo(self.admin, change))
        self.assertEqual(undo.status, "deployed", undo.result)
        self.assertEqual(self.apic.objects, before)
        self.assertFalse(EndpointGroup.objects.filter(name="epg-db").exists())
        self.assertTrue(EndpointGroup.objects.filter(name="epg-web").exists())
        change.refresh_from_db()
        self.assertEqual(change.status, "undone")

    def test_new_faults_are_reported_with_the_change(self) -> None:
        def _fault(kind: str, text: str, state: str) -> dict:
            return {kind: {"attributes": {"code": "F0467", "descr": text, "severity": "minor", "lc": state}}}

        epg_dn = "uni/tn-shop/ap-store/epg-epg-web"
        old = _fault("faultInst", "was here before", "raised")
        self.apic.faults[epg_dn] = [old]
        self.apic.before_send = lambda: self.apic.faults.update(
            {
                epg_dn: [
                    old,
                    _fault("faultDelegate", "Fault delegate: eth1/9 due to Invalid Path", "soaking"),
                    _fault("faultInst", "BD IDs Not Allocated", "soaking-clearing"),
                ]
            }
        )
        port = {"path": self.ports[2].get_intent_key(), "domain": self.domain.get_intent_key()}
        document = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "east"],
            "records": [
                {
                    "key": ["StaticBinding", self.epg.get_intent_key(), port["path"]],
                    "fields": {"encap_vid": 120},
                    "refs": {"domain": port["domain"]},
                }
            ],
        }
        change = self.deploy(draft_change(self.admin, document=document)[0])
        self.assertEqual(change.status, "deployed", change.result)
        self.assertEqual(change.result["faults"], [{"code": "F0467", "message": "eth1/9 due to Invalid Path"}])

    def test_a_late_result_is_not_mistaken_for_a_failure(self) -> None:
        self.apic.lose_contact = "before"
        change = self.deploy(self.draft())
        self.assertEqual(change.status, "unknown")
        self.apic.lose_contact = ""
        # Checked too early, the answer is still open. Later, what the fabric shows is final.
        self.assertEqual(check_outcome(self.admin, change, transport=self.apic).status, "unknown")
        change.result["sent_at"] = (timezone.now() - timedelta(minutes=10)).isoformat()
        change.save()
        self.assertEqual(check_outcome(self.admin, change, transport=self.apic).status, "failed")

    def test_a_worker_that_was_killed_does_not_block_the_fabric_for_good(self) -> None:
        change = self.draft()
        prepare_change(change, transport=self.apic)
        job = Job.objects.filter(module_name="nautobot_aci_models.jobs").first()
        result = JobResult.objects.create(name="deploy", job_model=job, user=self.admin)
        started = timezone.now().isoformat()
        Change.objects.filter(pk=change.pk).update(
            status="deploying", job_result=result, result={"started_at": started}
        )
        change.refresh_from_db()
        with self.assertRaises(ChangeConflictError):
            check_outcome(self.admin, change, transport=self.apic)
        change.result["started_at"] = (timezone.now() - timedelta(hours=1)).isoformat()
        change.save()
        self.assertEqual(check_outcome(self.admin, change, transport=self.apic).status, "failed")

    def test_later_edits_in_nautobot_survive_a_deployment_and_its_undo(self) -> None:
        change = self.edit(self.bd, arp_flooding=True, description="Web servers")
        BridgeDomain.objects.filter(pk=self.bd.pk).update(ip_learning=False)
        change = self.deploy(change)
        self.bd.refresh_from_db()
        self.assertEqual((self.bd.arp_flooding, self.bd.description, self.bd.ip_learning), (True, "Web servers", False))
        self.deploy(draft_undo(self.admin, change))
        self.bd.refresh_from_db()
        self.assertEqual((self.bd.arp_flooding, self.bd.description), (False, ""))
        self.assertEqual(self.bd.ip_learning, False)

    def test_undo_restores_a_link_to_nautobot_and_a_deleted_record_comes_back_whole(self) -> None:
        vlans = [
            VLAN.objects.create(
                vid=vid, name=f"v{vid}", vlan_group=group, status=Status.objects.get_for_model(VLAN).first()
            )
            for group in [VLANGroup.objects.create(name="shop")]
            for vid in (120, 121)
        ]
        StaticBinding.objects.filter(pk=self.binding.pk).update(vlan=vlans[0], mode="untagged")
        self.apic.objects[self.dn(7)]["mode"] = "untagged"
        CoreAlias.objects.create(fabric=self.fabric, core_model="ipam.vlan", alias="new", target_uuid=vlans[1].pk)
        document = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "east"],
            "records": [
                {
                    "key": self.binding.get_intent_key(),
                    "fields": {"encap_vid": 121},
                    "refs": {"vlan": {"core": "ipam.vlan", "alias": "new"}},
                }
            ],
        }
        change = self.deploy(draft_change(self.admin, document=document)[0])
        self.binding.refresh_from_db()
        self.assertEqual((self.binding.encap_vid, self.binding.vlan), (121, vlans[1]), change.result)
        undo = draft_undo(self.admin, change)
        prepare_change(undo, transport=self.apic)
        undo = deploy_change(self.admin, undo, digest=undo.deploy_digest, transport=self.apic)
        self.binding.refresh_from_db()
        self.assertIsNone(undo.result.get("nautobot_error"))
        self.assertEqual((self.binding.encap_vid, self.binding.vlan), (120, vlans[0]))

        StaticBinding.objects.filter(pk=self.binding.pk).update(vlan=vlans[0])
        self.binding.refresh_from_db()
        change = self.edit(self.binding, mode="native")
        prepare_change(change, transport=self.apic)
        StaticBinding.objects.filter(pk=self.binding.pk).update(authority="local")
        StaticBinding.objects.get(pk=self.binding.pk).delete()
        change = deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        restored = StaticBinding.objects.get(epg=self.epg)
        self.assertEqual((restored.encap_vid, restored.mode, restored.domain), (120, "native", self.domain))
        self.assertEqual(restored.vlan, vlans[0])

    def test_comparing_never_overwrites_a_deployment_that_started_meanwhile(self) -> None:
        change = self.draft()

        def _deployed_elsewhere(dns: list) -> dict:
            Change.objects.filter(pk=change.pk).update(status="deploying")
            return FakeApic.read_objects(self.apic, dns)

        with mock.patch.object(self.apic, "read_objects", _deployed_elsewhere):
            with self.assertRaises(ChangeConflictError):
                prepare_change(change, transport=self.apic)
        self.assertEqual(Change.objects.get(pk=change.pk).status, "deploying")

    def test_edit_of_a_mirrored_record_must_be_deployed_and_touches_nothing_else(self) -> None:
        change = self.edit(self.bd, arp_flooding=True)
        with self.assertRaises(ChangeConflictError) as caught:
            save_design(self.admin, change, digest=change.digest)
        self.assertEqual(caught.exception.code, "DEPLOY_REQUIRED")
        self.apic.objects["uni/tn-shop/BD-bd-web"]["descr"] = "set by hand"
        self.deploy(change)
        live = self.apic.objects["uni/tn-shop/BD-bd-web"]
        self.assertEqual((live["arpFlood"], live["descr"], live["unicastRoute"]), ("yes", "set by hand", "yes"))
        self.bd.refresh_from_db()
        self.assertTrue(self.bd.arp_flooding)

    def test_nothing_is_sent_when_the_fabric_moved_after_review(self) -> None:
        change = self.edit(self.bd, arp_flooding=True)
        prepare_change(change, transport=self.apic)
        self.apic.objects["uni/tn-shop/BD-bd-web"]["arpFlood"] = "yes"
        change = deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual((change.status, self.apic.sent), ("failed", []))
        self.assertIn("Bridge domain bd-web was changed (arpFlood)", change.result["error"])
        self.bd.refresh_from_db()
        self.assertFalse(self.bd.arp_flooding)

    def test_refusal_shows_the_controllers_own_words(self) -> None:
        self.apic.reject = "Validation failed: eth1/5 has more than 1 untagged encap"
        change = self.deploy(self.draft())
        self.assertEqual(change.status, "failed")
        self.assertIn("eth1/5 has more than 1 untagged encap", change.result["error"])
        self.assertFalse(EndpointGroup.objects.filter(name="epg-db").exists())
        # Nothing was sent, so the same change can be tried again once the cause is fixed.
        self.apic.reject = ""
        self.assertEqual(self.deploy(change).status, "deployed")

    def test_overlapping_gateway_is_caught_before_anything_is_sent(self) -> None:
        self._save(GatewaySubnet(bridge_domain=self.bd, address_with_mask="192.0.2.1/24"))
        change = self.draft(gateway_mode="aci", gateways=["192.0.2.129/25"])
        prepare_change(change, transport=self.apic)
        self.assertIn("overlaps 192.0.2.0/24 on bridge domain bd-web", change.deploy_notes["blockers"][0])

    def test_vlan_of_another_epg_on_the_port_is_caught_before_anything_is_sent(self) -> None:
        change = self.draft(vid=120, paths=[PORT.format(7)])
        prepare_change(change, transport=self.apic)
        self.assertIn(
            "VLAN 120 on leaf 101 port 1/7 is wanted for EPG epg-db, but EPG epg-web",
            change.deploy_notes["blockers"][0],
        )
        # A port may carry both networks on different VLANs.
        change = self.draft(vid=130, paths=[PORT.format(7)])
        self.assertEqual(self.deploy(change).status, "deployed")

    def test_lost_contact_is_resolved_by_reading_back(self) -> None:
        for lost, expected, vid in (("after", "deployed", 140), ("before", "unknown", 141)):
            with self.subTest(lost=lost):
                self.apic.lose_contact = lost
                change = self.deploy(self.draft(segment=f"db-{lost}", vid=vid))
                self.assertEqual(change.status, expected)
                self.assertEqual(EndpointGroup.objects.filter(name=f"epg-db-{lost}").exists(), lost == "after")

    def test_unknown_outcome_can_be_checked_later(self) -> None:
        change = self.draft()
        prepare_change(change, transport=self.apic)

        def _cut() -> None:
            self.apic.unreadable = True

        self.apic.before_send, self.apic.lose_contact = _cut, "after"
        change = deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual(change.status, "unknown")
        self.assertFalse(EndpointGroup.objects.filter(name="epg-db").exists())
        self.apic.unreadable = False
        self.assertEqual(check_outcome(self.admin, change, transport=self.apic).status, "deployed")
        self.assertTrue(EndpointGroup.objects.filter(name="epg-db").exists())

    def test_saved_design_can_be_deployed_later_and_survives_an_undo(self) -> None:
        set_control(self.admin, self.tenant, in_nautobot=True)
        saved = self.draft()
        save_design(self.admin, saved, digest=saved.digest)
        change = self.deploy(self.draft())
        self.assertEqual(change.status, "deployed", change.result)
        self.assertEqual(EndpointGroup.objects.get(name="epg-db").authority, "local")
        self.deploy(draft_undo(self.admin, change))
        self.assertNotIn("uni/tn-shop/ap-store/epg-epg-db", self.apic.objects)
        self.assertTrue(EndpointGroup.objects.filter(name="epg-db").exists())

    def test_undo_refuses_when_somebody_built_on_the_change(self) -> None:
        change = self.deploy(self.draft())
        self.apic.objects[self.dn(9, "epg-db")] = {"tDn": PORT.format(9), "encap": "vlan-130"}
        undo = prepare_change(draft_undo(self.admin, change), transport=self.apic)
        self.assertIn("It was added later, so this can't be undone.", undo.deploy_notes["blockers"][0])

    def test_change_cannot_be_deployed_twice_or_with_another_digest(self) -> None:
        change = self.draft()
        prepare_change(change, transport=self.apic)
        with self.assertRaises(ChangeConflictError):
            deploy_change(self.admin, change, digest="0" * 64, transport=self.apic)
        deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        with self.assertRaises(ChangeConflictError):
            deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual(len(self.apic.sent), 1)

    def test_only_one_deployment_per_fabric_runs_at_a_time(self) -> None:
        change = self.draft()
        prepare_change(change, transport=self.apic)
        Change.objects.filter(pk=self.draft(segment="x", vid=150).pk).update(status="deploying")
        with self.assertRaises(ChangeConflictError) as caught:
            deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual(caught.exception.code, "FABRIC_BUSY")

    def test_every_switch_must_be_on(self) -> None:
        change = self.draft()
        prepare_change(change, transport=self.apic)
        reader = User.objects.create_user(username="aci_reader", password="pass")
        set_setting("deploy_enabled", False)
        with self.assertRaisesRegex(ChangePermissionError, "turned off"):
            deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        set_setting("deploy_enabled", True)
        with self.assertRaisesRegex(ChangePermissionError, "permission to deploy"):
            deploy_change(reader, change, digest=change.deploy_digest, transport=self.apic)
        Source.objects.update(deploy_integration=None)
        with self.assertRaisesRegex(ChangePermissionError, "read-only"):
            deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual(self.apic.sent, [])

    def test_deploy_permission_can_be_limited_to_a_fabric(self) -> None:
        user = User.objects.create_user(username="aci_west_only", password="pass")
        permission = ObjectPermission.objects.get(name="ACI Models - Deployer")
        permission.constraints = {"fabric__key": "west"}
        permission.save()
        permission.users.add(user)
        change = self.draft()
        self.assertIn("permission to deploy", deployer.deploy_obstacle(user, change))
        permission.constraints = {"fabric__key": "east"}
        permission.save()
        self.assertIn("permission to add", deployer.deploy_obstacle(User.objects.get(pk=user.pk), change))

    def test_operators_can_undo_what_they_deployed_but_not_delete_other_records(self) -> None:
        user = User.objects.create_user(username="aci_operator", password="pass")
        for name in ("ACI Models - Operator (Read/Write)", "ACI Models - Deployer"):
            ObjectPermission.objects.get(name=name).users.add(user)
        change = self.draft(user)
        prepare_change(change, transport=self.apic)
        # Seeing your own changes takes no extra permission, in the list or on their page.
        self.client.force_login(user)
        self.assertContains(self.client.get(change.get_absolute_url()), "Deploy now")
        listed = self.client.get(reverse("plugins:nautobot_aci_models:change_list"), headers={"HX-Request": "true"})
        self.assertContains(listed, change.get_absolute_url())
        change = deploy_change(user, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual(change.status, "deployed", change.result)
        undo = draft_undo(user, change)
        prepare_change(undo, transport=self.apic)
        undo = deploy_change(user, undo, digest=undo.deploy_digest, transport=self.apic)
        self.assertEqual((undo.status, undo.result.get("nautobot_error")), ("deployed", None))
        self.assertFalse(EndpointGroup.objects.filter(name="epg-db").exists())

        retirement = draft_retirement(user, plan_retirement(user, self.app))
        self.assertIn("permission to delete", deployer.deploy_obstacle(user, retirement))


class ApprovalTests(ChangeTestCase):
    """Nautobot's own job approval guards deployments when it is turned on."""

    def setUp(self) -> None:
        super().setUp()
        refresh_job_model_from_job_class(Job, AciDeployChangeJob)
        Job.objects.filter(job_class_name="AciDeployChangeJob").update(enabled=True)
        set_setting("require_approval", True)
        self.definition = ApprovalWorkflowDefinition.objects.get(name=DEFINITION_NAME)

    def _request(self) -> Change:
        change = self.draft()
        prepare_change(change, transport=self.apic)
        return request_deployment(self.admin, change, digest=change.deploy_digest)

    def _answer(self, change: Change, user: object, state: str) -> None:
        stage = change.scheduled_job.associated_approval_workflows.get().approval_workflow_stages.get()
        ApprovalWorkflowStageResponse.objects.create(approval_workflow_stage=stage, user=user, state=state)
        change.refresh_from_db()

    def test_setting_builds_a_definition_and_never_overwrites_edits(self) -> None:
        stage = self.definition.approval_workflow_stage_definitions.get()
        self.assertEqual((stage.approver_group.name, stage.min_approvers), (APPROVER_GROUP, 1))
        page = self.client.get(reverse("plugins:nautobot_aci_models:settings"))
        self.assertContains(page, "Nobody can approve changes yet.")
        self.assertContains(page, self.definition.get_absolute_url())
        stage.min_approvers = 2
        stage.approver_group = Group.objects.create(name="Network leads")
        stage.validated_save()
        set_setting("require_approval", False)
        change = self.draft()
        prepare_change(change, transport=self.apic)
        with mock.patch.object(JobResult, "enqueue_job", return_value=None):
            self.assertEqual(request_deployment(self.admin, change, digest=change.deploy_digest).status, "scheduled")
        set_setting("require_approval", True)
        stage.refresh_from_db()
        self.assertEqual((stage.approver_group.name, stage.min_approvers), ("Network leads", 2))
        self.assertEqual(self._request().status, "awaiting_approval")

    def test_approval_from_somebody_else_lets_the_job_run(self) -> None:
        change = self._request()
        self.assertEqual(change.status, "awaiting_approval")
        job_result = JobResult(scheduled_job=change.scheduled_job)
        self.assertIn("was not approved", approval_obstacle(change, job_result))
        self.assertIn("was not approved", approval_obstacle(change, JobResult()))
        approver = User.objects.create_user(username="aci_approver", password="pass")
        self._answer(change, approver, ApprovalWorkflowStateChoices.APPROVED)
        self.assertEqual(change.status, "scheduled")
        self.assertEqual(approval_obstacle(change, JobResult(scheduled_job=change.scheduled_job)), "")

    def test_chosen_group_can_answer_in_the_ui_but_sees_no_other_approvals(self) -> None:
        group = Group.objects.create(name="Network leads")
        stage = self.definition.approval_workflow_stage_definitions.get()
        stage.approver_group = group
        stage.validated_save()
        change = self._request()
        approver = User.objects.create_user(username="aci_lead", password="pass")
        approver.groups.add(group)
        self.client.force_login(approver)
        workflow = change.scheduled_job.associated_approval_workflows.get()
        # Being asked is enough to read this change, but not any other.
        self.assertContains(self.client.get(change.get_absolute_url()), workflow.get_absolute_url())
        self.assertEqual(self.client.get(self.draft(vid=133).get_absolute_url()).status_code, 404)
        self.assertContains(self.client.get(workflow.get_absolute_url()), change.get_absolute_url())
        url = reverse("extras:approvalworkflowstage_approve", args=(workflow.approval_workflow_stages.get().pk,))
        self.client.post(url, {"comments": "Looks right"})
        change.refresh_from_db()
        self.assertEqual(change.status, "scheduled")
        self.assertFalse(ScheduledJob.objects.restrict(approver, "view").exclude(pk=change.scheduled_job_id).exists())

    def test_own_approval_does_not_count(self) -> None:
        change = self._request()
        self._answer(change, self.admin, ApprovalWorkflowStateChoices.APPROVED)
        self.assertIn("Somebody other than", approval_obstacle(change, JobResult(scheduled_job=change.scheduled_job)))

    def test_own_approval_does_not_fill_one_of_two_places(self) -> None:
        stage = self.definition.approval_workflow_stage_definitions.get()
        stage.min_approvers = 2
        stage.validated_save()
        change = self._request()
        self._answer(change, self.admin, ApprovalWorkflowStateChoices.APPROVED)
        colleague = User.objects.create_user(username="aci_colleague", password="pass")
        self._answer(change, colleague, ApprovalWorkflowStateChoices.APPROVED)
        self.assertEqual(change.status, "scheduled")
        self.assertIn("2 approvals", approval_obstacle(change, JobResult(scheduled_job=change.scheduled_job)))

    def test_denied_and_withdrawn_changes_can_be_used_again(self) -> None:
        change = self._request()
        approver = User.objects.create_user(username="aci_denier", password="pass")
        self._answer(change, approver, ApprovalWorkflowStateChoices.DENIED)
        self.assertEqual(change.status, "denied")
        change = request_deployment(self.admin, change, digest=change.deploy_digest)
        self.assertEqual(withdraw_request(self.admin, change).status, "canceled")
        self.assertTrue(change.is_editable)

    def test_missing_definition_blocks_deployments_instead_of_skipping_approval(self) -> None:
        self.definition.delete()
        with self.assertRaises(ChangeConflictError) as caught:
            self._request()
        self.assertEqual(caught.exception.code, "APPROVAL_NOT_CONFIGURED")

    def test_scheduled_deployment_keeps_its_time(self) -> None:
        set_setting("require_approval", False)
        change = self.draft()
        prepare_change(change, transport=self.apic)
        start = timezone.now() + timedelta(hours=6)
        change = request_deployment(self.admin, change, digest=change.deploy_digest, start_time=start)
        self.assertEqual((change.status, change.scheduled_job.start_time), ("scheduled", start))


class ApiFixture(ChangeFixture):
    """The fixture, reached through the REST API and the Job."""

    def setUp(self) -> None:
        super().setUp()
        for target in ("build_source_transport", "build_deploy_transport"):
            patcher = mock.patch.object(deployer, target, return_value=self.apic)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.url = "/api/plugins/nautobot-aci-models/changes/"

    def call(self, change: Change, step: str, **data: object) -> object:
        """Run one step through the REST API."""
        return self.client.post(f"{self.url}{change.pk}/{step}/", data, content_type="application/json")


class DeployJobTests(ApiFixture, TransactionTestCase):
    """Deploy through the Job. Nautobot cannot write job logs inside the transaction a TestCase holds open."""

    serialized_rollback = True

    def test_change_is_prepared_queued_deployed_by_the_job_and_undone(self) -> None:
        refresh_job_model_from_job_class(Job, AciDeployChangeJob)
        job = Job.objects.get(job_class_name="AciDeployChangeJob")
        job.enabled = True
        job.validated_save()
        change = self.draft()
        prepared = self.call(change, "prepare").json()
        self.assertEqual(prepared["blockers"], [])
        # Celery runs the job as soon as the transaction ends, with the arguments a worker would receive.
        with override_settings(CELERY_TASK_ALWAYS_EAGER=True):
            response = self.call(change, "deploy", digest=prepared["deploy_digest"])
        self.assertEqual((response.status_code, response.json()["status"]), (200, "scheduled"), response.content)
        change.refresh_from_db()
        self.assertEqual(change.status, "deployed", change.result)
        self.assertIsNotNone(change.job_result)
        undo = self.call(change, "undo")
        self.assertEqual((undo.status_code, undo.json()["status"]), (200, "draft"), undo.content)

    def test_job_refuses_what_was_canceled_or_replaced(self) -> None:
        refresh_job_model_from_job_class(Job, AciDeployChangeJob)
        job = Job.objects.get(job_class_name="AciDeployChangeJob")
        job.enabled = True
        job.validated_save()
        change = self.draft()
        prepare_change(change, transport=self.apic)
        queue = mock.patch.object(JobResult, "enqueue_job", autospec=True, return_value=None)
        with queue:
            change = request_deployment(self.admin, change, digest=change.deploy_digest)
        self.assertEqual(withdraw_request(self.admin, change).status, "canceled")
        arguments = {"change": change.pk, "digest": change.deploy_digest}
        # Canceled while the job was already waiting for its turn.
        with self.assertRaises(ChangeConflictError):
            deploy_change(
                self.admin,
                change,
                digest=change.deploy_digest,
                transport=self.apic,
                job_result=JobResult(user=self.admin),
            )
        self.assertEqual(self.run_job(job, arguments).status, "FAILURE")
        change.refresh_from_db()
        self.assertEqual(change.status, "canceled")
        leftover = JobResult.objects.create(name="old", job_model=job, user=self.admin)
        Change.objects.filter(pk=change.pk).update(job_result=leftover)
        later = timezone.now() + timedelta(days=2)
        change = request_deployment(self.admin, change, digest=change.deploy_digest, start_time=later)
        # The first job is still in the queue. It must not run the request that was made for later.
        with self.assertRaises(ChangeConflictError):
            deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic, job_result=leftover)
        # Refusing the old job leaves the new request alone, with and without approval.
        for name in (False, True):
            set_setting("require_approval", name)
            self.assertEqual(self.run_job(job, arguments).status, "FAILURE")
            change.refresh_from_db()
            self.assertEqual(change.status, "scheduled")
        set_setting("require_approval", False)
        withdraw_request(self.admin, change)
        change.refresh_from_db()
        with queue:
            request_deployment(self.admin, change, digest=change.deploy_digest)
        self.assertEqual(self.run_job(job, {**arguments, "digest": "0" * 64}).status, "FAILURE")
        change.refresh_from_db()
        self.assertEqual((change.status, self.apic.sent), ("failed", []))
        self.assertIn("not the version that was reviewed", change.result["error"])

    def run_job(self, job: Job, arguments: dict[str, object]) -> JobResult:
        """Run the deployment job the way a worker does."""
        return run_job_for_testing(job, self.admin.username, **job_arguments(run_job_for_testing, arguments))


class ApiTests(ApiFixture, ChangeTestCase):
    """The same steps through the REST API."""

    def test_steps_report_why_they_were_refused(self) -> None:
        change = self.draft()
        self.assertEqual(self.call(change, "undo").status_code, 409)
        self.assertEqual(self.call(change, "deploy", digest="0" * 64).status_code, 409)
        self.apic.unreadable = True
        self.assertEqual(self.call(change, "prepare").status_code, 502)
        other = User.objects.create_user(username="aci_nobody", password="pass")
        self.client.force_login(other)
        self.assertEqual(self.call(change, "prepare").status_code, 404)


class ImpactAndPageTests(ChangeTestCase):
    """What people read before they decide."""

    def test_impact_counts_everything_but_names_only_visible_records(self) -> None:
        impact = impact_of_record(self.admin, self.bd)
        self.assertEqual((impact.epg_total, impact.port_total, impact.hidden_epgs), (1, 1, 0))
        self.assertEqual(impact.headline, "Used by 1 EPG and 1 port.")
        stranger = User.objects.create_user(username="aci_stranger", password="pass")
        impact = impact_of_record(stranger, self.bd)
        self.assertEqual((impact.epgs, impact.ports, impact.hidden_epgs), ([], [], 1))

        new = impact_of_change(self.admin, self.draft())
        self.assertIn("Only adds new configuration", new.headline)

    def test_risks_name_lost_gateways_and_one_sided_contracts(self) -> None:
        self._save(GatewaySubnet(bridge_domain=self.bd, address_with_mask="192.0.2.1/24"))
        change = self.edit(self.bd, unicast_routing=False)
        self.assertIn("ACI stops routing", impact_of_change(self.admin, change).risks[0])
        contract = self._save(Contract(tenant=self.tenant, name="web"))
        binding = self._save(ContractBinding(epg=self.epg, role="provide", contract=contract))
        change.operations = [{"op": "delete", "key": binding.get_intent_key(), "before": {}, "after": None}]
        self.assertIn("left without a provider", impact_of_change(self.admin, change).risks[0])

    def test_pages_offer_the_right_next_step(self) -> None:
        change = self.edit(self.bd, arp_flooding=True)
        page = self.client.get(change.get_absolute_url())
        self.assertContains(page, "Compare with the fabric")
        self.assertNotContains(page, "Deploy now")
        self.assertNotContains(page, "Save in Nautobot only")
        step = reverse("plugins:nautobot_aci_models:change_step", kwargs={"pk": change.pk, "step": "prepare"})
        with mock.patch.object(deployer, "build_source_transport", return_value=self.apic):
            page = self.client.post(step, follow=True)
        self.assertContains(page, "Deploy now")
        self.assertContains(page, "arpFlood")
        ticket = render_ticket(self.admin, Change.objects.get(pk=change.pk))
        for text in ("## Impact", "Affects 1 EPG and 1 port.", "no -> yes", "## Rollback"):
            self.assertIn(text, ticket)

    def test_record_pages_link_to_impact_history_and_control(self) -> None:
        FabricEvent.objects.create(
            source=self.source,
            occurred_at=timezone.now(),
            action="modified",
            summary="Port 1/7 moved to VLAN 121 in EPG epg-web.",
            person="dana",
            external_key=self.dn(7),
            external_key_digest="0" * 64,
            origin="audit",
        )
        page = self.client.get(self.epg.get_absolute_url())
        self.assertContains(page, "Port 1/7 moved to VLAN 121")
        self.assertContains(page, reverse("plugins:nautobot_aci_models:impact", args=("endpointgroup", self.epg.pk)))
        self.assertContains(self.client.get(self.tenant.get_absolute_url()), "Who Is In Charge")
        self.assertNotContains(self.client.get(self.vrf.get_absolute_url()), "Port 1/7 moved")
        self.assertContains(self.client.get(reverse("plugins:nautobot_aci_models:overview")), "moved to VLAN 121")

    def test_other_peoples_drafts_are_private(self) -> None:
        change = self.draft()
        self.client.force_login(User.objects.create_user(username="aci_nosy", password="pass"))
        for name in ("change_ticket", "change_details"):
            url = reverse(f"plugins:nautobot_aci_models:{name}", kwargs={"pk": change.pk})
            self.assertEqual(self.client.get(url).status_code, 404)
        step = reverse("plugins:nautobot_aci_models:change_step", kwargs={"pk": change.pk, "step": "prepare"})
        self.assertEqual(self.client.post(step).status_code, 404)

    def test_changes_of_hidden_fabrics_stay_hidden_whatever_the_permission(self) -> None:
        user = User.objects.create_user(username="aci_blind", password="pass")
        ObjectPermission.objects.get(name="ACI Models - Deployer").users.add(user)
        change = self.draft()
        self.client.force_login(user)
        self.assertEqual(self.client.get(change.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.get("/api/plugins/nautobot-aci-models/changes/").json()["count"], 0)

    def test_control_moves_the_whole_tenant(self) -> None:
        url = reverse("plugins:nautobot_aci_models:tenant_control", kwargs={"pk": self.tenant.pk})
        self.client.post(url, {"in_charge": "nautobot"})
        for record in (self.tenant, self.bd, self.epg, self.binding):
            record.refresh_from_db()
            self.assertEqual(record.authority, "local")
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.authority, "local")
        self.client.post(url, {"in_charge": "apic"})
        self.binding.refresh_from_db()
        self.assertEqual(self.binding.authority, "discovered")

    def test_records_owned_by_an_orchestrator_are_blocked(self) -> None:
        change = self.edit(self.bd, arp_flooding=True)
        with mock.patch.object(deployer, "Realization") as realization:
            found = realization.objects.filter.return_value.values_list.return_value.distinct
            found.return_value = [self.bd.canonical_key]
            prepare_change(change, transport=self.apic)
        self.assertIn("managed by an orchestrator", change.deploy_notes["blockers"][0])
