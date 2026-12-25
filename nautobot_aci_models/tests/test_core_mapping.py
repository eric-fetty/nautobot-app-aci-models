"""The Mapping Checklist: shared matching rules, remembered decisions, creating what is missing, and the page."""

from __future__ import annotations

from typing import Any
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from nautobot.apps.testing import TransactionTestCase, run_job_for_testing
from nautobot.apps.utils import refresh_job_model_from_job_class
from nautobot.dcim.models import Controller, Device, DeviceRedundancyGroup, SoftwareVersion
from nautobot.extras.models import ExternalIntegration, Job, JobResult, ObjectChange, ObjectMetadata, Status
from nautobot.ipam.models import VLAN, VRF, IPAddress, Namespace, Prefix, VLANGroup
from nautobot.tenancy.models import Tenant
from nautobot.users.models import ObjectPermission

from nautobot_aci_models.filters import FILTERSETS_BY_MODEL
from nautobot_aci_models.jobs import AciMapFabricJob
from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    AciTenant,
    BridgeDomain,
    Context,
    CoreAlias,
    Fabric,
    FabricNode,
    GatewaySubnet,
    Source,
    StaticBinding,
    VlanPool,
)
from nautobot_aci_models.services import core_mapping
from nautobot_aci_models.services.core_mapping import (
    NAMESPACES,
    MappingError,
    build_areas,
    decide,
    dismiss_missing,
    find_match,
    list_links,
    map_fabric,
    mapping_options,
)
from nautobot_aci_models.services.schedules import job_arguments
from nautobot_aci_models.tests.full_apic import SHOP
from nautobot_aci_models.tests.test_core_inventory import InventoryTestCase
from nautobot_aci_models.tests.test_population import PopulationFixture, mo

LAB = "uni/tn-lab"


class MappingTestCase(InventoryTestCase):
    """Two ACI tenants that both have a VRF called ``prod``."""

    def setUp(self) -> None:
        super().setUp()
        self.objects["tenant"] += [
            mo("fvTenant", LAB, name="lab"),
            mo("fvCtx", f"{LAB}/ctx-prod", name="prod"),
            mo("fvBD", f"{LAB}/BD-web", name="web", unicastRoute="yes"),
            mo("fvRsCtx", f"{LAB}/BD-web/rsctx", tDn=f"{LAB}/ctx-prod"),
            mo("fvSubnet", f"{LAB}/BD-web/subnet-[10.0.0.1/24]", ip="10.0.0.1/24"),
            mo("fvTenant", "uni/tn-common", name="common"),
            mo("fvCtx", "uni/tn-common/ctx-default", name="default"),
        ]
        self.other = Namespace.objects.create(name="lab")

    def off(self) -> None:
        """Import the fabric without linking anything."""
        self.configure("off")
        self.populate()

    def area(self, key: str, user: Any = None) -> core_mapping.Area:
        """Return one part of the checklist."""
        areas = build_areas(user or self.admin, Fabric.objects.get(pk=self.fabric.pk))
        return next(area for area in areas if area.spec.key == key)

    def match(self, key: str, label: str, user: Any = None) -> Any:
        """Return one item of the checklist."""
        return next(match for match in self.area(key, user).matches if match.label == label)

    def link(self, **options: Any) -> core_mapping.MappingResult:
        """Do what the button on the page does."""
        return map_fabric(self.admin, self.fabric, mapping_options(self.fabric, **options))

    def rule(self, tenant: str, namespace: Namespace | None) -> None:
        """Say where all VRFs of a tenant are."""
        key = f"tenant:{tenant}"
        decide(self.admin, self.fabric, NAMESPACES, find_match(self.admin, self.fabric, NAMESPACES, key), namespace)

    def group(self, name: str, *vids: int) -> VLANGroup:
        """Create a VLAN group with VLANs."""
        group = VLANGroup.objects.create(name=name)
        for vid in vids:
            VLAN.objects.create(vid=vid, name=f"net-{vid}", vlan_group=group, status=self.active)
        return group


