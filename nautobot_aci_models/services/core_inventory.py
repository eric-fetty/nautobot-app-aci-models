"""Link discovered ACI records to Nautobot's own objects, and optionally create or complete those objects."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from ipaddress import ip_interface
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from nautobot.dcim.choices import InterfaceTypeChoices
from nautobot.dcim.models import (
    Cable,
    Device,
    DeviceType,
    Interface,
    InventoryItem,
    Location,
    Manufacturer,
    SoftwareVersion,
)
from nautobot.extras.models import ObjectMetadata, Role, Status
from nautobot.ipam.models import VLAN, VRF, IPAddress, IPAddressToInterface, Namespace, Prefix, VLANGroup
from nautobot.tenancy.models import Tenant

from nautobot_aci_models.adapters.apic_records import number
from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.choices import AuthorityChoices, CoreInventoryModeChoices, NodeRoleChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE, FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.paths import parse_access_path_dn
from nautobot_aci_models.models import (
    ControllerMember,
    Fabric,
    FabricNode,
    GatewaySubnet,
    ManagementAddress,
    NodeLink,
    Source,
    StaticBinding,
)
from nautobot_aci_models.permissions import has_model_perm, user_can_access_object
from nautobot_aci_models.services import core_matching as rules
from nautobot_aci_models.services.core_matching import CoreMatcher, Match, short_interface_name
from nautobot_aci_models.services.reconciliation import MetadataStamper, source_metadata_label

_NODE_DN = re.compile(r"^topology/pod-\d+/node-(\d+)/")
_INTERFACE_DN = re.compile(r"/(?:phys|mgmt|cphys|aggr|if)-\[([^\]]+)\]")
_EXAMPLES = 3
_BATCH = 500
# Classes that say which interfaces exist and how they are used.
INTERFACE_CLASSES = ("mgmtMgmtIf", "pcAggrIf", "l1PhysIf", "cnwPhysIf", "ethpmPhysIf", "pcRsMbrIfs", "lldpAdjEp")


def _long_interface_name(name: str) -> str:
    """Return the name that switches show, which is what Nautobot usually holds."""
    if name.startswith("eth"):
        return f"Ethernet{name[3:]}"
    return f"port-channel{name[2:]}" if name.startswith("po") else name


@dataclass(frozen=True)
class InventoryOptions:  # pylint: disable=too-many-instance-attributes
    """What may be done with Nautobot's own objects, and what new ones need."""

    areas: frozenset[str] = frozenset(rules.AREAS)
    # Create objects that are missing.
    create: bool = False
    # Fill in blank fields of objects that already exist.
    complete: bool = False
    # Leave out records that a person or an orchestrator owns.
    is_discovery: bool = False
    components: bool = False
    namespace: Namespace | None = None
    vrf_namespace: Namespace | None = None
    leaf_role: Role | None = None
    spine_role: Role | None = None
    controller_role: Role | None = None
    device_location: Location | None = None
    vlan_group_location: Location | None = None

    @classmethod
    def from_source(cls, source: Source) -> InventoryOptions:
        """Return what a discovery source asks for."""
        is_filling = source.core_inventory == CoreInventoryModeChoices.FILL
        return cls(
            create=is_filling,
            complete=is_filling,
            is_discovery=True,
            components=is_filling and source.core_components,
            namespace=source.core_namespace,
            leaf_role=source.leaf_role,
            spine_role=source.spine_role,
            controller_role=source.controller_role,
            device_location=source.device_location,
        )


