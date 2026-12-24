"""Spreadsheets, retiring applications, and copying them."""

from __future__ import annotations

import json
from unittest import mock

from django.urls import reverse
from nautobot.dcim.models import Cable, Device, DeviceType, Interface, Location, LocationType, Manufacturer
from nautobot.extras.models import Role, Status
from nautobot.ipam.models import VLAN, VLANGroup

from nautobot_aci_models.models import (
    AccessPath,
    BridgeDomain,
    Change,
    Contract,
    ContractBinding,
    Domain,
    EndpointGroup,
    Fabric,
    FabricNode,
    Filter,
    FilterEntry,
    GatewaySubnet,
    PathMember,
    Pod,
    StaticBinding,
    Subject,
    SubjectFilter,
)
from nautobot_aci_models.services import deployer, retire
from nautobot_aci_models.services.application_copy import Destination, draft_copy, plan_copy
from nautobot_aci_models.services.bulk import BulkPlanner, parse_table
from nautobot_aci_models.services.deployer import deploy_change, draft_undo, prepare_change
from nautobot_aci_models.services.planner import ChangeConflictError, save_design
from nautobot_aci_models.services.ports import PortResolver
from nautobot_aci_models.services.retire import add_live_endpoints, draft_retirement, plan_retirement
from nautobot_aci_models.tests.test_changes import PORT, ChangeTestCase


class SpreadsheetTests(ChangeTestCase):
    """Many ports at once."""

    def _check(self, text: str, **defaults: str) -> tuple[BulkPlanner, list]:
        rows, problem = parse_table(text)
        self.assertEqual(problem, "")
        planner = BulkPlanner(self.admin, self.fabric, self.domain, defaults)
        planner.check(rows)
        return planner, rows

    def test_mixed_rows_become_one_deployed_change(self) -> None:
        text = "port\tnetwork\tvlan\tgateway\tTagging\n101 1/8\tweb\n101 1/8\tdb\t130\t192.0.2.1/24\nleaf-101 eth1/9\tdb\t\t\taccess"
        planner, rows = self._check(text, tenant="shop", vrf="blue", application="store")
        self.assertEqual([row.errors for row in rows], [[], [], []])
        change, findings = planner.draft(rows)
        self.assertIsNotNone(change, findings)
        change = self.deploy(change)
        self.assertEqual(change.status, "deployed", change.result)
        self.assertEqual(self.apic.objects[self.dn(8)]["encap"], "vlan-120")
        self.assertEqual(self.apic.objects[self.dn(8, "epg-db")]["mode"], "regular")
        self.assertEqual(self.apic.objects[self.dn(9, "epg-db")]["mode"], "untagged")
        self.assertTrue(GatewaySubnet.objects.filter(bridge_domain__name="bd-db").exists())
        self.assertEqual(len(self.apic.sent), 1)

    def test_every_problem_is_reported_at_once(self) -> None:
        text = "\n".join(
            (
                "port,network,vlan,gateway,tagging",
                "101 1/99,web,,,",
                "101 1/8,new,,,",
                "101 1/7,other,120,,",
                "101 1/8,app,300,192.0.2.0,",
                "101 1/9,db,130,,access",
                "101 1/9,cache,131,,access",
                "101 1/9,db,132,,",
                "101 1/8,web,5000,,",
            )
        )
        _planner, rows = self._check(text, tenant="shop", vrf="blue", application="store")
        expected = (
            "Leaf 101 has no port 1/99.",
            "'new' is new, so it also needs: VLAN.",
            "VLAN 120 on this port already belongs to EPG epg-web.",
            "'192.0.2.0' isn't a gateway",
            "",
            "Row 5 already has it.",
            "Row 5 gives this network a different VLAN.",
            "'5000' isn't a VLAN",
        )
        for row, text_expected in zip(rows, expected):
            with self.subTest(row=row.number):
                self.assertIn(text_expected, " ".join(row.errors))
        self.assertIn("isn't in the pool", rows[3].warnings[0])
        _planner, rows = self._check("101 1/8,web,121")
        self.assertIn("uses VLAN 120 on its other ports", rows[0].warnings[0])

    def test_shared_values_and_header_are_optional(self) -> None:
        rows, problem = parse_table("101 1/8;web;120")
        self.assertEqual((problem, rows[0].values), ("", {"port": "101 1/8", "network": "web", "vlan": "120"}))
        self.assertIn("no 'port' column", parse_table("network,vlan\nweb,1")[1])
        self.assertIn("Paste some rows", parse_table("  \n")[1])

    def test_ports_are_found_by_every_name(self) -> None:
        status = Status.objects.get_for_model(Device).first()
        location_type = LocationType.objects.create(name="Site")
        location = Location.objects.create(
            name="DC", location_type=location_type, status=Status.objects.get_for_model(Location).first()
        )
        device_type = DeviceType.objects.create(manufacturer=Manufacturer.objects.create(name="Acme"), model="X")
        role = Role.objects.create(name="Server")
        interfaces = []
        for name, port in (("leaf-a", "Ethernet1/8"), ("server12", "eno1")):
            device = Device.objects.create(
                name=name, device_type=device_type, role=role, location=location, status=status
            )
            interfaces.append(
                Interface.objects.create(
                    device=device, name=port, type="1000base-t", status=Status.objects.get_for_model(Interface).first()
                )
            )
        Cable.objects.create(
            termination_a=interfaces[0], termination_b=interfaces[1], status=Status.objects.get_for_model(Cable).first()
        )
        self._save(PathMember(path=self.ports[1], node=self.leaf, module=1, port=8, interface=interfaces[0]))
        resolver = PortResolver(self.admin, self.fabric)
        for text in (
            "101 1/8",
            "101/1/8",
            "Leaf 101 Eth1/8",
            "leaf-101 1/8",
            PORT.format(8),
            "server12 eno1",
            "leaf-a Ethernet1/8",
        ):
            with self.subTest(text=text):
                self.assertEqual(resolver.find(text), (self.ports[1], ""))
        self.assertIn("There is no interface", resolver.find("server99 eno1")[1])

    def test_page_checks_then_creates(self) -> None:
        url = reverse("plugins:nautobot_aci_models:bulk")
        data = {"fabric": self.fabric.pk, "domain": self.domain.pk, "table": "port,network\n101 1/8,web\n101 1/77,web"}
        page = self.client.post(url, data)
        self.assertContains(page, "1 of 2 rows needs fixing")
        self.assertContains(page, "Leaf 101 has no port 1/77.")
        self.assertFalse(Change.objects.exists())
        with mock.patch.object(deployer, "build_source_transport", return_value=self.apic):
            page = self.client.post(
                url, {**data, "table": "port,network\n101 1/8,web", "action": "create"}, follow=True
            )
        self.assertContains(page, "Add 1 port to 1 network")
        self.assertContains(page, "Deploy now")