class VrfTests(MappingTestCase):
    """A name is only proof when it is unique on both sides."""

    def setUp(self) -> None:
        super().setUp()
        self.vrfs = {ns.name: VRF.objects.create(name="prod", namespace=ns) for ns in (self.namespace, self.other)}

    def test_one_rule_settles_two_tenants_and_discovery_remembers_it(self) -> None:
        Prefix.objects.create(prefix="10.0.0.0/24", namespace=self.other, status=self.active)
        self.configure("link")
        self.populate()
        self.assertFalse(Context.objects.filter(vrf__isnull=False).exists())
        match = self.match("vrfs", "lab/prod")
        self.assertEqual([item.confidence for item in match.ranked], ["ambiguous", "ambiguous"])
        self.assertEqual(match.ranked[0].target, self.vrfs["lab"], "The namespace that holds the subnets comes first.")
        self.assertIn("Choose the VRF for these ACI VRFs (Contexts)", self.open_messages())

        self.rule("lab", self.other)
        self.populate()
        linked = dict(Context.objects.filter(name="prod").values_list("tenant__name", "vrf"))
        self.assertEqual(linked, {"lab": self.vrfs["lab"].pk, "shop": self.vrfs["east"].pk})
        self.assertEqual(self.area("vrfs").counts["decide"], 0)

        changes = ObjectChange.objects.count()
        self.assertEqual(dict(self.populate().inventory), {})
        self.assertEqual(self.link().counts, {})
        self.assertEqual(ObjectChange.objects.count(), changes)

    def test_a_hidden_vrf_with_the_same_name_prevents_a_match(self) -> None:
        self.objects["tenant"] = [entry for entry in self.objects["tenant"] if f"{LAB}/" not in str(entry)]
        self.off()
        user = self.grant("view", models=[Namespace, *INTENT_MODEL_REGISTRY.values()])
        partial = ObjectPermission.objects.create(
            name="partial", actions=["view"], constraints={"namespace__name": "east"}
        )
        partial.object_types.add(ContentType.objects.get_for_model(VRF))
        partial.users.add(user)
        match = self.match("vrfs", "shop/prod", user)
        self.assertEqual(match.state, "decide")
        self.assertIn("can't view", match.ranked[0].reason)

    def test_built_in_and_dismissed_vrfs_are_not_outstanding(self) -> None:
        self.off()
        self.assertEqual(self.match("vrfs", "common/default").state, "not_needed")
        self.rule("lab", None)
        self.assertEqual(self.match("vrfs", "lab/prod").state, "not_needed")
        self.assertEqual(self.match("vrfs", "shop/prod").state, "decide", "Two VRFs still have this name.")

    def test_a_vrf_of_another_fabric_needs_a_decision(self) -> None:
        self.vrfs["lab"].delete()
        self.objects["tenant"] = [entry for entry in self.objects["tenant"] if f"{LAB}/" not in str(entry)]
        self.off()
        west = Fabric.objects.create(key="west", display_name="West")
        tenant = AciTenant.objects.create(fabric=west, name="shop")
        Context.objects.create(tenant=tenant, name="prod", vrf=self.vrfs["east"])
        match = self.match("vrfs", "shop/prod")
        self.assertEqual((match.state, match.ranked[0].reason[-11:]), ("decide", "fabric West"))
        user = self.grant("view", models=[VRF, Namespace, Context, AciTenant])
        self.assertIn("linked to another fabric", self.match("vrfs", "shop/prod", user).ranked[0].reason)

    def test_choosing_another_vrf_replaces_the_link_and_runs_never_do(self) -> None:
        self.off()
        self.rule("shop", self.namespace)
        self.link()
        vrf = VRF.objects.create(name="special", namespace=self.other)
        context = Context.objects.get(tenant__name="shop")
        CoreAlias.objects.create(
            fabric=self.fabric, core_model="ipam.vrf", alias="shop/prod", target_uuid=self.vrfs["lab"].pk
        )
        self.link()
        context.refresh_from_db()
        self.assertEqual(context.vrf, self.vrfs["east"])
        decide(self.admin, self.fabric, "vrfs", find_match(self.admin, self.fabric, "vrfs", "shop/prod"), vrf)
        context.refresh_from_db()
        self.assertEqual((context.vrf, context.authority), (vrf, "discovered"))