class CoreInventory:
    """Link the records of a fabric to Nautobot objects, and create those objects on request.

    ``CoreMatcher`` decides what belongs together. This class writes it: links that are already set stay as they
    are, values are never overwritten, nothing is deleted, and every object needs the user's own permission.
    """

    def __init__(
        self,
        user: Any,
        fabric: Fabric,
        options: InventoryOptions,
        snapshot: list[tuple[str, str, dict[str, Any]]] | None = None,
        *,
        label: str = "",
    ) -> None:
        """Prepare for one run.

        Args:
            user: User whose permissions apply.
            fabric: Fabric to link.
            options: What may be written.
            snapshot: ``(class, DN, attributes)`` of the objects that were read. The last collection when left out.
            label: Metadata label of the discovery tool. That of APIC discovery when left out.
        """
        self.user = user
        self.options = options
        # Population may have completed the fabric since the caller loaded it.
        self.fabric = Fabric.objects.select_related("controller__platform", "managed_group", "software_version").get(
            pk=fabric.pk
        )
        self.label = label or source_metadata_label("apic")
        self.rows: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        if snapshot is None:
            self.rows.update(rules.last_collection(self.fabric, INTERFACE_CLASSES))
        for cls_name, dn, attrs in snapshot or ():
            self.rows[cls_name][dn] = attrs
        self.matcher = CoreMatcher(
            user,
            self.fabric,
            action="change",
            areas=options.areas,
            is_discovery=options.is_discovery,
            namespace=options.namespace,
            port_channels=self.rows["pcAggrIf"],
        )
        self.counts: Counter[str] = Counter()
        self.notes: dict[str, list[str]] = defaultdict(list)
        self.created: list[Any] = []
        self.created_pks: set[Any] = set()
        self.statuses: dict[type, Status | None] = {}

    def update(self) -> Counter[str]:
        """Link and, if asked, create and complete Nautobot objects.

        Returns:
            Counts such as ``{"devices linked": 4}``.
        """
        steps = (
            (rules.DEVICES, self._update_devices),
            (rules.CONTROLLER, self._update_controller),
            (rules.SOFTWARE, self._update_software),
            (rules.TENANTS, self._update_tenants),
            (rules.VRFS, self._update_vrfs),
            (rules.VLAN_GROUPS, self._update_vlan_groups),
            (rules.VLAN_POOLS, self._update_vlan_pools),
            (rules.VLANS, self._update_vlans),
            (rules.INTERFACES, self._update_interfaces),
            (rules.PORT_CHANNELS, self._update_port_channels),
            (rules.PREFIXES, self._update_prefixes),
            (rules.ADDRESSES, self._update_addresses),
            (rules.INTERFACES, self._update_cables),
        )
        for area, step in steps:
            if area in self.options.areas:
                step()
        if self.options.components:
            self._update_components()
        stamper = MetadataStamper(self.label)
        stamper.stamp_created([(obj, []) for obj in self.created], names=("Discovered By",))
        return self.counts

    @property
    def findings(self) -> list[FindingItem]:
        """Return one finding for each reason why something could not be linked or created."""
        items = []
        for reason, names in self.notes.items():
            examples = ", ".join(sorted(set(names))[:_EXAMPLES])
            more = f" and {len(set(names)) - _EXAMPLES} more" if len(set(names)) > _EXAMPLES else ""
            items.append(
                FindingItem(
                    code=FindingCode.CORE_NOT_LINKED,
                    severity=FindingSeverity.WARNING,
                    record_key=self.fabric.get_intent_key(),
                    message=redact_text(f"{reason}: {examples}{more}."),
                    remediation=REMEDIATION_GUIDE[FindingCode.CORE_NOT_LINKED],
                )
            )
        return items

    # Shared steps

    def _status(self, model: type, name: str = "Active") -> Status | None:
        if model not in self.statuses:
            self.statuses[model] = Status.objects.get_for_model(model).filter(name=name).first()
        return self.statuses[model]

    def _count(self, model: type, action: str, amount: int = 1) -> None:
        if amount:
            self.counts[f"{str(model._meta.verbose_name_plural)} {action}"] += amount

    def _create(self, obj: Any, label: str) -> Any:
        """Save a new Nautobot object if the user may add it. Returns ``None`` and explains when that fails."""
        model = type(obj)
        if not self._save(obj, "add", label, f"Could not create {model._meta.verbose_name}"):
            return None
        self.created.append(obj)
        self.created_pks.add(obj.pk)
        self._count(model, "created")
        return obj

    def _save(self, obj: Any, action: str, label: str, problem: str) -> bool:
        """Save an object within the user's permissions, or explain why not."""
        plural = type(obj)._meta.verbose_name_plural
        if not has_model_perm(self.user, type(obj), action) or (
            action == "change" and not user_can_access_object(self.user, obj, action)
        ):
            self.notes[f"You don't have permission to {action} these {plural}"].append(label)
            return False
        try:
            with transaction.atomic():
                obj.validated_save()
                if not user_can_access_object(self.user, obj, action):
                    raise ValidationError("your permissions don't cover it")
        except ValidationError as exc:
            self.notes[f"{problem} ({' '.join(exc.messages).rstrip('.')})"].append(label)
            return False
        except IntegrityError as exc:
            self.notes[f"{problem} ({str(exc).splitlines()[0]})"].append(label)
            return False
        return True

    def _complete(self, obj: Any, values: dict[str, Any], label: str) -> None:
        """Fill in blank fields of an existing object. Another discovery tool's objects are left alone."""
        blanks = {name: value for name, value in values.items() if value not in (None, "") and not getattr(obj, name)}
        is_allowed = self.options.complete or obj.pk in self.created_pks
        if not is_allowed or not blanks or self._is_managed_elsewhere(obj):
            return
        for name, value in blanks.items():
            setattr(obj, name, value)
        if self._save(obj, "change", label, f"Could not complete {type(obj)._meta.verbose_name}"):
            self._count(type(obj), "completed")
        else:
            for name in blanks:
                setattr(obj, name, type(obj)._meta.get_field(name).get_default())

    def _is_managed_elsewhere(self, obj: Any) -> bool:
        """Return True when metadata says that another discovery tool manages an object."""
        rows = ObjectMetadata.objects.filter(
            metadata_type__name="Managed By Discovery",
            assigned_object_type=ContentType.objects.get_for_model(type(obj)),
            assigned_object_id=obj.pk,
        )
        return any(row.value != self.label for row in rows)

    def _link(self, matches: list[Match]) -> None:
        """Point ACI records at Nautobot objects. This isn't an edit, so it adds no change-log entries.

        That also keeps records which follow the controller as they are: linking doesn't take them over.
        """
        changed: dict[tuple[type, str], list[Any]] = defaultdict(list)
        for match in matches:
            if match.state == rules.READY:
                setattr(match.record, match.name, match.target)
                changed[(match.model, match.name)].append(match.record)
        self._save_links(changed)

    def _save_links(self, changed: dict[tuple[type, str], list[Any]]) -> None:
        for (model, name), records in changed.items():
            model.objects.bulk_update(records, [name], batch_size=_BATCH)
            self._count(model._meta.get_field(name).related_model, "linked", len(records))

    def _link_fabric(self, match: Match) -> None:
        """Set a link on the fabric itself. People own fabrics, so this is an ordinary, logged edit."""
        target = match.target
        if match.state != rules.READY:
            return
        setattr(self.fabric, match.name, target)
        self.fabric.allow_managed_write = True
        if self._save(self.fabric, "change", str(self.fabric), "Could not link the fabric"):
            self._count(type(target), "linked")
        else:
            setattr(self.fabric, match.name, None)

    def _note_open(self, matches: list[Match], related: type) -> None:
        """Say which records need a decision."""
        for match in matches:
            if match.state == rules.DECIDE:
                self.notes[
                    f"Choose the {related._meta.verbose_name} for these {match.model._meta.verbose_name_plural} on the "
                    "Mapping Checklist of the fabric"
                ].append(match.label)

    # Controller, devices and software

    def _update_controller(self) -> None:
        for match in self.matcher.controller:
            self._link_fabric(match)

    def _update_devices(self) -> None:
        """Link switches and APICs to devices, and create devices that are missing."""
        matches = self.matcher.devices
        for match in matches:
            if match.state == rules.MISSING and self.options.create and self.matcher.serial(match.record):
                device = self._create_device(match.record, self.matcher.serial(match.record))
                if device is not None:
                    match.accept(device)
            elif match.state == rules.DECIDE and self.options.create:
                self.notes["Devices with these names have another serial number, or none"].append(match.label)
        if not self.options.create:
            self._note_open(matches, Device)
        self._link(matches)

    def _update_software(self) -> None:
        """Link switches to the software version they run, and record it on devices that have none."""
        matches = self.matcher.software
        versions: dict[tuple[Any, str], SoftwareVersion | None] = {}
        for match in matches:
            if match.state != rules.MISSING or not self.options.create or match.parent is None:
                continue
            key = (match.parent, match.key)
            if key not in versions:
                version = SoftwareVersion(
                    platform_id=match.parent, version=match.key, status=self._status(SoftwareVersion)
                )
                versions[key] = self._create(version, match.key)
            if versions[key] is not None:
                match.accept(versions[key])
        self._link([match for match in matches if match.model is FabricNode])
        for match in matches:
            if match.model is Fabric:
                self._link_fabric(match)
        if not self.options.complete:
            return
        for item in self.matcher.devices:
            release = getattr(item.record, "running_release", "")
            device = item.target
            if device is None or not release:
                continue
            if device.platform_id is None:
                self.notes["Devices need a platform before their software version can be recorded"].append(str(device))
                continue
            version = self.matcher.find_version(device.platform_id, release)
            if version is None:
                version = versions.get((device.platform_id, release))
            if version is None and item.model is ControllerMember:
                version = versions[(device.platform_id, release)] = self._create(
                    SoftwareVersion(
                        platform_id=device.platform_id, version=release, status=self._status(SoftwareVersion)
                    ),
                    release,
                )
            if version is None:
                continue
            if device.software_version_id and device.software_version_id != version.pk:
                self.notes["Devices run another release than Nautobot says"].append(f"{device} runs {release}")
            self._complete(device, {"software_version": version}, str(device))

    def _create_device(self, node: Any, serial: str) -> Device | None:
        """Create a device when everything Nautobot requires is known. Nothing is guessed."""
        options = self.options
        if isinstance(node, ControllerMember):
            name, role, kind = node.node_name, options.controller_role, "an APIC"
        elif node.role == NodeRoleChoices.SPINE:
            name, role, kind = node.name, options.spine_role, "a spine"
        else:
            name, role, kind = node.name, options.leaf_role, "a leaf"
        # Discovery takes these from its source, and people choose them on the Mapping Checklist.
        origin = "The discovery source has" if options.is_discovery else "You chose"
        if role is None:
            self.notes[f"{origin} no device role for {kind}, so these were not created"].append(name)
            return None
        places = list(node.pod.locations.all()[:2]) if node.pod else []
        location = places[0] if len(places) == 1 else options.device_location
        if location is None:
            self.notes[f"{origin} no device location, so these were not created"].append(name)
            return None
        model = node.hardware_model
        types = self.matcher.visible(DeviceType).filter(Q(model__iexact=model) | Q(part_number__iexact=model))[:2]
        if not model or len(types) != 1:
            self.notes["Nautobot has no single device type for these models"].append(model or name)
            return None
        device = Device(
            name=name,
            serial=serial,
            role=role,
            location=location,
            device_type=types[0],
            status=self._status(Device),
        )
        return self._create(device, name)

    # Interfaces

    def _update_interfaces(self) -> None:
        """Link the ports of access paths to interfaces, and create and complete interfaces on request."""
        if (self.options.create or self.options.complete) and self.matcher.device_by_node:
            for cls_name in ("mgmtMgmtIf", "pcAggrIf", "l1PhysIf", "cnwPhysIf"):
                for dn, attrs in sorted(self.rows[cls_name].items()):
                    self._update_interface(cls_name, dn, attrs)
            for dn, attrs in self.rows["pcRsMbrIfs"].items():
                _node, lag = self._interface_at(dn.split("/rsmbrIfs-", 1)[0])
                _node, port = self._interface_at(str(attrs.get("tDn") or ""))
                if lag is not None and port is not None and port.lag_id is None:
                    self._complete(port, {"lag": lag}, str(port))
        self._link(self.matcher.interfaces)

    def _update_port_channels(self) -> None:
        self._link(self.matcher.port_channels)

    def _interface_at(self, dn: str) -> tuple[int, Interface | None]:
        """Return the node ID and the interface that a DN names."""
        node, name = _NODE_DN.match(dn), _INTERFACE_DN.search(dn)
        if node is None or name is None or int(node[1]) not in self.matcher.device_by_node:
            return 0, None
        return int(node[1]), self.matcher.interface(int(node[1]), name[1])

    def _update_interface(self, cls_name: str, dn: str, attrs: dict[str, Any]) -> None:
        """Complete one interface, or create it."""
        node = _NODE_DN.match(dn)
        device = self.matcher.device_by_node.get(int(node[1])) if node else None
        name = short_interface_name(str(attrs.get("id") or ""))
        if device is None or not name:
            return
        hardware = self.rows["ethpmPhysIf"].get(f"{dn}/phys", {})
        mac = str(hardware.get("backplaneMac") or attrs.get("routerMac") or "")
        values = {
            "description": attrs.get("descr") or "",
            "mtu": number(attrs.get("mtu")),
            "mac_address": mac if re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", mac) else None,
        }
        label = f"{device} {name}"
        existing = self.matcher.interfaces_by_name.get((device.pk, name), [])
        if existing:
            self._complete(existing[0], values, label)
            return
        if not self.options.create:
            return
        kind = {"pcAggrIf": InterfaceTypeChoices.TYPE_LAG, "mgmtMgmtIf": InterfaceTypeChoices.TYPE_1GE_FIXED}
        interface = Interface(
            device=device,
            name=name if cls_name == "cnwPhysIf" else _long_interface_name(name),
            # APIC reports the speed in use, not what the port is, so the type is left for people to refine.
            type=kind.get(cls_name, InterfaceTypeChoices.TYPE_OTHER),
            enabled=attrs.get("adminSt") != "down",
            mgmt_only=cls_name == "mgmtMgmtIf",
            status=self._status(Interface),
            **values,
        )
        if self._create(interface, label) is not None:
            self.matcher.interfaces_by_name[(device.pk, name)].append(interface)

    # VRFs, business tenants and VLANs

    def _update_tenants(self) -> None:
        """Link ACI tenants to business tenants. Discovery never creates these, because the link is optional."""
        matches = self.matcher.tenants
        if self.options.create and not self.options.is_discovery:
            for match in matches:
                if match.state == rules.MISSING:
                    tenant = self._create(Tenant(name=match.label), match.label)
                    if tenant is not None:
                        match.accept(tenant)
        self._note_open(matches, Tenant)
        self._link(matches)

    def _update_vrfs(self) -> None:
        """Link VRFs, and create missing ones in a namespace that somebody chose."""
        matches = self.matcher.vrfs
        for match in matches:
            if match.state != rules.MISSING or not self.options.create:
                continue
            namespace, name = match.parent or self.options.vrf_namespace, match.record.name
            if namespace is None:
                if not self.options.is_discovery:
                    self.notes["Nobody chose a namespace for these VRFs, so they were not created"].append(match.label)
                continue
            if VRF.objects.filter(namespace=namespace, name=name).exists():
                self.notes[f"Namespace {namespace} already has VRFs with these names"].append(match.label)
                continue
            vrf = self._create(VRF(name=name, namespace=namespace, status=self._status(VRF)), match.label)
            if vrf is not None:
                match.accept(vrf)
        self._note_open(matches, VRF)
        self._link(matches)

    def _update_vlan_groups(self) -> None:
        """Link tenants to VLAN groups, and create groups for tenants that have none."""
        matches = self.matcher.vlan_groups
        for match in matches:
            if match.state == rules.MISSING and self.options.create:
                name = f"{self.matcher.group_prefix}:{match.record.name}"
                group = self._create(VLANGroup(name=name, location=self.options.vlan_group_location), name)
                if group is not None:
                    match.accept(group)
        self._note_open(matches, VLANGroup)
        self._link(matches)

    def _update_vlan_pools(self) -> None:
        matches = self.matcher.vlan_pools
        self._note_open(matches, VLANGroup)
        self._link(matches)

    def _update_vlans(self) -> None:
        """Link static bindings to VLANs. Only VLANs in use are created, never a whole range."""
        targets: dict[tuple[Any, Any, int], VLAN] = {}
        made: dict[tuple[Any, int], VLAN | None] = {}
        for match in self.matcher.vlans:
            vid = match.record[2]
            if match.state == rules.MISSING and self.options.create and match.parent is None:
                self.notes[match.reason].append(match.label)
            elif match.state == rules.MISSING and self.options.create:
                key = (match.parent.pk, vid)
                if key not in made:
                    made[key] = self._create_vlan(match.parent, vid)
                if made[key] is not None:
                    match.accept(made[key])
            if match.state == rules.READY:
                targets[match.record] = match.target
        if not targets:
            return
        # One statement per VLAN instead of one per binding, because fabrics have many ports for each VLAN.
        bindings: dict[Any, list[Any]] = defaultdict(list)
        rows = self.matcher.records(StaticBinding).order_by()
        names = ("pk", "vlan_id", "authority", "epg__application__tenant_id", "domain__vlan_pool_id", "encap_vid")
        for pk, linked, authority, *group in rows.values_list(*names):
            target = targets.get(tuple(group))
            is_open = linked is None or authority == AuthorityChoices.DISCOVERED
            if target is not None and is_open and linked != target.pk:
                bindings[target.pk].append(pk)
        for vlan, pks in bindings.items():
            for start in range(0, len(pks), _BATCH):
                chunk = StaticBinding.objects.filter(pk__in=pks[start : start + _BATCH])
                self._count(VLAN, "linked", chunk.update(vlan=vlan))

    def _create_vlan(self, group: VLANGroup, vid: int) -> VLAN | None:
        if vid not in group.expanded_range:
            self.notes["These VLAN groups do not allow the VLANs that ports use"].append(f"{group} {vid}")
            return None
        vlan = VLAN(vid=vid, name=f"VLAN{vid:04d}", vlan_group=group, status=self._status(VLAN))
        return self._create(vlan, f"{group} {vid}")

    # Addresses

    def _update_prefixes(self) -> None:
        """Link networks to prefixes. Only gateway networks are created, because route filters are no networks."""
        matches = self.matcher.prefixes
        for match in matches:
            if match.state != rules.MISSING or match.model is not GatewaySubnet:
                continue
            network = ip_interface(match.record.address_with_mask).network
            if match.parent is None:
                self._note_homeless(match, str(network))
            elif self.options.create:
                prefix = self._prefix(match.parent, network)
                if prefix is not None:
                    match.accept(prefix)
        self._link(matches)

    def _note_homeless(self, match: Match, label: str) -> None:
        """Explain what an address needs before it can be found or created."""
        if self.options.create:
            self.notes[match.reason].append(label)

    def _prefix(self, namespace: Namespace, network: Any) -> Prefix | None:
        """Return the IPAM prefix of a network. Host routes are not networks, so they are never created."""
        prefix = self.matcher.find_prefix(namespace, network)
        if prefix is None and self.options.create and network.num_addresses > 1:
            prefix = self._create(
                Prefix(prefix=str(network), namespace=namespace, status=self._status(Prefix)), str(network)
            )
            if prefix is not None:
                self.matcher.add_prefix(prefix, network)
        return prefix

    def _update_addresses(self) -> None:
        """Link gateways, routed addresses and management addresses to IPAM."""
        matches = self.matcher.addresses
        for match in matches:
            if match.state != rules.MISSING:
                continue
            if match.parent is None:
                if match.model is not GatewaySubnet or rules.PREFIXES not in self.options.areas:
                    self._note_homeless(match, str(ip_interface(match.label).network))
                continue
            address = self._address(match.parent, match.label)
            if address is not None:
                match.accept(address)
        self._link(matches)
        self._link_controller_addresses(matches)

    def _address(self, namespace: Namespace, value: str) -> IPAddress | None:
        """Return the IPAM address with this host and mask, which may be new."""
        interface = ip_interface(value)
        for found in self.matcher.find_address(namespace, value):
            if found.mask_length == interface.network.prefixlen:
                return found
            self.notes["IPAM has these addresses with another mask"].append(value)
            return None
        if not self.options.create:
            return None
        self._prefix(namespace, interface.network)
        address = self._create(IPAddress(address=value, namespace=namespace, status=self._status(IPAddress)), value)
        if address is not None:
            self.matcher.add_address(namespace, address)
        return address

    def _link_controller_addresses(self, matches: list[Match]) -> None:
        """Repeat management addresses on APICs, and assign them to the management port of their device."""
        changed: dict[tuple[type, str], list[Any]] = defaultdict(list)
        for match in matches:
            if match.model is not ManagementAddress or match.record.ip_address is None:
                continue
            item, member = match.record, match.record.controller_member
            name = "oob_ip" if item.kind == "oob" else "inband_ip"
            if member is not None and item.family == "ipv4":
                known = getattr(member, f"{name}_id")
                is_ours = member.authority == AuthorityChoices.DISCOVERED
                # On discovered APICs this only repeats the management address, so it follows that.
                if known != item.ip_address_id if is_ours else known is None and not self.options.is_discovery:
                    setattr(member, name, item.ip_address)
                    changed[(ControllerMember, name)].append(member)
            if item.kind == "oob":
                self._assign_management_address(item, item.ip_address)
        self._save_links(changed)

    def _assign_management_address(self, item: ManagementAddress, address: IPAddress) -> None:
        """Put an out-of-band address on ``mgmt0``, and make it the primary address if the device has none."""
        node_id = item.node.node_id if item.node else item.controller_member.member_id
        device = self.matcher.device_by_node.get(node_id)
        if not self.options.complete or device is None:
            return
        port = self.matcher.interface(node_id, "mgmt0")
        if port is None:
            return
        if not IPAddressToInterface.objects.filter(ip_address=address).exists():
            self._create(IPAddressToInterface(ip_address=address, interface=port), f"{device} {address}")
        if IPAddressToInterface.objects.filter(ip_address=address, interface=port).exists():
            self._complete(device, {f"primary_ip{address.ip_version}": address}, str(device))

    # Cables

    def _update_cables(self) -> None:
        """Match fabric links to cables. Both ends must be known interfaces."""
        matches = []
        for link in self.matcher.records(NodeLink).select_related("node_a", "node_b"):
            if link.cable_id is not None:
                continue
            cable = self._cable(
                self.matcher.interface(link.node_a.node_id, link.port_a),
                self.matcher.interface(link.node_b.node_id, link.port_b),
            )
            if cable is not None:
                match = Match(NodeLink, link, "cable", str(cable))
                match.accept(cable)
                matches.append(match)
        self._link(matches)
        for dn, attrs in sorted(self.rows["lldpAdjEp"].items()):
            # Switches see APICs only as neighbors, so these cables come from what the APIC reports.
            node_id, end = self._interface_at(dn)
            try:
                far = parse_access_path_dn(str(attrs.get("portDesc") or ""))
            except CanonicalCodecError:
                continue
            if end is not None and node_id and far.kind == "port" and end.device_id in self._controller_devices():
                self._cable(end, self.matcher.interface(far.node_id, f"eth{far.module}/{far.port}"))

    def _controller_devices(self) -> set[Any]:
        return {
            match.target.pk
            for match in self.matcher.devices
            if match.model is ControllerMember and match.target is not None
        }

    def _cable(self, end_a: Interface | None, end_b: Interface | None) -> Cable | None:
        """Return the cable between two ports, creating it when neither port has one."""
        if end_a is None or end_b is None:
            return None
        if end_a.cable_id or end_b.cable_id:
            if end_a.cable_id == end_b.cable_id:
                return self.matcher.visible(Cable).filter(pk=end_a.cable_id).first()
            self.notes["Ports are cabled differently in Nautobot"].append(
                f"{end_a.device} {end_a} to {end_b.device} {end_b}"
            )
            return None
        if not self.options.complete:
            return None
        cable = Cable(termination_a=end_a, termination_b=end_b, status=self._status(Cable, "Connected"))
        if self._create(cable, f"{end_a.device} {end_a} to {end_b.device} {end_b}") is None:
            return None
        for end in (end_a, end_b):
            end.refresh_from_db()
        return cable

    # Hardware components

    def _update_components(self) -> None:
        """Record line cards, supervisors, power supplies, fans and optics as inventory items."""
        names = {"eqptSupC": "Supervisor", "eqptLC": "Line Card", "eqptPsu": "Power Supply", "eqptFt": "Fan Tray"}
        known = {
            (item.device_id, item.name): item
            for item in self.matcher.visible(InventoryItem).filter(device__in=self.matcher.device_by_node.values())
        }
        makers = {maker.name.lower(): maker for maker in self.matcher.visible(Manufacturer)}

        def _add(dn: str, name: str, attrs: dict[str, Any], keys: tuple[str, str, str, str]) -> None:
            node = _NODE_DN.match(dn)
            device = self.matcher.device_by_node.get(int(node[1])) if node else None
            if device is None:
                return
            part, serial, description, vendor = (
                "" if str(attrs.get(key) or "").strip().lower() in ("n/a", "unknown") else str(attrs.get(key) or "")
                for key in keys
            )
            values = {
                "part_id": part.strip(),
                "serial": serial.strip(),
                "description": description.strip(),
                "manufacturer": makers.get(vendor.strip().lower()),
            }
            existing = known.get((device.pk, name))
            if existing is not None:
                self._complete(existing, values, f"{device} {name}")
            else:
                self._create(InventoryItem(device=device, name=name, discovered=True, **values), f"{device} {name}")

        for cls_name, label in names.items():
            for dn, attrs in sorted(self.rows[cls_name].items()):
                _add(dn, f"{label} {attrs.get('id')}", attrs, ("model", "ser", "descr", "vendor"))
        for dn, attrs in sorted(self.rows["ethpmFcot"].items()):
            port = _INTERFACE_DN.search(dn)
            if port and attrs.get("isFcotPresent") == "yes":
                _add(dn, f"Optic {port[1]}", attrs, ("vendorPn", "vendorSn", "typeName", "vendorName"))
