"""F2 (Application-Centric Coexistence & ESGs) and F7 (L2Out/L3Out, Services, FCoE, Multicast, Policies) tests."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Status

from nautobot_aci_models.intent.codes import FindingCode
from nautobot_aci_models.models import (
    AccessPath,
    AciTenant,
    ApplicationProfile,
    BdOutside,
    BgpPeer,
    BridgeDomain,
    ContainerMapping,
    Context,
    Contract,
    ContractBinding,
    ContractInheritance,
    ContractInterface,
    Domain,
    EndpointGroup,
    ExternalDomain,
    ExternalEpg,
    ExternalSubnet,
    Fabric,
    FabricNode,
    FabricPolicy,
    Filter,
    FilterEntry,
    GraphBinding,
    GraphEdge,
    GraphNode,
    Handoff,
    L2Attachment,
    L2Out,
    L3Out,
    LogicalInterfaceProfile,
    LogicalNodeProfile,
    ManagementAddress,
    ManagementEpg,
    MulticastPolicy,
    NextHop,
    Pod,
    ProtectionGroup,
    RedirectDestination,
    RedirectPolicy,
    RoutedAddress,
    RoutedAttachment,
    RoutedNode,
    RouteProfile,
    RouteTerm,
    SecurityGroup,
    SecuritySelector,
    ServiceCluster,
    ServiceConnector,
    ServiceGraph,
    SharedService,
    StaticBinding,
    StaticRoute,
    StorageAttachment,
    Subject,
    SubjectFilter,
    VsanBlock,
)
from nautobot_aci_models.services.planner import draft_change, save_design
from nautobot_aci_models.services.trace import preview_esg_migration, trace_contract
from nautobot_aci_models.services.validation import validate_fabric
from nautobot_aci_models.tests.round_trip import assert_design_can_be_copied

User = get_user_model()


class F2F7AcceptanceTests(TestCase):
    """Acceptance tests for F2 application policy/workloads and F7 north-south/services/storage."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="aci_admin_f2", email="a2@example.com", password="pass")
        self.planned = Status.objects.get(name="Planned")
        self.fab = Fabric(
            key="west", display_name="West", raw_release="6.1(1f)", cluster_kind="physical", status=self.planned
        )
        self.fab.validated_save()
        self.pod = Pod(fabric=self.fab, number=1, name="Pod 1")
        self.pod.validated_save()
        self.leaf1 = FabricNode(fabric=self.fab, pod=self.pod, node_id=101, name="leaf-101", role="leaf", tier=1)
        self.leaf1.validated_save()
        self.leaf2 = FabricNode(fabric=self.fab, pod=self.pod, node_id=102, name="leaf-102", role="leaf", tier=1)
        self.leaf2.validated_save()

    def test_f2_application_tiers_contracts_esgs_and_containers(self) -> None:
        # 1. Commit application_tiers recipe (web->api 8443, api->db 5432)
        change, findings = draft_change(
            self.admin,
            recipe="application_tiers",
            recipe_args={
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
            },
        )
        self.assertIsNotNone(change, findings)
        save_design(self.admin, change, digest=change.digest)

        ctr = Contract.objects.get(fabric=self.fab, name="ctr-web-to-api-tcp-8443")
        trace = trace_contract(self.admin, ctr)
        self.assertEqual(len(trace["providers"]), 1)
        self.assertEqual(len(trace["consumers"]), 1)
        self.assertIn("api", trace["providers"][0])
        self.assertIn("web", trace["consumers"][0])

        # 2. Private cross-tenant contract direct bind rejected; common or ContractInterface succeeds
        tn_shop = AciTenant.objects.get(fabric=self.fab, name="shop")
        tn_other = AciTenant(fabric=self.fab, name="payments")
        tn_other.validated_save()
        ctx_other = Context(fabric=self.fab, tenant=tn_other, name="green")
        ctx_other.validated_save()
        bd_other = BridgeDomain(fabric=self.fab, tenant=tn_other, name="bd-pay", context=ctx_other)
        bd_other.validated_save()
        ap_other = ApplicationProfile(fabric=self.fab, tenant=tn_other, name="pay-ap")
        ap_other.validated_save()
        epg_other = EndpointGroup(fabric=self.fab, application=ap_other, name="pay-epg", bridge_domain=bd_other)
        epg_other.validated_save()

        with self.assertRaises(ValidationError):
            ContractBinding(fabric=self.fab, epg=epg_other, role="consume", contract=ctr).validated_save()

        ctr.scope = "global"
        ctr.validated_save()
        cif = ContractInterface(fabric=self.fab, tenant=tn_other, name="imp-web-api", source_contract=ctr)
        cif.validated_save()
        ContractBinding(
            fabric=self.fab, epg=epg_other, role="consume_interface", contract_interface=cif
        ).validated_save()

        # 3. ContractInheritance cycle rejected
        epg_web = EndpointGroup.objects.get(fabric=self.fab, name="web")
        epg_api = EndpointGroup.objects.get(fabric=self.fab, name="api")
        ContractInheritance(fabric=self.fab, epg=epg_web, source_epg=epg_api).validated_save()
        with self.assertRaises(ValidationError):
            ContractInheritance(fabric=self.fab, epg=epg_api, source_epg=epg_web).validated_save()

        # 4. ESG selectors: same VRF passes, cross-VRF rejected, migration preview preserves original EPG
        ctx_blue = Context.objects.get(fabric=self.fab, tenant=tn_shop, name="blue")
        ap_checkout = ApplicationProfile.objects.get(fabric=self.fab, name="checkout")
        esg = SecurityGroup(fabric=self.fab, application=ap_checkout, name="esg-app", context=ctx_blue)
        esg.validated_save()
        SecuritySelector(fabric=self.fab, esg=esg, kind="epg", selector_key="web", epg=epg_web).validated_save()
        with self.assertRaises(ValidationError):
            SecuritySelector(fabric=self.fab, esg=esg, kind="epg", selector_key="pay", epg=epg_other).validated_save()

        mig = preview_esg_migration(self.admin, esg)
        self.assertTrue(mig["original_attachments_preserved"])
        self.assertIn("web", mig["selected_epgs"])
        self.assertIn("api", mig["uncovered_vrf_epgs"])

        # 5. Active container mapping flags proposed VLAN mismatch
        dom = Domain(fabric=self.fab, kind="physical", name="phys")
        dom.validated_save()
        path = AccessPath(fabric=self.fab, pod=self.pod, kind="port", node=self.leaf1, module=1, port=7)
        path.validated_save()
        StaticBinding(fabric=self.fab, epg=epg_web, path=path, domain=dom, encap_vid=120).validated_save()
        ContainerMapping(
            fabric=self.fab,
            cluster_key="k8s-prod",
            kind="network_attachment",
            namespace="store",
            resource="nad-web",
            epg=epg_web,
            orchestrator="openshift",
            vlan_id=125,
            active_use=True,
        ).validated_save()
        self.assertTrue(any(f.code == FindingCode.ACTIVE_WORKLOAD_VLAN_CHANGE for f in validate_fabric(self.fab)))

        assert_design_can_be_copied(self, self.admin, self.fab)

    def test_f7_l2out_l3out_services_pbr_fcoe_and_policies(self) -> None:
        tn = AciTenant(fabric=self.fab, name="corp")
        tn.validated_save()
        ctx = Context(fabric=self.fab, tenant=tn, name="main")
        ctx.validated_save()
        bd = BridgeDomain(fabric=self.fab, tenant=tn, name="bd-edge", context=ctx)
        bd.validated_save()
        ap = ApplicationProfile(fabric=self.fab, tenant=tn, name="edge-ap")
        ap.validated_save()
        epg = EndpointGroup(fabric=self.fab, application=ap, name="epg-app", bridge_domain=bd)
        epg.validated_save()

        # L2Out
        l2_dom = Domain(fabric=self.fab, kind="l2_external", name="l2-ext")
        l2_dom.validated_save()
        l2out = L2Out(fabric=self.fab, tenant=tn, name="l2-wan", bridge_domain=bd, domain=l2_dom)
        l2out.validated_save()
        path1 = AccessPath(fabric=self.fab, pod=self.pod, kind="port", node=self.leaf1, module=1, port=1)
        path1.validated_save()
        L2Attachment(
            fabric=self.fab, l2out=l2out, node_profile="np-1", interface_profile="ip-1", path=path1, encap_vid=500
        ).validated_save()

        # L3Out with vPC SVI sides A/B + secondary, BGP peer, static default with 2 next hops, ExternalSubnet 0.0.0.0/0
        l3_dom = Domain(fabric=self.fab, kind="l3_external", name="l3-ext")
        l3_dom.validated_save()
        l3out = L3Out(
            fabric=self.fab,
            tenant=tn,
            name="l3-inet",
            context=ctx,
            domain=l3_dom,
            purpose="tenant",
            protocols=["bgp", "static"],
        )
        l3out.validated_save()
        BdOutside(fabric=self.fab, bridge_domain=bd, l3out=l3out).validated_save()

        lnp = LogicalNodeProfile(fabric=self.fab, l3out=l3out, name="border-nodes")
        lnp.validated_save()
        rn1 = RoutedNode(fabric=self.fab, profile=lnp, node=self.leaf1, router_id="10.255.0.1")
        rn1.validated_save()
        rn2 = RoutedNode(fabric=self.fab, profile=lnp, node=self.leaf2, router_id="10.255.0.2")
        rn2.validated_save()

        pg = ProtectionGroup(fabric=self.fab, group_id=1, name="vpc-border", node_a=self.leaf1, node_b=self.leaf2)
        pg.validated_save()
        vpc_path = AccessPath(fabric=self.fab, pod=self.pod, kind="vpc", protection_group=pg, bundle_name="vpc-wan")
        vpc_path.validated_save()
        lifp = LogicalInterfaceProfile(fabric=self.fab, node_profile=lnp, name="wan-svi")
        lifp.validated_save()
        ratt = RoutedAttachment(
            fabric=self.fab, profile=lifp, path=vpc_path, attachment_type="svi", encap_vid=600, mtu=9000
        )
        ratt.validated_save()
        RoutedAddress(
            fabric=self.fab, attachment=ratt, side="A", address_with_mask="198.51.100.2/29", address_kind="primary"
        ).validated_save()
        RoutedAddress(
            fabric=self.fab, attachment=ratt, side="B", address_with_mask="198.51.100.3/29", address_kind="primary"
        ).validated_save()
        RoutedAddress(
            fabric=self.fab,
            attachment=ratt,
            side="virtual",
            address_with_mask="198.51.100.1/29",
            address_kind="secondary",
        ).validated_save()

        BgpPeer(
            fabric=self.fab,
            routed_attachment=ratt,
            neighbor_prefix="198.51.100.4/32",
            remote_asn=65500,
            address_families=["ipv4"],
        ).validated_save()
        sr = StaticRoute(fabric=self.fab, routed_node=rn1, prefix="0.0.0.0/0")
        sr.validated_save()
        NextHop(fabric=self.fab, route=sr, hop_type="prefix", address="198.51.100.4").validated_save()
        NextHop(fabric=self.fab, route=sr, hop_type="prefix", address="198.51.100.5").validated_save()

        ext_epg = ExternalEpg(fabric=self.fab, l3out=l3out, name="internet")
        ext_epg.validated_save()
        ext_sub = ExternalSubnet(fabric=self.fab, external_epg=ext_epg, prefix="0.0.0.0/0", classify=True)
        ext_sub.validated_save()
        self.assertFalse(ext_sub.import_control)
        self.assertFalse(ext_sub.export_control)

        # RouteProfile + MulticastPolicy + SharedService gap detection
        rp = RouteProfile(fabric=self.fab, tenant=tn, name="rp-out")
        rp.validated_save()
        RouteTerm(fabric=self.fab, profile=rp, sequence=10, action="permit").validated_save()
        MulticastPolicy(
            fabric=self.fab,
            context=ctx,
            family="ipv4",
            name="mcast-v4",
            group_ranges=["239.0.0.0/16"],
            rp_addresses=["10.255.0.1"],
        ).validated_save()

        ctx2 = Context(fabric=self.fab, tenant=tn, name="shared-vrf")
        ctx2.validated_save()
        ctr = Contract(fabric=self.fab, tenant=tn, kind="standard", name="ctr-fw", scope="tenant")
        ctr.validated_save()
        subj = Subject(fabric=self.fab, contract=ctr, name="subj-fw")
        subj.validated_save()
        flt = Filter(fabric=self.fab, tenant=tn, name="flt-https")
        flt.validated_save()
        FilterEntry(
            fabric=self.fab,
            aci_filter=flt,
            name="tcp-443",
            ether_type="ip",
            ip_protocol="tcp",
            dst_port_from=443,
            dst_port_to=443,
        ).validated_save()
        SubjectFilter(fabric=self.fab, subject=subj, direction="both", aci_filter=flt).validated_save()

        SharedService(fabric=self.fab, provider_context=ctx, consumer_context=ctx2, contract=ctr).validated_save()
        self.assertTrue(any(f.code == FindingCode.SHARED_SERVICE_GAP for f in validate_fabric(self.fab)))

        # Two-sided Firewall ServiceGraph + PBR + cycle rejection
        sclus = ServiceCluster(fabric=self.fab, tenant=tn, name="fw-ha", function="firewall")
        sclus.validated_save()
        c_cons = ServiceConnector(fabric=self.fab, cluster=sclus, name="leg-in", side="consumer", bridge_domain=bd)
        c_cons.validated_save()
        c_prov = ServiceConnector(fabric=self.fab, cluster=sclus, name="leg-out", side="provider", bridge_domain=bd)
        c_prov.validated_save()
        sg = ServiceGraph(fabric=self.fab, tenant=tn, name="sg-fw")
        sg.validated_save()
        gn = GraphNode(
            fabric=self.fab, graph=sg, name="fw1", function="firewall", order=1, mode="redirect", service_cluster=sclus
        )
        gn.validated_save()
        GraphEdge(fabric=self.fab, graph=sg, source="consumer", destination="fw1").validated_save()
        GraphEdge(fabric=self.fab, graph=sg, source="fw1", destination="provider").validated_save()
        with self.assertRaises(ValidationError):
            GraphEdge(fabric=self.fab, graph=sg, source="provider", destination="consumer").validated_save()

        pbr = RedirectPolicy(fabric=self.fab, tenant=tn, name="pbr-fw", track_policy="ipsla-1")
        pbr.validated_save()
        RedirectDestination(
            fabric=self.fab, policy=pbr, address="192.0.2.254", mac="00:50:56:00:00:01"
        ).validated_save()
        GraphBinding(
            fabric=self.fab,
            subject=subj,
            graph=sg,
            node=gn,
            side="consumer",
            connector=c_cons,
            redirect_policy=pbr,
            context=ctx,
        ).validated_save()
        GraphBinding(
            fabric=self.fab,
            subject=subj,
            graph=sg,
            node=gn,
            side="provider",
            connector=c_prov,
            redirect_policy=pbr,
            context=ctx,
        ).validated_save()
        tr = trace_contract(self.admin, ctr)
        self.assertEqual(len(tr["subjects"][0]["service_graphs"]), 2)

        # FCoE StorageAttachment: VSAN pool, competing VSAN, cross-leaf/spine rejected
        fc_dom = Domain(fabric=self.fab, kind="fc", name="fc-san", encap_type="vsan")
        fc_dom.validated_save()
        VsanBlock(fabric=self.fab, domain=fc_dom, first=10, last=20).validated_save()
        StorageAttachment(
            fabric=self.fab, epg=epg, path=path1, domain=fc_dom, vsan=10, mode="fcoe", fcoe_vlan=100
        ).validated_save()
        with self.assertRaises(ValidationError):
            StorageAttachment(
                fabric=self.fab, epg=epg, path=path1, domain=fc_dom, vsan=99, mode="fcoe", fcoe_vlan=100
            ).validated_save()
        path_leaf2 = AccessPath(fabric=self.fab, pod=self.pod, kind="port", node=self.leaf2, module=1, port=1)
        path_leaf2.validated_save()
        with self.assertRaises(ValidationError):
            StorageAttachment(
                fabric=self.fab, epg=epg, path=path_leaf2, domain=fc_dom, vsan=10, mode="fcoe", fcoe_vlan=100
            ).validated_save()

        # SR-MPLS ExternalDomain handoff + Management + FabricPolicy secret redaction
        ed = ExternalDomain(fabric=self.fab, key="wan-srmpls", kind="sr_mpls", external_identifier="as65000-core")
        ed.validated_save()
        Handoff(fabric=self.fab, external_domain=ed, name="sr-handoff", l3out=l3out, context=ctx).validated_save()

        tn_mgmt = AciTenant(fabric=self.fab, name="mgmt")
        tn_mgmt.validated_save()
        mepg = ManagementEpg(fabric=self.fab, tenant=tn_mgmt, kind="oob", name="default")
        mepg.validated_save()
        ManagementAddress(
            fabric=self.fab, node=self.leaf1, kind="oob", family="ipv4", address="192.0.2.101/24", management_epg=mepg
        ).validated_save()

        FabricPolicy(
            fabric=self.fab, kind="ntp", name="ntp-corp", parameters={"servers": ["192.0.2.123"]}
        ).validated_save()
        with self.assertRaises(ValidationError):
            FabricPolicy(
                fabric=self.fab, kind="monitoring", name="bad-snmp", parameters={"community": "secret"}
            ).validated_save()
        assert_design_can_be_copied(self, self.admin, self.fab)
