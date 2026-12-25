"""Linking discovered records to Nautobot's own objects, and creating or completing those objects on request."""

from __future__ import annotations

from typing import Any
from unittest import TestCase as PlainTestCase

from django.contrib.contenttypes.models import ContentType
from nautobot.dcim.models import (
    Cable,
    Device,
    DeviceType,
    Interface,
    InventoryItem,
    Location,
    LocationType,
    Manufacturer,
    Platform,
    SoftwareVersion,
)
from nautobot.extras.models import MetadataType, ObjectChange, ObjectMetadata, Role, Status
from nautobot.ipam.models import VLAN, VRF, IPAddress, Namespace, Prefix, VLANGroup

from nautobot_aci_models.models import (
    INTENT_MODEL_REGISTRY,
    Context,
    ControllerMember,
    CoreAlias,
    FabricNode,
    Finding,
    GatewaySubnet,
    NodeLink,
    PathMember,
    StaticBinding,
)
from nautobot_aci_models.services.core_inventory import short_interface_name
from nautobot_aci_models.services.population import populate_from_run
from nautobot_aci_models.tests.full_apic import LEAF, SHOP
from nautobot_aci_models.tests.test_population import mo
from nautobot_aci_models.tests.test_population_coverage import CoverageTestCase

CORE_MODELS = (Device, Interface, Cable, IPAddress, Prefix, VLAN, VLANGroup, SoftwareVersion, InventoryItem)


class InventoryTestCase(CoverageTestCase):
    """A discovery source next to a small Nautobot inventory."""

    def setUp(self) -> None:
        super().setUp()
        self.active = Status.objects.get(name="Active")
        device_type = ContentType.objects.get_for_model(Device)
        site = LocationType.objects.create(name="Site")
        site.content_types.add(device_type)
        self.location = Location.objects.create(name="East", location_type=site, status=self.active)
        self.maker = Manufacturer.objects.create(name="Cisco")
        self.platform = Platform.objects.create(name="Cisco ACI", manufacturer=self.maker)
        self.models = {
            name: DeviceType.objects.create(manufacturer=self.maker, model=name)
            for name in ("N9K-SYNTHETIC", "APIC-SERVER-M3")
        }
        self.roles = {name: Role.objects.create(name=name) for name in ("ACI Leaf", "ACI Spine", "APIC")}
        for role in self.roles.values():
            role.content_types.add(device_type)
        self.namespace = Namespace.objects.create(name="east")

    def configure(self, mode: str, **values: Any) -> None:
        """Set what population may do with Nautobot's own objects."""
        self.source.core_inventory = mode
        for name, value in values.items():
            setattr(self.source, name, value)
        self.source.validated_save()

    def fill(self, **values: Any) -> None:
        """Let population create everything it can."""
        self.configure(
            "fill",
            leaf_role=self.roles["ACI Leaf"],
            spine_role=self.roles["ACI Spine"],
            controller_role=self.roles["APIC"],
            device_location=self.location,
            core_namespace=self.namespace,
            **values,
        )

    def device(self, name: str, serial: str, *interfaces: str, **values: Any) -> Device:
        """Create a device that somebody documented by hand."""
        device = Device.objects.create(
            name=name,
            serial=serial,
            device_type=self.models["N9K-SYNTHETIC"],
            role=self.roles["ACI Leaf"],
            location=self.location,
            status=self.active,
            **values,
        )
        for interface in interfaces:
            Interface.objects.create(device=device, name=interface, type="other", status=self.active)
        return device

    def open_messages(self) -> str:
        """Return every open message about Nautobot objects."""
        return " ".join(
            Finding.objects.filter(code="CORE_NOT_LINKED", resolved=False).values_list("message", flat=True)
        )


