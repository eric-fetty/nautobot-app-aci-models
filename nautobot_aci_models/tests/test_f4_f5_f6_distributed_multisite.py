"""F4 (Multi-Pod & Remote Leaf), F5 (Multi-Site NDO + Unified ND), and F6 (Small, Virtual, Cloud, Legacy) tests."""

from __future__ import annotations

import json

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from nautobot.apps.testing import TestCase
from nautobot.extras.models import Status

from nautobot_aci_models.choices import ExportFormatChoices
from nautobot_aci_models.intent.codes import FindingCode
from nautobot_aci_models.models import (
    AciTenant,
    CloudMapping,
    CloudSite,
    ControllerMember,
    Fabric,
    FabricNode,
    OrchestratedTenant,
    Orchestrator,
    Placement,
    Pod,
    Realization,
    RemoteLocation,
    ResiliencyGroup,
    Schema,
    Site,
    SiteConnection,
    SiteOverride,
    Template,
    TemplateDependency,
    TemplateObject,
    TenantPlacement,
    TepPool,
    Transport,
)
from nautobot_aci_models.services.exporter import create_export_artifact
from nautobot_aci_models.services.validation import validate_fabric, validate_orchestrator
from nautobot_aci_models.tests.round_trip import assert_design_can_be_copied

User = get_user_model()


