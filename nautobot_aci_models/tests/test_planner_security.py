"""Object permissions, digest integrity, merge semantics and recipe behavior of review plans."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Status
from nautobot.ipam.models import VRF, Namespace
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.models import (
    AccessPath,
    AciTenant,
    BridgeDomain,
    Change,
    Context,
    CoreAlias,
    Domain,
    Fabric,
    FabricNode,
    Orchestrator,
    Pod,
    Site,
)
from nautobot_aci_models.services.exporter import export_intent_document
from nautobot_aci_models.services.planner import ChangeConflictError, ChangePermissionError, draft_change, save_design

User = get_user_model()


def intent(root: list, *records: tuple) -> dict:
    """Build an intent document from ``(key, fields, refs)`` tuples."""
    return {
        "schema": "nautobot-aci/intent/v1",
        "root": root,
        "records": [{"key": key, "fields": fields, "refs": refs} for key, fields, refs in records],
    }


class PlannerTestCase(TestCase):
    """Two fabrics, with a tenant, VRF and bridge domain on the first."""

    def setUp(self) -> None:
        super().setUp()
        self.planned = Status.objects.get(name="Planned")
        self.admin = User.objects.create_superuser(username="plan_admin", email="p@example.com", password="pass")
        self.east = self._fabric("east")
        self.west = self._fabric("west")
        self.tenant = AciTenant(fabric=self.east, name="shop")
        self.tenant.validated_save()
        self.vrf_context = Context(
            tenant=self.tenant, name="blue", enforcement="unenforced", preferred_group_enabled=True
        )
        self.vrf_context.validated_save()
        self.bd = BridgeDomain(tenant=self.tenant, name="bd-web", context=self.vrf_context, mac="00:22:bd:00:00:01")
        self.bd.validated_save()

    def _fabric(self, key: str) -> Fabric:
        fabric = Fabric(
            key=key, display_name=key.title(), raw_release="6.1(1f)", cluster_kind="physical", status=self.planned
        )
        fabric.validated_save()
        return fabric

    def _user(self, name: str, *grants: tuple) -> object:
        user = User.objects.create_user(username=name, password="pass")
        for index, (model, actions, constraints) in enumerate(grants):
            perm = ObjectPermission.objects.create(name=f"{name}-{index}", actions=actions, constraints=constraints)
            perm.object_types.add(ContentType.objects.get_for_model(model))
            perm.users.add(user)
        return user

    def _rename(self, fabric: Fabric, name: str) -> dict:
        return intent(["Fabric", fabric.key], (["Fabric", fabric.key], {"display_name": name}, {}))


class PlanPermissionTests(PlannerTestCase):
    """Constraints on ObjectPermissions apply to every record in a change."""

    def test_preview_hides_records_the_user_cannot_view(self) -> None:
        user = self._user("east_only", (Fabric, ["view", "change"], {"key": "east"}))
        change, findings = draft_change(user, document=self._rename(self.west, "Mine"))
        self.assertIsNone(change)
        self.assertNotIn("West", str([f.to_dict() for f in findings]))

    def test_change_outside_constraints_is_blocked(self) -> None:
        user = self._user("viewer", (Fabric, ["view"], None), (Fabric, ["change"], {"key": "east"}))
        change, _ = draft_change(user, document=self._rename(self.west, "Mine"))
        self.assertEqual(change.counts["blocked"], 1)
        with self.assertRaises(ChangeConflictError):
            save_design(user, change, digest=change.digest)
        change, _ = draft_change(user, document=self._rename(self.east, "Mine"))
        save_design(user, change, digest=change.digest)
        self.east.refresh_from_db()
        self.assertEqual(self.east.display_name, "Mine")

    def test_permission_narrowed_after_preview_is_enforced_at_commit(self) -> None:
        user = self._user("narrowed", (Fabric, ["view", "change"], None))
        change, _ = draft_change(user, document=self._rename(self.west, "Mine"))
        ObjectPermission.objects.filter(name="narrowed-0").update(constraints={"key": "east"})
        user = User.objects.get(pk=user.pk)
        with self.assertRaises(ChangePermissionError):
            save_design(user, change, digest=change.digest)
        self.west.refresh_from_db()
        self.assertEqual(self.west.display_name, "West")

    def test_edit_cannot_move_a_record_into_the_users_scope(self) -> None:
        user = self._user("grabber", (Fabric, ["view", "change"], None))
        change, _ = draft_change(user, document=self._rename(self.west, "Mine"))
        # Only the edited record would match, so checking after the save is not enough.
        ObjectPermission.objects.filter(name="grabber-0").update(constraints={"display_name": "Mine"})
        ObjectPermission.objects.create(name="grabber-view", actions=["view"]).users.add(user)
        ObjectPermission.objects.get(name="grabber-view").object_types.add(ContentType.objects.get_for_model(Fabric))
        with self.assertRaises(ChangePermissionError):
            save_design(User.objects.get(pk=user.pk), change, digest=change.digest)

    def test_create_outside_add_constraints_rolls_back_the_whole_plan(self) -> None:
        user = self._user(
            "creator", (Fabric, ["view"], None), (AciTenant, ["view"], None), (AciTenant, ["add"], {"name": "ok"})
        )
        root = ["Fabric", "east"]
        document = intent(root, (["AciTenant", root, "ok"], {}, {}), (["AciTenant", root, "zz-denied"], {}, {}))
        change, _ = draft_change(user, document=document)
        with self.assertRaises(ChangePermissionError):
            save_design(user, change, digest=change.digest)
        self.assertFalse(AciTenant.objects.filter(name__in=["ok", "zz-denied"]).exists())

    def test_hidden_dependency_cannot_be_referenced(self) -> None:
        user = self._user(
            "no_vrf_view", (Fabric, ["view"], None), (AciTenant, ["view"], None), (BridgeDomain, ["view", "add"], None)
        )
        key = ["BridgeDomain", self.tenant.get_intent_key(), "bd-new"]
        document = intent(["Fabric", "east"], (key, {}, {"context": self.vrf_context.get_intent_key()}))
        change, findings = draft_change(user, document=document)
        self.assertIsNone(change)
        self.assertIn("MISSING_REFERENCE", [f.code for f in findings])

    def test_record_from_another_root_is_rejected(self) -> None:
        document = intent(["Fabric", "east"], (["AciTenant", ["Fabric", "west"], "x"], {}, {}))
        change, findings = draft_change(self.admin, document=document)
        self.assertIsNone(change)
        self.assertIn("CROSS_SCOPE", [f.code for f in findings])


class PlanIntegrityTests(PlannerTestCase):
    """The digest covers exactly what was reviewed."""

    def test_operations_changed_after_review_are_rejected(self) -> None:
        change, _ = draft_change(self.admin, document=self._rename(self.east, "Reviewed"))
        change.operations[0]["after"]["fields"]["display_name"] = "Tampered"
        change.save()
        with self.assertRaises(ChangeConflictError) as caught:
            save_design(self.admin, Change.objects.get(pk=change.pk), digest=change.digest)
        self.assertEqual(caught.exception.code, "CHANGE_ALTERED")

    def test_wrong_digest_and_failed_record_leave_nothing_behind(self) -> None:
        root = ["Fabric", "east"]
        filter_key = ["Filter", ["AciTenant", root, "new"], "flt"]
        document = intent(
            root,
            (["AciTenant", root, "new"], {}, {}),
            (filter_key, {}, {}),
            (["FilterEntry", filter_key, "e"], {"ip_protocol": "icmp", "dst_port_from": 1}, {}),
        )
        change, _ = draft_change(self.admin, document=document)
        with self.assertRaises(ChangeConflictError):
            save_design(self.admin, change, digest="0" * 64)
        with self.assertRaises(ValidationError):
            save_design(self.admin, change, digest=change.digest)
        self.assertFalse(AciTenant.objects.filter(name="new").exists())
        change.refresh_from_db()
        self.assertEqual(change.status, "failed")

    def test_invalid_choice_is_reported_by_preview(self) -> None:
        document = intent(["Fabric", "east"], (["Fabric", "east"], {"cluster_kind": "bogus"}, {}))
        change, findings = draft_change(self.admin, document=document)
        self.assertIsNone(change)
        self.assertEqual(findings[0].field_name, "cluster_kind")


class PlanMergeTests(PlannerTestCase):
    """Nulls clear values and core links survive import."""

    def _commit(self, document: dict) -> Change:
        change, findings = draft_change(self.admin, document=document)
        self.assertIsNotNone(change, [f.message for f in findings])
        return save_design(self.admin, change, digest=change.digest)

    def test_null_clears_field_once(self) -> None:
        document = intent(["Fabric", "east"], (self.bd.get_intent_key(), {"mac": None}, {}))
        self._commit(document)
        self.bd.refresh_from_db()
        self.assertEqual(self.bd.mac, "")
        change, _ = draft_change(self.admin, document=document)
        self.assertEqual(change.counts["noop"], 1)

    def test_core_reference_resolves_round_trips_and_clears(self) -> None:
        namespace, _ = Namespace.objects.get_or_create(name="aci-east-shop-blue")
        vrf = VRF.objects.create(name="blue", namespace=namespace)
        link = {"core": "ipam.vrf", "alias": "blue-vrf"}
        document = intent(["Fabric", "east"], (self.vrf_context.get_intent_key(), {}, {"vrf": link}))

        change, findings = draft_change(self.admin, document=document)
        self.assertEqual(change.counts["blocked"], 1)
        self.assertIn("UNRESOLVED_ALIAS", [f.code for f in findings])

        CoreAlias(fabric=self.east, core_model="ipam.vrf", alias="blue-vrf", target_uuid=vrf.pk).validated_save()
        self._commit(document)
        self.vrf_context.refresh_from_db()
        self.assertEqual(self.vrf_context.vrf, vrf)

        exported, _ = export_intent_document(self.admin, self.east)
        change, _ = draft_change(self.admin, document=exported)
        self.assertEqual(change.counts["noop"], len(exported["records"]))

        self._commit(intent(["Fabric", "east"], (self.vrf_context.get_intent_key(), {}, {"vrf": None})))
        self.vrf_context.refresh_from_db()
        self.assertIsNone(self.vrf_context.vrf)

    def test_remapped_alias_invalidates_reviewed_plan(self) -> None:
        namespace, _ = Namespace.objects.get_or_create(name="aci-east-shop-blue")
        first, second = (VRF.objects.create(name=name, namespace=namespace) for name in ("one", "two"))
        alias = CoreAlias(fabric=self.east, core_model="ipam.vrf", alias="v", target_uuid=first.pk)
        alias.validated_save()
        link = {"core": "ipam.vrf", "alias": "v"}
        change, _ = draft_change(
            self.admin,
            document=intent(["Fabric", "east"], (self.vrf_context.get_intent_key(), {}, {"vrf": link})),
        )
        alias.target_uuid = second.pk
        alias.validated_save()
        with self.assertRaises(ChangeConflictError):
            save_design(self.admin, change, digest=change.digest)

    def test_exported_orchestrator_with_fabric_links_can_be_imported(self) -> None:
        orchestrator = Orchestrator(key="ndo", display_name="NDO", status=self.planned)
        orchestrator.validated_save()
        Site(orchestrator=orchestrator, key="site-east", display_name="East", fabric=self.east).validated_save()
        exported, findings = export_intent_document(self.admin, orchestrator)
        self.assertIsNotNone(exported, findings)
        self.assertIn(["Fabric", "east"], [r["refs"].get("fabric") for r in exported["records"]])
        change, findings = draft_change(self.admin, document=exported)
        self.assertIsNotNone(change, [f.message for f in findings])
        self.assertEqual(change.counts["noop"], len(exported["records"]))


class RecipeTests(PlannerTestCase):
    """Recipes shape new records and leave reused ones alone."""

    def setUp(self) -> None:
        super().setUp()
        pod = Pod(fabric=self.east, number=1, name="Pod 1")
        pod.validated_save()
        node = FabricNode(fabric=self.east, pod=pod, node_id=101, name="leaf-101", role="leaf")
        node.validated_save()
        Domain(fabric=self.east, kind="physical", provider="", name="phys").validated_save()
        AccessPath(fabric=self.east, pod=pod, node=node, kind="port", module=1, port=7).validated_save()
        self.args = {
            "fabric": "east",
            "tenant": "shop",
            "context": "blue",
            "application": "store",
            "segment": "db",
            "vid": 120,
            "domain": "phys",
            "paths": ["topology/pod-1/paths-101/pathep-[eth1/7]"],
        }

    def _operations(self, **changes: object) -> dict:
        change, findings = draft_change(self.admin, recipe="network_segment", recipe_args={**self.args, **changes})
        self.assertIsNotNone(change, [f.message for f in findings])
        return {op["target"]: op for op in change.operations}

    def test_existing_vrf_keeps_its_policy(self) -> None:
        operations = self._operations()
        self.assertEqual(operations["Context"]["op"], "noop")
        self.assertEqual(operations["BridgeDomain"]["op"], "create")

    def test_existing_bridge_domain_changes_only_when_asked(self) -> None:
        self.assertEqual(self._operations(segment="web")["BridgeDomain"]["op"], "noop")
        self.bd.unicast_routing = False
        self.bd.validated_save()
        operation = self._operations(segment="web", gateway_mode="aci", gateways=["192.0.2.1/24"])["BridgeDomain"]
        changed = {k for k, v in operation["after"]["fields"].items() if operation["before"]["fields"].get(k) != v}
        self.assertEqual(changed, {"unicast_routing"})

    def test_name_collision_with_different_parent_is_blocked(self) -> None:
        other = Context(tenant=self.tenant, name="red")
        other.validated_save()
        self.assertEqual(self._operations(segment="web", context="red")["BridgeDomain"]["op"], "blocked")

    def test_malformed_arguments_become_findings(self) -> None:
        for recipe, args in (
            ("application_tiers", {**self.args, "tiers": [{"name": "web"}]}),
            ("application_tiers", {**self.args, "tiers": ["web"]}),
            ("segment_to_esg", {**self.args, "esgs": [{"name": "e", "selectors": [{"kind": "epg"}]}]}),
            ("network_segment", ["not", "an", "object"]),
        ):
            with self.subTest(recipe=recipe, args=args):
                change, findings = draft_change(self.admin, recipe=recipe, recipe_args=args)
                self.assertIsNone(change)
                self.assertEqual(findings[0].code, "INVALID_RECORD")
