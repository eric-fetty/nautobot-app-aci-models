"""Populating Nautobot from a fabric that uses every imported setting: saving, upgrading and permissions."""

from __future__ import annotations

from importlib import import_module
from typing import Any
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from nautobot.apps.testing import TestCase
from nautobot.extras.models import ObjectChange, ObjectMetadata
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.adapters.apic_deploy import record_objects
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    AaepBinding,
    AccessPath,
    AciTenant,
    BridgeDomain,
    Context,
    EndpointGroup,
    FabricEvent,
    FabricNode,
    Finding,
    L3Out,
    Ownership,
    PolicyGroup,
    RelayPolicy,
    RouteProfile,
    StaticBinding,
)
from nautobot_aci_models.services.exporter import serialize_model_instance
from nautobot_aci_models.services.population import PopulationError, populate_from_run
from nautobot_aci_models.services.reconciliation import collect_source_snapshot
from nautobot_aci_models.tests.full_apic import SHOP, full_snapshot
from nautobot_aci_models.tests.test_population import EPG, PopulationFixture, User, mo


class CoverageTestCase(PopulationFixture, TestCase):
    """A source that reads the fabric with every setting in use."""

    def setUp(self) -> None:
        super().setUp()
        self.objects = full_snapshot()

    def without(self, *class_names: str) -> None:
        """Remove every object of some classes from the controller."""
        self.objects = {
            dataset: [entry for entry in entries if not set(class_names) & set(entry)]
            for dataset, entries in self.objects.items()
        }

    def edit(self, dn: str, **attrs: str) -> None:
        """Change an object on the controller."""
        for entries in self.objects.values():
            for entry in entries:
                body = next(iter(entry.values()))
                if body["attributes"]["dn"] == dn:
                    body["attributes"].update(attrs)

    def grant(self, *actions: str, models: Any) -> Any:
        """Create a user with permission for some models."""
        user = User.objects.create_user(username="limited")
        permission = ObjectPermission.objects.create(name="limited", actions=list(actions))
        permission.object_types.set(ContentType.objects.get_for_models(*models).values())
        permission.users.add(user)
        return user


