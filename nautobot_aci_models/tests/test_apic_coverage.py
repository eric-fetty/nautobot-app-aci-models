"""Discovery imports every setting it says it does, and says so about every setting it leaves out."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from unittest import TestCase

from nautobot_aci_models.adapters import apic_coverage as coverage
from nautobot_aci_models.adapters.apic import APIC_DATASET_CLASSES, ApicAdapter
from nautobot_aci_models.intent.codes import FindingCode
from nautobot_aci_models.intent.registry import RECORD_SCHEMAS, validate_intent_document
from nautobot_aci_models.tests.full_apic import L3OUT, SHOP, full_snapshot
from nautobot_aci_models.tests.test_population import EPG, FABRIC, VPC_PATH, mo


class _Watched(dict):
    """Attributes that remember whether anything read them."""

    def __init__(self, cls_name: str, attrs: dict[str, Any], seen: set[str]) -> None:
        super().__init__(attrs)
        self.cls_name, self.seen = cls_name, seen

    def get(self, key: str, default: Any = None) -> Any:
        self.seen.add(self.cls_name)
        return super().get(key, default)

    def __getitem__(self, key: str) -> Any:
        self.seen.add(self.cls_name)
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        self.seen.add(self.cls_name)
        return super().__contains__(key)


def records(objects: dict[str, list[dict]], seen: set[str] | None = None, **kwargs: Any) -> Any:
    """Decode a snapshot in which every default dataset was read completely."""
    adapter = ApicAdapter("apic-6.0")
    entries = [entry for group in objects.values() for entry in group]
    observations, _ = adapter.decode(FABRIC, {"imdata": entries})
    kwargs.setdefault("collected_classes", adapter.expected_classes(adapter.default_datasets))
    return adapter.build_records(
        FABRIC,
        [
            (
                o.vendor_class,
                o.external_key,
                _Watched(o.vendor_class, o.normalized_fields, set() if seen is None else seen),
            )
            for o in observations
        ],
        **kwargs,
    )


def one(record_set: Any, record_type: str, *ends: Any) -> Any:
    """Return the only record of a type whose key ends with ``ends``."""
    found = [
        r
        for r in record_set.records.values()
        if r.key[0] == record_type and r.key[len(r.key) - len(ends) :] == list(ends)
    ]
    if len(found) != 1:
        raise AssertionError(f"{len(found)} {record_type} records end with {ends}")
    return found[0]


class CoverageTests(TestCase):
    """Nothing is dropped without a decision in ``apic_coverage``."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.seen: set[str] = set()
        cls.record_set = records(full_snapshot(), cls.seen)
        cls.filled: dict[str, set[str]] = defaultdict(set)
        for record in cls.record_set.records.values():
            values = {**record.fields, **record.refs}
            cls.filled[record.key[0]] |= {name for name, value in values.items() if value not in (None, "", [])}

    def test_the_example_fabric_is_imported_without_problems(self) -> None:
        self.assertEqual([f.message for f in self.record_set.findings], [])
        self.assertEqual(self.record_set.incomplete, {})

    def test_every_field_is_imported_or_explained(self) -> None:
        for record_type, schema in RECORD_SCHEMAS.items():
            if schema.root_type != "Fabric" or record_type in coverage.PLANNED_RECORD_TYPES:
                continue
            explained = coverage.NOT_ON_CONTROLLER.get(record_type, set()) | coverage.PLANNED_FIELDS.get(
                record_type, set()
            )
            for name in (*schema.fields, *schema.refs):
                with self.subTest(field=f"{record_type}.{name}"):
                    if schema.refs.get(name, "").startswith("core"):
                        continue
                    self.assertNotEqual(name in self.filled[record_type], name in explained)

    def test_planned_record_types_are_not_imported_yet(self) -> None:
        self.assertFalse(coverage.PLANNED_RECORD_TYPES & set(self.filled))

    def test_every_class_that_is_read_is_used(self) -> None:
        used = self.seen | {cls_name for cls_name, _dn in self.record_set.contributions}
        # Groups only connect a policy to its switches, and are found by name.
        used |= {"firmwareFwGrp", "maintMaintGrp", "rtctrlSubjP", "rtctrlAttrP", "mgmtInstP"}
        explained = coverage.EVIDENCE_CLASSES | coverage.INVENTORY_CLASSES
        for dataset, classes in APIC_DATASET_CLASSES.items():
            for cls_name in classes:
                with self.subTest(dataset=dataset, cls=cls_name):
                    self.assertTrue(cls_name in used or cls_name in explained)

    def test_records_are_valid_design_documents(self) -> None:
        # A discovered record must survive being taken over and exported.
        document = {
            "schema": "nautobot-aci/intent/v1",
            "root": FABRIC,
            "records": [
                {
                    "key": record.key,
                    "fields": {k: v for k, v in record.fields.items() if v is not None},
                    "refs": {k: v for k, v in record.refs.items() if v is not None},
                }
                for record in self.record_set.records.values()
            ],
        }
        _normalized, findings = validate_intent_document(document)
        self.assertEqual([f.message for f in findings], [])


