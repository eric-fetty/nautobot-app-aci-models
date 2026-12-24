"""APIC renderer scope, omitted-setting warnings, and attribute mapping round trips."""

from __future__ import annotations

from unittest import TestCase

from nautobot_aci_models.adapters.apic import ApicAdapter
from nautobot_aci_models.adapters.apic_mapping import decode_attributes, encode_attributes

FABRIC = ["Fabric", "east"]
FABRIC_RECORD = {"key": FABRIC, "fields": {"cluster_kind": "physical", "deployment": "standard"}, "refs": {}}


def tenant_records(name: str) -> list[dict]:
    """Build one record of every allowlisted type inside a tenant."""
    tenant = ["AciTenant", FABRIC, name]
    context = ["Context", tenant, "vrf"]
    bridge_domain = ["BridgeDomain", tenant, "bd"]
    app = ["ApplicationProfile", tenant, "app"]
    epg = ["EndpointGroup", app, "epg"]
    contract = ["Contract", tenant, "standard", "ctr"]
    subject = ["Subject", contract, "subj"]
    flt = ["Filter", tenant, "flt"]
    path = ["AccessPath", FABRIC, "topology/pod-1/paths-101/pathep-[eth1/7]"]
    return [
        {"key": tenant, "fields": {}, "refs": {}},
        {"key": context, "fields": {}, "refs": {}},
        {"key": bridge_domain, "fields": {}, "refs": {"context": context}},
        {"key": ["GatewaySubnet", bridge_domain, "10.0.0.1/24"], "fields": {}, "refs": {}},
        {"key": app, "fields": {}, "refs": {}},
        {"key": epg, "fields": {}, "refs": {"bridge_domain": bridge_domain}},
        {"key": ["EpgDomain", epg, ["Domain", FABRIC, "physical", "", "phys"]], "fields": {}, "refs": {}},
        {"key": ["StaticBinding", epg, path], "fields": {"encap_vid": 10}, "refs": {}},
        {"key": flt, "fields": {}, "refs": {}},
        {"key": ["FilterEntry", flt, "e"], "fields": {"ip_protocol": "tcp", "dst_port_from": 80}, "refs": {}},
        {"key": contract, "fields": {"scope": "application"}, "refs": {}},
        {"key": subject, "fields": {}, "refs": {}},
        {"key": ["SubjectFilter", subject, "both", flt], "fields": {}, "refs": {}},
        {"key": ["ContractBinding", epg, "provide", contract], "fields": {}, "refs": {}},
    ]


class ApicRendererTests(TestCase):
    """The plan stays inside its allowlist and says what it leaves out."""

    def render(self, records: list[dict]) -> dict:
        """Render records and return the artifact."""
        result = ApicAdapter().render(FABRIC, [FABRIC_RECORD, *records])
        self.assertIsNotNone(result.artifact, [f.message for f in result.findings])
        return result.artifact

    def test_system_tenants_are_never_rendered(self) -> None:
        for name in ("common", "infra", "mgmt"):
            with self.subTest(tenant=name):
                records = tenant_records(name)
                artifact = self.render(records)
                self.assertEqual(artifact["operations"], [])
                self.assertEqual(len(artifact["warnings"]), len(records))

    def test_user_tenant_renders_valid_apic_values(self) -> None:
        operations = {op["key"]: op for op in self.render(tenant_records("shop"))["operations"]}
        contract = operations["ctr:shop/ctr"]["body"]["vzBrCP"]["attributes"]
        self.assertEqual(contract["scope"], "application-profile")
        entry = operations["fent:shop/flt/e"]["body"]["vzEntry"]["attributes"]
        self.assertEqual((entry["dFromPort"], entry["dToPort"]), ("80", "80"))

    def test_dependencies_only_name_rendered_operations(self) -> None:
        common_bd = ["BridgeDomain", ["AciTenant", FABRIC, "common"], "default"]
        records = [r for r in tenant_records("shop") if r["key"][0] in ("AciTenant", "ApplicationProfile")]
        epg = ["EndpointGroup", ["ApplicationProfile", ["AciTenant", FABRIC, "shop"], "app"], "epg"]
        operations = self.render([*records, {"key": epg, "fields": {}, "refs": {"bridge_domain": common_bd}}])[
            "operations"
        ]
        keys = {op["key"] for op in operations}
        self.assertTrue(all(set(op["depends_on"]) <= keys for op in operations))

    def test_configured_settings_are_rendered_or_reported(self) -> None:
        records = tenant_records("shop")
        records[1]["fields"] = {"preferred_group_enabled": True}
        records[2]["fields"] = {"mac": "00:22:bd:00:00:01", "l2_multicast_flood": "opt_flood", "intersite_bum": True}
        artifact = self.render(records)
        attrs = next(op for op in artifact["operations"] if op["key"] == "bd:shop/bd")["body"]["fvBD"]["attributes"]
        self.assertEqual((attrs["mac"], attrs["intersiteBumTrafficAllow"]), ("00:22:bd:00:00:01", "yes"))
        self.assertEqual(len(artifact["warnings"]), 2)
        self.assertIn("preferred_group_enabled", artifact["warnings"][0])
        self.assertIn("l2_multicast_flood", artifact["warnings"][1])


class ApicMappingTests(TestCase):
    """What the renderer writes, the comparison reads back unchanged."""

    def test_round_trip(self) -> None:
        cases = {
            "fvBD": {"unicast_routing": False, "multi_dest_flood": "encap_flood", "ep_move_detect": True},
            "fvAEPg": {"preferred_group_member": True, "intra_epg_isolation": True, "qos_class": "level1"},
            "fvSubnet": {"scope_public": True, "scope_shared": True, "ctrl_nd": True, "is_virtual": False},
            "fvRsDomAtt": {"deployment_immediacy": "lazy", "resolution_immediacy": "pre_provision"},
            "fvRsPathAtt": {"encap_vid": 120, "primary_vid": 121, "mode": "native"},
            "vzEntry": {"ip_protocol": "tcp", "dst_port_from": 443, "tcp_flags": ["est"], "stateful": True},
            "vzBrCP": {"scope": "application", "dscp": "EF"},
            "vzRsSubjFiltAtt": {"action": "deny", "log": True},
        }
        for vendor_class, fields in cases.items():
            with self.subTest(vendor_class=vendor_class):
                decoded = decode_attributes(vendor_class, encode_attributes(vendor_class, fields))
                self.assertEqual({name: decoded.get(name) for name in fields}, fields)

    def test_named_ports_and_unset_values(self) -> None:
        decoded = decode_attributes("vzEntry", {"dFromPort": "https", "sFromPort": "unspecified", "prot": "tcp"})
        self.assertEqual(decoded, {"dst_port_from": 443, "src_port_from": None, "ip_protocol": "tcp"})