class VlanTests(MappingTestCase):
    """VLANs are decided per tenant, and the bindings follow."""

    def test_bindings_follow_the_group_of_their_tenant(self) -> None:
        for name in ("shop", "east:shop"):
            with self.subTest(name):
                group = self.group(name, 110, 113)
                self.off()
                result = self.link(areas=("vlan_groups", "vlans"))
                self.assertEqual(AciTenant.objects.get(name="shop").vlan_group, group)
                self.assertEqual(
                    set(StaticBinding.objects.exclude(vlan=None).values_list("vlan__vid", flat=True)), {110, 113}
                )
                self.assertEqual(result.counts["VLAN groups linked"], 1)
                left = self.area("vlans").missing
                self.assertEqual([item.reason for item in left], [f"VLAN group {name} has no VLAN with this ID"])
                self.assertIsNone(VlanPool.objects.get(name="servers").vlan_group, "Its tenants decide.")
                StaticBinding.objects.update(vlan=None)
                AciTenant.objects.update(vlan_group=None)
                VLAN.objects.all().delete()
                group.delete()

    def test_groups_that_do_not_fit_clearly_are_not_used(self) -> None:
        self.off()
        Fabric.objects.create(key="west", display_name="West")
        self.group("west:shop", 110)
        self.assertEqual(self.match("vlan_groups", "shop").state, "missing", "That group belongs to another fabric.")
        self.group("unknown:shop", 110)
        self.assertEqual(self.match("vlan_groups", "shop").state, "decide")
        exact = self.group("shop", 110)
        self.assertEqual(self.match("vlan_groups", "shop").target, exact)
        self.group("east:shop")
        ranked = self.match("vlan_groups", "shop").ranked
        self.assertEqual([item.confidence for item in ranked], ["ambiguous", "ambiguous", "likely"])
        self.assertEqual(ranked[0].target, exact, "It has the VLANs in use.")

    def test_a_group_per_pool_is_still_used(self) -> None:
        group = self.group("east-servers", 110)
        self.fill()
        self.populate()
        self.assertEqual(VlanPool.objects.get(name="servers").vlan_group, group)
        self.assertEqual(StaticBinding.objects.get(encap_vid=110).vlan.vlan_group, group)
        self.assertEqual(list(VLANGroup.objects.all()), [group], "Discovery creates no second group.")

    def test_a_new_choice_moves_the_bindings(self) -> None:
        self.group("shop", 110)
        self.off()
        self.link()
        other = self.group("special", 110)
        match = find_match(self.admin, self.fabric, "vlan_groups", "tenant:shop")
        decide(self.admin, self.fabric, "vlan_groups", match, other)
        self.link()
        self.assertEqual(StaticBinding.objects.get(encap_vid=110).vlan.vlan_group, other)

    def test_a_refreshed_binding_keeps_its_vlan_unless_the_vlan_id_changes(self) -> None:
        self.group("shop", 110)
        self.off()
        self.link()
        binding = StaticBinding.objects.get(encap_vid=110)
        dn = f"{SHOP}/ap-store/epg-web/rspathAtt-[{binding.path.path_key}]"
        self.edit(dn, mode="untagged")
        self.populate()
        binding.refresh_from_db()
        self.assertEqual((binding.mode, binding.vlan.vid), ("untagged", 110))
        self.edit(dn, encap="vlan-120")
        self.populate()
        binding.refresh_from_db()
        self.assertEqual((binding.encap_vid, binding.vlan), (120, None))


class OtherMatchTests(MappingTestCase):
    """Controllers, devices, software and business tenants."""

    def controller(self, name: str, **values: Any) -> Controller:
        """Create a controller."""
        self.location.location_type.content_types.add(ContentType.objects.get_for_model(Controller))
        return Controller.objects.create(name=name, status=self.active, location=self.location, **values)

    def test_the_controller_is_found_by_its_address_or_its_devices(self) -> None:
        self.off()
        named = self.controller("east")
        self.assertEqual(self.match("controller", "APIC cluster").state, "decide", "A name proves nothing.")
        self.source.primary_integration = ExternalIntegration.objects.create(
            name="Read", remote_url="https://apic.example.com/"
        )
        self.source.save()
        same = ExternalIntegration.objects.create(name="Old", remote_url="https://apic.example.com")
        found = self.controller("apic", external_integration=same)
        self.assertEqual(self.match("controller", "APIC cluster").target, found)
        found.delete()

        group = DeviceRedundancyGroup.objects.create(name="apics", status=self.active)
        self.device("apic1", "synapic1", device_redundancy_group=group)
        found = self.controller("cluster", controller_device_redundancy_group=group)
        self.assertEqual(self.match("controller", "APIC cluster").target, found)
        self.link()
        self.fabric.refresh_from_db()
        self.assertEqual(self.fabric.controller, found)
        self.assertNotEqual(self.fabric.controller, named)

    def test_a_name_is_only_a_suggestion_for_a_device(self) -> None:
        self.device("leaf-101", "")
        self.off()
        match = self.match("devices", "leaf-101 (node 101)")
        self.assertEqual((match.state, match.ranked[0].confidence), ("decide", "likely"))

    def test_software_and_business_tenants(self) -> None:
        self.device("sw1", "SYN101", platform=self.platform)
        version = SoftwareVersion.objects.create(platform=self.platform, version="16.0(9d)", status=self.active)
        tenant = Tenant.objects.create(name="shop")
        self.off()
        self.link()
        self.assertEqual(FabricNode.objects.get(node_id=101).software_version, version)
        self.assertEqual(AciTenant.objects.get(name="shop").business_tenant, tenant)
        self.assertEqual(dismiss_missing(self.admin, self.fabric, "tenants"), 1)
        self.assertEqual(self.area("tenants").counts["missing"], 0)


