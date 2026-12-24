"""Link discovered ACI records to Nautobot's own objects, and optionally create or complete those objects."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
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
    Manufacturer,
    SoftwareVersion,
)
from nautobot.extras.models import ObjectMetadata, Status
from nautobot.ipam.models import VLAN, VRF, IPAddress, IPAddressToInterface, Namespace, Prefix, VLANGroup
from nautobot.tenancy.models import Tenant

from nautobot_aci_models.adapters.apic_records import number
from nautobot_aci_models.adapters.base import redact_text
from nautobot_aci_models.choices import AuthorityChoices, CoreInventoryModeChoices, NodeRoleChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError
from nautobot_aci_models.intent.codes import REMEDIATION_GUIDE, FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.paths import parse_access_path_dn
from nautobot_aci_models.models import (
    AciTenant,
    Context,
    ControllerMember,
    CoreAlias,
    ExternalSubnet,
    FabricNode,
    GatewaySubnet,
    ManagementAddress,
    NodeLink,
    PathMember,
    RoutedAddress,
    Source,
    StaticBinding,
    TepPool,
    VlanPool,
)
from nautobot_aci_models.permissions import has_model_perm, restrict_queryset, user_can_access_object
from nautobot_aci_models.services.reconciliation import MetadataStamper, source_metadata_label

_NODE_DN = re.compile(r"^topology/pod-\d+/node-(\d+)/")
_INTERFACE_DN = re.compile(r"/(?:phys|mgmt|cphys|aggr|if)-\[([^\]]+)\]")
_LONG_NAMES = (("port-channel", "po"), ("ethernet", "eth"), ("management", "mgmt"))
_EXAMPLES = 3
_BATCH = 500


def short_interface_name(name: str) -> str:
    """Return the name APIC uses for an interface, such as ``eth1/7`` for ``Ethernet1/7``.

    Args:
        name: Interface name in Nautobot or on the controller.

    Returns:
        Lowercase short name.
    """
    short = name.strip().lower().replace(" ", "")
    for long_name, prefix in _LONG_NAMES:
        if short.startswith(long_name):
            return prefix + short[len(long_name) :]
    return short


def _long_interface_name(name: str) -> str:
    """Return the name that switches show, which is what Nautobot usually holds."""
    if name.startswith("eth"):
        return f"Ethernet{name[3:]}"
    return f"port-channel{name[2:]}" if name.startswith("po") else name


class CoreInventory:
    """Work out which Nautobot objects the discovered records describe.

    Only exact matches count: a serial number, an address in its namespace, a VLAN in its group. Values that
    are already set are never overwritten, nothing is deleted, and every object needs the user's own permission.
    """

    def __init__(self, user: Any, source: Source, snapshot: list[tuple[str, str, dict[str, Any]]]) -> None:
        """Prepare for one population.

        Args:
            user: User whose permissions apply.
            source: Discovery source with its inventory settings.
            snapshot: ``(class, DN, attributes)`` of the objects that were read.
        """
        self.user = user
        self.source = source
        self.fabric = source.fabric
        self.is_filling = source.core_inventory == CoreInventoryModeChoices.FILL
        self.rows: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for cls_name, dn, attrs in snapshot:
            self.rows[cls_name][dn] = attrs
        self.counts: Counter[str] = Counter()
        self.notes: dict[str, list[str]] = defaultdict(list)
        self.created: list[Any] = []
        self.statuses: dict[type, Status | None] = {}
        self.devices: dict[int, Device] = {}
        self.interfaces: dict[tuple[Any, str], Interface] = {}

    def update(self) -> Counter[str]:
        """Link and, if the source asks for it, create and complete Nautobot objects.

        Returns:
            Counts such as ``{"devices linked": 4}``.
        """
        self._update_devices()
        self._update_interfaces()
        self._link_by_alias()
        self._update_vlans()
        self._update_addresses()
        self._update_cables()
        if self.is_filling and self.source.core_components:
            self._update_components()
        stamper = MetadataStamper(source_metadata_label(self.source.adapter_profile))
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

    def _records(self, model: type) -> Any:
        """Return the discovered records of this fabric that the user may change."""
        queryset = model.objects.filter(fabric=self.fabric, authority=AuthorityChoices.DISCOVERED)
        return restrict_queryset(queryset, self.user, "change")

    def _visible(self, model: type) -> Any:
        return restrict_queryset(model.objects.all(), self.user, "view")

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
        if not self.is_filling or not blanks or self._is_managed_elsewhere(obj):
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
        return any(row.value != source_metadata_label(self.source.adapter_profile) for row in rows)

    def _link(self, links: Iterable[tuple[Any, str, Any]]) -> None:
        """Point discovered records at Nautobot objects. This isn't an edit, so it adds no change-log entries."""
        changed: dict[tuple[type, str], list[Any]] = defaultdict(list)
        for record, name, target in links:
            if target is not None and getattr(record, f"{name}_id") != target.pk:
                setattr(record, name, target)
                changed[(type(record), name)].append(record)
        for (model, name), records in changed.items():
            model.objects.bulk_update(records, [name], batch_size=_BATCH)
            self._count(model._meta.get_field(name).related_model, "linked", len(records))

    # Devices

    def _update_devices(self) -> None:
        """Match switches and APICs to devices by serial number."""
        nodes = [
            *self._records(FabricNode).select_related("pod").order_by("node_id"),
            *self._records(ControllerMember).select_related("pod").order_by("member_id"),
        ]
        serials = {node.pk: getattr(node, "planned_serial", "") or getattr(node, "serial", "") for node in nodes}
        known: dict[str, list[Device]] = defaultdict(list)
        for device in self._visible(Device).filter(serial__in={value for value in serials.values() if value}):
            known[device.serial].append(device)
        taken = dict(FabricNode.objects.filter(device__isnull=False).values_list("device_id", "pk"))
        links = []
        for node in nodes:
            serial = serials[node.pk]
            if not serial:
                continue
            found = known.get(serial, [])
            if len(found) > 1:
                self.notes["Several devices have the same serial number"].append(serial)
                continue
            device = found[0] if found else self._create_device(node, serial)
            if device is None:
                continue
            if isinstance(node, FabricNode) and taken.get(device.pk, node.pk) != node.pk:
                self.notes["Devices are already linked to another fabric node"].append(str(device))
                continue
            node_id = node.node_id if isinstance(node, FabricNode) else node.member_id
            self.devices[node_id] = device
            links.append((node, "device", device))
            version = self._software_version(device, node.running_release)
            if isinstance(node, FabricNode):
                links.append((node, "software_version", version))
        self._link(links)

    def _create_device(self, node: Any, serial: str) -> Device | None:
        """Create a device when everything Nautobot requires is known. Nothing is guessed."""
        if not self.is_filling:
            return None
        if isinstance(node, ControllerMember):
            name, role, kind = node.node_name, self.source.controller_role, "an APIC"
        elif node.role == NodeRoleChoices.SPINE:
            name, role, kind = node.name, self.source.spine_role, "a spine"
        else:
            name, role, kind = node.name, self.source.leaf_role, "a leaf"
        if role is None:
            self.notes[f"The discovery source has no device role for {kind}, so these were not created"].append(name)
            return None
        places = list(node.pod.locations.all()[:2]) if node.pod else []
        location = places[0] if len(places) == 1 else self.source.device_location
        if location is None:
            self.notes["The discovery source has no device location, so these were not created"].append(name)
            return None
        if self._visible(Device).filter(name=name).exists():
            self.notes["Devices with these names have another serial number, or none"].append(name)
            return None
        model = node.hardware_model
        types = self._visible(DeviceType).filter(Q(model__iexact=model) | Q(part_number__iexact=model))[:2]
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

    def _software_version(self, device: Device, release: str) -> SoftwareVersion | None:
        """Return the software version that a device runs, and record it on the device if it has none."""
        if not release:
            return None
        if device.platform_id is None:
            self.notes["Devices need a platform before their software version can be recorded"].append(str(device))
            return None
        version = self._visible(SoftwareVersion).filter(platform_id=device.platform_id, version=release).first()
        if version is None and self.is_filling:
            version = self._create(
                SoftwareVersion(platform=device.platform, version=release, status=self._status(SoftwareVersion)),
                release,
            )
        if version is None:
            return None
        if device.software_version_id and device.software_version_id != version.pk:
            self.notes["Devices run another release than Nautobot says"].append(f"{device} runs {release}")
        self._complete(device, {"software_version": version}, str(device))
        return version

    # Interfaces

    def _update_interfaces(self) -> None:
        """Match switch ports and port channels to interfaces by name."""
        if not self.devices:
            return
        for interface in self._visible(Interface).filter(device__in=self.devices.values()).select_related("lag"):
            self.interfaces[(interface.device_id, short_interface_name(interface.name))] = interface
        for cls_name in ("mgmtMgmtIf", "pcAggrIf", "l1PhysIf", "cnwPhysIf"):
            for dn, attrs in sorted(self.rows[cls_name].items()):
                self._update_interface(cls_name, dn, attrs)
        lags: dict[tuple[int, str], Interface] = {}
        for dn, attrs in self.rows["pcAggrIf"].items():
            node_id, lag = self._interface_at(dn)
            if lag is not None and attrs.get("name"):
                lags[(node_id, attrs["name"])] = lag
        for dn, attrs in self.rows["pcRsMbrIfs"].items():
            _node, lag = self._interface_at(dn.split("/rsmbrIfs-", 1)[0])
            _node, port = self._interface_at(str(attrs.get("tDn") or ""))
            if lag is not None and port is not None and port.lag_id is None:
                self._complete(port, {"lag": lag}, str(port))
        links = []
        for member in self._records(PathMember).select_related("path", "node"):
            device = self.devices.get(member.node.node_id)
            if device is None or member.fex_id:
                continue
            name = f"eth{member.module}/{member.port}" + (f"/{member.subport}" if member.subport else "")
            links.append((member, "interface", self.interfaces.get((device.pk, name))))
            if member.path.bundle_name:
                links.append((member, "lag", lags.get((member.node.node_id, member.path.bundle_name))))
        self._link(links)

    def _interface_at(self, dn: str) -> tuple[int, Interface | None]:
        """Return the node ID and the interface that a DN names."""
        node, name = _NODE_DN.match(dn), _INTERFACE_DN.search(dn)
        if node is None or name is None or int(node[1]) not in self.devices:
            return 0, None
        device = self.devices[int(node[1])]
        return int(node[1]), self.interfaces.get((device.pk, short_interface_name(name[1])))

    def _update_interface(self, cls_name: str, dn: str, attrs: dict[str, Any]) -> None:
        """Complete one interface, or create it."""
        node = _NODE_DN.match(dn)
        device = self.devices.get(int(node[1])) if node else None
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
        existing = self.interfaces.get((device.pk, name))
        if existing is not None:
            self._complete(existing, values, label)
            return
        if not self.is_filling:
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
            self.interfaces[(device.pk, name)] = interface

    # VRFs, business tenants and VLANs

    def _link_by_alias(self) -> None:
        """Link VRFs and tenants that an administrator mapped. Names alone never prove that two are the same."""
        targets: dict[tuple[str, str], Any] = {
            (alias.core_model.lower(), alias.alias): alias.target_uuid
            for alias in CoreAlias.objects.filter(fabric=self.fabric, target_uuid__isnull=False)
        }
        links = []
        for context in self._records(Context).select_related("tenant"):
            uuid = targets.get(("ipam.vrf", f"{context.tenant.name}/{context.name}"))
            links.append((context, "vrf", self._visible(VRF).filter(pk=uuid).first() if uuid else None))
        for tenant in self._records(AciTenant):
            uuid = targets.get(("tenancy.tenant", tenant.name))
            links.append((tenant, "business_tenant", self._visible(Tenant).filter(pk=uuid).first() if uuid else None))
        self._link(links)

    def _update_vlans(self) -> None:
        """Match VLAN pools to VLAN groups, and the VLANs that ports use to VLANs in those groups."""
        links = []
        for pool in self._records(VlanPool).prefetch_related("blocks").select_related("vlan_group"):
            group = pool.vlan_group
            if group is None:
                # The fabric is part of the name, because every fabric can have a pool called "servers".
                name = f"{self.fabric.key}-{pool.name}"
                group = self._visible(VLANGroup).filter(name=name).first()
                if group is None and self.is_filling:
                    ranges = ",".join(f"{b.first}-{b.last}" for b in pool.blocks.all())
                    group = self._create(VLANGroup(name=name, **({"range": ranges} if ranges else {})), name)
                links.append((pool, "vlan_group", group))
            if group is not None:
                self._update_pool_vlans(pool, group)
        self._link(links)

    def _update_pool_vlans(self, pool: VlanPool, group: VLANGroup) -> None:
        """Link the bindings of one pool. Only VLANs in use are created, never a whole range."""
        bindings = self._records(StaticBinding).filter(domain__vlan_pool=pool)
        known = {vlan.vid: vlan for vlan in self._visible(VLAN).filter(vlan_group=group)}
        allowed = set(group.expanded_range)
        for vid in sorted(set(bindings.order_by().values_list("encap_vid", flat=True))):
            vlan = known.get(vid)
            if vlan is None and self.is_filling and vid not in allowed:
                self.notes["Ports use VLANs outside their VLAN pool, so these have no VLAN in Nautobot"].append(
                    f"{pool.name} {vid}"
                )
            elif vlan is None and self.is_filling:
                vlan = VLAN(vid=vid, name=f"VLAN{vid:04d}", vlan_group=group, status=self._status(VLAN))
                vlan = self._create(vlan, f"{group} {vid}")
            if vlan is not None:
                unlinked = bindings.filter(encap_vid=vid).exclude(vlan=vlan)
                self._count(VLAN, "linked", unlinked.update(vlan=vlan))

    # Addresses

    def _update_addresses(self) -> None:
        """Match gateways, routed addresses and management addresses to IPAM."""
        subnets = list(
            self._records(GatewaySubnet).select_related(
                "bridge_domain__context__vrf__namespace", "epg__bridge_domain__context__vrf__namespace"
            )
        )
        routed = list(
            self._records(RoutedAddress).select_related(
                "attachment__profile__node_profile__l3out__context__vrf__namespace"
            )
        )
        contexts = {item.pk: item.resolved_context for item in subnets} | {
            item.pk: item.attachment.profile.node_profile.l3out.context for item in routed
        }
        # One namespace can hold each network once, so the same network in two VRFs needs a mapping.
        users: dict[Any, set[Any]] = defaultdict(set)
        for item in (*subnets, *routed):
            context = contexts[item.pk]
            if context is None or context.vrf is None:
                users[ip_interface(item.address_with_mask).network].add(context.pk if context else None)
        links: list[tuple[Any, str, Any]] = []
        for item in (*subnets, *routed):
            context, network = contexts[item.pk], ip_interface(item.address_with_mask).network
            if context is not None and context.vrf is not None:
                namespace = context.vrf.namespace
            elif len(users[network]) > 1:
                self.notes["These networks are in several VRFs. Map each VRF first"].append(str(network))
                continue
            else:
                namespace = self.source.core_namespace
            if namespace is None:
                continue
            prefix = self._prefix(namespace, network)
            address = self._address(namespace, item.address_with_mask)
            links.append((item, "ip_address", address))
            if isinstance(item, GatewaySubnet):
                links.append((item, "prefix", prefix))
        if self.source.core_namespace is not None:
            links.extend(self._management_links(self.source.core_namespace))
            for subnet in self._records(ExternalSubnet).exclude(prefix__in=("0.0.0.0/0", "::/0")):
                links.append((subnet, "prefix_obj", self._find_prefix(self.source.core_namespace, subnet.prefix)))
            for pool in self._records(TepPool):
                links.append((pool, "prefix_obj", self._find_prefix(self.source.core_namespace, pool.cidr)))
        elif subnets or routed:
            unmapped = [str(network) for network, owners in users.items() if owners]
            if unmapped:
                self.notes["The discovery source has no IPAM namespace, so these networks were skipped"].extend(
                    unmapped
                )
        self._link(links)

    def _find_prefix(self, namespace: Namespace, network: Any) -> Prefix | None:
        return self._visible(Prefix).filter(namespace=namespace).net_equals(str(network)).first()

    def _prefix(self, namespace: Namespace, network: Any) -> Prefix | None:
        """Return the IPAM prefix of a network. Host routes are not networks, so they are never created."""
        prefix = self._find_prefix(namespace, network)
        if prefix is None and self.is_filling and network.num_addresses > 1:
            prefix = self._create(
                Prefix(prefix=str(network), namespace=namespace, status=self._status(Prefix)), str(network)
            )
        return prefix

    def _address(self, namespace: Namespace, value: str) -> IPAddress | None:
        """Return the IPAM address with this host and mask."""
        interface = ip_interface(value)
        found = self._visible(IPAddress).filter(parent__namespace=namespace, host=str(interface.ip)).first()
        if found is not None:
            if found.mask_length != interface.network.prefixlen:
                self.notes["IPAM has these addresses with another mask"].append(value)
                return None
            return found
        if not self.is_filling:
            return None
        return self._create(IPAddress(address=value, namespace=namespace, status=self._status(IPAddress)), value)

    def _management_links(self, namespace: Namespace) -> list[tuple[Any, str, Any]]:
        """Match management addresses, and assign them to the management port of their device."""
        links: list[tuple[Any, str, Any]] = []
        for item in self._records(ManagementAddress).select_related("node", "controller_member"):
            self._prefix(namespace, ip_interface(item.address).network)
            address = self._address(namespace, item.address)
            links.append((item, "ip_address", address))
            member = item.controller_member
            if member is not None and item.family == "ipv4" and member.authority == AuthorityChoices.DISCOVERED:
                links.append((member, "oob_ip" if item.kind == "oob" else "inband_ip", address))
            if address is not None and item.kind == "oob":
                self._assign_management_address(item, address)
        return links

    def _assign_management_address(self, item: ManagementAddress, address: IPAddress) -> None:
        """Put an out-of-band address on ``mgmt0``, and make it the primary address if the device has none."""
        device = self.devices.get(item.node.node_id if item.node else item.controller_member.member_id)
        if not self.is_filling or device is None:
            return
        port = self.interfaces.get((device.pk, "mgmt0"))
        if port is None:
            return
        if not IPAddressToInterface.objects.filter(ip_address=address).exists():
            self._create(IPAddressToInterface(ip_address=address, interface=port), f"{device} {address}")
        if IPAddressToInterface.objects.filter(ip_address=address, interface=port).exists():
            self._complete(device, {f"primary_ip{address.ip_version}": address}, str(device))

    # Cables

    def _update_cables(self) -> None:
        """Match fabric links to cables. Both ends must be known interfaces."""
        links = []
        for link in self._records(NodeLink).select_related("node_a", "node_b"):
            ends = [self._port(link.node_a.node_id, link.port_a), self._port(link.node_b.node_id, link.port_b)]
            links.append((link, "cable", self._cable(*ends)))
        for dn, attrs in sorted(self.rows["lldpAdjEp"].items()):
            # Switches see APICs only as neighbors, so these cables come from what the APIC reports.
            node_id, end = self._interface_at(dn)
            try:
                far = parse_access_path_dn(str(attrs.get("portDesc") or ""))
            except CanonicalCodecError:
                continue
            if end is not None and node_id and far.kind == "port" and end.device_id in self._controller_devices():
                self._cable(end, self._port(far.node_id, f"eth{far.module}/{far.port}"))
        self._link(links)

    def _controller_devices(self) -> set[Any]:
        members = ControllerMember.objects.filter(fabric=self.fabric).values_list("member_id", flat=True)
        return {self.devices[member_id].pk for member_id in members if member_id in self.devices}

    def _port(self, node_id: int, name: str) -> Interface | None:
        device = self.devices.get(node_id)
        return self.interfaces.get((device.pk, short_interface_name(name))) if device else None

    def _cable(self, end_a: Interface | None, end_b: Interface | None) -> Cable | None:
        """Return the cable between two ports, creating it when neither port has one."""
        if end_a is None or end_b is None:
            return None
        if end_a.cable_id or end_b.cable_id:
            if end_a.cable_id == end_b.cable_id:
                return self._visible(Cable).filter(pk=end_a.cable_id).first()
            self.notes["Ports are cabled differently in Nautobot"].append(
                f"{end_a.device} {end_a} to {end_b.device} {end_b}"
            )
            return None
        if not self.is_filling:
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
            for item in self._visible(InventoryItem).filter(device__in=self.devices.values())
        }
        makers = {maker.name.lower(): maker for maker in self._visible(Manufacturer)}

        def _add(dn: str, name: str, attrs: dict[str, Any], keys: tuple[str, str, str, str]) -> None:
            node = _NODE_DN.match(dn)
            device = self.devices.get(int(node[1])) if node else None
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