class F4F5F6AcceptanceTests(TestCase):
    """Acceptance tests for Multi-Pod, Remote Leaf, Multi-Site (NDO & ND), Cloud, and form factors."""

    def setUp(self) -> None:
        super().setUp()
        self.admin = User.objects.create_superuser(username="aci_admin_f4", email="a4@example.com", password="pass")
        self.planned = Status.objects.get(name="Planned")

    def test_f4_multipod_ipn_remote_leaf_and_back_to_back_gates(self) -> None:
        fab = Fabric(
            key="east-mp",
            display_name="East Multi-Pod",
            raw_release="6.1(1f)",
            cluster_kind="physical",
            status=self.planned,
        )
        fab.validated_save()
        pod1 = Pod(fabric=fab, number=1, name="Pod 1")
        pod1.validated_save()
        pod2 = Pod(fabric=fab, number=2, name="Pod 2")
        pod2.validated_save()
        self.assertTrue(fab.is_multipod)

        leaf101 = FabricNode(fabric=fab, pod=pod1, node_id=101, name="leaf-101", role="leaf", tier=1)
        leaf101.validated_save()
        # Reusing node_id 101 in pod 2 of the SAME fabric must fail
        with self.assertRaises(ValidationError):
            FabricNode(fabric=fab, pod=pod2, node_id=101, name="dup-101", role="leaf", tier=1).validated_save()

        # Missing transport on Multi-Pod flags INCOMPLETE_TOPOLOGY
        self.assertTrue(any(f.code == FindingCode.INCOMPLETE_TOPOLOGY for f in validate_fabric(fab)))

        TepPool(pod=pod1, kind="internal", cidr="10.1.0.0/16").validated_save()
        TepPool(pod=pod2, kind="internal", cidr="10.2.0.0/16").validated_save()
        Transport(fabric=fab, name="ipn-core", kind="ipn", mtu=9150, routing_protocol="ospf").validated_save()
        self.assertFalse(any(f.code == FindingCode.INCOMPLETE_TOPOLOGY for f in validate_fabric(fab)))
        self.assertFalse(any(f.code == FindingCode.TEP_OVERLAP for f in validate_fabric(fab)))

        # Overlapping TEP range flagged
        TepPool(pod=pod2, kind="external_routable", cidr="10.1.128.0/17").validated_save()
        self.assertTrue(any(f.code == FindingCode.TEP_OVERLAP for f in validate_fabric(fab)))

        # Remote leaf logically in pod 1 (does not create pod 3)
        rloc = RemoteLocation(fabric=fab, key="branch-a", name="Branch A", parent_pod=pod1, forwarding_mode="direct")
        rloc.validated_save()
        rl501 = FabricNode(fabric=fab, pod=pod1, node_id=501, name="rl-501", role="leaf", tier=1, remote_location=rloc)
        rl501.validated_save()
        rg = ResiliencyGroup(fabric=fab, name="rg-branch-a", remote_location=rloc)
        rg.validated_save()
        rg.members.add(rl501)
        self.assertEqual(fab.pods.count(), 2)

        # Separate Back-to-Back 2-pod fabric with 5.1 release blocked, 6.1 OSPF passes
        b2b = Fabric(key="b2b", display_name="B2B", raw_release="5.1(1h)", cluster_kind="physical", status=self.planned)
        b2b.validated_save()
        Pod(fabric=b2b, number=1, name="Pod 1").validated_save()
        Pod(fabric=b2b, number=2, name="Pod 2").validated_save()
        Transport(fabric=b2b, name="b2b-links", kind="back_to_back", routing_protocol="ospf").validated_save()
        self.assertTrue(any(f.code == FindingCode.UNSUPPORTED_PROFILE for f in validate_fabric(b2b)))
        b2b.raw_release = "6.1(1f)"
        b2b.validated_save()
        self.assertFalse(any(f.code == FindingCode.UNSUPPORTED_PROFILE for f in validate_fabric(b2b)))

        assert_design_can_be_copied(self, self.admin, fab)

    def test_f5_multisite_ndo_and_unified_nd_ownership_and_stretch(self) -> None:
        east = Fabric(
            key="east-ms", display_name="East", raw_release="6.1(1f)", cluster_kind="physical", status=self.planned
        )
        east.validated_save()
        Pod(fabric=east, number=1, name="Pod 1").validated_save()
        Pod(fabric=east, number=2, name="Pod 2").validated_save()
        west = Fabric(
            key="west-ms", display_name="West", raw_release="6.1(1f)", cluster_kind="physical", status=self.planned
        )
        west.validated_save()
        Pod(fabric=west, number=1, name="Pod 1").validated_save()

        tn_east = AciTenant(fabric=east, name="shop")
        tn_east.validated_save()
        tn_west = AciTenant(fabric=west, name="shop")
        tn_west.validated_save()

        orch = Orchestrator(
            key="ndo-prod", display_name="NDO Prod", manager="ndo", version="4.4(1)", status=self.planned
        )
        orch.validated_save()
        site_e = Site(
            orchestrator=orch, key="east", display_name="East", kind="aci", fabric=east, connectivity_enabled=True
        )
        site_e.validated_save()
        site_w = Site(
            orchestrator=orch, key="west", display_name="West", kind="aci", fabric=west, connectivity_enabled=True
        )
        site_w.validated_save()

        # Cannot register a second active orchestrator site writer for the same Fabric
        orch2 = Orchestrator(
            key="nd-other", display_name="ND Other", manager="nd", version="4.2.1", status=self.planned
        )
        orch2.validated_save()
        with self.assertRaises(ValidationError):
            Site(orchestrator=orch2, key="east-dup", display_name="Dup", kind="aci", fabric=east).validated_save()

        oten = OrchestratedTenant(orchestrator=orch, key="shop", policy_name="shop")
        oten.validated_save()
        TenantPlacement(orchestrator=orch, orchestrated_tenant=oten, site=site_e, local_tenant=tn_east).validated_save()
        TenantPlacement(orchestrator=orch, orchestrated_tenant=oten, site=site_w, local_tenant=tn_west).validated_save()

        schema = Schema(orchestrator=orch, name="commerce")
        schema.validated_save()
        t_routing = Template(
            orchestrator=orch,
            family="application",
            schema=schema,
            orchestrated_tenant=oten,
            name="routing",
            mode="autonomous",
        )
        t_routing.validated_save()
        t_store = Template(
            orchestrator=orch,
            family="application",
            schema=schema,
            orchestrated_tenant=oten,
            name="store",
            mode="multi_fabric",
        )
        t_store.validated_save()
        TemplateDependency(orchestrator=orch, template=t_store, requires=t_routing).validated_save()

        # Non-application template requires no Schema
        t_fab = Template(orchestrator=orch, family="fabric_policy", name="ntp-global", mode="autonomous")
        t_fab.validated_save()
        self.assertEqual(t_fab.scope_key, "fabric_policy")

        # Missing prerequisite on west blocks validation
        Placement(orchestrator=orch, template=t_routing, site=site_e, desired_revision=1).validated_save()
        Placement(orchestrator=orch, template=t_store, site=site_e, desired_revision=1).validated_save()
        Placement(orchestrator=orch, template=t_store, site=site_w, desired_revision=1).validated_save()
        self.assertTrue(any(f.code == FindingCode.MISSING_PREREQUISITE for f in validate_orchestrator(orch)))

        # Add routing placement on west -> now stretched store still lacks EVPN SiteConnection!
        Placement(orchestrator=orch, template=t_routing, site=site_w, desired_revision=1).validated_save()
        self.assertTrue(any(f.code == FindingCode.UNREACHABLE_SITE for f in validate_orchestrator(orch)))

        # Add EVPN SiteConnection -> now clean!
        isn = Transport(orchestrator=orch, name="isn-wan", kind="isn", mtu=9000, routing_protocol="bgp")
        isn.validated_save()
        SiteConnection(orchestrator=orch, site_a=site_e, site_b=site_w, transport=isn, routing="evpn").validated_save()
        self.assertEqual(validate_orchestrator(orch), [])

        # TemplateObject + allowed site override (encap_vid) vs prohibited global identity override
        tobj = TemplateObject(
            orchestrator=orch,
            template=t_store,
            kind="EndpointGroup",
            relative_key="epg-web",
            definition={"name": "epg-web"},
        )
        tobj.validated_save()
        SiteOverride(
            orchestrator=orch, template_object=tobj, site=site_e, field="encap_vid", override_value=120
        ).validated_save()
        SiteOverride(
            orchestrator=orch, template_object=tobj, site=site_w, field="encap_vid", override_value=220
        ).validated_save()
        with self.assertRaises(ValidationError):
            SiteOverride(
                orchestrator=orch, template_object=tobj, site=site_w, field="name", override_value="renamed"
            ).validated_save()

        # Render both NDO 4.4 and Unified ND 4.2.1 artifacts separately!
        ndo_art, ndo_f = create_export_artifact(self.admin, orch, export_format=ExportFormatChoices.NDO_PLAN_V1)
        self.assertIsNotNone(ndo_art, ndo_f)
        self.assertEqual(json.loads(ndo_art.payload)["schema"], "nautobot-aci/ndo-plan/v1")

        nd_art, nd_f = create_export_artifact(self.admin, orch, export_format=ExportFormatChoices.ND_PLAN_V1)
        self.assertIsNotNone(nd_art, nd_f)
        self.assertEqual(json.loads(nd_art.payload)["schema"], "nautobot-aci/nd-plan/v1")

        # Realization marks tn_east as orchestrator-owned -> direct APIC render is blocked with OWNERSHIP_CONFLICT
        Realization(
            orchestrator=orch,
            template_object=tobj,
            site=site_e,
            local_key=tn_east.canonical_key,
            role="owned",
        ).validated_save()
        apic_art, apic_f = create_export_artifact(self.admin, east, export_format=ExportFormatChoices.APIC_PLAN_V1)
        self.assertIsNone(apic_art)
        self.assertTrue(any(f.code == FindingCode.OWNERSHIP_CONFLICT for f in apic_f))

    def test_f6_mini_virtual_legacy_vpod_and_cloud_only(self) -> None:
        # Mini ACI: 1 physical + 2 virtual members
        mini = Fabric(
            key="mini-fab", display_name="Mini", raw_release="6.1(1f)", cluster_kind="mini", status=self.planned
        )
        mini.validated_save()
        ControllerMember(fabric=mini, member_id=1, form_factor="physical", role="active").validated_save()
        ControllerMember(fabric=mini, member_id=2, form_factor="virtual", role="active").validated_save()
        ControllerMember(fabric=mini, member_id=3, form_factor="virtual", role="standby").validated_save()
        self.assertEqual(validate_fabric(mini), [])

        # Legacy Virtual Pod blocked on 6.x
        vpod_fab = Fabric(
            key="vpod-fab",
            display_name="Legacy VPod",
            raw_release="6.1(1f)",
            cluster_kind="physical",
            status=self.planned,
        )
        vpod_fab.validated_save()
        Pod(fabric=vpod_fab, number=1, name="Pod 1", kind="physical").validated_save()
        Pod(fabric=vpod_fab, number=2, name="VPod 2", kind="legacy_virtual").validated_save()
        self.assertTrue(any(f.code == FindingCode.MIGRATION_ADVISORY for f in validate_fabric(vpod_fab)))

        # Cloud-only orchestrator without any fabricated physical pods or switches
        orch_cloud = Orchestrator(
            key="cloud-nd", display_name="Cloud ND", manager="nd", version="4.2.1", status=self.planned
        )
        orch_cloud.validated_save()
        cs = CloudSite(orchestrator=orch_cloud, key="aws-east", provider="aws", account_ref="123456789012")
        cs.validated_save()
        CloudMapping(
            orchestrator=orch_cloud, cloud_site=cs, region="us-east-1", network_key="vpc-prod"
        ).validated_save()
        Site(
            orchestrator=orch_cloud, key="aws-site", display_name="AWS East", kind="cloud", cloud_site=cs
        ).validated_save()
        self.assertEqual(validate_orchestrator(orch_cloud), [])
        assert_design_can_be_copied(self, self.admin, orch_cloud)
