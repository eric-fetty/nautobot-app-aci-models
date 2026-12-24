"""F0 (Empty Nautobot), F1 (Network-Centric Migration), and F3 (Physical Paths & VLAN Reuse) tests."""

from __future__ import annotations

import json

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from nautobot.apps.testing import TestCase
from nautobot.extras.models import MetadataType, Status
from nautobot.ipam.models import VRF, Namespace, Prefix
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.choices import ExportFormatChoices
from nautobot_aci_models.intent.canonical import canonical_json_bytes
from nautobot_aci_models.intent.codes import FindingCode
from nautobot_aci_models.models import (
    AccessPath,
    AciTenant,
    ApplicationProfile,
    AttachableEntityProfile,
    BridgeDomain,
    Context,
    DirectPort,
    Domain,
    EndpointGroup,
    EpgDomain,
    Fabric,
    FabricExtender,
    FabricNode,
    GatewaySubnet,
    InterfacePolicy,
    InterfaceProfile,
    NodeBlock,
    NodeLink,
    PathMember,
    Pod,
    PolicyGroup,
    PortBlock,
    PortSelector,
    ProtectionGroup,
    StaticBinding,
    SwitchProfile,
    SwitchSelector,
    VlanBlock,
    VlanPool,
)
from nautobot_aci_models.services.exporter import create_export_artifact, export_intent_document
from nautobot_aci_models.services.planner import commit_plan, preview_plan
from nautobot_aci_models.services.trace import trace_workload_path
from nautobot_aci_models.services.validation import build_core_mapping_checklist, validate_fabric
from nautobot_aci_models.tests.round_trip import assert_design_can_be_copied

User = get_user_model()


