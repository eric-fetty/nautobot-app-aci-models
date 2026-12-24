"""Turn a spreadsheet of ports and networks into one change, reporting every problem at once."""

from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from nautobot_aci_models.choices import AllocationModeChoices, DomainKindChoices, PathKindChoices
from nautobot_aci_models.intent.canonical import CanonicalCodecError, canonical_json_bytes, normalize_ip_interface
from nautobot_aci_models.intent.describe import describe_port
from nautobot_aci_models.intent.recipes import compile_network_segment
from nautobot_aci_models.intent.registry import INTENT_SCHEMA_URI
from nautobot_aci_models.models import AccessPath, Change, Domain, EndpointGroup, Fabric, StaticBinding
from nautobot_aci_models.permissions import restrict_queryset
from nautobot_aci_models.services.planner import draft_change
from nautobot_aci_models.services.ports import PortResolver

MAX_ROWS = 1000
COLUMNS = ("port", "network", "vlan", "tenant", "vrf", "application", "gateway", "tagging")
_ALIASES = {
    "interface": "port",
    "leaf port": "port",
    "switch port": "port",
    "epg": "network",
    "segment": "network",
    "vlan id": "vlan",
    "vlanid": "vlan",
    "vid": "vlan",
    "context": "vrf",
    "app": "application",
    "application profile": "application",
    "ap": "application",
    "gw": "gateway",
    "default gateway": "gateway",
    "subnet": "gateway",
    "mode": "tagging",
    "tagged": "tagging",
}
_TAGGING = {
    "": "",
    "trunk": "regular",
    "tagged": "regular",
    "regular": "regular",
    "yes": "regular",
    "access": "untagged",
    "untagged": "untagged",
    "no": "untagged",
    "native": "native",
}
_DEFAULTED = ("tenant", "vrf", "application")


@dataclass
class Row:
    """One line of the spreadsheet and what is wrong with it."""

    number: int
    values: dict[str, str]
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    path: AccessPath | None = None
    epg: EndpointGroup | None = None
    domain: Domain | None = None
    vlan: int | None = None
    summary: str = ""

    @property
    def cells(self) -> list[tuple[str, str]]:
        """Return the values in column order for the page."""
        return [(name, self.values.get(name, "")) for name in COLUMNS]


def parse_table(text: str) -> tuple[list[Row], str]:
    """Read pasted cells or CSV text, with or without a header row.

    Args:
        text: Tab-, comma- or semicolon-separated text.

    Returns:
        Rows, and an error message when the text cannot be used at all.
    """
    lines = [line for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if line.strip()]
    if not lines:
        return [], "Paste some rows first."
    delimiter = next((mark for mark in ("\t", ";", ",") if mark in lines[0]), "\t")
    table = [
        [cell.strip() for cell in cells] for cells in csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    ]
    names = [_ALIASES.get(cell.lower().replace("_", " "), cell.lower()) for cell in table[0]]
    if "port" in names or "network" in names:
        missing = [name for name in ("port", "network") if name not in names]
        if missing:
            return [], f"The header row has no '{missing[0]}' column."
        table = table[1:]
    else:
        names = list(COLUMNS)
    if len(table) > MAX_ROWS:
        return [], f"That is {len(table)} rows. Use {MAX_ROWS} or fewer per change."
    rows = [
        Row(number, {name: value for name, value in zip(names, cells) if name in COLUMNS})
        for number, cells in enumerate(table, start=1)
        if any(cells)
    ]
    return rows, "" if rows else "There are no rows below the header."