class SavedRecordTests(CoverageTestCase):
    """Everything the builder produces is accepted by the models, once."""

    def test_everything_is_saved_and_a_second_run_changes_nothing(self) -> None:
        result = self.populate()
        self.assertEqual(result.totals()["skipped"], 0, [f.message for f in result.findings])
        for record in ("RouteTerm", "ManagementAddress", "FabricPolicy", "DirectPort", "AaepBinding", "TepPool"):
            self.assertTrue(INTENT_MODEL_REGISTRY[record].objects.exists(), record)
        self.assertEqual(AciTenant.objects.get(name="shop").alias, "store")
        self.assertEqual([epg.name for epg in RelayPolicy.objects.get().provider_epgs.all()], ["web"])

        changes = ObjectChange.objects.count()
        again = self.populate()
        self.assertEqual((again.totals()["created"], again.totals()["updated"]), (0, 0))
        self.assertEqual(ObjectChange.objects.count(), changes)
        self.assertFalse(Finding.objects.filter(resolved=False).exists())

    def test_fabric_facts_fill_blanks_and_never_replace_an_entry(self) -> None:
        self.fabric.infra_vlan = 4000
        self.fabric.validated_save()
        self.populate()
        self.fabric.refresh_from_db()
        self.assertEqual(
            (self.fabric.raw_release, self.fabric.fabric_id, self.fabric.fabric_asn), ("6.0(9d)", 7, 65001)
        )
        self.assertEqual((self.fabric.infra_vlan, self.fabric.authority), (4000, "local"))
        self.assertFalse(Ownership.objects.filter(model_label="Fabric").exists())
        self.populate()
        drift = Finding.objects.get(code="CONFIG_DRIFT", resolved=False)
        self.assertEqual((drift.field_name, drift.desired_value, drift.observed_value), ("infra_vlan", 4000, 3967))

    def test_generated_identifiers_are_stored_without_a_change_log_entry(self) -> None:
        self.populate()
        context = Context.objects.get(name="prod")
        self.assertEqual((context.vnid, context.pc_tag), (2654208, 16386))
        self.assertEqual(FabricNode.objects.get(node_id=101).running_release, "n9000-16.0(9d)")
        self.assertNotIn("vnid", serialize_model_instance(context)["fields"])
        changes = ObjectChange.objects.count()
        self.edit(f"{SHOP}/ctx-prod", scope="999")
        self.assertEqual(self.populate().totals()["updated"], 0)
        context.refresh_from_db()
        self.assertEqual((context.vnid, ObjectChange.objects.count()), (999, changes))
        self.assertFalse(FabricEvent.objects.exists(), "A new identifier is not a configuration change.")

    def test_a_setting_removed_on_the_controller_is_removed_here(self) -> None:
        self.populate()
        self.assertIsNotNone(PolicyGroup.objects.get(name="edge").aaep)
        self.without("infraRsAttEntP", "ospfExtP", "bgpRsPeerToProfile")
        result = self.populate()
        self.assertIsNone(PolicyGroup.objects.get(name="edge").aaep)
        self.assertEqual(L3Out.objects.get(name="wan").ospf_area, "")
        self.assertTrue(result.updated["PolicyGroup"] and result.updated["L3Out"])

    def test_controller_leftovers_are_kept_until_they_are_fixed(self) -> None:
        self.edit(f"{SHOP}/BD-web/rsctx", tDn="", tnFvCtxName="gone")
        self.without("fabricExplicitGEp")
        self.populate()
        bridge_domain, path = BridgeDomain.objects.get(name="web"), AccessPath.objects.get(kind="vpc")
        self.assertIsNone(bridge_domain.context)
        self.assertEqual([leaf.node_id for leaf in path.leaves], [101, 102])
        self.assertTrue(StaticBinding.objects.filter(path=path).exists())
        codes = set(Finding.objects.filter(resolved=False).values_list("code", flat=True))
        self.assertEqual(codes, {"INCOMPLETE_ON_CONTROLLER", "MISSING_PROTECTION_GROUP"})

        self.edit(f"{SHOP}/BD-web/rsctx", tDn=f"{SHOP}/ctx-prod")
        self.objects["ports"] = full_snapshot()["ports"]
        self.populate()
        bridge_domain.refresh_from_db()
        path = AccessPath.objects.get(kind="vpc")
        self.assertEqual(bridge_domain.context.name, "prod")
        self.assertEqual((path.protection_group.group_id, path.node, path.peer_node), (10, None, None))
        self.assertFalse(Finding.objects.filter(resolved=False).exists())

    def test_designs_still_need_what_discovery_may_lack(self) -> None:
        self.populate()
        tenant = AciTenant.objects.get(name="shop")
        with self.assertRaisesMessage(Exception, "A bridge domain requires a VRF."):
            BridgeDomain(tenant=tenant, name="design").validated_save()
        with self.assertRaisesMessage(Exception, "An L3Out requires a VRF."):
            L3Out(tenant=tenant, name="design", purpose="ipn").validated_save()

    def test_a_tenant_filter_leaves_references_to_other_tenants_alone(self) -> None:
        self.populate(tenants=["shop"])
        self.assertEqual(set(AciTenant.objects.values_list("name", flat=True)), {"shop"})
        self.assertEqual({b.epg.name for b in AaepBinding.objects.all()}, {"web"})
        address = INTENT_MODEL_REGISTRY["ManagementAddress"].objects.first()
        self.assertIsNone(address.management_epg)
        self.assertFalse(Finding.objects.filter(resolved=False).exists())


class UpgradeTests(CoverageTestCase):
    """A fabric that an earlier version populated picks up new settings without side effects."""

    def test_new_settings_reach_existing_records_and_their_ownership(self) -> None:
        self.populate()
        web = EndpointGroup.objects.get(name="web")
        EndpointGroup.objects.filter(pk=web.pk).update(shutdown=False, alias="")
        Ownership.objects.filter(object_uuid=web.pk).update(managed_fields=["description", "retired_field"])
        ObjectMetadata.objects.filter(assigned_object_id=web.pk, metadata_type__name="Managed By Discovery").update(
            scoped_fields=["description"]
        )
        self.populate()
        web.refresh_from_db()
        self.assertEqual((web.shutdown, web.alias), (True, "w"))
        managed = Ownership.objects.get(object_uuid=web.pk).managed_fields
        self.assertIn("shutdown", managed)
        self.assertNotIn("retired_field", managed)
        metadata = ObjectMetadata.objects.get(assigned_object_id=web.pk, metadata_type__name="Managed By Discovery")
        self.assertEqual(metadata.scoped_fields, managed)

    def test_classes_that_were_not_read_before_are_not_new_objects(self) -> None:
        first = self.collect()
        first.observations.filter(vendor_class__startswith="rtctrl").delete()
        for classes in ([], [name for name in first.collected_classes if not name.startswith("rtctrl")]):
            type(first).objects.filter(pk=first.pk).update(collected_classes=classes)
            with self.subTest(recorded=bool(classes)):
                second = self.collect()
                self.assertFalse(FabricEvent.objects.exists())
                second.delete()
        self.objects["tenant"].append(mo("fvAp", f"{SHOP}/ap-new", name="new"))
        self.collect()
        self.assertEqual(FabricEvent.objects.get().external_key, f"{SHOP}/ap-new")

    def test_new_settings_are_no_drift_on_a_design_that_leaves_them_blank(self) -> None:
        self.edit(f"{SHOP}/brc-web/subj-web", provMatchT="AtleastOne", targetDscp="unspecified", nameAlias="")
        self.populate()
        INTENT_MODEL_REGISTRY["Subject"].objects.update(
            authority="local", match_criteria="", consumer_match_criteria=""
        )
        self.collect()
        self.assertFalse(Finding.objects.filter(code="CONFIG_DRIFT", resolved=False).exists())

    def test_a_release_without_some_classes_still_populates(self) -> None:
        transport = self.transport()
        transport.unsupported_classes = frozenset({"rtctrlSetAddComm", "bgpRsPeerToProfile"})
        run = collect_source_snapshot(self.source, transport, user=self.admin)
        self.assertNotIn("rtctrlSetAddComm", run.collected_classes)
        populate_from_run(self.admin, run)
        finding = Finding.objects.get(code="UNSUPPORTED_CLASS")
        self.assertIn("bgpRsPeerToProfile, rtctrlSetAddComm", finding.message)

    def test_unread_classes_never_make_records_stale(self) -> None:
        self.populate()
        self.without("mgmtRsOoBStNode", "mgmtRsInBStNode", "topSystem")
        for _ in range(2):
            transport = self.transport()
            transport.unsupported_classes = frozenset({"mgmtRsOoBStNode"})
            collect_source_snapshot(self.source, transport, user=self.admin)
        self.assertFalse(Ownership.objects.filter(model_label="ManagementAddress", is_stale=True).exists())