class LinkTests(InventoryTestCase):
    """Linking finds exact matches, and changes nothing outside this app."""

    def test_new_sources_link_unless_turned_off(self) -> None:
        self.device("sw1", "SYN101")
        self.configure("off")
        self.assertEqual(dict(self.populate().inventory), {})
        self.assertIsNone(FabricNode.objects.get(node_id=101).device)
        self.configure(type(self.source)().core_inventory)
        self.assertEqual(dict(self.populate().inventory), {"devices linked": 1})

    def test_exact_matches_are_linked_without_touching_them(self) -> None:
        leaf = self.device("sw1", "SYN101", "Ethernet1/7", "Eth1/53")
        spine = self.device("sw2", "SYN201", "Ethernet1/1")
        ends = [leaf.interfaces.get(name="Eth1/53"), spine.interfaces.get()]
        cable = Cable.objects.create(
            termination_a=ends[0], termination_b=ends[1], status=Status.objects.get(name="Connected")
        )
        prefix = Prefix.objects.create(prefix="10.0.0.0/24", namespace=self.namespace, status=self.active)
        self.configure("link", core_namespace=self.namespace)
        counts = {model: model.objects.count() for model in CORE_MODELS}
        updated = {obj.pk: obj.last_updated for obj in (leaf, spine)}
        self.populate()
        self.assertEqual(FabricNode.objects.get(node_id=101).device, leaf)
        self.assertEqual(PathMember.objects.get(path__path_key__endswith="[eth1/7]").interface.name, "Ethernet1/7")
        self.assertEqual(NodeLink.objects.get().cable, cable)
        self.assertEqual(GatewaySubnet.objects.get(bridge_domain__name="web").prefix, prefix)
        self.assertEqual({model: model.objects.count() for model in CORE_MODELS}, counts)
        self.assertEqual({d.pk: d.last_updated for d in Device.objects.filter(pk__in=updated)}, updated)

    def test_a_name_alone_is_no_match(self) -> None:
        self.device("leaf-101", "OTHER")
        self.configure("link")
        self.populate()
        self.assertIsNone(FabricNode.objects.get(node_id=101).device)

    def test_a_replaced_switch_moves_the_link(self) -> None:
        self.device("old", "SYN101")
        new = self.device("new", "SYN999")
        self.configure("link")
        self.populate()
        self.edit("topology/pod-1/node-101", serial="SYN999")
        self.populate()
        self.assertEqual(FabricNode.objects.get(node_id=101).device, new)

    def test_an_alias_decides_before_a_unique_name(self) -> None:
        VRF.objects.create(name="prod", namespace=self.namespace)
        vrf = VRF.objects.create(name="shop-prod", namespace=self.namespace)
        CoreAlias(fabric=self.fabric, core_model="ipam.vrf", alias="shop/prod", target_uuid=vrf.pk).validated_save()
        self.configure("link")
        self.populate()
        self.assertEqual(Context.objects.get(name="prod").vrf, vrf)

    def test_local_records_are_never_linked(self) -> None:
        self.device("sw1", "SYN101")
        self.configure("off")
        self.populate()
        FabricNode.objects.filter(node_id=101).update(authority="local")
        self.configure("link")
        self.populate()
        self.assertIsNone(FabricNode.objects.get(node_id=101).device)