class BulkPlanner:
    """Check every row, then build one document for all of them."""

    def __init__(self, user: Any, fabric: Fabric, domain: Domain | None, defaults: dict[str, str]) -> None:
        """Load what the checks need, so each row costs no queries.

        Args:
            user: Requesting user.
            fabric: Target fabric.
            domain: Physical domain for new networks.
            defaults: Tenant, VRF and application for rows that leave them blank.
        """
        self.user, self.fabric, self.domain = user, fabric, domain
        self.defaults = {name: defaults.get(name, "").strip() for name in _DEFAULTED}
        self.ports = PortResolver(user, fabric)
        self.stated_vlans: dict[str, int] = {}
        epgs = restrict_queryset(EndpointGroup.objects.filter(fabric=fabric, epg_type="standard"), user)
        self.epgs: dict[str, list[EndpointGroup]] = {}
        for epg in epgs.select_related("application__tenant", "bridge_domain__context"):
            self.epgs.setdefault(epg.name.lower(), []).append(epg)
        self.bindings: dict[tuple[Any, int], list[StaticBinding]] = {}
        self.epg_vlans: dict[Any, Counter] = {}
        self.leaf_vlans: dict[tuple[Any, int], set[Any]] = {}
        existing = StaticBinding.objects.filter(fabric=fabric).select_related("path__protection_group", "domain")
        for binding in existing:
            self.bindings.setdefault((binding.path_id, binding.encap_vid), []).append(binding)
            self.epg_vlans.setdefault(binding.epg_id, Counter())[binding.encap_vid] += 1
            for leaf in _leaves(binding.path):
                self.leaf_vlans.setdefault((leaf, binding.encap_vid), set()).add(binding.epg_id)
        self.epg_domains: dict[Any, list[Domain]] = {}
        domains = Domain.objects.filter(fabric=fabric, kind=DomainKindChoices.PHYSICAL)
        self.domains = {
            item.pk: item for item in domains.select_related("vlan_pool").prefetch_related("vlan_pool__blocks")
        }
        for item in self.domains.values():
            for epg_id in item.epg_bindings.values_list("epg_id", flat=True):
                self.epg_domains.setdefault(epg_id, []).append(item)

    def check(self, rows: list[Row]) -> None:
        """Fill in errors, warnings and a summary for every row.

        Args:
            rows: Parsed rows.
        """
        self.stated_vlans = {}
        for row in rows:
            vlan = row.values.get("vlan", "")
            if vlan.isdigit():
                self.stated_vlans.setdefault(self._new_network_id(row), int(vlan))
        for row in rows:
            self._check_row(row)
        self._check_together(rows)

    def _new_network_id(self, row: Row) -> str:
        """Return what identifies a new network, with the shared values filled in."""
        values = {**row.values, **{name: row.values.get(name) or self.defaults[name] for name in _DEFAULTED}}
        return _network_name(values)

    def _check_row(self, row: Row) -> None:
        """Check one row by itself."""
        row.path, problem = self.ports.find(row.values.get("port", ""))
        if problem:
            row.errors.append(problem)
        name = row.values.get("network", "")
        if not name:
            row.errors.append("Enter a network.")
            return
        if row.values.get("tagging", "").lower() not in _TAGGING:
            row.errors.append("Tagging must be trunk, access or native.")
        vlan = row.values.get("vlan", "")
        if vlan and not (vlan.isdigit() and 1 <= int(vlan) <= 4094):
            row.errors.append(f"'{vlan}' isn't a VLAN. Use 1 to 4094.")
            return
        row.vlan = int(vlan) if vlan else None
        matches = self._matching_epgs(row, name)
        if len(matches) > 1:
            places = ", ".join(sorted(f"{e.application.tenant.name}/{e.application.name}" for e in matches)[:4])
            row.errors.append(f"'{name}' exists in more than one place ({places}). Fill in the tenant and application.")
            return
        if matches:
            self._check_existing(row, matches[0])
        else:
            self._check_new(row, name)
        self._check_vlan(row)

    def _matching_epgs(self, row: Row, name: str) -> list[EndpointGroup]:
        """Find existing networks by EPG name, with or without the wizard's prefix."""
        found = self.epgs.get(name.lower()) or self.epgs.get(f"epg-{name}".lower()) or []
        for column, attribute in (("tenant", "application.tenant.name"), ("application", "application.name")):
            wanted = row.values.get(column, "") or (self.defaults[column] if len(found) > 1 else "")
            if wanted:
                found = [epg for epg in found if _lookup(epg, attribute).lower() == wanted.lower()]
        return found

    def _check_existing(self, row: Row, epg: EndpointGroup) -> None:
        """Join an existing network, using its VLAN and domain unless the row says otherwise."""
        row.epg = epg
        common = self.epg_vlans.get(epg.pk)
        if row.vlan is None:
            if not common:
                row.errors.append(f"EPG {epg.name} has no VLAN yet. Enter one.")
                return
            row.vlan = common.most_common(1)[0][0]
        elif common and row.vlan not in common:
            row.warnings.append(f"This network uses VLAN {common.most_common(1)[0][0]} on its other ports.")
        if row.values.get("gateway"):
            row.warnings.append("The gateway is ignored, because this network already exists.")
        attached = self.epg_domains.get(epg.pk, [])
        row.domain = next((item for item in attached if _allows(item, row.vlan)), None)
        row.domain = row.domain or (attached[0] if attached else self.domain)
        if row.domain is None:
            row.errors.append(f"EPG {epg.name} has no physical domain. Choose one above.")
        row.summary = f"Joins EPG {epg.name} (tenant {epg.application.tenant.name}) on VLAN {row.vlan}"

    def _check_new(self, row: Row, name: str) -> None:
        """Create a network, which needs every detail."""
        for column in _DEFAULTED:
            row.values[column] = row.values.get(column) or self.defaults[column]
        needed = [column for column in _DEFAULTED if not row.values[column]]
        # The VLAN of a new network only has to be entered once.
        row.vlan = row.vlan or self.stated_vlans.get(self._new_network_id(row))
        if row.vlan is None:
            needed.insert(0, "VLAN")
        if needed:
            row.errors.append(f"'{name}' is new, so it also needs: {', '.join(needed)}.")
        if self.domain is None:
            row.errors.append("Choose a physical domain above for new networks.")
        row.domain = self.domain
        gateway = row.values.get("gateway")
        if gateway:
            try:
                normalize_ip_interface(gateway)
            except CanonicalCodecError:
                row.errors.append(f"'{gateway}' isn't a gateway. Use an address and mask, such as 192.0.2.1/24.")
        row.summary = f"Creates network {name} on VLAN {row.vlan or '?'}"

    def _check_vlan(self, row: Row) -> None:
        """Check the VLAN against the pool and against what is already on the port and leaf."""
        if row.vlan is None:
            return
        if row.domain is not None and not _allows(row.domain, row.vlan):
            row.warnings.append(
                f"VLAN {row.vlan} isn't in the pool of domain {row.domain.name}, so the APIC will raise a fault."
            )
        if self.fabric.infra_vlan == row.vlan:
            row.errors.append(f"VLAN {row.vlan} is this fabric's infrastructure VLAN.")
        if row.path is None:
            return
        epg_id = row.epg.pk if row.epg else None
        on_port = self.bindings.get((row.path.pk, row.vlan), [])
        if any(item.epg_id == epg_id for item in on_port):
            row.warnings.append("This port already has this network. Nothing changes.")
        elif on_port:
            row.errors.append(f"VLAN {row.vlan} on this port already belongs to EPG {on_port[0].epg.name}.")
        elif any(self.leaf_vlans.get((leaf, row.vlan), set()) - {epg_id} for leaf in _leaves(row.path)):
            row.warnings.append(f"Another EPG on the same leaf already uses VLAN {row.vlan}.")

    def _check_together(self, rows: list[Row]) -> None:
        """Find rows that contradict each other."""
        seen_ports: dict[tuple[Any, str], int] = {}
        untagged: dict[Any, int] = {}
        port_vlans: dict[tuple[Any, int], tuple[int, str]] = {}
        networks: dict[str, tuple[int, dict[str, str]]] = {}
        for row in rows:
            network = _network_id(row)
            if row.path is not None:
                first = seen_ports.setdefault((row.path.pk, network), row.number)
                if first != row.number:
                    row.errors.append(f"Same port and network as row {first}.")
                if row.vlan is not None:
                    number, other = port_vlans.setdefault((row.path.pk, row.vlan), (row.number, network))
                    if other != network:
                        row.errors.append(f"Row {number} puts another network on the same port and VLAN.")
                if _TAGGING.get(row.values.get("tagging", "").lower()) == "untagged":
                    first = untagged.setdefault(row.path.pk, row.number)
                    if first != row.number:
                        row.errors.append(f"A port can have one untagged network. Row {first} already has it.")
            if row.epg is None and network:
                details = {name: row.values.get(name, "") for name in ("vlan", "vrf", "gateway")}
                number, first_details = networks.setdefault(network, (row.number, details))
                for name, value in details.items():
                    if value and first_details[name] and value != first_details[name]:
                        row.errors.append(
                            f"Row {number} gives this network a different {'VLAN' if name == 'vlan' else name}."
                        )

    def draft(self, rows: list[Row]) -> tuple[Change | None, list[Any]]:
        """Create one change for every row.

        Args:
            rows: Checked rows without errors.

        Returns:
            Draft (or ``None``) and findings.
        """
        records: dict[bytes, dict[str, Any]] = {}
        requested: dict[bytes, set[str]] = {}
        new_networks: dict[str, list[Row]] = {}
        for row in rows:
            if row.epg is None:
                new_networks.setdefault(_network_id(row), []).append(row)
            else:
                self._add_binding(row, records, requested)
        for members in new_networks.values():
            first = members[0].values
            gateway = next((row.values["gateway"] for row in members if row.values.get("gateway")), "")
            document, findings = compile_network_segment(
                {
                    "fabric": self.fabric.key,
                    "tenant": first["tenant"],
                    "context": first["vrf"],
                    "application": first["application"],
                    "segment": first["network"],
                    "vid": members[0].vlan,
                    "domain": self.domain.name,
                    "paths": sorted(row.path.path_key for row in members),
                    "gateway_mode": "aci" if gateway else "external",
                    "gateways": [gateway] if gateway else [],
                }
            )
            if document is None:
                return None, findings
            for record in document["records"]:
                records.setdefault(canonical_json_bytes(record["key"]), record)
            for row in members:
                mode = _TAGGING[row.values.get("tagging", "").lower()]
                if mode:
                    epg_key = next(r["key"] for r in document["records"] if r["key"][0] == "EndpointGroup")
                    key = canonical_json_bytes(["StaticBinding", epg_key, row.path.get_intent_key()])
                    records[key]["fields"]["mode"] = mode
        networks = {_network_id(row) for row in rows}
        change, findings = draft_change(
            self.user,
            document={
                "schema": INTENT_SCHEMA_URI,
                "root": self.fabric.get_intent_key(),
                "records": list(records.values()),
            },
            explicit=lambda record: requested.get(canonical_json_bytes(record["key"]), set()),
            kind="bulk",
        )
        if change is not None:
            change.title = f"Add {_count(len(rows), 'port')} to {_count(len(networks), 'network')}"
            change.save()
        return change, findings

    def _add_binding(self, row: Row, records: dict[bytes, dict[str, Any]], requested: dict[bytes, set[str]]) -> None:
        """Add one port to an existing network."""
        epg_key, domain_key = row.epg.get_intent_key(), row.domain.get_intent_key()
        mode = _TAGGING[row.values.get("tagging", "").lower()]
        binding = {
            "key": ["StaticBinding", epg_key, row.path.get_intent_key()],
            "fields": {"encap_vid": row.vlan, "mode": mode or "regular", "deployment_immediacy": "immediate"},
            "refs": {"domain": domain_key},
        }
        key = canonical_json_bytes(binding["key"])
        records[key] = binding
        requested[key] = {"encap_vid"} | ({"mode"} if mode else set())
        if row.domain not in self.epg_domains.get(row.epg.pk, []):
            link = {
                "key": ["EpgDomain", epg_key, domain_key],
                "fields": {"deployment_immediacy": "immediate", "resolution_immediacy": "immediate"},
                "refs": {},
            }
            records.setdefault(canonical_json_bytes(link["key"]), link)


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _lookup(record: Any, dotted: str) -> str:
    """Follow a dotted attribute path."""
    for name in dotted.split("."):
        record = getattr(record, name)
    return str(record)


def _network_id(row: Row) -> str:
    """Return what makes two rows the same network."""
    if row.epg is not None:
        return str(row.epg.pk)
    return _network_name(row.values)


def _network_name(values: dict[str, str]) -> str:
    """Return the full name of a network that doesn't exist yet."""
    return "/".join(values.get(name, "").lower() for name in ("tenant", "application", "network"))


def _leaves(path: AccessPath) -> list[Any]:
    """Return the primary keys of the leaves behind a port."""
    if path.kind == PathKindChoices.VPC and path.protection_group_id:
        return [path.protection_group.node_a_id, path.protection_group.node_b_id]
    return [path.node_id] if path.node_id else []


def _allows(domain: Domain, vlan: int) -> bool:
    """Return True when a domain's pool has a static range with this VLAN."""
    if domain.vlan_pool is None:
        return False
    return any(
        block.first <= vlan <= block.last
        for block in domain.vlan_pool.blocks.all()
        if block.effective_allocation == AllocationModeChoices.STATIC
    )


def describe_row_port(row: Row) -> str:
    """Return the port a row resolved to.

    Args:
        row: Checked row.

    Returns:
        Text, or an empty string.
    """
    return describe_port(row.path.path_key) if row.path else ""