class ApplicationTestCase(ChangeTestCase):
    """An application that shares one bridge domain and one contract with another."""

    def setUp(self) -> None:
        super().setUp()
        own_bd = self._save(BridgeDomain(tenant=self.tenant, name="bd-own", context=self.vrf))
        self._save(GatewaySubnet(bridge_domain=own_bd, address_with_mask="198.51.100.1/24"))
        self.old_app = self._save(type(self.app)(tenant=self.tenant, name="legacy"))
        self.first = self._save(EndpointGroup(application=self.old_app, name="front", bridge_domain=own_bd))
        self.second = self._save(EndpointGroup(application=self.old_app, name="back", bridge_domain=self.bd))
        self._save(StaticBinding(epg=self.first, path=self.ports[2], domain=self.domain, encap_vid=150))
        self.own = self._contract("own", self.first, self.second)
        self.shared = self._contract("shared", self.first, self.epg)
        for record in type(self.app).objects.filter(name="legacy"):
            self.assertEqual(record.authority, "local")
        self._mirror()

    def _contract(self, name: str, provider: EndpointGroup, consumer: EndpointGroup) -> Contract:
        contract = self._save(Contract(tenant=self.tenant, name=name))
        subject = self._save(Subject(contract=contract, name="s"))
        aci_filter = self._save(Filter(tenant=self.tenant, name=f"{name}-ports"))
        self._save(
            FilterEntry(aci_filter=aci_filter, name="https", ip_protocol="tcp", dst_port_from=443, dst_port_to=443)
        )
        self._save(SubjectFilter(subject=subject, aci_filter=aci_filter))
        self._save(ContractBinding(epg=provider, role="provide", contract=contract))
        self._save(ContractBinding(epg=consumer, role="consume", contract=contract))
        return contract

    def _mirror(self) -> None:
        """Put every record on the fake fabric."""
        from nautobot_aci_models.adapters.apic_deploy import record_objects  # pylint: disable=import-outside-toplevel
        from nautobot_aci_models.services.reversal import records_under  # pylint: disable=import-outside-toplevel

        for record in records_under(self.admin, self.tenant.get_intent_key()):
            for item in record_objects(record):
                self.apic.objects.setdefault(item.dn, item.attributes)