class FillTests(InventoryTestCase):
    """Filling creates what is missing and completes blanks. It never overwrites or guesses."""

    def test_an_empty_inventory_is_created_once(self) -> None:
        self.fill()
        result = self.populate()
        leaf = FabricNode.objects.get(node_id=101)
        self.assertEqual((leaf.device.serial, leaf.device.location), ("SYN101", self.location))
        self.assertEqual(ControllerMember.objects.get().device.role, self.roles["APIC"])
        port = leaf.device.interfaces.get(name="Ethernet1/7")
        self.assertEqual((port.description, port.mtu, port.enabled), ("Server 7", 9000, True))
        self.assertFalse(leaf.device.interfaces.get(name="Ethernet1/9").enabled)
        member = PathMember.objects.get(path__bundle_name="vpc-esx")
        self.assertEqual((member.interface.name, member.lag.name), ("Ethernet1/9", "port-channel1"))
        self.assertEqual(member.interface.lag, member.lag)
        self.assertIsNotNone(NodeLink.objects.get().cable)
        gateway = GatewaySubnet.objects.get(bridge_domain__name="web")
        self.assertEqual((str(gateway.prefix.prefix), str(gateway.ip_address.address)), ("10.0.0.0/24", "10.0.0.1/24"))
        self.assertEqual(set(VLAN.objects.values_list("vid", flat=True)), {110, 113, 114}, "Only VLANs in use.")
        self.assertEqual(StaticBinding.objects.get(encap_vid=110).vlan.vlan_group.name, "east:shop")
        self.assertEqual(result.inventory["devices created"], 4)

        changes = ObjectChange.objects.count()
        counts = {model: model.objects.count() for model in CORE_MODELS}
        self.assertEqual(dict(self.populate().inventory), {})
        self.assertEqual({model: model.objects.count() for model in CORE_MODELS}, counts)
        self.assertEqual(ObjectChange.objects.count(), changes)

    def test_a_preview_creates_nothing(self) -> None:
        self.fill()
        preview = self.populate(dry_run=True)
        self.assertEqual(preview.inventory["devices created"], 4)
        self.assertFalse(Device.objects.exists() or Prefix.objects.filter(namespace=self.namespace).exists())
        self.assertEqual(preview.inventory, self.populate().inventory)

    def test_blanks_are_completed_and_entries_are_kept(self) -> None:
        leaf = self.device("sw1", "SYN101", "Ethernet1/7", "Ethernet1/9", platform=self.platform)
        Interface.objects.filter(name="Ethernet1/7").update(description="Ask Pat first")
        self.fill()
        self.populate()
        leaf.refresh_from_db()
        self.assertEqual((leaf.name, leaf.software_version.version), ("sw1", "n9000-16.0(9d)"))
        self.assertEqual(FabricNode.objects.get(node_id=101).software_version, leaf.software_version)
        ports = dict(leaf.interfaces.values_list("name", "description"))
        self.assertEqual((ports["Ethernet1/7"], ports["Ethernet1/9"]), ("Ask Pat first", "ESX uplink"))
        self.assertEqual(leaf.interfaces.get(name="Ethernet1/7").mtu, 9000)

        self.edit("topology/pod-1/node-101", version="n9000-16.1(1f)")
        self.populate()
        leaf.refresh_from_db()
        self.assertEqual(leaf.software_version.version, "n9000-16.0(9d)")
        self.assertIn("Devices run another release than Nautobot says: sw1", self.open_messages())

    def test_what_another_tool_manages_is_not_completed(self) -> None:
        leaf = self.device("sw1", "SYN101", platform=self.platform)
        managed = MetadataType.objects.get(name="Managed By Discovery")
        content_type = ContentType.objects.get_for_model(Device)
        managed.content_types.add(content_type)
        other = managed.choices.create(value="Another tool")
        ObjectMetadata.objects.create(
            metadata_type=managed,
            assigned_object_type=content_type,
            assigned_object_id=leaf.pk,
            _value=other.value,
            scoped_fields=[],
        )
        self.fill()
        self.populate()
        leaf.refresh_from_db()
        self.assertIsNone(leaf.software_version)
        self.assertEqual(FabricNode.objects.get(node_id=101).device, leaf)

    def test_nothing_is_guessed(self) -> None:
        self.models["APIC-SERVER-M3"].delete()
        self.device("spine-201", "")
        self.fill()
        self.source.leaf_role = None
        self.source.validated_save()
        self.populate()
        self.assertEqual(set(Device.objects.values_list("name", flat=True)), {"spine-201"})
        text = self.open_messages()
        for reason in (
            "has no device role for a leaf",
            "Devices with these names have another serial number, or none: spine-201",
            "Nautobot has no single device type for these models: APIC-SERVER-M3",
        ):
            self.assertIn(reason, text)

        self.source.leaf_role = self.roles["ACI Leaf"]
        self.source.validated_save()
        self.populate()
        self.assertNotIn("has no device role for a leaf", self.open_messages())

    def test_one_network_in_two_vrfs_needs_a_mapping(self) -> None:
        self.objects["tenant"] += [
            mo("fvCtx", f"{SHOP}/ctx-test", name="test"),
            mo("fvBD", f"{SHOP}/BD-test", name="test"),
            mo("fvRsCtx", f"{SHOP}/BD-test/rsctx", tDn=f"{SHOP}/ctx-test"),
            mo("fvSubnet", f"{SHOP}/BD-test/subnet-[10.0.0.1/24]", ip="10.0.0.1/24"),
        ]
        self.fill()
        self.populate()
        self.assertFalse(Prefix.objects.filter(namespace=self.namespace).net_equals("10.0.0.0/24").exists())
        self.assertIn("These networks are in several VRFs. Map each VRF first: 10.0.0.0/24", self.open_messages())

        vrf = VRF.objects.create(name="test", namespace=Namespace.objects.create(name="test"))
        CoreAlias(fabric=self.fabric, core_model="ipam.vrf", alias="shop/test", target_uuid=vrf.pk).validated_save()
        self.populate()
        names = set(
            GatewaySubnet.objects.filter(prefix__isnull=False).values_list("prefix__namespace__name", flat=True)
        )
        self.assertEqual(names, {"east", "test"})

    def test_a_moved_binding_follows_its_new_vlan(self) -> None:
        self.fill()
        self.populate()
        binding = StaticBinding.objects.get(encap_vid=110)
        self.edit(f"{SHOP}/ap-store/epg-web/rspathAtt-[{binding.path.path_key}]", encap="vlan-120")
        self.assertEqual(self.populate().totals()["skipped"], 0)
        binding.refresh_from_db()
        self.assertEqual((binding.encap_vid, binding.vlan.vid), (120, 120))

    def test_components_are_optional(self) -> None:
        self.objects["hardware"] = [
            mo(
                "eqptPsu",
                f"{LEAF}/sys/ch/psuslot-1/psu",
                id="1",
                model="PSU-A",
                ser="PSU1",
                descr="PSU",
                vendor="Cisco",
            ),
            mo("eqptFt", f"{LEAF}/sys/ch/ftslot-1/ft", id="1", model="FAN-A", ser="n/a", vendor="Unknown maker"),
            mo("ethpmFcot", f"{LEAF}/sys/phys-[eth1/7]/phys/fcot", isFcotPresent="no", vendorSn="0,0"),
            mo("mgmtMgmtIf", f"{LEAF}/sys/mgmt-[mgmt0]", id="mgmt0", adminSt="up", mtu="1500"),
        ]
        self.fill()
        self.populate()
        self.assertFalse(InventoryItem.objects.exists())
        device = FabricNode.objects.get(node_id=101).device
        self.assertEqual(str(device.primary_ip4.address), "192.0.2.12/24")
        self.fill(core_components=True)
        self.populate()
        items = {item.name: (item.serial, item.manufacturer) for item in InventoryItem.objects.all()}
        self.assertEqual(items, {"Power Supply 1": ("PSU1", self.maker), "Fan Tray 1": ("", None)})


