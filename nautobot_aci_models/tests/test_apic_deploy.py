"""Working out the smallest request, and refusing what is unsafe. No database or network."""

from __future__ import annotations

from unittest import TestCase

from nautobot_aci_models.adapters.apic_deploy import (
    build_requests,
    confirm,
    extra_children,
    has_secret,
    moved_since,
    needed_dns,
    prepare,
    restorable_tree,
    why_unwritable,
)
from nautobot_aci_models.adapters.apic_events import (
    is_automatic,
    locate_record,
    parse_change_set,
    readable_values,
    summarize,
)

FABRIC = ["Fabric", "east"]
TENANT = ["AciTenant", FABRIC, "shop"]
VRF = ["Context", TENANT, "blue"]
BD = ["BridgeDomain", TENANT, "bd-web"]
APP = ["ApplicationProfile", TENANT, "store"]
EPG = ["EndpointGroup", APP, "web"]
PORT = "topology/pod-1/paths-101/pathep-[eth1/8]"
BINDING = ["StaticBinding", EPG, ["AccessPath", FABRIC, PORT]]
BD_DN = "uni/tn-shop/BD-bd-web"
EPG_DN = "uni/tn-shop/ap-store/epg-web"
BINDING_DN = f"{EPG_DN}/rspathAtt-[{PORT}]"


def record(key: list, fields: dict | None = None, refs: dict | None = None) -> dict:
    """Build a record."""
    return {"key": key, "fields": fields or {}, "refs": refs or {}}


def op(name: str, before: dict | None, after: dict | None, **extra: object) -> dict:
    """Build an operation."""
    key = (after or before)["key"]
    return {"op": name, "key": key, "target": key[0], "before": before, "after": after, **extra}


BD_RECORD = record(BD, {"arp_flooding": True, "unicast_routing": False}, {"context": VRF})