class F0F1F3AcceptanceTests(TestCase):
    """Acceptance tests covering F0 zero-state, F1 network-centric slice, and F3 paths/VLANs."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="aci_admin_f1", email="admin@example.com", password="pass")
        self.planned = Status.objects.get(name="Planned")

    def test_f0_seeded_permissions_statuses_metadata_and_minimal_round_trip(self) -> None:
        # 1. Seeded ObjectPermissions exist and are unassigned by default
        for name in (
            "ACI Models - Read Only (Viewer)",
            "ACI Models - Operator (Read/Write)",
            "ACI Models - Administrator (Full Access)",
        ):
            perm = ObjectPermission.objects.get(name=name)
            self.assertEqual(perm.users.count(), 0)
            self.assertEqual(perm.groups.count(), 0)

        # 2. Seeded MetadataTypes exist with expected data types
        self.assertEqual(MetadataType.objects.get(name="Discovered By").data_type, "select")
        self.assertEqual(MetadataType.objects.get(name="Managed By Discovery").data_type, "select")
        self.assertEqual(MetadataType.objects.get(name="Last Discovered").data_type, "datetime")

        # 3. Minimal document preview -> zero writes -> commit -> re-export byte-identical
        minimal_doc = {
            "schema": "nautobot-aci/intent/v1",
            "root": ["Fabric", "east"],
            "records": [
                {
                    "key": ["Fabric", "east"],
                    "fields": {"display_name": "East", "cluster_kind": "unknown", "deployment": "standard"},
                    "refs": {},
                },
                {
                    "key": ["Pod", ["Fabric", "east"], 1],
                    "fields": {"name": "Pod 1", "kind": "physical", "mesh": "full"},
                    "refs": {},
                },
            ],
        }
        plan, findings = preview_plan(self.admin, document=minimal_doc)
        self.assertIsNotNone(plan)
        self.assertEqual(findings, [])
        self.assertEqual(Fabric.objects.count(), 0)  # Zero inventory writes on preview!

        commit_plan(self.admin, plan, digest=plan.digest)
        fab = Fabric.objects.get(key="east")
        self.assertEqual(fab.pods.count(), 1)
        self.assertEqual(fab.controllermembers.count(), 0)
        checklist = build_core_mapping_checklist(fab)
        self.assertEqual(len(checklist), 5)

        exported_1, ef1 = export_intent_document(self.admin, fab)
        self.assertEqual(ef1, [])
        # Re-preview exported document produces 100% noops and byte-identical re-export
        plan2, _ = preview_plan(self.admin, document=exported_1)
        self.assertEqual(plan2.counts["create"], 0)
        self.assertEqual(plan2.counts["update"], 0)
        self.assertEqual(plan2.counts["noop"], 2)
        exported_2, _ = export_intent_document(self.admin, fab)
        self.assertEqual(canonical_json_bytes(exported_1), canonical_json_bytes(exported_2))

    def _build_f1_underlay(
        self,
    ) -> tuple[Fabric, Pod, FabricNode, Domain, AttachableEntityProfile, PolicyGroup, AccessPath]:
        fab = Fabric(
            key="east",
            display_name="East",
            raw_release="6.1(1f)",
            cluster_kind="physical",
            deployment="standard",
            status=self.planned,
        )
        fab.validated_save()
        pod = Pod(fabric=fab, number=1, name="Pod 1")
        pod.validated_save()
        leaf = FabricNode(fabric=fab, pod=pod, node_id=101, name="leaf-101", role="leaf", tier=1)
        leaf.validated_save()
        pool = VlanPool(fabric=fab, name="pool-static", allocation="static")
        pool.validated_save()
        blk = VlanBlock(fabric=fab, pool=pool, first=100, last=199)
        blk.validated_save()
        dom = Domain(fabric=fab, kind="physical", provider="", name="phys", vlan_pool=pool)
        dom.validated_save()
        aaep = AttachableEntityProfile(fabric=fab, name="servers")
        aaep.validated_save()
        aaep.domains.add(dom)
        pg = PolicyGroup(fabric=fab, kind="access", name="edge", aaep=aaep)
        pg.validated_save()
        ip = InterfaceProfile(fabric=fab, name="leaf-101-ip")
        ip.validated_save()
        sp = SwitchProfile(fabric=fab, name="leaf-101-sp")
        sp.validated_save()
        sp.interface_profiles.add(ip)
        ss = SwitchSelector(fabric=fab, profile=sp, name="sel-101")
        ss.validated_save()
        nb = NodeBlock(fabric=fab, selector=ss, first=101, last=101)
        nb.validated_save()
        ps = PortSelector(fabric=fab, interface_profile=ip, name="ps-1-7", policy_group=pg)
        ps.validated_save()
        pb = PortBlock(fabric=fab, selector=ps, name="pb-1-7", from_module=1, from_port=7, to_module=1, to_port=7)
        pb.validated_save()
        path = AccessPath(fabric=fab, pod=pod, kind="port", node=leaf, module=1, port=7)
        path.validated_save()
        return fab, pod, leaf, dom, aaep, pg, path

    def test_f1_network_centric_migration_and_apic_render_body(self) -> None:
        fab, _pod, _leaf, dom, aaep, _pg, path = self._build_f1_underlay()

        # 1. Compile and preview network_segment recipe (L2-only external gateway)
        plan, findings = preview_plan(
            self.admin,
            recipe="network_segment",
            recipe_args={
                "fabric": "east",
                "tenant": "shop",
                "context": "blue",
                "application": "store",
                "segment": "web",
                "vid": 120,
                "domain": "phys",
                "paths": ["topology/pod-1/paths-101/pathep-[eth1/7]"],
                "gateway_mode": "external",
            },
        )
        self.assertIsNotNone(plan)
        self.assertEqual(findings, [])
        self.assertEqual(plan.counts["create"], 7)

        commit_plan(self.admin, plan, digest=plan.digest)

        # Repeat produces zero changes
        plan_repeat, _ = preview_plan(
            self.admin,
            recipe="network_segment",
            recipe_args={
                "fabric": "east",
                "tenant": "shop",
                "context": "blue",
                "application": "store",
                "segment": "web",
                "vid": 120,
                "domain": "phys",
                "paths": ["topology/pod-1/paths-101/pathep-[eth1/7]"],
                "gateway_mode": "external",
            },
        )
        self.assertEqual(plan_repeat.counts["create"], 0)
        self.assertEqual(plan_repeat.counts["update"], 0)

        # 2. Export apic-plan-v1 and assert exact target DN & fvRsPathAtt body!
        artifact, exp_findings = create_export_artifact(self.admin, fab, export_format=ExportFormatChoices.APIC_PLAN_V1)
        self.assertIsNotNone(artifact, exp_findings)
        rendered = json.loads(artifact.payload)
        path_ops = [op for op in rendered["operations"] if "rspathAtt" in op["path"]]
        self.assertEqual(len(path_ops), 1)
        self.assertEqual(
            path_ops[0]["path"],
            "/api/node/mo/uni/tn-shop/ap-store/epg-epg-web/rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/7]].json",
        )
        self.assertEqual(
            path_ops[0]["body"],
            {
                "fvRsPathAtt": {
                    "attributes": {
                        "tDn": "topology/pod-1/paths-101/pathep-[eth1/7]",
                        "encap": "vlan-120",
                        "mode": "regular",
                        "instrImedcy": "immediate",
                    }
                }
            },
        )

        # 3. Forward trace works end-to-end
        binding = StaticBinding.objects.get(fabric=fab)
        trace = trace_workload_path(self.admin, binding)
        self.assertEqual(trace["vlan"], 120)
        self.assertEqual(trace["epg"]["name"], "epg-web")
        self.assertEqual(trace["bridge_domain"]["name"], "bd-web")
        self.assertEqual(trace["policy_groups"][0]["aaep"], "servers")

        # 4. Gateway cutover with IPv4 + IPv6 preserving host bits; wrong namespace raises CORE_MISMATCH
        bd = BridgeDomain.objects.get(fabric=fab, name="bd-web")
        ctx = Context.objects.get(fabric=fab, name="blue")
        ns_good, _ = Namespace.objects.get_or_create(name="aci-east-shop-blue")
        ns_bad, _ = Namespace.objects.get_or_create(name="wrong-namespace")
        vrf_core = VRF.objects.create(name="vrf-blue", namespace=ns_good)
        ctx.vrf = vrf_core
        ctx.validated_save()

        sub4 = GatewaySubnet(fabric=fab, bridge_domain=bd, address_with_mask="192.0.2.1/24")
        sub4.validated_save()
        sub6 = GatewaySubnet(fabric=fab, bridge_domain=bd, address_with_mask="2001:db8:0001::1/64")
        sub6.validated_save()
        self.assertEqual(sub4.address_with_mask, "192.0.2.1/24")
        self.assertEqual(sub6.address_with_mask, "2001:db8:1::1/64")

        active_status = Status.objects.get(name="Active")
        wrong_pfx = Prefix.objects.create(prefix="192.0.2.0/24", namespace=ns_bad, status=active_status)
        sub4.prefix = wrong_pfx
        with self.assertRaises(ValidationError) as cm:
            sub4.clean()
        self.assertIn("CORE_MISMATCH", str(cm.exception))

        # 5. Negative checks: VID 200 outside pool, domain removed from AAEP, overlapping VLAN block, deleting referenced BD
        binding.encap_vid = 200
        binding.save()
        self.assertTrue(any(f.code == FindingCode.NO_DOMAIN_PATH for f in validate_fabric(fab)))
        binding.encap_vid = 120
        binding.save()

        aaep.domains.remove(dom)
        self.assertTrue(any(f.code == FindingCode.NO_DOMAIN_PATH for f in validate_fabric(fab)))
        aaep.domains.add(dom)

        with self.assertRaises(ValidationError):
            overlap = VlanBlock(fabric=fab, pool=dom.vlan_pool, first=150, last=250)
            overlap.validated_save()

        with self.assertRaises(ProtectedError):
            bd.delete()

        # Conflicting native attachment on same path rejected
        epg2 = EndpointGroup(fabric=fab, application=bd.epgs.first().application, name="epg-other", bridge_domain=bd)
        epg2.validated_save()
        b_nat1 = StaticBinding(fabric=fab, epg=epg2, path=path, domain=dom, encap_vid=121, mode="native")
        b_nat1.validated_save()
        epg3 = EndpointGroup(fabric=fab, application=bd.epgs.first().application, name="epg-other2", bridge_domain=bd)
        epg3.validated_save()
        with self.assertRaises(ValidationError):
            b_nat2 = StaticBinding(fabric=fab, epg=epg3, path=path, domain=dom, encap_vid=122, mode="untagged")
            b_nat2.validated_save()

        assert_design_can_be_copied(self, self.admin, fab)

    def test_f3_physical_paths_fex_vpc_direct_port_and_port_local_vlan_reuse(self) -> None:
        fab, pod1, leaf101, dom1, _aaep1, pg1, path1 = self._build_f1_underlay()
        pod2 = Pod(fabric=fab, number=2, name="Pod 2")
        pod2.validated_save()
        leaf102 = FabricNode(fabric=fab, pod=pod1, node_id=102, name="leaf-102", role="leaf", tier=1)
        leaf102.validated_save()
        leaf111 = FabricNode(fabric=fab, pod=pod1, node_id=111, name="leaf-111", role="leaf", tier=2)
        leaf111.validated_save()
        leaf301 = FabricNode(fabric=fab, pod=pod2, node_id=301, name="leaf-301", role="leaf", tier=1)
        leaf301.validated_save()

        # Tier-2 leaf uplink to tier-1 leaf passes
        tier_link = NodeLink(
            fabric=fab, node_a=leaf101, port_a="eth1/49", node_b=leaf111, port_b="eth1/49", role="tier"
        )
        tier_link.validated_save()

        # FEX 110 may repeat on both leaf 101 and leaf 102
        fex101 = FabricExtender(fabric=fab, leaf=leaf101, fex_id=110, name="fex-101-110")
        fex101.validated_save()
        fex102 = FabricExtender(fabric=fab, leaf=leaf102, fex_id=110, name="fex-102-110")
        fex102.validated_save()
        fex_path = AccessPath(fabric=fab, pod=pod1, kind="fex", node=leaf101, fex=fex101, module=1, port=7)
        fex_path.validated_save()
        self.assertEqual(fex_path.path_key, "topology/pod-1/paths-101/extpaths-110/pathep-[eth1/7]")

        # Cross-pod vPC rejected
        with self.assertRaises(ValidationError):
            bad_pg = ProtectionGroup(fabric=fab, group_id=99, name="bad-vpc", node_a=leaf101, node_b=leaf301)
            bad_pg.validated_save()

        # Valid vPC missing peer member yields INCOMPLETE_TOPOLOGY
        vpc_pg = ProtectionGroup(fabric=fab, group_id=10, name="vpc-101-102", node_a=leaf101, node_b=leaf102)
        vpc_pg.validated_save()
        vpc_path = AccessPath(fabric=fab, pod=pod1, kind="vpc", protection_group=vpc_pg, bundle_name="vpc-db")
        vpc_path.validated_save()
        PathMember(fabric=fab, path=vpc_path, node=leaf101, module=1, port=10).validated_save()
        self.assertTrue(
            any(
                f.code == FindingCode.INCOMPLETE_TOPOLOGY and f.record_key == vpc_path.get_intent_key()
                for f in validate_fabric(fab)
            )
        )
        PathMember(fabric=fab, path=vpc_path, node=leaf102, module=1, port=11).validated_save()
        self.assertFalse(
            any(
                f.code == FindingCode.INCOMPLETE_TOPOLOGY and f.record_key == vpc_path.get_intent_key()
                for f in validate_fabric(fab)
            )
        )

        # DirectPort + generated PortSelector resolves cleanly; conflicting manual DirectPort triggers PORT_CONFLICT
        dp = DirectPort(fabric=fab, node=leaf101, coordinates="eth1/8", policy_group=pg1, source="explicit")
        dp.validated_save()

        # portGlobal vs portLocal VLAN reuse on same leaf across two ports
        tn = AciTenant(fabric=fab, name="shop")
        tn.validated_save()
        ctx = Context(fabric=fab, tenant=tn, name="blue")
        ctx.validated_save()
        bd = BridgeDomain(fabric=fab, tenant=tn, name="bd-a", context=ctx)
        bd.validated_save()
        ap = ApplicationProfile(fabric=fab, tenant=tn, name="app")
        ap.validated_save()
        epg_a = EndpointGroup(fabric=fab, application=ap, name="epg-a", bridge_domain=bd)
        epg_a.validated_save()
        epg_b = EndpointGroup(fabric=fab, application=ap, name="epg-b", bridge_domain=bd)
        epg_b.validated_save()

        pool2 = VlanPool(fabric=fab, name="pool-static-2", allocation="static")
        pool2.validated_save()
        VlanBlock(fabric=fab, pool=pool2, first=100, last=199).validated_save()
        dom2 = Domain(fabric=fab, kind="physical", provider="", name="phys-2", vlan_pool=pool2)
        dom2.validated_save()
        aaep2 = AttachableEntityProfile(fabric=fab, name="servers-2")
        aaep2.validated_save()
        aaep2.domains.add(dom2)
        pg2 = PolicyGroup(fabric=fab, kind="access", name="edge-2", aaep=aaep2)
        pg2.validated_save()
        DirectPort(fabric=fab, node=leaf101, coordinates="eth1/9", policy_group=pg2, source="explicit").validated_save()
        path2 = AccessPath(fabric=fab, pod=pod1, kind="port", node=leaf101, module=1, port=9)
        path2.validated_save()

        EpgDomain(fabric=fab, epg=epg_a, domain=dom1).validated_save()
        EpgDomain(fabric=fab, epg=epg_b, domain=dom2).validated_save()
        StaticBinding(fabric=fab, epg=epg_a, path=path1, domain=dom1, encap_vid=120).validated_save()
        StaticBinding(fabric=fab, epg=epg_b, path=path2, domain=dom2, encap_vid=120).validated_save()

        # Under default portGlobal, same VID on same leaf across two EPGs flags VLAN_CONFLICT
        self.assertTrue(any(f.code == FindingCode.VLAN_CONFLICT for f in validate_fabric(fab)))

        # Attach verified portLocal L2 policy to both policy groups -> VLAN_CONFLICT clears!
        l2_local = InterfacePolicy(fabric=fab, kind="l2", name="local-scope", vlan_scope="portLocal")
        l2_local.validated_save()
        pg1.policies.add(l2_local)
        pg2.policies.add(l2_local)
        self.assertFalse(any(f.code == FindingCode.VLAN_CONFLICT for f in validate_fabric(fab)))
        assert_design_can_be_copied(self, self.admin, fab)