class PermissionTests(CoverageTestCase):
    """A new record type must not break a schedule that uses narrower permissions."""

    def test_record_types_without_permission_are_skipped_and_reported(self) -> None:
        run = self.collect()
        models = [m for m in INTENT_MODEL_REGISTRY.values() if m is not RouteProfile]
        user = self.grant("view", "add", "change", models=[type(self.source), *models])
        result = populate_from_run(user, run)
        self.assertTrue(StaticBinding.objects.exists())
        self.assertFalse(RouteProfile.objects.exists())
        self.assertEqual(result.skipped["RouteProfile"], 2)
        message = Finding.objects.get(code="NOT_IMPORTED").message
        self.assertIn("you don't have permission to add and change Route Control Profiles", message)

    def test_a_user_who_can_write_nothing_is_refused(self) -> None:
        run = self.collect()
        user = self.grant("view", "change", models=[type(self.source), type(self.fabric)])
        with self.assertRaises(PopulationError):
            populate_from_run(user, run)


class DeploymentTests(CoverageTestCase):
    """Settings that are only read never reach the controller."""

    def test_new_settings_are_not_sent(self) -> None:
        self.populate()
        for obj in (BridgeDomain.objects.get(name="web"), EndpointGroup.objects.get(name="web")):
            record = serialize_model_instance(obj)
            blank = {**record, "fields": {k: v for k, v in record["fields"].items() if k not in _READ_ONLY}}
            with self.subTest(record=record["key"][0]):
                self.assertTrue(_READ_ONLY & set(record["fields"]))
                self.assertEqual(record_objects(record), record_objects(blank))


_READ_ONLY = {
    "alias",
    "flood_on_encap",
    "host_routes",
    "ipv6_multicast_enabled",
    "l2_multicast_flood",
    "limit_ip_learning",
    "multicast_arp_drop",
    "shutdown",
    "virtual_mac",
}


class MigrationTests(CoverageTestCase):
    """Going back to an earlier version keeps everything that depends on a record without a VRF."""

    def test_records_without_a_vrf_get_a_placeholder(self) -> None:
        self.edit(f"{SHOP}/BD-web/rsctx", tDn="", tnFvCtxName="gone")
        self.edit(f"{SHOP}/out-wan/rsectx", tDn="", tnFvCtxName="gone")
        self.edit(f"{EPG}/rsdomAtt-[uni/phys-servers]", tDn="uni/phys-gone")
        self.populate()
        bindings = StaticBinding.objects.count()
        migration = import_module("nautobot_aci_models.migrations.0008_discovery_coverage_data")
        state = MigrationExecutor(connection).loader.project_state(
            ("nautobot_aci_models", "0008_discovery_coverage_data")
        )
        migration.backward(state.apps, mock.Mock(connection=connection))
        placeholder = Context.objects.get(name="missing-vrf")
        self.assertEqual(placeholder.key_digest, placeholder.compute_canonical_identity()[1])
        self.assertEqual(BridgeDomain.objects.get(name="web").context, placeholder)
        self.assertEqual(L3Out.objects.get(name="wan").context, placeholder)
        self.assertEqual(StaticBinding.objects.count(), bindings)
