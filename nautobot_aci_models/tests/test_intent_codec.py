"""T02 Zero-ORM intent codec, DN parser, topological graph, capability profiles, and recipe compiler tests."""

from __future__ import annotations

from unittest import TestCase

from nautobot_aci_models.intent import (
    CanonicalCodecError,
    FindingCode,
    build_access_path_dn,
    build_intent_json_schema,
    canonical_json_bytes,
    compile_application_tiers,
    compile_network_segment,
    compile_place_template,
    compile_segment_to_esg,
    compute_key_digest,
    detect_graph_cycles,
    evaluate_back_to_back_multipod,
    evaluate_release_and_form_factor,
    extract_rspath_target,
    make_slug_key,
    normalize_ip_interface,
    normalize_mac_address,
    normalize_strict_prefix,
    parse_access_path_dn,
    parse_apic_release,
    parse_strict_json,
    resolve_dependency_closure,
    sha256_canonical,
    sort_records_topologically,
    split_dn_segments,
    validate_intent_document,
    validate_slug_key,
)


class IntentCodecTests(TestCase):
    """Pure-Python T02 unit tests covering strict JSON, normalization, DNs, sorting, capabilities, and recipes."""

    def test_strict_json_rejects_duplicates_floats_nan_bom_and_depth(self) -> None:
        with self.assertRaises(CanonicalCodecError):
            parse_strict_json('{"a": 1, "a": 2}')
        with self.assertRaises(CanonicalCodecError):
            parse_strict_json('{"val": 1.5}')
        with self.assertRaises(CanonicalCodecError):
            parse_strict_json('{"val": NaN}')
        with self.assertRaises(CanonicalCodecError):
            parse_strict_json(b'\xef\xbb\xbf{"ok": true}')
        deep = "[" * 70 + "1" + "]" * 70
        with self.assertRaises(CanonicalCodecError):
            parse_strict_json(deep)

    def test_case_sensitivity_and_ip_normalization(self) -> None:
        self.assertNotEqual(
            compute_key_digest(["AciTenant", "east", "Shop"]), compute_key_digest(["AciTenant", "east", "shop"])
        )
        self.assertEqual(normalize_ip_interface("192.0.2.1/24"), "192.0.2.1/24")
        self.assertEqual(normalize_ip_interface("2001:db8:0001::0001/64"), "2001:db8:1::1/64")
        self.assertEqual(normalize_strict_prefix("2001:db8:0001::/64"), "2001:db8:1::/64")
        with self.assertRaises(CanonicalCodecError):
            normalize_strict_prefix("192.0.2.1/24")
        self.assertEqual(normalize_mac_address("AA-BB-CC-DD-EE-FF"), "aa:bb:cc:dd:ee:ff")
        self.assertEqual(normalize_mac_address("aabb.ccdd.eeff"), "aa:bb:cc:dd:ee:ff")

    def test_slug_key_from_display_name(self) -> None:
        self.assertEqual(make_slug_key("East ACI Fabric 1.0"), "east-aci-fabric-1-0")
        self.assertEqual(make_slug_key("Zürich / Prod"), "zurich-prod")
        self.assertEqual(make_slug_key("***"), "")
        self.assertEqual(validate_slug_key(make_slug_key("a" * 62 + " b")), "a" * 62)

    def test_access_path_dn_round_trip_and_bracket_depth(self) -> None:
        fixtures = [
            ("topology/pod-1/paths-101/pathep-[eth1/7]", "port"),
            ("topology/pod-1/paths-101/pathep-[eth1/7/1]", "port"),
            ("topology/pod-1/paths-101/pathep-[pc-db]", "pc"),
            ("topology/pod-1/protpaths-101-102/pathep-[vpc-db]", "vpc"),
            ("topology/pod-1/paths-101/extpaths-110/pathep-[eth1/7]", "fex"),
        ]
        for dn, expected_kind in fixtures:
            parsed = parse_access_path_dn(dn)
            self.assertEqual(parsed.kind, expected_kind)
            self.assertEqual(build_access_path_dn(parsed), dn)

        nested = "uni/tn-shop/ap-store/epg-epg-web/rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/7]]"
        segs = split_dn_segments(nested)
        self.assertEqual(len(segs), 5)
        self.assertEqual(extract_rspath_target(nested), "topology/pod-1/paths-101/pathep-[eth1/7]")

        # Invalid bracket, reversed vPC nodes, and malformed path
        for bad in (
            "topology/pod-1/paths-101/pathep-[eth1/7",
            "topology/pod-1/protpaths-102-101/pathep-[vpc-db]",
            "topology/pod-1/protpaths-101-102/pathep-[eth1/7]",
        ):
            with self.assertRaises(CanonicalCodecError):
                parse_access_path_dn(bad)

    def test_topological_sort_deterministic_and_cycle_detection(self) -> None:
        doc, findings = compile_network_segment(
            {
                "fabric": "east",
                "tenant": "shop",
                "context": "blue",
                "application": "store",
                "segment": "web",
                "vid": 120,
                "domain": "phys",
                "paths": ["topology/pod-1/paths-101/pathep-[eth1/7]"],
                "gateway_mode": "external",
            }
        )
        self.assertIsNotNone(doc)
        self.assertEqual(findings, [])
        forward, f1 = sort_records_topologically(doc["records"], allow_missing_external=True)
        backward, f2 = sort_records_topologically(list(reversed(doc["records"])), allow_missing_external=True)
        self.assertEqual(f1, [])
        self.assertEqual(f2, [])
        self.assertEqual(canonical_json_bytes(forward), canonical_json_bytes(backward))
        self.assertEqual(sha256_canonical(forward), sha256_canonical(backward))

        # Cycle detection
        cycles = detect_graph_cycles([("A", "B"), ("B", "C"), ("C", "A")])
        self.assertTrue(len(cycles) >= 1)

        # Dependency closure detects missing target
        _, miss_findings = resolve_dependency_closure(
            forward, target_keys=[["AciTenant", ["Fabric", "east"], "missing"]]
        )
        self.assertEqual(miss_findings[0].code, FindingCode.MISSING_REFERENCE)

    def test_recipes_and_intent_schema(self) -> None:
        schema = build_intent_json_schema()
        self.assertEqual(schema["properties"]["schema"]["const"], "nautobot-aci/intent/v1")

        # Application tiers recipe: web->api 8443, api->db 5432 (no web->db)
        app_doc, app_findings = compile_application_tiers(
            {
                "fabric": "west",
                "tenant": "shop",
                "application": "checkout",
                "context": "blue",
                "tiers": [
                    {"name": "web", "bd": "bd-app"},
                    {"name": "api", "bd": "bd-app"},
                    {"name": "db", "bd": "bd-db"},
                ],
                "flows": [
                    {"consumer": "web", "provider": "api", "protocol": "tcp", "port_from": 8443},
                    {"consumer": "api", "provider": "db", "protocol": "tcp", "port_from": 5432},
                ],
            }
        )
        self.assertIsNotNone(app_doc)
        self.assertEqual(app_findings, [])
        norm, vfindings = validate_intent_document(app_doc)
        self.assertIsNotNone(norm)
        self.assertEqual(vfindings, [])
        types = [r["key"][0] for r in norm["records"]]
        self.assertEqual(types.count("Contract"), 2)
        self.assertEqual(types.count("ContractBinding"), 4)

        # Segment to ESG recipe preserves EPGs and emits advisory
        esg_doc, esg_findings = compile_segment_to_esg(
            {
                "fabric": "east",
                "tenant": "shop",
                "application": "store",
                "context": "blue",
                "esgs": [
                    {"name": "esg-web", "selectors": [{"kind": "epg", "key": "epg-web"}]},
                ],
            }
        )
        self.assertIsNotNone(esg_doc)
        self.assertTrue(any(f.code == FindingCode.MIGRATION_ADVISORY for f in esg_findings))

        # Place template recipe
        tmpl_doc, tmpl_findings = compile_place_template(
            {
                "orchestrator": "ndo1",
                "template_name": "store",
                "family": "application",
                "mode": "multi_fabric",
                "schema": "commerce",
                "orchestrated_tenant": "shop",
                "sites": ["east", "west"],
            }
        )
        self.assertIsNotNone(tmpl_doc)
        self.assertEqual(tmpl_findings, [])

    def test_capability_and_release_gates(self) -> None:
        self.assertEqual(parse_apic_release("6.1(1f)"), (6, 1, 1))
        self.assertEqual(parse_apic_release("5.2(3e)"), (5, 2, 3))
        self.assertIsNone(parse_apic_release("invalid"))

        # Legacy virtual pod on 6.x blocked
        f_vpod = evaluate_release_and_form_factor(
            fabric_key="lab1",
            cluster_kind="physical",
            deployment="standard",
            raw_release="6.1(1f)",
            physical_members=3,
            virtual_members=0,
            has_legacy_virtual_pod=True,
        )
        self.assertTrue(any(f.code == FindingCode.MIGRATION_ADVISORY and f.is_blocking for f in f_vpod))

        # Mini ACI needs 1 physical + 2 virtual
        f_mini_ok = evaluate_release_and_form_factor(
            fabric_key="mini1",
            cluster_kind="mini",
            deployment="standard",
            raw_release="6.1(1f)",
            physical_members=1,
            virtual_members=2,
            has_legacy_virtual_pod=False,
        )
        self.assertEqual(f_mini_ok, [])

        # Back-to-back Multi-Pod gate
        self.assertEqual(
            evaluate_back_to_back_multipod(
                fabric_key="b2b", raw_release="6.1(1f)", pod_count=2, routing_protocol="ospf", has_remote_leaf=False
            ),
            [],
        )
        b2b_bad = evaluate_back_to_back_multipod(
            fabric_key="b2b", raw_release="5.1(2e)", pod_count=3, routing_protocol="bgp", has_remote_leaf=True
        )
        self.assertEqual(len(b2b_bad), 4)
