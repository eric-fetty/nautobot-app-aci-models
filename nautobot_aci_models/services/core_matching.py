"""Decide which Nautobot object each ACI record describes.

Discovery and the Mapping Checklist both use these rules, so they can never disagree. Nothing here writes. Every
step reads a whole fabric with a fixed number of queries, because large fabrics hold tens of thousands of bindings.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import cached_property
from ipaddress import IPv4Interface, IPv6Interface, ip_interface, ip_network
from typing import Any
from urllib.parse import urlsplit

from django.db.models import Count, Q
from django.db.models.functions import Lower, Upper
from nautobot.dcim.models import Controller, Device, Interface, SoftwareVersion
from nautobot.ipam.models import VLAN, VRF, IPAddress, Namespace, Prefix, VLANGroup
from nautobot.tenancy.models import Tenant

from nautobot_aci_models.choices import AuthorityChoices, FormFactorChoices, TenantKindChoices
from nautobot_aci_models.models import (
    AciTenant,
    BridgeDomain,
    Context,
    ControllerMember,
    CoreAlias,
    ExternalSubnet,
    Fabric,
    FabricNode,
    GatewaySubnet,
    ManagementAddress,
    PathMember,
    RoutedAddress,
    Source,
    StaticBinding,
    TepPool,
    VlanPool,
)
from nautobot_aci_models.permissions import restrict_queryset

LINKED = "linked"
READY = "ready"
DECIDE = "decide"
MISSING = "missing"
NOT_NEEDED = "not_needed"
STATES = (LINKED, READY, DECIDE, MISSING, NOT_NEEDED)

EXACT = "exact"
LIKELY = "likely"
AMBIGUOUS = "ambiguous"

CONTROLLER = "controller"
DEVICES = "devices"
SOFTWARE = "software"
TENANTS = "tenants"
VRFS = "vrfs"
VLAN_GROUPS = "vlan_groups"
VLAN_POOLS = "vlan_pools"
VLANS = "vlans"
PREFIXES = "prefixes"
ADDRESSES = "addresses"
INTERFACES = "interfaces"
PORT_CHANNELS = "port_channels"
# In the order in which later areas depend on earlier ones.
AREAS = (
    CONTROLLER,
    DEVICES,
    SOFTWARE,
    TENANTS,
    VRFS,
    VLAN_GROUPS,
    VLAN_POOLS,
    VLANS,
    PREFIXES,
    ADDRESSES,
    INTERFACES,
    PORT_CHANNELS,
)

# VRFs that every APIC has. The two in "mgmt" are often documented, so those are still linked when their name is unique.
_BUILT_IN_VRFS = frozenset(
    {("common", "copy"), ("common", "default"), ("infra", "ave-ctrl"), ("infra", "overlay-1"), ("mgmt", "inb")}
    | {("mgmt", "oob")}
)
_EVERYWHERE = frozenset({"0.0.0.0/0", "::/0", "0.0.0.0/1", "128.0.0.0/1", "::/1", "8000::/1"})
_LONG_NAMES = (("port-channel", "po"), ("ethernet", "eth"), ("management", "mgmt"))
_INTERFACE_DN = re.compile(r"^topology/pod-\d+/node-(\d+)/.*/(?:phys|mgmt|cphys|aggr|if)-\[([^\]]+)\]")


def tenant_key(name: str) -> str:
    """Return the alias of a decision that holds for a whole ACI tenant.

    Args:
        name: ACI tenant name.

    Returns:
        Alias for a ``CoreAlias``.
    """
    return f"tenant:{name}"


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


def _plain(name: str) -> str:
    """Return a name without case and punctuation, to find spelling variants."""
    return re.sub(r"[\W_]+", "", name).lower()


@dataclass(frozen=True)
class Candidate:
    """A Nautobot object that may be the one, and why."""

    target: Any
    confidence: str
    reason: str
    # Supporting evidence. It only orders candidates; it never makes one of them exact.
    score: int = 0


@dataclass
class Match:
    """What is known about one link from an ACI record to a Nautobot object."""

    model: type
    # The record, or the group of equal records that ``amount`` counts.
    record: Any
    name: str
    label: str
    # Under which alias a decision is remembered. Without one, the link follows from other decisions.
    key: str = ""
    tenant: str = ""
    amount: int = 1
    current: Any = None
    candidates: list[Candidate] = field(default_factory=list)
    reason: str = ""
    forced: str = ""
    is_decided: bool = False
    # What a new object would belong to, such as a namespace or VLAN group. Unknown when it can't be created yet.
    parent: Any = None

    @property
    def exact(self) -> list[Candidate]:
        """Return the candidates that are beyond doubt when there is only one of them."""
        return [candidate for candidate in self.candidates if candidate.confidence == EXACT]

    @property
    def state(self) -> str:
        """Return ``linked``, ``ready``, ``decide``, ``missing`` or ``not_needed``."""
        if self.current is not None:
            return LINKED
        if self.forced:
            return self.forced
        if len(self.exact) == 1:
            return READY
        return DECIDE if self.candidates else MISSING

    @property
    def target(self) -> Any:
        """Return the linked object, or the only one that fits exactly."""
        if self.current is not None:
            return self.current
        return self.exact[0].target if self.state == READY else None

    @property
    def ranked(self) -> list[Candidate]:
        """Return the candidates, best first. Several that fit equally well are ambiguous."""
        found = self.candidates
        if len(self.exact) > 1:
            found = [replace(item, confidence=AMBIGUOUS) if item.confidence == EXACT else item for item in found]
        return sorted(found, key=lambda item: (item.confidence == LIKELY, -item.score, str(item.target)))

    def accept(self, target: Any, reason: str = "Created") -> None:
        """Use an object that was just created."""
        self.forced, self.reason = "", reason
        self.candidates = [Candidate(target, EXACT, reason)]


class CoreMatcher:  # pylint: disable=too-many-public-methods
    """Finds the Nautobot objects that the records of one fabric describe.

    Areas are worked out on first use, and later ones build on earlier ones: interfaces need devices, and addresses
    need VRFs. An object that is created in between is therefore taken into account.
    """

    def __init__(
        self,
        user: Any,
        fabric: Fabric,
        *,
        action: str = "view",
        areas: Iterable[str] = AREAS,
        is_discovery: bool = False,
        namespace: Namespace | None = None,
        port_channels: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Prepare to match one fabric.

        Args:
            user: User whose object permissions apply to both sides.
            fabric: Fabric to match.
            action: Permission needed on the ACI records.
            areas: Areas that will be linked. In the others, only links that already exist count.
            is_discovery: Consider only records that discovery owns.
            namespace: Where addresses belong when their VRF is not linked.
            port_channels: ``pcAggrIf`` objects by DN. The last collection is used when this is left out.
        """
        self.user = user
        self.fabric = fabric
        self.action = action
        self.areas = frozenset(areas)
        self.is_discovery = is_discovery
        self.namespace = namespace
        self._port_channels = port_channels

    # Shared steps

    def records(self, model: type) -> Any:
        """Return the records of this fabric that the user may see or change."""
        queryset = model.objects.filter(fabric=self.fabric)
        if self.is_discovery:
            queryset = queryset.filter(authority=AuthorityChoices.DISCOVERED)
        return restrict_queryset(queryset, self.user, self.action)

    def visible(self, model: type) -> Any:
        """Return the Nautobot objects that the user may see."""
        return restrict_queryset(model.objects.all(), self.user, "view")

    @cached_property
    def _fabric_names(self) -> dict[Any, str]:
        return dict(self.visible(Fabric).values_list("pk", "display_name"))

    def _fabric_name(self, pk: Any) -> str:
        """Return how to call a fabric, without naming one that the user can't view."""
        return f"fabric {self._fabric_names[pk]}" if pk in self._fabric_names else "another fabric"

    def usable(self, match: Match | None, area: str) -> Any:
        """Return the object that later areas may build on."""
        if match is None:
            return None
        return match.target if area in self.areas else match.current

    @cached_property
    def _aliases(self) -> dict[str, dict[str, CoreAlias]]:
        """Return what people decided earlier, by core model and alias."""
        found: dict[str, dict[str, CoreAlias]] = defaultdict(dict)
        for alias in CoreAlias.objects.filter(fabric=self.fabric).filter(
            Q(target_uuid__isnull=False) | Q(not_needed=True)
        ):
            found[alias.core_model.lower()][alias.alias] = alias
        return found

    def decisions(self, model: type) -> dict[str, tuple[Any, bool]]:
        """Return ``alias -> (chosen object, not needed)``. A chosen object that is gone or hidden is ``None``."""
        if model not in self._decisions:
            aliases = self._aliases.get(model._meta.label_lower, {})
            chosen = {alias.target_uuid for alias in aliases.values() if alias.target_uuid}
            related = {VRF: ("namespace",), SoftwareVersion: ("platform",), Device: ("platform", "software_version")}
            found = self.visible(model).filter(pk__in=chosen).select_related(*related.get(model, (None,)))
            targets = {obj.pk: obj for obj in found} if chosen else {}
            self._decisions[model] = {
                name: (targets.get(alias.target_uuid), alias.not_needed) for name, alias in aliases.items()
            }
        return self._decisions[model]

    @cached_property
    def _decisions(self) -> dict[type, dict[str, tuple[Any, bool]]]:
        return {}

    def _apply_decision(self, match: Match, model: type, key: str = "") -> bool:
        """Use what somebody decided earlier. Returns False when nobody did."""
        decision = self.decisions(model).get(key or match.key)
        if decision is None:
            return False
        target, is_unneeded = decision
        match.is_decided = True
        if is_unneeded:
            match.forced, match.reason = NOT_NEEDED, "Somebody marked it as not needed"
        elif target is None:
            match.forced, match.reason = DECIDE, "The object chosen earlier was deleted, or you can't view it"
        else:
            match.candidates = [Candidate(target, EXACT, "Chosen earlier")]
        return True

    def _is_void(self, record: Any, is_contradicted: bool) -> bool:
        """Return True for a link that what the controller reports now contradicts, such as a replaced switch.

        Only links on discovered records can be void, because nobody but this app sets those.
        """
        return is_contradicted and record.authority == AuthorityChoices.DISCOVERED

    # Controller

    @cached_property
    def controller(self) -> list[Match]:
        """Match the APIC cluster to a controller by its integration or its devices."""
        match = Match(Fabric, self.fabric, "controller", "APIC cluster", "controller", current=self.fabric.controller)
        if match.current is None and not self._apply_decision(match, Controller):
            match.candidates = self._controller_candidates()
            match.reason = "No controller in Nautobot uses this fabric's external integration or its APIC devices"
        return [match]

    def _controller_candidates(self) -> list[Candidate]:
        integrations = {}
        for source in Source.objects.filter(fabric=self.fabric).select_related("primary_integration"):
            for integration in (source.primary_integration, *source.peer_integrations.all()):
                if integration is not None:
                    integrations[integration.pk] = integration
        hosts = {host for item in integrations.values() if (host := urlsplit(item.remote_url).hostname)}
        members = [match for match in self.devices if match.model is ControllerMember]
        devices = [device for match in members if (device := self.usable(match, DEVICES)) is not None]
        groups = {device.device_redundancy_group_id for device in devices} - {None}
        names = {self.fabric.key.lower(), self.fabric.display_name.lower()}
        query = (
            Q(external_integration__in=integrations)
            | Q(controller_device__in=devices)
            | Q(controller_device_redundancy_group__in=groups)
            | Q(lowered__in=names)
        )
        for host in hosts:
            query |= Q(external_integration__remote_url__icontains=host)
        if self.fabric.managed_group is not None:
            # The model accepts no other controller next to this group.
            query = Q(pk=self.fabric.managed_group.controller_id)
        found = list(
            self.visible(Controller)
            .annotate(lowered=Lower("name"))
            .filter(query)
            .select_related("external_integration")
        )
        others = dict(
            Fabric.objects.filter(controller__in=found).exclude(pk=self.fabric.pk).values_list("controller_id", "pk")
        )
        candidates = []
        for item in found:
            url = item.external_integration.remote_url if item.external_integration else ""
            reasons = []
            if self.fabric.managed_group is not None:
                reasons.append("it controls the device group of this fabric")
            if item.external_integration_id in integrations:
                reasons.append("it uses the same external integration")
            elif urlsplit(url).hostname in hosts:
                reasons.append("its external integration has the same address")
            if item.controller_device_id in {device.pk for device in devices}:
                reasons.append("it runs on an APIC of this fabric")
            if item.controller_device_redundancy_group_id in groups:
                reasons.append("its redundancy group holds the APICs of this fabric")
            if item.pk in others:
                candidates.append(
                    Candidate(item, LIKELY, f"Already used by {self._fabric_name(others[item.pk])}", len(reasons))
                )
            elif reasons:
                text = " and ".join(reasons)
                candidates.append(Candidate(item, EXACT, text[:1].upper() + text[1:], len(reasons)))
            elif item.lowered in names:
                candidates.append(Candidate(item, LIKELY, "Only its name is the same"))
        return candidates

    # Devices and software

    @cached_property
    def devices(self) -> list[Match]:
        """Match switches and APICs to devices by serial number."""
        nodes: list[Any] = [
            *self.records(FabricNode)
            .select_related("pod", "device__platform", "device__software_version", "software_version__platform")
            .order_by("node_id"),
            *self.records(ControllerMember).select_related("pod", "device__platform").order_by("member_id"),
        ]
        matches = []
        for node in nodes:
            is_switch = isinstance(node, FabricNode)
            number = node.node_id if is_switch else node.member_id
            name = (node.name if is_switch else node.node_name) or f"node {number}"
            match = Match(type(node), node, "device", f"{name} (node {number})", key=f"node-{number}")
            matches.append(match)
            serials = {self.serial(node), str(node.device.serial).strip().upper() if node.device else ""} - {""}
            if not self._is_void(node, len(serials) > 1 and match.key not in self.decisions(Device)):
                match.current = node.device
        self._match_devices([match for match in matches if match.current is None])
        return matches

    def _match_devices(self, matches: list[Match]) -> None:
        serials = {id(match): self.serial(match.record) for match in matches}
        names = {id(match): self._node_name(match.record).lower() for match in matches}
        query = Q(serial_key__in=set(serials.values()) - {""}) | Q(name_key__in=set(names.values()) - {""})
        keyed = Device.objects.annotate(serial_key=Upper("serial"), name_key=Lower("name")).filter(query)
        totals = Counter(keyed.exclude(serial="").order_by().values_list("serial_key", flat=True))
        by_serial, by_name = defaultdict(list), defaultdict(list)
        for device in restrict_queryset(keyed, self.user, "view").select_related("platform", "software_version"):
            by_serial[device.serial_key].append(device)
            by_name[device.name_key].append(device)
        taken = dict(FabricNode.objects.filter(device__isnull=False).values_list("device_id", "fabric_id"))
        for match in matches:
            if self._apply_decision(match, Device):
                continue
            serial, name = serials[id(match)], names[id(match)]
            if getattr(match.record, "form_factor", "") == FormFactorChoices.VIRTUAL:
                match.forced, match.reason = NOT_NEEDED, "A virtual APIC has no device"
                continue
            same = by_serial.get(serial, []) if serial else []
            for device in same:
                if match.model is FabricNode and device.pk in taken:
                    match.reason = f"Its device already belongs to a switch of {self._fabric_name(taken[device.pk])}"
                elif len(same) == totals[serial]:
                    match.candidates.append(Candidate(device, EXACT, f"Same serial number, {serial}"))
                else:
                    match.candidates.append(
                        Candidate(
                            device, LIKELY, "Several devices have this serial number, and you can't view them all"
                        )
                    )
            if not match.candidates and not match.reason:
                match.candidates = [
                    Candidate(
                        device,
                        LIKELY,
                        f"Same name, but its serial number is {device.serial}"
                        if device.serial
                        else "Same name, but it has no serial number",
                    )
                    for device in by_name.get(name, [])
                    if name and device.pk not in taken
                ]
                match.reason = (
                    f"No device has serial number {serial}" if serial else "The controller reported no serial number"
                )

    @staticmethod
    def serial(node: Any) -> str:
        """Return the serial number of a switch or APIC."""
        return str(getattr(node, "planned_serial", "") or getattr(node, "serial", "")).strip().upper()

    @staticmethod
    def _node_name(node: Any) -> str:
        return node.name if isinstance(node, FabricNode) else node.node_name

    @cached_property
    def device_by_node(self) -> dict[int, Device]:
        """Return the devices of all nodes, by node ID. APICs count as nodes 1 to 9 or so."""
        found = {}
        for match in self.devices:
            device = self.usable(match, DEVICES)
            if device is not None:
                node = match.record
                found[node.node_id if isinstance(node, FabricNode) else node.member_id] = device
        return found

    @cached_property
    def software(self) -> list[Match]:
        """Match releases to software versions of the device's platform."""
        matches: list[tuple[Match, str, Any]] = []
        for item in self.devices:
            if item.model is not FabricNode:
                continue
            node = item.record
            release = node.running_release
            match = Match(FabricNode, node, "software_version", item.label, release)
            known = node.software_version
            is_other = known is not None and release and known.version not in (release, _short_release(release))
            if not self._is_void(node, bool(is_other and release not in self.decisions(SoftwareVersion))):
                match.current = known
            device = self.usable(item, DEVICES)
            if not release:
                match.reason = "The controller reported no release"
            elif device is None:
                match.reason = "Link the device first"
            elif device.platform_id is None:
                match.reason = "The device has no platform in Nautobot"
            matches.append((match, release, device.platform_id if device else None))
        matches.append(self._fabric_software())
        platforms = {platform for _match, _release, platform in matches} - {None}
        releases = {name for _match, release, _platform in matches for name in (release, _short_release(release))}
        known = self._versions
        found = self.visible(SoftwareVersion).filter(platform__in=platforms, version__in=releases - {""})
        for version in found.select_related("platform"):
            known[(version.platform_id, version.version)] = version
        for match, release, platform in matches:
            if match.current is not None or match.reason or self._apply_decision(match, SoftwareVersion):
                continue
            version = self.find_version(platform, release)
            if version is not None:
                match.candidates = [Candidate(version, EXACT, "Same release and platform")]
            match.parent, match.reason = platform, f"The platform has no software version {release}"
        return [match for match, _release, _platform in matches]

    @cached_property
    def _versions(self) -> dict[tuple[Any, str], SoftwareVersion]:
        return {}

    def find_version(self, platform: Any, release: str) -> SoftwareVersion | None:
        """Return the software version of a platform that stands for a release, once ``software`` is known."""
        return self._versions.get((platform, release)) or self._versions.get((platform, _short_release(release)))

    def _fabric_software(self) -> tuple[Match, str, Any]:
        """Match the release of the APIC cluster, which runs on the platform of its devices."""
        fabric = self.fabric
        platforms = {
            device.platform_id
            for item in self.devices
            if item.model is ControllerMember and (device := self.usable(item, DEVICES)) is not None
        } - {None}
        controller = self.usable(self.controller[0], CONTROLLER)
        if not platforms and controller is not None and controller.platform_id:
            platforms = {controller.platform_id}
        match = Match(Fabric, fabric, "software_version", "APIC cluster", fabric.raw_release)
        match.current = fabric.software_version
        if not fabric.raw_release:
            match.reason = "The controller reported no release"
        elif len(platforms) != 1:
            match.reason = "The APIC devices have no platform in Nautobot, or are not linked yet"
        return match, fabric.raw_release, next(iter(platforms)) if len(platforms) == 1 else None

    # Business tenants and VRFs

    @cached_property
    def tenants(self) -> list[Match]:
        """Match ACI tenants to business tenants by name."""
        tenants = list(self.records(AciTenant).select_related("business_tenant", "vlan_group").order_by("name"))
        matches = [
            Match(AciTenant, item, "business_tenant", item.name, item.name, item.name, current=item.business_tenant)
            for item in tenants
        ]
        by_name = defaultdict(list)
        if any(match.current is None for match in matches):
            for tenant in self.visible(Tenant).only("pk", "name"):
                by_name[_plain(tenant.name)].append(tenant)
        for match in matches:
            if match.current is not None or self._apply_decision(match, Tenant):
                continue
            if match.record.kind != TenantKindChoices.USER:
                match.forced, match.reason = NOT_NEEDED, "Built in to ACI"
                continue
            match.candidates = [
                Candidate(tenant, EXACT, "Same name")
                if tenant.name == match.label
                else Candidate(tenant, LIKELY, "Almost the same name")
                for tenant in by_name.get(_plain(match.label), [])
            ]
            match.reason = "No Nautobot tenant has this name. This link is optional"
        return matches

    @cached_property
    def vrfs(self) -> list[Match]:
        """Match VRFs by name. A tenant can have a rule that says in which namespace its VRFs are."""
        contexts = list(
            self.records(Context).select_related("tenant", "vrf__namespace").order_by("tenant__name", "name")
        )
        matches = [
            Match(
                Context,
                item,
                "vrf",
                f"{item.tenant.name}/{item.name}",
                f"{item.tenant.name}/{item.name}",
                item.tenant.name,
                current=item.vrf,
            )
            for item in contexts
        ]
        open_names = {match.record.name.lower() for match in matches if match.current is None}
        keyed = VRF.objects.annotate(name_key=Lower("name")).filter(name_key__in=open_names)
        totals = Counter(keyed.order_by().values_list("name", flat=True))
        by_name = defaultdict(list)
        for vrf in restrict_queryset(keyed, self.user, "view").select_related("namespace"):
            by_name[vrf.name_key].append(vrf)
        undecided = []
        for match in matches:
            if match.current is None and not self._apply_decision(match, VRF) and not self._apply_rule(match, by_name):
                undecided.append(match)
        self._match_vrf_names(undecided, matches, by_name, totals)
        return matches

    def _apply_rule(self, match: Match, by_name: dict[str, list[VRF]]) -> bool:
        """Use the namespace that somebody chose for all VRFs of the tenant. Returns False when there is none."""
        rule = Match(Context, None, "vrf", "", tenant_key(match.tenant))
        if not self._apply_decision(rule, Namespace):
            return False
        match.is_decided = True
        if rule.forced:
            match.forced, match.reason = rule.forced, rule.reason
            return True
        namespace = rule.target
        inside = [vrf for vrf in by_name.get(match.record.name.lower(), []) if vrf.namespace_id == namespace.pk]
        same = [vrf for vrf in inside if vrf.name == match.record.name] or inside
        match.candidates = [
            Candidate(vrf, EXACT, f"Same name in {namespace}, which was chosen for this tenant") for vrf in same
        ]
        match.parent, match.reason = namespace, f"Namespace {namespace} has no VRF with this name"
        return True

    def _match_vrf_names(
        self, undecided: list[Match], matches: list[Match], by_name: dict[str, list[VRF]], totals: Counter[str]
    ) -> None:
        """Match by name alone. Only a name that is unique on both sides is exact."""
        claimed = {match.target.pk: match.label for match in matches if match.target is not None}
        found = [vrf for items in by_name.values() for vrf in items]
        elsewhere = dict(
            Context.objects.filter(vrf__in=found).exclude(fabric=self.fabric).values_list("vrf_id", "fabric_id")
        )
        same_name = Counter(match.record.name for match in undecided)
        holders = self._namespaces_with_subnets if undecided else {}
        for match in undecided:
            name = match.record.name
            built_in = (match.tenant, name) in _BUILT_IN_VRFS
            if built_in and match.tenant != "mgmt":
                match.forced, match.reason = NOT_NEEDED, "Built in to ACI"
                continue
            visible = by_name.get(name.lower(), [])
            options = [vrf for vrf in visible if vrf.pk not in claimed]
            rivals = sum(vrf.name == name for vrf in options)
            is_partial = sum(vrf.name == name for vrf in visible) < totals[name]
            counts = holders.get(match.record.pk, Counter())
            for vrf in options:
                held = counts[vrf.namespace_id]
                if vrf.name != name:
                    confidence, reason = LIKELY, "Same name, but in other capitals"
                elif vrf.pk in elsewhere:
                    confidence, reason = (
                        LIKELY,
                        f"Same name, but already linked to {self._fabric_name(elsewhere[vrf.pk])}",
                    )
                elif same_name[name] > 1:
                    confidence, reason = AMBIGUOUS, f"{same_name[name]} ACI tenants have a VRF with this name"
                elif rivals > 1:
                    confidence, reason = AMBIGUOUS, f"{rivals} VRFs in Nautobot have this name"
                elif is_partial:
                    confidence, reason = AMBIGUOUS, "Other VRFs that you can't view have the same name"
                elif len(options) < len(visible):
                    confidence, reason = EXACT, "Same name, and the others with it belong to other ACI tenants"
                else:
                    confidence, reason = EXACT, "Same name, and no other VRF has it"
                if held:
                    reason += f". {vrf.namespace} holds {held} of its {counts['all']} subnets"
                match.candidates.append(Candidate(vrf, confidence, reason, held))
            match.reason = "No VRF in Nautobot has this name"
            if visible and not options:
                match.reason = "The only VRFs with this name are linked to other VRFs of this fabric"
            if built_in and match.state != READY:
                match.forced, match.reason = NOT_NEEDED, "Built in to ACI"

    @cached_property
    def _namespaces_with_subnets(self) -> dict[Any, Counter[Any]]:
        """Return how many subnets of each VRF every namespace holds. ``all`` is the number of its subnets."""
        found: dict[Any, Counter[Any]] = defaultdict(Counter)
        namespaces = defaultdict(set)
        for namespace, network in self._known_prefixes:
            namespaces[network].add(namespace)
        for subnet in self.subnets:
            context = self._context_of(subnet)
            if context:
                counts = found[context]
                counts["all"] += 1
                counts.update(namespaces.get(str(ip_interface(subnet.address_with_mask).network), ()))
        return found

    # VLANs

    @cached_property
    def _binding_groups(self) -> list[dict[str, Any]]:
        """Return the static bindings, counted per tenant, pool, VLAN ID and linked VLAN."""
        return list(
            self.records(StaticBinding)
            .order_by()
            .values(
                "epg__application__tenant_id",
                "domain__vlan_pool_id",
                "encap_vid",
                "vlan_id",
                "vlan__vlan_group_id",
                "authority",
            )
            .annotate(amount=Count("pk"))
        )

    @cached_property
    def _controller_name(self) -> str:
        """Return the name that VLAN groups of this fabric start with, if the controller is known."""
        if self.fabric.controller_id:
            return self.fabric.controller.name
        target = self.controller[0].target
        return target.name if target is not None else ""

    @property
    def group_prefix(self) -> str:
        """Return what comes before the tenant in the names of new VLAN groups."""
        return self._controller_name or self.fabric.key

    @cached_property
    def _vids_by_tenant(self) -> dict[Any, set[int]]:
        found: dict[Any, set[int]] = defaultdict(set)
        for row in self._binding_groups:
            found[row["epg__application__tenant_id"]].add(row["encap_vid"])
        return found

    @cached_property
    def vlan_groups(self) -> list[Match]:
        """Match the tenants that use VLANs to VLAN groups. Tenants whose pools all have a group need none."""
        covered = {match.record.pk for match in self.vlan_pools if match.target is not None}
        pools = defaultdict(set)
        for row in self._binding_groups:
            if row["domain__vlan_pool_id"]:
                pools[row["epg__application__tenant_id"]].add(row["domain__vlan_pool_id"])
        for match in self._tenant_groups:
            used = pools[match.record.pk]
            if match.state == MISSING and used and used <= covered:
                match.forced, match.reason = NOT_NEEDED, "Its VLAN pools have their own VLAN groups"
        return self._tenant_groups

    @cached_property
    def _tenant_groups(self) -> list[Match]:
        """Find VLAN groups that are named after the controller and the tenant, or only after the tenant."""
        matches = [
            Match(
                AciTenant,
                item.record,
                "vlan_group",
                item.record.name,
                tenant_key(item.record.name),
                item.record.name,
                current=item.record.vlan_group,
            )
            for item in self.tenants
            if item.record.vlan_group_id or item.record.pk in self._vids_by_tenant
        ]
        names = {match.record.name for match in matches if match.current is None}
        query = Q(pk__in=[])
        for name in names:
            query |= Q(name__iexact=name) | Q(name__iendswith=f":{name}")
        groups = list(self.visible(VLANGroup).filter(query)) if names else []
        ours = {name.lower() for name in (self._controller_name, self.fabric.key, self.fabric.display_name) if name}
        others = {
            name.lower()
            for pair in Fabric.objects.exclude(pk=self.fabric.pk).values_list("key", "display_name", "controller__name")
            for name in pair
            if name
        } - ours
        vids = defaultdict(set)
        used = {vid for found in self._vids_by_tenant.values() for vid in found}
        for group, vid in (
            self.visible(VLAN).filter(vlan_group__in=groups, vid__in=used).values_list("vlan_group_id", "vid")
        ):
            vids[group].add(vid)
        for match in matches:
            if match.current is not None or self._apply_decision(match, VLANGroup):
                continue
            name = match.record.name
            wanted = self._vids_by_tenant[match.record.pk]
            for group in groups:
                prefix, _separator, suffix = group.name.rpartition(":")
                if group.name.lower() == name.lower():
                    prefix, suffix = "", group.name
                if suffix.lower() != name.lower() or prefix.lower() in others:
                    continue
                held = len(wanted & vids[group.pk])
                evidence = f"It has {held} of the {len(wanted)} VLANs in use"
                if suffix != name:
                    confidence, reason = LIKELY, "Same name, but in other capitals"
                elif not prefix:
                    confidence, reason = EXACT, "Named after the tenant"
                elif prefix.lower() in ours:
                    confidence, reason = EXACT, "Named after the controller and the tenant"
                else:
                    confidence, reason = LIKELY, f"Named after the tenant and {prefix}, which is not this fabric"
                match.candidates.append(Candidate(group, confidence, f"{reason}. {evidence}", held))
            match.reason = f"No VLAN group is called {self.group_prefix}:{name} or {name}"
        return matches

    @cached_property
    def vlan_pools(self) -> list[Match]:
        """Match VLAN pools, for fabrics that keep one VLAN group per pool instead of per tenant."""
        pools = list(self.records(VlanPool).select_related("vlan_group").order_by("name", "allocation"))
        names = {
            pool.pk: {
                f"{prefix}{separator}{pool.name}".lower()
                for prefix in (self._controller_name, self.fabric.key, self.fabric.display_name)
                for separator in ("-", ":")
                if prefix
            }
            for pool in pools
        }
        wanted = {name for pool in pools if pool.vlan_group_id is None for name in names[pool.pk]}
        groups = {
            group.name.lower(): group
            for group in self.visible(VLANGroup).annotate(lowered=Lower("name")).filter(lowered__in=wanted)
        }
        users = defaultdict(set)
        for row in self._binding_groups:
            users[row["domain__vlan_pool_id"]].add(row["epg__application__tenant_id"])
        own_group = {match.record.pk for match in self._tenant_groups if match.state in (LINKED, READY, DECIDE)}
        matches = []
        for pool in pools:
            match = Match(VlanPool, pool, "vlan_group", pool.name, f"pool:{pool.name}", current=pool.vlan_group)
            matches.append(match)
            if match.current is not None or self._apply_decision(match, VLANGroup):
                continue
            match.candidates = [
                Candidate(groups[name], EXACT, "Named after the fabric and the pool")
                for name in sorted(names[pool.pk])
                if name in groups
            ]
            if users[pool.pk] & own_group:
                match.forced, match.reason = NOT_NEEDED, "The tenants that use this pool have their own VLAN groups"
            elif not match.candidates:
                match.forced = NOT_NEEDED
                match.reason = (
                    "VLAN groups are kept per tenant" if users[pool.pk] else "No static binding uses this pool"
                )
        return matches

    @cached_property
    def group_of(self) -> dict[tuple[Any, Any], tuple[VLANGroup | None, Match | None]]:
        """Return the VLAN group for each tenant and pool, and the match that is to blame when there is none.

        A linked pool decides, because the model accepts no other VLANs in it. Otherwise the tenant comes first.
        """
        tenants = {match.record.pk: match for match in self.vlan_groups}
        pools = {match.record.pk: match for match in self.vlan_pools}
        found: dict[tuple[Any, Any], tuple[VLANGroup | None, Match | None]] = {}
        for row in self._binding_groups:
            pair = (row["epg__application__tenant_id"], row["domain__vlan_pool_id"])
            if pair in found:
                continue
            tenant, pool = tenants.get(pair[0]), pools.get(pair[1])
            group = self.usable(pool, VLAN_POOLS)
            if group is None:
                group = self.usable(tenant, VLAN_GROUPS)
            if group is None and pool is not None and tenant is not None and tenant.state == MISSING and pool.exact:
                group = pool.exact[0].target if VLAN_POOLS in self.areas else None
            found[pair] = (group, tenant)
        return found

    @cached_property
    def vlans(self) -> list[Match]:
        """Match static bindings to VLANs, for each tenant, pool and VLAN ID together."""
        names = {match.record.pk: match.record.name for match in self.tenants}
        groups = {group.pk for group, _tenant in self.group_of.values() if group is not None}
        vids = {row["encap_vid"] for row in self._binding_groups}
        known = {
            (vlan.vlan_group_id, vlan.vid): vlan
            for vlan in self.visible(VLAN).filter(vlan_group__in=groups, vid__in=vids)
        }
        matches = []
        for row in sorted(
            self._binding_groups,
            key=lambda row: (names.get(row["epg__application__tenant_id"], ""), row["encap_vid"]),
        ):
            tenant, vid = names.get(row["epg__application__tenant_id"], "?"), row["encap_vid"]
            pair = (row["epg__application__tenant_id"], row["domain__vlan_pool_id"])
            match = Match(
                StaticBinding,
                (*pair, vid),
                "vlan",
                f"{tenant} VLAN {vid}",
                tenant=tenant,
                amount=row["amount"],
                current=row["vlan_id"],
            )
            matches.append(match)
            group, owner = self.group_of[pair]
            is_elsewhere = group is not None and row["vlan__vlan_group_id"] != group.pk
            if row["authority"] == AuthorityChoices.DISCOVERED and is_elsewhere:
                # Bindings follow the VLAN group of their tenant or pool.
                match.current = None
            if match.current is not None:
                continue
            if group is not None:
                match.parent = group
                vlan = known.get((group.pk, vid))
                if vlan is not None:
                    match.candidates = [Candidate(vlan, EXACT, f"Same VLAN ID in {group.name}")]
                match.reason = f"VLAN group {group.name} has no VLAN with this ID"
            elif owner is not None and owner.is_decided and owner.state == NOT_NEEDED:
                match.forced, match.reason = NOT_NEEDED, "The VLANs of this tenant are marked as not needed"
            elif pair[1] is None and owner is not None and owner.state == NOT_NEEDED:
                match.reason = "The EPG has no domain, so its VLAN pool is unknown"
            elif owner is not None and owner.state == DECIDE:
                match.reason = f"Choose the VLAN group of tenant {tenant} first"
            else:
                match.reason = f"Tenant {tenant} has no VLAN group"
        return matches

    # Addresses

    @cached_property
    def subnets(self) -> list[GatewaySubnet]:
        """Return the gateway subnets with what decides their VRF."""
        return list(
            self.records(GatewaySubnet).select_related(
                "bridge_domain", "epg__bridge_domain", "prefix", "ip_address__parent"
            )
        )

    @cached_property
    def _routed(self) -> list[RoutedAddress]:
        return list(
            self.records(RoutedAddress).select_related("attachment__profile__node_profile__l3out", "ip_address__parent")
        )

    @cached_property
    def management(self) -> list[ManagementAddress]:
        """Return the management addresses of switches and APICs."""
        return list(self.records(ManagementAddress).select_related("node", "controller_member", "ip_address__parent"))

    @cached_property
    def _external(self) -> list[ExternalSubnet]:
        return list(self.records(ExternalSubnet).select_related("external_epg__l3out", "prefix_obj"))

    def _context_of(self, record: Any) -> Any:
        """Return the ID of the VRF that an address belongs to."""
        if isinstance(record, GatewaySubnet):
            owner = record.bridge_domain or record.epg.bridge_domain
            return owner.context_id if owner else None
        if isinstance(record, RoutedAddress):
            return record.attachment.profile.node_profile.l3out.context_id
        if isinstance(record, ExternalSubnet):
            return record.external_epg.l3out.context_id if record.external_epg.l3out else None
        if isinstance(record, ManagementAddress):
            name = "mgmt/oob" if record.kind == "oob" else "mgmt/inb"
            return next((match.record.pk for match in self.vrfs if match.label == name), None)
        return None

    @cached_property
    def _known_prefixes(self) -> dict[tuple[Any, str], Prefix]:
        """Return the prefixes that have the network of any address of this fabric, by namespace and network."""
        networks = {
            *(ip_interface(item.address_with_mask).network for item in (*self.subnets, *self._routed)),
            *(ip_interface(item.address).network for item in self.management),
            *(ip_network(item.prefix, strict=False) for item in self._external),
            *(ip_network(pool.cidr, strict=False) for pool in self._tep_pools),
        }
        found = self.visible(Prefix).filter(network__in={str(network.network_address) for network in networks})
        return {(prefix.namespace_id, str(ip_network(str(prefix.prefix)))): prefix for prefix in found}

    @cached_property
    def _tep_pools(self) -> list[TepPool]:
        return list(self.records(TepPool).select_related("prefix_obj"))

    @cached_property
    def _known_addresses(self) -> dict[tuple[Any, str], list[IPAddress]]:
        """Return the IP addresses that have the host of any address of this fabric, by namespace and host."""
        hosts = {
            *(str(ip_interface(item.address_with_mask).ip) for item in (*self.subnets, *self._routed)),
            *(str(ip_interface(item.address).ip) for item in self.management),
        }
        found: dict[tuple[Any, str], list[IPAddress]] = defaultdict(list)
        for address in self.visible(IPAddress).filter(host__in=hosts).select_related("parent"):
            if address.parent_id:
                found[(address.parent.namespace_id, str(address.host))].append(address)
        return found

    @cached_property
    def _vrf_by_context(self) -> dict[Any, Match]:
        return {match.record.pk: match for match in self.vrfs}

    @cached_property
    def _shared_networks(self) -> set[Any]:
        """Return the networks that several VRFs without a namespace use. One namespace can hold each only once."""
        users = defaultdict(set)
        for item in (*self.subnets, *self._routed):
            context = self._context_of(item)
            if self._own_namespace(context) is None:
                users[ip_interface(item.address_with_mask).network].add(context)
        return {network for network, contexts in users.items() if len(contexts) > 1}

    def _own_namespace(self, context: Any) -> Namespace | None:
        """Return the namespace of a VRF, or the one chosen for its tenant."""
        match = self._vrf_by_context.get(context)
        if match is None:
            return None
        vrf = self.usable(match, VRFS)
        if vrf is not None:
            return vrf.namespace
        return self.decisions(Namespace).get(tenant_key(match.tenant), (None, False))[0]

    def namespace_for(self, record: Any, network: Any = None) -> tuple[Namespace | None, str, str]:
        """Return where an address belongs, or the state and reason when that is unknown.

        Args:
            record: ACI record with an address.
            network: Its network, when several VRFs could share it.

        Returns:
            Namespace, state and reason.
        """
        context = self._context_of(record)
        namespace = self._own_namespace(context)
        if namespace is not None:
            return namespace, "", ""
        match = self._vrf_by_context.get(context)
        if match is not None and match.state == DECIDE:
            return None, MISSING, f"Decide about the VRFs of tenant {match.tenant} first"
        if network in self._shared_networks:
            return None, MISSING, "These networks are in several VRFs. Map each VRF first"
        if self.namespace is not None:
            return self.namespace, "", ""
        if match is None:
            return None, MISSING, "It has no VRF, so its namespace is unknown"
        if match.state == NOT_NEEDED:
            return None, NOT_NEEDED, f"Its VRF, {match.label}, is not needed in Nautobot"
        return None, MISSING, f"Link the VRFs of tenant {match.tenant} first, because they say which namespace it is"

    def _is_misplaced(self, record: Any, namespace_id: Any) -> bool:
        """Return True when a link that discovery made contradicts the VRF, which the model does not accept."""
        if not isinstance(record, GatewaySubnet):
            return False
        match = self._vrf_by_context.get(self._context_of(record))
        vrf = self.usable(match, VRFS)
        return self._is_void(record, vrf is not None and vrf.namespace_id != namespace_id)

    @cached_property
    def prefixes(self) -> list[Match]:
        """Match gateway subnets, external subnets and TEP pools to prefixes with exactly the same network."""
        matches = []
        for item in self.subnets:
            matches.append(self._prefix_match(item, "prefix", ip_interface(item.address_with_mask).network))
        for item in self._external:
            matches.append(self._prefix_match(item, "prefix_obj", ip_network(item.prefix, strict=False)))
        for item in self._tep_pools:
            matches.append(self._prefix_match(item, "prefix_obj", ip_network(item.cidr, strict=False)))
        silent = self.records(BridgeDomain).filter(subnets__isnull=True).count()
        if silent:
            match = Match(BridgeDomain, None, "", "Bridge domains without a gateway", amount=silent)
            match.forced, match.reason = NOT_NEEDED, "They work at Layer 2 only, so they have no prefix"
            matches.append(match)
        return matches

    def _prefix_match(self, record: Any, name: str, network: Any) -> Match:
        current = getattr(record, name)
        match = Match(type(record), record, name, str(network), current=current)
        if current is not None and self._is_misplaced(record, current.namespace_id):
            match.current = None
        if match.current is not None:
            return match
        if str(network) in _EVERYWHERE:
            match.forced, match.reason = NOT_NEEDED, "It stands for every address"
            return match
        shared = network if isinstance(record, GatewaySubnet) else None
        namespace, match.forced, match.reason = self.namespace_for(record, shared)
        if namespace is None:
            return match
        match.parent = namespace
        prefix = self._known_prefixes.get((namespace.pk, str(network)))
        if prefix is not None:
            match.candidates = [Candidate(prefix, EXACT, f"Same network in {namespace}")]
        elif network.num_addresses == 1:
            match.forced, match.reason = NOT_NEEDED, "It is a single address, not a network"
        else:
            match.reason = f"Namespace {namespace} has no such prefix"
        return match

    @cached_property
    def addresses(self) -> list[Match]:
        """Match gateways, routed addresses and management addresses to IP addresses with the same mask."""
        matches = []
        for item in (*self.subnets, *self._routed, *self.management):
            value = item.address if isinstance(item, ManagementAddress) else item.address_with_mask
            interface = ip_interface(value)
            match = Match(type(item), item, "ip_address", value, current=item.ip_address)
            matches.append(match)
            if match.current is not None and self._is_misplaced(item, match.current.parent.namespace_id):
                match.current = None
            if match.current is None:
                self._match_address(match, interface)
        return matches

    def _match_address(self, match: Match, interface: IPv4Interface | IPv6Interface) -> None:
        if interface.ip.is_link_local:
            match.forced, match.reason = NOT_NEEDED, "A link-local address is not unique"
            return
        shared = None if isinstance(match.record, ManagementAddress) else interface.network
        namespace, match.forced, match.reason = self.namespace_for(match.record, shared)
        if namespace is None:
            return
        match.parent = namespace
        found = self._known_addresses.get((namespace.pk, str(interface.ip)), [])
        match.candidates = [
            Candidate(address, EXACT, f"Same address and mask in {namespace}")
            for address in found
            if address.mask_length == interface.network.prefixlen
        ]
        match.reason = (
            "IPAM has these addresses with another mask" if found else f"Namespace {namespace} has no such address"
        )

    def add_prefix(self, prefix: Prefix, network: Any) -> None:
        """Take a new prefix into account."""
        self._known_prefixes[(prefix.namespace_id, str(network))] = prefix

    def find_prefix(self, namespace: Namespace, network: Any) -> Prefix | None:
        """Return the prefix with exactly this network."""
        return self._known_prefixes.get((namespace.pk, str(network)))

    def add_address(self, namespace: Namespace, address: IPAddress) -> None:
        """Take a new IP address into account."""
        self._known_addresses[(namespace.pk, str(address.host))].append(address)

    def find_address(self, namespace: Namespace, value: str) -> list[IPAddress]:
        """Return the IP addresses with this host."""
        return self._known_addresses.get((namespace.pk, str(ip_interface(value).ip)), [])

    # Interfaces

    @cached_property
    def interfaces_by_name(self) -> dict[tuple[Any, str], list[Interface]]:
        """Return the interfaces of all known devices, by device and short name."""
        found: dict[tuple[Any, str], list[Interface]] = defaultdict(list)
        devices = {device.pk for device in self.device_by_node.values()}
        for interface in self.visible(Interface).filter(device__in=devices).select_related("lag"):
            found[(interface.device_id, short_interface_name(interface.name))].append(interface)
        return found

    def interface(self, node_id: int, name: str) -> Interface | None:
        """Return the only interface of a node that has this name."""
        device = self.device_by_node.get(node_id)
        found = self.interfaces_by_name.get((device.pk, short_interface_name(name)), []) if device else []
        return found[0] if len(found) == 1 else None

    @cached_property
    def _members(self) -> list[PathMember]:
        return list(self.records(PathMember).select_related("path", "node", "interface", "lag"))

    def _port_link(self, member: PathMember, port: Interface | None) -> Interface | None:
        """Return the linked port, unless its switch was replaced by another device."""
        device = self.device_by_node.get(member.node.node_id)
        is_other = port is not None and device is not None and port.device_id != device.pk
        return None if self._is_void(member, is_other) else port

    @cached_property
    def interfaces(self) -> list[Match]:
        """Match the ports of access paths to interfaces by device and name."""
        matches = []
        for member in self._members:
            name = f"eth{member.module}/{member.port}" + (f"/{member.subport}" if member.subport else "")
            match = Match(PathMember, member, "interface", f"{member.node.name} {name}")
            match.current = self._port_link(member, member.interface)
            matches.append(match)
            if match.current is not None:
                continue
            device = self.device_by_node.get(member.node.node_id)
            if member.fex_id:
                match.forced, match.reason = NOT_NEEDED, "Ports of fabric extenders are not matched"
            elif device is None:
                match.reason = "Link the device of the switch first"
            else:
                match.candidates = [
                    Candidate(interface, EXACT, "Same device and name")
                    for interface in self.interfaces_by_name.get((device.pk, name), [])
                ]
                match.reason = "The device has no interface with this name"
        return matches

    @cached_property
    def port_channels(self) -> list[Match]:
        """Match the bundles of access paths to LAG interfaces, by the number that the switch gave them."""
        numbers = {}
        for dn, attrs in self._collected_port_channels().items():
            place = _INTERFACE_DN.match(dn)
            if place is not None and attrs.get("name"):
                numbers[(int(place[1]), attrs["name"])] = place[2]
        matches = []
        for member in self._members:
            if not member.path.bundle_name or member.fex_id:
                continue
            node, bundle = member.node, member.path.bundle_name
            match = Match(
                PathMember, member, "lag", f"{node.name} {bundle}", current=self._port_link(member, member.lag)
            )
            matches.append(match)
            if match.current is not None:
                continue
            number = numbers.get((node.node_id, bundle))
            device = self.device_by_node.get(node.node_id)
            if device is None:
                match.reason = "Link the device of the switch first"
            elif number is None:
                match.reason = "The last collection does not say which port channel this is"
            else:
                match.candidates = [
                    Candidate(interface, EXACT, "Same device and port-channel number")
                    for interface in self.interfaces_by_name.get((device.pk, short_interface_name(number)), [])
                ]
                match.reason = "The device has no such port channel"
        return matches

    def _collected_port_channels(self) -> dict[str, dict[str, Any]]:
        if self._port_channels is None:
            self._port_channels = last_collection(self.fabric, ("pcAggrIf",)).get("pcAggrIf", {})
        return self._port_channels


def _short_release(release: str) -> str:
    """Return a switch release as Cisco writes it, such as ``16.1(5e)`` for ``n9000-16.1(5e)``."""
    return release.removeprefix("n9000-")


def last_collection(fabric: Fabric, classes: Iterable[str]) -> dict[str, dict[str, dict[str, Any]]]:
    """Return some objects from the last complete collection of a fabric.

    Args:
        fabric: Fabric that was read.
        classes: APIC class names.

    Returns:
        Attributes by class and DN.
    """
    found: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    run = fabric.sync_runs.filter(is_complete_baseline=True, scope_key="all").order_by("-completed_at").first()
    if run is not None:
        rows = run.observations.filter(vendor_class__in=tuple(classes))
        for name, dn, attrs in rows.values_list("vendor_class", "external_key", "normalized_fields"):
            found[name][dn] = attrs
    return found