class PrepareTests(TestCase):
    """What would be sent for a set of record operations."""

    def test_update_sends_only_what_differs_and_guards_against_surprises(self) -> None:
        after = record(BD, {"arp_flooding": True, "unicast_routing": True}, {"context": VRF})
        live = {BD_DN: {"arpFlood": "yes", "unicastRoute": "no", "descr": "set by hand"}, "uni/tn-shop": {}}
        plan = prepare([op("update", BD_RECORD, after)], live)
        self.assertEqual([item["set"] for item in plan.operations], [{"unicastRoute": "yes"}])
        self.assertEqual(plan.operations[0]["was"], {"unicastRoute": "no"})
        body = build_requests(plan.operations)[0]["body"]
        self.assertEqual(body["fvTenant"]["attributes"], {"dn": "uni/tn-shop", "status": "modified"})
        change = body["fvTenant"]["children"][0]["fvBD"]["attributes"]
        self.assertEqual(change, {"dn": BD_DN, "unicastRoute": "yes", "status": "modified"})

    def test_value_that_is_already_live_is_not_sent_again(self) -> None:
        after = record(BINDING, {"encap_vid": 130})
        live = {BINDING_DN: {"encap": "vlan-130"}, EPG_DN: {}, "uni/tn-shop/ap-store": {}, "uni/tn-shop": {}}
        plan = prepare([op("update", record(BINDING, {"encap_vid": 120}), after)], live)
        self.assertEqual((plan.operations, plan.blockers), ([], []))

    def test_new_design_is_nested_and_missing_pieces_are_named(self) -> None:
        operations = [op("create", None, record(APP)), op("create", None, record(EPG, {}, {"bridge_domain": BD}))]
        plan = prepare(operations, {"uni/tn-shop": {}, BD_DN: {"name": "bd-web"}})
        self.assertEqual(plan.blockers, [])
        app = build_requests(plan.operations)[0]["body"]["fvTenant"]["children"][0]["fvAp"]
        self.assertEqual(app["attributes"]["status"], "created")
        relation = app["children"][0]["fvAEPg"]["children"][0]["fvRsBd"]["attributes"]
        self.assertEqual((relation["tnFvBDName"], relation["status"]), ("bd-web", "created,modified"))

        plan = prepare(operations, {"uni/tn-shop": None})
        self.assertIn("EPG web needs bridge domain bd-web, which isn't on the APIC.", plan.blockers)
        self.assertIn("Tenant shop isn't on the APIC.", " ".join(plan.blockers))

    def test_saved_design_is_created_and_existing_objects_are_left_alone(self) -> None:
        operations = [op("noop", record(APP), record(APP))]
        self.assertEqual(prepare(operations, {"uni/tn-shop": {}}).operations[0]["action"], "create")
        self.assertEqual(
            prepare(operations, {"uni/tn-shop": {}, "uni/tn-shop/ap-store": {"descr": "x"}}).operations, []
        )

    def test_object_that_exists_with_other_settings_is_not_overwritten(self) -> None:
        live = {"uni/tn-shop": {}, BD_DN: {"arpFlood": "no"}, "uni/tn-shop/ctx-blue": {}}
        plan = prepare([op("create", None, BD_RECORD)], live)
        self.assertIn("already exists on the APIC with different settings", plan.blockers[0])

    def test_parent_removal_covers_its_children(self) -> None:
        live = {"uni/tn-shop": {}, "uni/tn-shop/ap-store": {}, EPG_DN: {}, BINDING_DN: {}}
        operations = [op("delete", record(key), None) for key in (APP, EPG, BINDING)]
        plan = prepare(operations, live)
        self.assertEqual([item["dn"] for item in plan.operations], ["uni/tn-shop/ap-store"])

    def test_orchestrator_is_refused_and_other_tools_are_mentioned(self) -> None:
        after = record(BD, {"arp_flooding": False, "unicast_routing": False}, {"context": VRF})
        operations = [op("update", BD_RECORD, after)]
        live = {"uni/tn-shop": {}, BD_DN: {"arpFlood": "yes", "annotation": "orchestrator:msc-shadow:no"}}
        self.assertIn("Nexus Dashboard Orchestrator", prepare(operations, live).blockers[0])
        live[BD_DN]["annotation"] = "orchestrator:ansible"
        plan = prepare(operations, live)
        self.assertEqual(plan.blockers, [])
        self.assertIn("managed by ansible", plan.warnings[0])

    def test_system_tenants_and_unsupported_records_are_refused(self) -> None:
        cases = {
            "system tenant": record(["Filter", ["AciTenant", FABRIC, "common"], "web"]),
            "micro-EPGs": record(EPG, {"epg_type": "micro"}),
            "tenant policy only": record(["VlanPool", FABRIC, "pool", "static"]),
            "TCP and UDP": record(["FilterEntry", ["Filter", TENANT, "f"], "e"], {"ip_protocol": "icmp"}),
        }
        for expected, item in cases.items():
            with self.subTest(expected=expected):
                self.assertIn(expected, why_unwritable(item["key"], item["fields"]))
                self.assertTrue(prepare([op("create", None, item)], {}).blockers)
                self.assertEqual(prepare([op("noop", item, item)], {}).blockers, [])

    def test_undo_is_refused_after_another_edit(self) -> None:
        undo = op(
            "update", BD_RECORD, BD_RECORD, attributes={BD_DN: {"arpFlood": "no"}}, expect={BD_DN: {"arpFlood": "yes"}}
        )
        self.assertIn(BD_DN, needed_dns([undo]))
        self.assertEqual(prepare([undo], {"uni/tn-shop": {}, BD_DN: {"arpFlood": "yes"}}).blockers, [])
        self.assertIn(
            "changed again since", prepare([undo], {"uni/tn-shop": {}, BD_DN: {"arpFlood": "no"}}).blockers[0]
        )

    def test_large_changes_are_split_without_separating_relations(self) -> None:
        records = [
            record(["EndpointGroup", APP, f"e{n}"], {"description": "x" * 120}, {"bridge_domain": BD})
            for n in range(6000)
        ]
        live = {"uni/tn-shop": {}, "uni/tn-shop/ap-store": {}, BD_DN: {}}
        requests = build_requests(prepare([op("create", None, item) for item in records], live).operations)
        self.assertGreater(len(requests), 1)
        self.assertEqual(sum(len(item["dns"]) for item in requests), 12000)
        self.assertFalse(any(item["dns"][0].endswith("/rsbd") for item in requests))