class RetireTests(ApplicationTestCase):
    """Removing an application."""

    def test_shared_things_stay_and_undo_restores_everything(self) -> None:
        self.apic.objects["uni/tn-shop/ap-legacy/epg-front"]["floodOnEncap"] = "enabled"
        before = {dn: dict(values) for dn, values in self.apic.objects.items()}
        result = plan_retirement(self.admin, self.old_app)
        removed = " / ".join(item["name"] for item in result.removed)
        for name in ("Application legacy", "Bridge domain bd-own", "Contract own", "Filter own-ports"):
            self.assertIn(name, removed)
        kept = {item["name"]: item["reason"] for item in result.kept}
        self.assertEqual(set(kept), {"Bridge domain bd-web", "Contract shared", "VRF blue"})
        self.assertIn("EPG epg-web", kept["Bridge domain bd-web"])

        change = self.deploy(draft_retirement(self.admin, result))
        self.assertEqual(change.status, "deployed", change.result)
        self.assertNotIn("nautobot_error", change.result)
        self.assertFalse(EndpointGroup.objects.filter(application__name="legacy").exists())
        self.assertFalse(Contract.objects.filter(name="own").exists())
        self.assertTrue(Contract.objects.filter(name="shared").exists())
        self.assertIn("uni/tn-shop/brc-shared", self.apic.objects)

        undo = self.deploy(draft_undo(self.admin, change))
        self.assertEqual(undo.status, "deployed", undo.result)
        self.assertNotIn("nautobot_error", undo.result)
        # This includes a setting that the app does not model.
        self.assertEqual(self.apic.objects, before)
        self.assertEqual(EndpointGroup.objects.filter(application__name="legacy").count(), 2)

    def test_nothing_unreviewed_or_orchestrated_is_deleted(self) -> None:
        change = draft_retirement(self.admin, plan_retirement(self.admin, self.old_app))
        prepare_change(change, transport=self.apic)
        added = "uni/tn-shop/ap-legacy/epg-new"
        self.apic.objects[added] = {"name": "new"}
        change = deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual((change.status, self.apic.sent), ("failed", []))
        self.assertIn("Something inside application legacy was added", change.result["error"])
        self.apic.objects[added]["annotation"] = "orchestrator:msc-shadow:no"
        prepare_change(change, transport=self.apic)
        self.assertIn("Nexus Dashboard Orchestrator manages", " ".join(change.deploy_notes["blockers"]))

    def test_takeover_by_an_orchestrator_stops_a_waiting_change(self) -> None:
        change = draft_retirement(self.admin, plan_retirement(self.admin, self.old_app))
        prepare_change(change, transport=self.apic)
        self.apic.objects["uni/tn-shop"]["annotation"] = "orchestrator:msc-shadow:no"
        change = deploy_change(self.admin, change, digest=change.deploy_digest, transport=self.apic)
        self.assertEqual((change.status, self.apic.sent), ("failed", []))

    def test_links_to_nautobot_survive_and_mirrored_records_cannot_be_deleted_by_saving(self) -> None:
        vlan = VLAN.objects.create(
            vid=150,
            name="legacy",
            vlan_group=VLANGroup.objects.create(name="shop"),
            status=Status.objects.get_for_model(VLAN).first(),
        )
        binding = StaticBinding.objects.get(epg__application=self.old_app)
        StaticBinding.objects.filter(pk=binding.pk).update(vlan=vlan)
        change = draft_retirement(self.admin, plan_retirement(self.admin, self.old_app))
        with self.assertRaises(ChangeConflictError) as caught:
            save_design(self.admin, change, digest=change.digest)
        self.assertEqual(caught.exception.code, "DEPLOY_REQUIRED")
        change = self.deploy(change)
        undo = self.deploy(draft_undo(self.admin, change))
        self.assertIsNone(undo.result.get("nautobot_error"))
        self.assertEqual(StaticBinding.objects.get(epg__application__name="legacy").vlan, vlan)

    def test_active_devices_and_the_name_must_be_confirmed(self) -> None:
        self.apic.endpoints["uni/tn-shop/ap-legacy/epg-front"] = [{"mac": "00:00:5E:00:53:01", "ip": "198.51.100.9"}]
        url = reverse("plugins:nautobot_aci_models:retire")
        data = {"fabric": self.fabric.pk, "application": self.old_app.pk}
        with (
            mock.patch.object(retire, "build_source_transport", return_value=self.apic),
            mock.patch.object(deployer, "build_source_transport", return_value=self.apic),
        ):
            self.assertContains(self.client.get(url, data), "00:00:5E:00:53:01")
            self.assertContains(self.client.post(url, {**data, "name": "wrong"}), "Type legacy exactly")
            self.assertContains(self.client.post(url, {**data, "name": "legacy"}), "may lose their connection")
            self.assertFalse(Change.objects.exists())
            page = self.client.post(url, {**data, "name": "legacy", "accept_active": "1"}, follow=True)
        self.assertContains(page, "Retire application legacy")

    def test_unreachable_fabric_is_reported(self) -> None:
        self.source.active = False
        self.source.validated_save()
        result = plan_retirement(self.admin, self.first)
        add_live_endpoints(result)
        self.assertIn("isn't connected", result.endpoint_error)