class RecordSafetyTests(MappingTestCase):
    """Linking touches nothing but blank links, and needs permission on both sides."""

    def test_records_of_the_controller_stay_discovered_and_unlogged(self) -> None:
        leaf = self.device("sw1", "SYN101")
        self.off()
        changes = ObjectChange.objects.count()
        self.link()
        node = FabricNode.objects.get(node_id=101)
        self.assertEqual((node.device, node.authority), (leaf, "discovered"))
        self.assertEqual(ObjectChange.objects.count(), changes)

    def test_a_filled_link_on_a_local_record_is_kept(self) -> None:
        self.device("sw1", "SYN101")
        chosen = self.device("by-hand", "OTHER")
        self.off()
        FabricNode.objects.filter(node_id=101).update(authority="local", device=chosen)
        self.link()
        self.assertEqual(FabricNode.objects.get(node_id=101).device, chosen)

    def test_permissions_apply_to_both_sides(self) -> None:
        self.device("sw1", "SYN101")
        self.off()
        aci = list(INTENT_MODEL_REGISTRY.values())
        options = mapping_options(self.fabric)
        user = self.grant("view", "change", models=aci)
        self.assertEqual(map_fabric(user, self.fabric, options).counts, {}, "The device is hidden.")
        user.object_permissions.get().object_types.add(ContentType.objects.get_for_model(Device))
        permission = user.object_permissions.get()
        permission.actions = ["view"]
        permission.save()
        user = type(user).objects.get(pk=user.pk)
        self.assertEqual(map_fabric(user, self.fabric, options).counts, {}, "The switch can't be changed.")
        with self.assertRaisesMessage(MappingError, "don't have permission to add"):
            decide(user, self.fabric, "devices", find_match(user, self.fabric, "devices", "node-101"))

    def test_only_apic_sources_link_by_default(self) -> None:
        self.assertEqual(Source().core_inventory, "link")
        source = Source(name="nd", fabric=self.fabric, adapter_profile="nd-4.2.1", active=False)
        source.clean()
        self.assertEqual(source.core_inventory, "off")


class CreateTests(MappingTestCase):
    """Creating is a choice, and never guesses where something belongs."""

    def test_missing_objects_are_created_once(self) -> None:
        self.off()
        self.rule("lab", self.other)
        areas = ("tenants", "vrfs", "vlan_groups", "vlans", "prefixes", "addresses")
        options = mapping_options(self.fabric, areas=areas, create=True, vrf_namespace=self.namespace)
        preview = map_fabric(self.admin, self.fabric, options, dry_run=True)
        self.assertFalse(VRF.objects.exists() or VLANGroup.objects.exists() or Tenant.objects.exists())
        result = map_fabric(self.admin, self.fabric, options)
        self.assertEqual((preview.counts, preview.notes), (result.counts, result.notes))
        self.assertEqual(set(VRF.objects.values_list("name", "namespace__name")), {("prod", "lab"), ("prod", "east")})
        self.assertEqual(VLANGroup.objects.get().name, "east:shop")
        self.assertEqual(set(VLAN.objects.values_list("vid", flat=True)), {110, 113, 114})
        self.assertEqual(Prefix.objects.net_equals("10.0.0.0/24").count(), 2)
        self.assertFalse(Device.objects.exists(), "Nobody asked for devices.")
        for obj in (*VRF.objects.all(), *Tenant.objects.all(), *VLAN.objects.all(), *IPAddress.objects.all()):
            stamp = ObjectMetadata.objects.get(assigned_object_id=obj.pk)
            self.assertEqual((stamp.metadata_type.name, stamp.value), ("Discovered By", "ACI Models: APIC"))
        changes = ObjectChange.objects.count()
        self.assertEqual(map_fabric(self.admin, self.fabric, options).counts, {})
        self.assertEqual(ObjectChange.objects.count(), changes)

    def test_a_vrf_needs_a_namespace(self) -> None:
        self.off()
        result = self.link(areas=("vrfs",), create=True)
        self.assertFalse(VRF.objects.exists())
        self.assertIn("Nobody chose a namespace for these VRFs", " ".join(result.notes))

    def test_existing_devices_are_linked_but_not_completed(self) -> None:
        leaf = self.device("sw1", "SYN101", "Ethernet1/7", platform=self.platform)
        self.off()
        self.link(areas=("devices", "software", "interfaces"), create=True)
        leaf.refresh_from_db()
        self.assertIsNone(leaf.software_version)
        self.assertEqual(leaf.interfaces.get(name="Ethernet1/7").description, "")
        self.assertEqual(FabricNode.objects.get(node_id=101).software_version.version, "n9000-16.0(9d)")