class TranslationTests(TestCase):
    """Values that need more than copying."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.full = records(full_snapshot())

    def test_fabric_facts_come_from_the_controller_not_a_switch(self) -> None:
        fabric = one(self.full, "Fabric", "east")
        self.assertEqual(
            fabric.fields, {"raw_release": "6.0(9d)", "fabric_id": 7, "infra_vlan": 3967, "fabric_asn": 65001}
        )
        self.assertTrue(fabric.fill_blank)

    def test_switch_functions(self) -> None:
        self.assertEqual(one(self.full, "FabricNode", 101).fields["functions"], ["border"])
        self.assertEqual(one(self.full, "FabricNode", 201).fields["functions"], ["border", "route_reflector"])
        partial = records(full_snapshot(), collected_classes={"fabricNode"})
        self.assertNotIn("functions", one(partial, "FabricNode", 101).fields, "An unread class could add a function.")

    def test_switching_mode_is_only_for_virtual_domains(self) -> None:
        # APIC reports "native" for every domain, and the model refuses it on physical ones.
        modes = {r.key[2][2]: r.fields["switching_mode"] for r in self.full.records.values() if r.key[0] == "EpgDomain"}
        self.assertEqual(modes, {"physical": None, "vmm": "native"})

    def test_storm_control_per_kind_of_traffic(self) -> None:
        split = one(self.full, "InterfacePolicy", "storm_control", "custom").fields
        self.assertEqual(
            [split[f"storm_{n}rate"] for n in ("", "broadcast_", "multicast_", "unicast_")], [None, 5, 6, 7]
        )
        joint = one(self.full, "InterfacePolicy", "storm_control", "all").fields
        self.assertEqual((joint["storm_unit"], joint["storm_rate"], joint["storm_broadcast_rate"]), ("pps", 1000, None))

    def test_storm_control_without_a_rate(self) -> None:
        policy = "uni/infra/stormctrlifp-odd"
        snapshot = {"odd": [mo("stormctrlIfPol", policy, name="odd", rate="unspecified", ratePps="unspecified")]}
        self.assertEqual(one(records(snapshot), "InterfacePolicy", "odd").fields["storm_rate"], 100)

    def test_spine_policy_groups_keep_their_policies(self) -> None:
        """Spine groups use the same relation classes as leaf groups."""
        snapshot = full_snapshot()
        group, policy = "uni/infra/funcprof/spaccportgrp-uplink", "uni/infra/cdpIfP-spine-cdp"
        snapshot["spine"] = [
            mo("cdpIfPol", policy, name="spine-cdp", adminSt="enabled"),
            mo("infraRsCdpIfPol", f"{group}/rscdpIfPol", tDn=policy, tnCdpIfPolName="spine-cdp"),
        ]
        policies = one(records(snapshot), "PolicyGroup", "uplink").refs["policies"]
        self.assertEqual([key[-1] for key in policies], ["spine-cdp"])

    def test_unusual_management_and_misplaced_objects_do_not_stop_a_run(self) -> None:
        snapshot = full_snapshot()
        inband, external = "uni/tn-mgmt/mgmtp-default/inb-unresolved", "uni/tn-mgmt/extmgmt-default/instp-ops"
        broken = f"{L3OUT}/instP-any/extsubnet-[203.0.113.9/28]"
        snapshot["unusual"] = [
            mo("mgmtInB", inband, name="unresolved"),
            mo("mgmtRsMgmtBD", f"{inband}/rsmgmtBD", tDn=""),
            mo("mgmtSubnet", f"{external}/subnet-[203.0.113.17/28]", ip="203.0.113.17/28"),
            mo("l3extSubnet", broken, ip="203.0.113.9/28"),
            mo("l3extRsSubnetToProfile", f"{broken}/rssubnetToProfile-[partners]-export", tDn="", direction="export"),
            mo("infraAccPortP", "uni/infra/unknown-place/accportprof-x", name="x"),
        ]
        result = records(snapshot)
        self.assertIsNone(one(result, "ManagementEpg", "unresolved").refs["bridge_domain"])
        skipped = [item.message for item in result.findings if item.code == FindingCode.INVALID_PATH]
        self.assertTrue(any("mgmtSubnet" in message for message in skipped))
        self.assertTrue(any("l3extSubnet" in message for message in skipped))

    def test_management_addresses(self) -> None:
        def _fields(node: list[Any], *slot: str) -> tuple[Any, Any]:
            found = one(self.full, "ManagementAddress", node, *slot).fields
            return found["address"], found["gateway"]

        self.assertEqual(_fields(["ControllerMember", FABRIC, 1], "oob", "ipv4"), ("192.0.2.11/24", "192.0.2.254"))
        self.assertEqual(_fields(["FabricNode", FABRIC, 101], "oob", "ipv4"), ("192.0.2.12/24", "192.0.2.254"))
        self.assertEqual(_fields(["FabricNode", FABRIC, 101], "inband", "ipv6"), ("2001:db8::12/64", "2001:db8::1"))
        # Node 201 has no static address, so the running system supplies it. Link-local addresses never count.
        self.assertEqual(_fields(["FabricNode", FABRIC, 201], "oob", "ipv4"), ("192.0.2.11/24", "192.0.2.254"))
        self.assertEqual(sum(r.key[0] == "ManagementAddress" for r in self.full.records.values()), 4)
        self.assertEqual(
            one(self.full, "ManagementEpg", "oob", "default").fields["external_prefixes"], ["203.0.113.0/28"]
        )

    def test_route_map_terms(self) -> None:
        term = one(self.full, "RouteTerm", 0).fields
        self.assertEqual(term["prefix_matches"], [{"prefix": "10.0.0.0/8", "le": 24}])
        self.assertEqual(term["community_matches"], ["regular:as2-nn2:65000:100"])
        self.assertEqual((term["set_metric"], term["set_preference"], term["set_tag"]), (50, 200, 77))
        self.assertEqual(term["as_prepends"], [65001, 65002])
        self.assertEqual(one(self.full, "RouteTerm", 1).fields["set_communities"], [])
        parents = {r.key[1][0] for r in self.full.records.values() if r.key[0] == "RouteProfile"}
        self.assertEqual(parents, {"AciTenant", "L3Out"})

    def test_two_terms_with_one_order_are_reported(self) -> None:
        objects = full_snapshot()
        objects["routing"].append(mo("rtctrlCtxP", f"{SHOP}/prof-partners/ctx-twin", name="twin", order="0"))
        found = records(objects)
        self.assertEqual(one(found, "RouteTerm", 0).fields["name"], "allow")
        self.assertIn("two entries with order 0", found.findings[0].message)

    def test_icmp_type_follows_the_protocol(self) -> None:
        objects = full_snapshot()
        objects["policy"].append(
            mo("vzEntry", f"{SHOP}/flt-https/e-nd", etherT="ip", prot="icmpv6", icmpv4T="echo", icmpv6T="nbr-solicit")
        )
        found = records(objects)
        self.assertEqual(one(found, "FilterEntry", "ping").fields["icmp_type"], "echo")
        self.assertEqual(one(found, "FilterEntry", "nd").fields["icmp_type"], "nbr-solicit")
        self.assertIsNone(one(found, "FilterEntry", "arp").fields.get("icmp_type"))

    def test_generated_identifiers_are_facts_not_settings(self) -> None:
        self.assertEqual(one(self.full, "Context", "prod").facts, {"vnid": 2654208, "pc_tag": 16386})
        self.assertEqual(one(self.full, "BridgeDomain", "web").facts, {"vnid": 15400881})
        self.assertNotIn("vnid", one(self.full, "BridgeDomain", "web").fields)

    def test_tag_selectors_and_communities_are_not_mistaken_for_secrets(self) -> None:
        self.assertEqual(one(self.full, "SecuritySelector", "tag", "tier").fields["match_value"], "web")


class RemovedSettingTests(TestCase):
    """A relation that is gone from the controller is blank, but only when the controller was asked."""

    CASES = (
        ("infraRsVlanNs", "Domain", ("physical", "", "servers"), "vlan_pool"),
        ("infraRsAttEntP", "PolicyGroup", ("access", "edge"), "aaep"),
        ("infraRsAccBaseGrp", "PortSelector", ("web",), "policy_group"),
        ("l3extRsL3DomAtt", "L3Out", ("wan",), "domain"),
        ("ospfExtP", "L3Out", ("wan",), "ospf_area"),
        ("eigrpExtP", "L3Out", ("wan",), "eigrp_asn"),
        ("ospfRsIfPol", "RoutedAttachment", (VPC_PATH,), "ospf_cost"),
        ("bgpRsPeerPfxPol", "BgpPeer", ("198.51.100.6/32",), "max_prefixes"),
        ("fvRsBDToProfile", "BdOutside", (), "route_profile"),
    )

    def test_removed_relations_become_blank(self) -> None:
        for cls_name, record_type, ends, name in self.CASES:
            objects = {k: [e for e in v if cls_name not in e] for k, v in full_snapshot().items()}
            with self.subTest(cls=cls_name):
                record = one(records(objects), record_type, *ends)
                self.assertIsNone({**record.fields, **record.refs}[name])
                record = one(records(objects, collected_classes={"fvTenant"}), record_type, *ends)
                self.assertNotIn(name, {**record.fields, **record.refs}, "The class was not read, so nothing is known.")

    def test_a_deleted_bundle_group_leaves_the_path_without_one(self) -> None:
        objects = full_snapshot()
        objects["ports"] = [e for e in objects["ports"] if "infraAccBndlGrp" not in e]
        self.assertIsNone(one(records(objects), "AccessPath", VPC_PATH).refs["policy_group"])


class KeptRecordTests(TestCase):
    """What the controller accepts is imported, with a finding about what it lacks."""

    def test_missing_vrf_and_domain(self) -> None:
        objects = full_snapshot()
        for entry in (*objects["tenant"], *objects["external"]):
            for cls_name in ("fvRsCtx", "l3extRsEctx"):
                if cls_name in entry and "tn-shop" in entry[cls_name]["attributes"]["dn"]:
                    entry[cls_name]["attributes"] |= {"tDn": "", "tnFvCtxName": "gone"}
            if entry.get("l3extRsL3DomAtt"):
                entry["l3extRsL3DomAtt"]["attributes"]["tDn"] = "uni/l3dom-gone"
        found = records(objects)
        self.assertIsNone(one(found, "BridgeDomain", "web").refs["context"])
        l3out = one(found, "L3Out", "wan")
        self.assertEqual((l3out.refs["context"], l3out.refs["domain"]), (None, None))
        self.assertEqual({f.code for f in found.findings}, {"INCOMPLETE_ON_CONTROLLER"})
        text = " ".join(f.message for f in found.findings)
        self.assertIn("1 L3Out(s) and 1 bridge domain(s). Reason: VRF 'gone' does not exist", text)
        self.assertIn("uses domain 'gone'", text)

    def test_unpaired_leaves_are_named_on_the_path(self) -> None:
        objects = full_snapshot()
        objects["ports"] = [e for e in objects["ports"] if "fabricExplicitGEp" not in e]
        found = records(objects)
        refs = one(found, "AccessPath", VPC_PATH).refs
        self.assertIsNone(refs["protection_group"])
        self.assertEqual((refs["node"][2], refs["peer_node"][2]), (101, 102))
        self.assertEqual([f.code for f in found.findings], ["MISSING_PROTECTION_GROUP"])

    def test_two_untagged_networks_on_one_port(self) -> None:
        objects = full_snapshot()
        path = "topology/pod-1/paths-101/pathep-[eth1/8]"
        for epg in (EPG, f"{SHOP}/ap-store/epg-base"):
            objects["tenant"].append(
                mo("fvRsPathAtt", f"{epg}/rspathAtt-[{path}]", tDn=path, encap="vlan-120", mode="untagged")
            )
        found = records(objects)
        self.assertEqual(sum(r.key[0] == "StaticBinding" for r in found.records.values()), 5)
        self.assertIn("1 port(s) have more than one untagged or native EPG (2 bindings)", found.findings[0].message)

    def test_relay_label_prefers_the_own_tenant(self) -> None:
        relay = one(records(full_snapshot()), "BridgeDomain", "web").refs["relay_policies"]
        self.assertEqual(relay, [["RelayPolicy", ["AciTenant", FABRIC, "shop"], "dhcp"]])
