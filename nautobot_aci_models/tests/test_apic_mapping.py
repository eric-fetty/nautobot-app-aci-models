"""APIC attribute mapping round trips."""

from __future__ import annotations

from unittest import TestCase

from nautobot_aci_models.adapters.apic_mapping import decode_attributes, encode_attributes


class ApicMappingTests(TestCase):
    """What a deployment writes, the comparison reads back unchanged."""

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