class PageTests(MappingTestCase):
    """The page shows the same rules, quickly."""

    def setUp(self) -> None:
        super().setUp()
        self.off()
        self.client.force_login(self.admin)
        self.url = reverse("plugins:nautobot_aci_models:fabric_checklist", kwargs={"pk": self.fabric.pk})
        self.decide_url = reverse("plugins:nautobot_aci_models:fabric_mapping_decision", kwargs={"pk": self.fabric.pk})

    def test_preview_then_link(self) -> None:
        self.device("sw1", "SYN101")
        page = self.client.post(self.url, {"action": "preview"})
        self.assertContains(page, "1 devices linked")
        self.assertIsNone(FabricNode.objects.get(node_id=101).device)
        page = self.client.post(self.url, {"action": "apply"}, follow=True)
        self.assertContains(page, "Done: 1 devices linked.")
        self.assertIsNotNone(FabricNode.objects.get(node_id=101).device)

    def test_a_browser_accepts_a_single_box(self) -> None:
        page = self.client.get(self.url)
        self.assertContains(page, '<input type="checkbox" name="areas" value="vlans" class="form-check-input"')
        page = self.client.post(self.url, {"action": "preview", "create": "1", "areas": ["vlans"]})
        self.assertContains(page, "Tenant shop has no VLAN group")
        page = self.client.post(self.url, {"action": "preview", "create": "1", "areas": ["vlan_groups", "vlans"]})
        self.assertContains(page, "3 VLANs created")

    def test_a_tenant_rule_is_saved_from_the_page(self) -> None:
        for namespace in (self.namespace, self.other):
            VRF.objects.create(name="prod", namespace=namespace)
        page = self.client.get(self.url)
        self.assertContains(page, "Which namespace has the VRFs of ACI tenant lab?")
        data = {"area": "namespaces", "key": "tenant:lab", "choice": self.other.pk}
        page = self.client.post(self.decide_url, data, follow=True)
        self.assertContains(page, "All VRFs of lab → lab")
        self.assertNotContains(page, "Which namespace has")

    def test_one_item_can_get_any_object_or_none(self) -> None:
        device = self.device("spare", "OTHER")
        query = {"area": "devices", "key": "node-101"}
        self.assertContains(self.client.get(self.decide_url, query), "No device has serial number SYN101")
        page = self.client.post(self.decide_url, {**query, "choice": "other"})
        self.assertContains(page, "Choose an object.")
        self.client.post(self.decide_url, {**query, "choice": "other", "other": device.pk})
        self.assertEqual(self.match("devices", "leaf-101 (node 101)").target, device)
        self.client.post(self.decide_url, {"area": "devices", "key": "node-102", "choice": "none"})
        self.assertEqual(self.match("devices", "leaf-102 (node 102)").state, "not_needed")

    def test_layer_2_bridge_domains_are_not_outstanding(self) -> None:
        before = self.area("prefixes").counts
        tenant = AciTenant.objects.get(name="shop")
        BridgeDomain.objects.create(tenant=tenant, context=tenant.contexts.first(), name="quiet")
        after = self.area("prefixes").counts
        self.assertEqual((after["missing"], after["not_needed"]), (before["missing"], before["not_needed"] + 1))

    def test_lists_are_linked_only_when_their_filter_exists(self) -> None:
        area = self.area("devices")
        filters = {
            name: item for name, item in FILTERSETS_BY_MODEL[FabricNode].base_filters.items() if name != "has_device"
        }
        with mock.patch.object(FILTERSETS_BY_MODEL[FabricNode], "base_filters", filters):
            self.assertEqual(list_links(area, self.fabric)[0]["linked_url"], "")
        with mock.patch.object(FILTERSETS_BY_MODEL[FabricNode], "base_filters", {**filters, "has_device": None}):
            self.assertIn("has_device=True", list_links(area, self.fabric)[0]["linked_url"])

    def test_the_number_of_queries_does_not_grow(self) -> None:
        for namespace in (self.namespace, self.other):
            VRF.objects.create(name="prod", namespace=namespace)
        self.group("shop", 110)
        self.device("sw1", "SYN101", "Ethernet1/7")

        tenant = AciTenant.objects.get(name="shop")

        def _count(names: range) -> int:
            """Add more of everything, and count the queries of the page."""
            for index in names:
                context = Context.objects.create(tenant=tenant, name=f"more-{index}")
                domain = BridgeDomain.objects.create(tenant=tenant, context=context, name=f"more-{index}")
                GatewaySubnet.objects.create(bridge_domain=domain, address_with_mask=f"10.9.{index}.1/24")
                VRF.objects.create(name=f"more-{index}", namespace=self.namespace)
                Prefix.objects.create(prefix=f"10.9.{index}.0/24", namespace=self.namespace, status=self.active)
                self.device(f"spare-{index}", f"SPARE{index}")
            self.client.get(self.url)
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(self.url).status_code, 200)
            return len(queries)

        self.assertEqual(_count(range(1)), _count(range(1, 13)))

    def test_large_runs_go_to_the_job(self) -> None:
        self.device("sw1", "SYN101")
        refresh_job_model_from_job_class(Job, AciMapFabricJob)
        with mock.patch.object(core_mapping, "MAX_LINKS_PER_REQUEST", 0):
            self.assertContains(self.client.post(self.url, {"action": "preview"}), "a job does it")
            page = self.client.post(self.url, {"action": "apply"}, follow=True)
            self.assertContains(page, "An administrator must enable the job")
            Job.objects.filter(job_class_name="AciMapFabricJob").update(enabled=True)
            result = JobResult.objects.create(name="queued")
            with mock.patch.object(JobResult, "enqueue_job", return_value=result) as queue:
                page = self.client.post(self.url, {"action": "apply"})
        self.assertRedirects(page, result.get_absolute_url(), fetch_redirect_response=False)
        arguments = queue.call_args.kwargs.get("job_kwargs", queue.call_args.kwargs)
        self.assertEqual((arguments["fabric"], arguments["dryrun"]), (str(self.fabric.pk), False))
        self.assertIsNone(FabricNode.objects.get(node_id=101).device)

    def test_viewers_see_the_page_without_actions(self) -> None:
        user = self.grant("view", models=[Fabric, *INTENT_MODEL_REGISTRY.values()])
        self.client.force_login(user)
        page = self.client.get(self.url)
        self.assertContains(page, "you need permission to change ACI records")
        self.assertNotContains(page, "Preview")


class MappingJobTests(PopulationFixture, TransactionTestCase):
    """The job writes only when asked to."""

    serialized_rollback = True

    def test_dry_run_then_link(self) -> None:
        Source.objects.update(core_inventory="off")
        self.source.refresh_from_db()
        self.populate()
        VLAN.objects.create(
            vid=110,
            name="web",
            vlan_group=VLANGroup.objects.create(name="shop"),
            status=Status.objects.get(name="Active"),
        )
        refresh_job_model_from_job_class(Job, AciMapFabricJob)
        job = Job.objects.get(job_class_name="AciMapFabricJob")
        job.enabled = True
        job.save()
        for is_preview in (True, False):
            arguments = {"fabric": str(self.fabric.pk), "areas": ["vlan_groups", "vlans"], "dryrun": is_preview}
            result = run_job_for_testing(job, self.admin.username, **job_arguments(run_job_for_testing, arguments))
            self.assertJobResultStatus(result)
            self.assertEqual(result.result["counts"], {"VLAN groups linked": 1, "VLANs linked": 1})
            self.assertEqual(StaticBinding.objects.filter(vlan__isnull=False).exists(), not is_preview)