class InventoryPermissionTests(InventoryTestCase):
    """Every Nautobot object needs the user's own permission."""

    def test_missing_permissions_are_reported_and_nothing_is_created(self) -> None:
        self.fill()
        run = self.collect()
        user = self.grant("view", "add", "change", models=[type(self.source), *INTENT_MODEL_REGISTRY.values()])
        populate_from_run(user, run)
        self.assertFalse(Device.objects.exists() or VLANGroup.objects.exists())
        self.assertIn("You don't have permission to add these VLAN groups: east:shop", self.open_messages())
        self.assertTrue(StaticBinding.objects.exists())

    def test_hidden_devices_are_not_revealed(self) -> None:
        self.device("secret-switch", "SYN101")
        self.configure("link")
        run = self.collect()
        user = self.grant("view", "add", "change", models=[type(self.source), *INTENT_MODEL_REGISTRY.values()])
        populate_from_run(user, run)
        self.assertIsNone(FabricNode.objects.get(node_id=101).device)
        self.assertNotIn("secret-switch", self.open_messages())


class InterfaceNameTests(PlainTestCase):
    """Nautobot and APIC spell interface names differently."""

    def test_short_names(self) -> None:
        for name, short in {
            "Ethernet1/7": "eth1/7",
            "eth1/7": "eth1/7",
            "Ethernet 1/49/2": "eth1/49/2",
            "port-channel1": "po1",
            "Management0": "mgmt0",
        }.items():
            self.assertEqual(short_interface_name(name), short)
