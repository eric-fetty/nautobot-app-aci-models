"""The Mapping Checklist: what is linked to Nautobot, what could be, what needs a decision, and doing it."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone
from nautobot.dcim.models import Controller, Device, SoftwareVersion
from nautobot.extras.choices import JobExecutionType
from nautobot.extras.models import Job, JobResult, ScheduledJob
from nautobot.ipam.models import VRF, Namespace, VLANGroup
from nautobot.tenancy.models import Tenant

from nautobot_aci_models.choices import AdapterProfileChoices
from nautobot_aci_models.filters import FILTERSETS_BY_MODEL
from nautobot_aci_models.models import (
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
)
from nautobot_aci_models.permissions import has_model_perm, restrict_queryset, user_can_access_object
from nautobot_aci_models.services import core_matching as rules
from nautobot_aci_models.services.core_inventory import CoreInventory, InventoryOptions
from nautobot_aci_models.services.core_matching import CoreMatcher, Match
from nautobot_aci_models.services.schedules import job_arguments

NAMESPACES = "namespaces"
MAPPING_JOB = "AciMapFabricJob"
# Options that people choose for new objects.
CHOICES = (
    "vrf_namespace",
    "namespace",
    "vlan_group_location",
    "device_location",
    "leaf_role",
    "spine_role",
    "controller_role",
)
# Larger runs go to a job, so that no request takes longer than a page should.
MAX_LINKS_PER_REQUEST = 2000
MAX_NEW_PER_REQUEST = 100
_EXAMPLES = 5
_ROWS = 25


class MappingError(Exception):
    """Raised when a decision or a run is not possible. The message is meant for the user."""


@dataclass(frozen=True)
class AreaSpec:
    """One part of the checklist."""

    key: str
    title: str
    text: str
    # Nautobot model that people choose from. Areas without one follow from decisions in other areas.
    core_model: type | None = None
    # Lists that show the records behind the counts: model and the filter that tells linked from open.
    lists: tuple[tuple[type, str], ...] = ()
    can_create: bool = True


AREA_SPECS = (
    AreaSpec(
        rules.CONTROLLER,
        "APIC controller",
        "Found by the external integration that the fabric is read with, or by the devices it runs on.",
        Controller,
        can_create=False,
    ),
    AreaSpec(
        rules.DEVICES,
        "Switches and APICs",
        "Found by serial number.",
        Device,
        ((FabricNode, "has_device"), (ControllerMember, "has_device")),
    ),
    AreaSpec(
        rules.SOFTWARE,
        "Software versions",
        "Found by release, among the versions of the device's platform.",
        SoftwareVersion,
        ((FabricNode, "has_software_version"),),
    ),
    AreaSpec(rules.TENANTS, "Business tenants", "Found by name. These links are optional.", Tenant),
    AreaSpec(
        rules.VRFS,
        "VRFs",
        "Found by name. When several fit, choose a namespace for the whole ACI tenant.",
        VRF,
        ((Context, "has_vrf"),),
    ),
    AreaSpec(
        rules.VLAN_GROUPS,
        "VLAN groups of tenants",
        "Found by name: the controller and the ACI tenant, or only the tenant if it spans fabrics.",
        VLANGroup,
    ),
    AreaSpec(
        rules.VLAN_POOLS,
        "VLAN groups of pools",
        "Only for fabrics that keep one VLAN group per pool.",
        VLANGroup,
        can_create=False,
    ),
    AreaSpec(
        rules.VLANS,
        "VLANs of static bindings",
        "Bindings follow the VLAN group of their tenant, so there is nothing to choose here.",
        lists=((StaticBinding, "has_vlan"),),
    ),
    AreaSpec(
        rules.PREFIXES,
        "Prefixes",
        "Found by network, in the namespace of the VRF.",
        lists=((GatewaySubnet, "has_prefix"), (ExternalSubnet, "has_prefix")),
    ),
    AreaSpec(
        rules.ADDRESSES,
        "IP addresses",
        "Gateways, routed interfaces and management. Found by address and mask, in the namespace of the VRF.",
        lists=(
            (GatewaySubnet, "has_ip_address"),
            (RoutedAddress, "has_ip_address"),
            (ManagementAddress, "has_ip_address"),
        ),
    ),
    AreaSpec(
        rules.INTERFACES,
        "Interfaces",
        "Ports of access paths. Found by device and name.",
        lists=((PathMember, "has_interface"),),
    ),
    AreaSpec(
        rules.PORT_CHANNELS,
        "Port channels",
        "Found by device and the number that the switch gave the bundle.",
        can_create=False,
    ),
)
SPECS = {spec.key: spec for spec in AREA_SPECS}


@dataclass
class ReasonGroup:
    """Everything that is left over for the same reason."""

    reason: str
    matches: list[Match] = field(default_factory=list)

    @property
    def amount(self) -> int:
        """Return the number of ACI records."""
        return sum(match.amount for match in self.matches)

    @property
    def examples(self) -> list[Match]:
        """Return a few of them."""
        return self.matches[:_EXAMPLES]

    @property
    def more(self) -> int:
        """Return how many are not among the examples."""
        return max(len(self.matches) - _EXAMPLES, 0)


@dataclass
class TenantRule:
    """The question in which namespace the VRFs of one ACI tenant are."""

    tenant: str
    amount: int
    # Namespace, number of open VRFs with a match in it, and number of subnets it holds.
    options: list[tuple[Any, int, int]]

    @property
    def key(self) -> str:
        """Return the alias under which the answer is remembered."""
        return rules.tenant_key(self.tenant)


@dataclass
class Area:
    """The state of one part of the checklist."""

    spec: AreaSpec
    matches: list[Match]
    counts: dict[str, int] = field(init=False)

    def __post_init__(self) -> None:
        """Count the ACI records in each state."""
        self.counts = dict.fromkeys(rules.STATES, 0)
        for match in self.matches:
            self.counts[match.state] += match.amount

    def _in_state(self, state: str) -> list[Match]:
        return [match for match in self.matches if match.state == state]

    @property
    def is_open(self) -> bool:
        """Return True when something can or must be done."""
        return any(self.counts[state] for state in (rules.READY, rules.DECIDE, rules.MISSING))

    @property
    def linked(self) -> list[Match]:
        """Return the links that people can change."""
        return self._in_state(rules.LINKED) if self.spec.core_model else []

    @property
    def ready(self) -> list[Match]:
        """Return the first links that would be made."""
        return self._in_state(rules.READY)[:_ROWS]

    @property
    def more_ready(self) -> int:
        """Return how many more links there are."""
        return max(len(self._in_state(rules.READY)) - _ROWS, 0)

    @property
    def undecided(self) -> list[Match]:
        """Return everything that needs a decision."""
        return self._in_state(rules.DECIDE)

    def _by_reason(self, state: str) -> list[ReasonGroup]:
        groups: dict[str, ReasonGroup] = {}
        for match in self._in_state(state):
            groups.setdefault(match.reason, ReasonGroup(match.reason)).matches.append(match)
        return sorted(groups.values(), key=lambda group: -group.amount)

    @property
    def missing(self) -> list[ReasonGroup]:
        """Return what has no match, by reason."""
        return self._by_reason(rules.MISSING)

    @property
    def not_needed(self) -> list[ReasonGroup]:
        """Return what needs no link, by reason."""
        return self._by_reason(rules.NOT_NEEDED)

    @property
    def creatable(self) -> int:
        """Return how many Nautobot objects could be new, if what they belong to is created or chosen too."""
        if not self.spec.can_create:
            return 0
        missing = self._in_state(rules.MISSING)
        if self.spec.key == rules.DEVICES:
            return sum(bool(CoreMatcher.serial(match.record)) for match in missing)
        if self.spec.key == rules.SOFTWARE:
            return len({(match.parent, match.key) for match in missing if match.parent is not None})
        if self.spec.core_model is not None:
            return len(missing)
        # External subnets are route filters, so they are left alone.
        missing = [match for match in missing if match.model is not ExternalSubnet]
        return len({(getattr(match.parent, "pk", None), match.label) for match in missing})

    @property
    def tenant_rules(self) -> list[TenantRule]:
        """Return the ACI tenants for which one namespace settles the VRFs."""
        if self.spec.key != rules.VRFS:
            return []
        tenants: dict[str, list[Match]] = defaultdict(list)
        for match in self._in_state(rules.DECIDE):
            tenants[match.tenant].append(match)
        found = []
        for tenant, matches in sorted(tenants.items()):
            hits: Counter[Any] = Counter()
            subnets: Counter[Any] = Counter()
            for match in matches:
                for candidate in match.candidates:
                    hits[candidate.target.namespace] += 1
                    subnets[candidate.target.namespace] += candidate.score
            options = [(namespace, hits[namespace], subnets[namespace]) for namespace in hits]
            options.sort(key=lambda option: (-option[2], -option[1], str(option[0])))
            found.append(TenantRule(tenant, len(matches), options))
        return found


@dataclass
class MappingResult:
    """What a run did, or would do."""

    counts: Counter[str]
    notes: list[str]
    # Names of new objects by kind.
    created: dict[str, list[str]]

    def describe(self) -> str:
        """Return the counts as text."""
        return ", ".join(f"{count} {name}" for name, count in sorted(self.counts.items()))


class _Rollback(Exception):
    """Undo a preview."""


def fabric_source(fabric: Fabric) -> Source | None:
    """Return the discovery source whose settings fit a fabric.

    Args:
        fabric: Fabric.

    Returns:
        Its APIC source, active ones first, or ``None``.
    """
    sources = Source.objects.filter(fabric=fabric, adapter_profile__in=AdapterProfileChoices.APIC_PROFILES)
    return sources.select_related("core_namespace").order_by("-active", "name").first()


def build_areas(user: Any, fabric: Fabric, namespace: Namespace | None = None) -> list[Area]:
    """Work out the whole checklist with a fixed number of queries.

    Args:
        user: User whose permissions apply.
        fabric: Fabric to check.
        namespace: Where addresses belong when their VRF is not linked.

    Returns:
        One area per kind of link.
    """
    matcher = CoreMatcher(user, fabric, namespace=namespace)
    return [Area(spec, getattr(matcher, spec.key)) for spec in AREA_SPECS]


def list_links(area: Area, fabric: Fabric) -> list[dict[str, Any]]:
    """Return the lists behind the counts of an area.

    Nautobot shows every record when it doesn't know a filter, so a list is linked only if its filter exists.

    Args:
        area: Area.
        fabric: Fabric.

    Returns:
        Label, counts and addresses for each kind of record.
    """
    found = []
    for model, name in area.spec.lists:
        matches = [match for match in area.matches if match.model is model]
        linked = sum(match.amount for match in matches if match.current is not None)
        base = reverse(f"plugins:nautobot_aci_models:{model._meta.model_name}_list")
        has_filter = name in FILTERSETS_BY_MODEL[model].base_filters
        urls = {
            value: f"{base}?{urlencode({'fabric': fabric.pk, name: value})}" if has_filter else ""
            for value in (True, False)
        }
        found.append(
            {
                "label": model._meta.verbose_name_plural,
                "linked": linked,
                "linked_url": urls[True],
                "open": sum(match.amount for match in matches) - linked,
                "open_url": urls[False],
            }
        )
    return found


def needs_job(areas: Iterable[Area], options: InventoryOptions) -> bool:
    """Return True when a run is too large for one request.

    Args:
        areas: The checklist.
        options: What would be done.
    """
    chosen = [area for area in areas if area.spec.key in options.areas]
    links = sum(area.counts[rules.READY] for area in chosen)
    if links > MAX_LINKS_PER_REQUEST:
        return True
    # Creating interfaces covers every port that was read, not only those with an access path.
    new = sum(area.creatable for area in chosen)
    return options.create and (new > MAX_NEW_PER_REQUEST or rules.INTERFACES in options.areas)


def mapping_options(
    fabric: Fabric, *, areas: Iterable[str] = rules.AREAS, create: bool = False, **choices: Any
) -> InventoryOptions:
    """Return what a run may do. Namespaces, roles and locations that nobody chose come from the discovery source.

    Args:
        fabric: Fabric to link.
        areas: Areas to work on.
        create: Create missing objects.
        choices: Namespaces, roles and locations, named like the fields of ``InventoryOptions``.

    Returns:
        Options for ``map_fabric``.
    """
    source = fabric_source(fabric)
    values = {name: value for name, value in choices.items() if value is not None}
    if source is not None:
        values.setdefault("namespace", source.core_namespace)
        for name in ("leaf_role", "spine_role", "controller_role", "device_location"):
            values.setdefault(name, getattr(source, name))
    return InventoryOptions(areas=frozenset(areas), create=create, **values)


def request_mapping_job(
    user: Any, fabric: Fabric, options: InventoryOptions, *, dry_run: bool
) -> JobResult | ScheduledJob:
    """Queue a run that is too large for one request.

    Args:
        user: Requesting user.
        fabric: Fabric to link.
        options: What may be done.
        dry_run: Report without saving.

    Returns:
        The queued job, or the request that waits for approval.

    Raises:
        MappingError: When the user can't run the job.
    """
    job = Job.objects.filter(module_name="nautobot_aci_models.jobs", job_class_name=MAPPING_JOB, installed=True).first()
    if job is None or not (user.has_perm("extras.run_job") and user_can_access_object(user, job, "run")):
        raise MappingError("This is a large run, and you don't have permission to run the job for it.")
    if not job.enabled:
        raise MappingError(f"This is a large run. An administrator must enable the job '{job.name}' first.")
    arguments: dict[str, Any] = {
        "fabric": str(fabric.pk),
        "areas": sorted(options.areas, key=rules.AREAS.index),
        "create": options.create,
        "dryrun": dry_run,
    }
    for name in CHOICES:
        if (value := getattr(options, name)) is not None:
            arguments[name] = str(value.pk)
    schedule = ScheduledJob.create_schedule(
        job,
        user,
        name=f"{job.name}: {fabric.key} ({timezone.now():%Y-%m-%d %H:%M:%S.%f})",
        start_time=timezone.now(),
        interval=JobExecutionType.TYPE_IMMEDIATELY,
        **job_arguments(ScheduledJob.create_schedule, arguments),
    )
    if schedule.has_approval_workflow_definition():
        return schedule
    schedule.delete()
    return JobResult.enqueue_job(job, user, **job_arguments(JobResult.enqueue_job, arguments))


def map_fabric(user: Any, fabric: Fabric, options: InventoryOptions, *, dry_run: bool = False) -> MappingResult:
    """Link the records of a fabric to Nautobot objects, and create missing ones if asked.

    A preview performs the same writes and rolls them back, so it also shows what would be refused.

    Args:
        user: User whose permissions apply.
        fabric: Fabric to link.
        options: What may be done.
        dry_run: Report without saving.

    Returns:
        Counts, new objects, and the reasons why something was left out.

    Raises:
        MappingError: When the user can't view the fabric.
    """
    if not user_can_access_object(user, fabric, "view"):
        raise MappingError("You don't have permission to view this fabric.")
    try:
        with transaction.atomic():
            # Discovery takes the same lock, so the two never interleave.
            no_key = connection.features.has_select_for_no_key_update
            Fabric.objects.select_for_update(no_key=no_key).get(pk=fabric.pk)
            inventory = CoreInventory(user, fabric, options)
            counts = inventory.update()
            created: dict[str, list[str]] = defaultdict(list)
            for obj in inventory.created:
                created[str(obj._meta.verbose_name_plural)].append(str(obj))
            if dry_run:
                raise _Rollback
    except _Rollback:
        pass
    return MappingResult(counts, [finding.message for finding in inventory.findings], dict(created))


def core_model_of(area: str) -> type:
    """Return the Nautobot model that people choose from in an area.

    Args:
        area: Area key, or ``namespaces`` for the rule of a whole ACI tenant.

    Returns:
        Model class.

    Raises:
        MappingError: When nothing can be chosen there.
    """
    model = Namespace if area == NAMESPACES else SPECS[area].core_model if area in SPECS else None
    if model is None:
        raise MappingError("There is nothing to decide in this area.")
    return model


def find_match(user: Any, fabric: Fabric, area: str, key: str) -> Match:
    """Return one item of the checklist that a person can decide about.

    Args:
        user: User whose permissions apply.
        fabric: Fabric.
        area: Area key, or ``namespaces`` for the rule of a whole ACI tenant.
        key: Alias under which the decision is remembered.

    Returns:
        The item, with its candidates.

    Raises:
        MappingError: When there is no such item.
    """
    core_model_of(area)
    matcher = CoreMatcher(user, fabric)
    if area != NAMESPACES:
        for match in getattr(matcher, area):
            if match.key == key:
                return match
        raise MappingError("This item is not on the checklist.")
    items = [match for match in matcher.vrfs if rules.tenant_key(match.tenant) == key]
    if not items:
        raise MappingError("This fabric has no such tenant, or it has no VRFs.")
    match = Match(Context, None, "vrf", f"All VRFs of {items[0].tenant}", key, items[0].tenant)
    for rule in Area(SPECS[rules.VRFS], items).tenant_rules:
        for namespace, hits, held in rule.options:
            reason = f"It has VRFs with {hits} of the {rule.amount} open names, and {held} of their subnets"
            match.candidates.append(rules.Candidate(namespace, rules.LIKELY, reason, held))
    return match


def decide(user: Any, fabric: Fabric, area: str, match: Match, target: Any = None) -> None:
    """Remember which Nautobot object somebody chose, or that none is needed.

    Discovery and the checklist apply the decision from now on. An existing link changes only here, because here
    somebody asked for exactly that.

    Args:
        user: User who decides.
        fabric: Fabric.
        area: Area key.
        match: Item from ``find_match``.
        target: Chosen object. ``None`` means that none is needed.

    Raises:
        MappingError: When the user may not decide this, or the choice is not possible.
    """
    label = core_model_of(area)._meta.label_lower
    alias = CoreAlias.objects.filter(fabric=fabric, core_model__iexact=label, alias=match.key).first()
    action = "add" if alias is None else "change"
    if not has_model_perm(user, CoreAlias, action):
        raise MappingError(f"You don't have permission to {action} core object aliases, which remember decisions.")
    if target is not None and not user_can_access_object(user, target, "view"):
        raise MappingError("You don't have permission to view the object you chose.")
    if target is None and match.current is not None:
        raise MappingError("This is already linked, so it can't be marked as not needed.")
    if alias is None:
        alias = CoreAlias(fabric=fabric, core_model=label, alias=match.key)
    elif not user_can_access_object(user, alias, action):
        raise MappingError("Your permissions don't cover this decision.")
    before = (alias.target_uuid, alias.not_needed)
    alias.target_uuid, alias.not_needed = (target.pk, False) if target else (None, True)
    try:
        with transaction.atomic():
            if (alias.target_uuid, alias.not_needed) != before:
                alias.validated_save()
                if not user_can_access_object(user, alias, action):
                    raise MappingError("Your permissions don't cover this decision.")
            if match.current is not None and match.current != target:
                _replace_link(user, match, target)
    except ValidationError as exc:
        raise MappingError(" ".join(exc.messages)) from exc
    except IntegrityError as exc:
        raise MappingError("Another ACI record is already linked to this object.") from exc


def dismiss_missing(user: Any, fabric: Fabric, area: str) -> int:
    """Mark everything without a match in one area as not needed.

    Args:
        user: User who decides.
        fabric: Fabric.
        area: Area key.

    Returns:
        Number of items.

    Raises:
        MappingError: When the user may not decide this.
    """
    core_model_of(area)
    if area == NAMESPACES:
        raise MappingError("There is nothing to decide in this area.")
    matches = {match.key: match for match in getattr(CoreMatcher(user, fabric), area) if match.state == rules.MISSING}
    matches.pop("", None)
    with transaction.atomic():
        for match in matches.values():
            decide(user, fabric, area, match)
    return len(matches)


def _replace_link(user: Any, match: Match, target: Any) -> None:
    """Point one record at another object, without taking it over from the controller."""
    if not user_can_access_object(user, match.record, "change"):
        raise MappingError(f"You don't have permission to change this {match.model._meta.verbose_name}.")
    if match.model is Fabric:
        setattr(match.record, match.name, target)
        match.record.allow_managed_write = True
        match.record.validated_save()
        return
    match.model.objects.filter(pk=match.record.pk).update(**{match.name: target})


def saved_decisions(user: Any, fabric: Fabric) -> list[dict[str, Any]]:
    """Return what people decided about a fabric.

    Args:
        user: User whose permissions apply.
        fabric: Fabric.

    Returns:
        Alias record, what it is about, and the chosen object.
    """
    matcher = CoreMatcher(user, fabric)
    models = {spec.core_model for spec in AREA_SPECS if spec.core_model} | {Namespace}
    aliases = {
        (alias.core_model.lower(), alias.alias): alias
        for alias in restrict_queryset(CoreAlias.objects.filter(fabric=fabric), user, "view")
    }
    found = []
    for model in sorted(models, key=lambda item: item._meta.label_lower):
        for name, (target, is_unneeded) in sorted(matcher.decisions(model).items()):
            alias = aliases.get((model._meta.label_lower, name))
            if alias is None:
                continue
            tenant = name.removeprefix("tenant:")
            found.append(
                {
                    "alias": alias,
                    "kind": model._meta.verbose_name,
                    "about": f"All VRFs of {tenant}" if model is Namespace else name,
                    "target": target,
                    "is_unneeded": is_unneeded,
                }
            )
    return found