class CopyTests(ApplicationTestCase):
    """Building the same application somewhere else."""

    def setUp(self) -> None:
        super().setUp()
        self.west = self._save(Fabric(key="west", display_name="West", status=Status.objects.get(name="Active")))
        pod = self._save(Pod(fabric=self.west, number=1, name="Pod 1"))
        leaf = self._save(FabricNode(fabric=self.west, pod=pod, node_id=201, name="leaf-201", role="leaf"))
        self._save(AccessPath(fabric=self.west, pod=pod, node=leaf, kind="port", module=1, port=1))
        self._save(Domain(fabric=self.west, kind="physical", name="servers"))
        self.plan = plan_copy(self.admin, self.old_app, self.west)

    def _to(self, **values: object) -> Destination:
        return Destination(
            **{
                "fabric": self.west,
                "tenant": "shop-west",
                "application": "legacy",
                "ports": {PORT.format(9): "201 1/1"},
                "domains": {"phys": "servers"},
                "vlans": {"150": "250"},
                "gateways": {"198.51.100.1/24": "203.0.113.1/24"},
                **values,
            }
        )

    def test_copy_uses_new_ports_vlans_and_gateways_and_leaves_the_original(self) -> None:
        self.assertEqual((self.plan.vlans, self.plan.gateways), ([150], ["198.51.100.1/24"]))
        before = EndpointGroup.objects.filter(fabric=self.fabric).count()
        change, notes = draft_copy(self.admin, self.plan, self.old_app, self._to())
        self.assertIsNotNone(change, notes)
        keys = [op["key"] for op in change.operations]
        self.assertTrue(all("east" not in str(key) for key in keys))
        binding = next(op for op in change.operations if op["key"][0] == "StaticBinding")
        self.assertEqual(binding["after"]["fields"]["encap_vid"], 250)
        self.assertIn("paths-201/pathep-[eth1/1]", binding["key"][2][2])
        self.assertIn(
            [
                "GatewaySubnet",
                ["BridgeDomain", ["AciTenant", ["Fabric", "west"], "shop-west"], "bd-own"],
                "203.0.113.1/24",
            ],
            keys,
        )
        self.assertEqual(EndpointGroup.objects.filter(fabric=self.fabric).count(), before)

    def test_blank_port_and_gateway_are_skipped_and_mistakes_are_listed(self) -> None:
        blank = self._to(ports={}, gateways={"198.51.100.1/24": ""})
        change, _notes = draft_copy(self.admin, self.plan, self.old_app, blank)
        kinds = {op["key"][0] for op in change.operations}
        self.assertFalse(kinds & {"StaticBinding", "GatewaySubnet"})
        wrong = self._to(ports={PORT.format(9): "999 1/1"}, domains={"phys": "nope"}, vlans={"150": "x"})
        change, problems = draft_copy(self.admin, self.plan, self.old_app, wrong)
        self.assertIsNone(change)
        self.assertEqual(len(problems), 3)

    def test_same_gateway_is_allowed_but_mentioned(self) -> None:
        change, _notes = draft_copy(self.admin, self.plan, self.old_app, self._to(gateways={}))
        self.assertIn("also still used by the original", change.reason)

    def test_page_suggests_and_creates(self) -> None:
        url = reverse("plugins:nautobot_aci_models:copy")
        data = {"fabric": self.fabric.pk, "application": self.old_app.pk, "target_fabric": self.west.pk}
        self.assertContains(self.client.get(url, data), "Leaf 101 port 1/9")
        mapping = {"domains": {"phys": "servers"}, "ports": {PORT.format(9): "201 1/1"}}
        page = self.client.post(url, {**data, "mapping": json.dumps(mapping)}, follow=True)
        self.assertContains(page, "Copy application legacy to west, tenant shop")
        self.assertContains(page, "Save to Nautobot")