class CheckTests(TestCase):
    """Noticing what moved, and what did not arrive."""

    def test_moved_objects_are_described(self) -> None:
        reviewed = {BD_DN: {"arpFlood": "yes"}, EPG_DN: None, "uni/tn-shop": {}}
        self.assertEqual(moved_since(reviewed, {BD_DN: {"arpFlood": "yes"}, "uni/tn-shop": {"descr": "new"}}), [])
        moved = moved_since(reviewed, {BD_DN: {"arpFlood": "no"}, EPG_DN: {"name": "web"}})
        self.assertEqual(
            moved, ["Bridge domain bd-web was changed (arpFlood)", "EPG web was added", "Tenant shop was removed"]
        )

    def test_confirm_understands_equivalent_values(self) -> None:
        entry_dn = "uni/tn-shop/flt-web/e-https"
        sent = [
            {"action": "create", "dn": entry_dn, "class": "vzEntry", "set": {"dFromPort": "443"}},
            {"action": "delete", "dn": EPG_DN, "class": "fvAEPg", "set": {}},
        ]
        self.assertEqual(set(confirm(sent, {entry_dn: {"dFromPort": "https"}}).values()), {"confirmed"})
        wrong = confirm(sent, {entry_dn: {"dFromPort": "80"}, EPG_DN: {}})
        self.assertEqual(wrong, {entry_dn: "Different on the APIC: dFromPort.", EPG_DN: "Still on the APIC."})

    def test_copy_for_restore_drops_generated_values_and_finds_extras(self) -> None:
        node = {
            "fvAEPg": {
                "attributes": {"name": "web", "dn": "", "userdom": ":all:"},
                "children": [
                    {"fvRsPathAtt": {"attributes": {"tDn": PORT, "encap": "vlan-9"}}},
                    {"fvRsCustQosPol": {"attributes": {"tnQosCustomPolName": ""}}},
                    {"fvRsSecInherited": {"attributes": {"tDn": "uni/tn-shop/ap-a/epg-b"}}},
                ],
            }
        }
        tree = restorable_tree(node, EPG_DN)
        self.assertEqual(tree["fvAEPg"]["attributes"], {"dn": EPG_DN, "name": "web"})
        self.assertEqual(len(tree["fvAEPg"]["children"]), 3)
        self.assertEqual(
            extra_children(node, EPG_DN, {EPG_DN, BINDING_DN}), ["fvRsSecInherited uni/tn-shop/ap-a/epg-b"]
        )
        self.assertEqual(len(extra_children(node, EPG_DN, {EPG_DN})), 2)
        node["fvAEPg"]["attributes"]["ownerKey"] = ""
        self.assertFalse(has_secret(node))
        node["fvAEPg"]["children"].append({"bgpPeerP": {"attributes": {"password": ""}}})
        self.assertTrue(has_secret(node))


class EventTests(TestCase):
    """Sentences for real audit records."""

    def _sentence(self, dn: str, action: str, change_set: str, cls: str = "") -> str:
        rows = readable_values(cls, parse_change_set(action, change_set))
        key, part = locate_record(FABRIC, dn)
        return summarize(dn, action, rows, key, part, "RsX created")

    def test_sentences(self) -> None:
        where = "(EPG web, application store, tenant shop)"
        cases = (
            (
                BINDING_DN,
                "created",
                f"encap:vlan-130, instrImedcy:immediate, tDn:{PORT}",
                "fvRsPathAtt",
                f"VLAN 130 added to leaf 101 port 1/8 {where}",
            ),
            (
                BINDING_DN,
                "modified",
                "encap (Old: vlan-130, New: vlan-140)",
                "fvRsPathAtt",
                f"Leaf 101 port 1/8: VLAN changed from 130 to 140 {where}",
            ),
            (
                BD_DN,
                "modified",
                "unicastRoute (Old: yes, New: no)",
                "fvBD",
                "Bridge domain bd-web: unicast routing changed from yes to no (tenant shop)",
            ),
            (BD_DN, "deleted", "", "fvBD", "Bridge domain bd-web removed (tenant shop)"),
            (
                f"{EPG_DN}/rsprov-web-api",
                "created",
                "tnVzBrCPName:web-api",
                "fvRsProv",
                "EPG web now provides contract web-api (application store, tenant shop)",
            ),
            (
                f"{EPG_DN}/rsbd",
                "modified",
                "tnFvBDName (Old: a, New: b)",
                "fvRsBd",
                "EPG web moved from bridge domain a to b (application store, tenant shop)",
            ),
        )
        for dn, action, change_set, cls, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(self._sentence(dn, action, change_set, cls), expected)

    def test_values_with_commas_and_colons_survive(self) -> None:
        rows = parse_change_set(
            "modified", "descr (Old: a, b, New: c: d), arpFlood (Old: no, New: yes), userdom (Old: x, New: y)"
        )
        self.assertEqual(
            [(r["attr"], r["old"], r["new"]) for r in rows], [("descr", "a, b", "c: d"), ("arpFlood", "no", "yes")]
        )

    def test_automatic_relations_are_noise_but_configured_ones_are_not(self) -> None:
        self.assertTrue(is_automatic(f"{EPG_DN}/rscustQosPol", "created", []))
        self.assertTrue(is_automatic(f"{BD_DN}/rsbdToEpRet", "created", [{"attr": "resolveAct"}]))
        self.assertFalse(is_automatic(f"{EPG_DN}/rscustQosPol", "modified", [{"attr": "tnQosCustomPolName"}]))
        self.assertFalse(is_automatic(BINDING_DN, "created", []))
