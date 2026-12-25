"""Translate one complete APIC snapshot into intent records (zero ORM imports)."""

from __future__ import annotations

from collections.abc import Iterable

from nautobot_aci_models.adapters.apic_infrastructure import read_fabric, read_management, read_port_overrides
from nautobot_aci_models.adapters.apic_records import Attrs, Key, SnapshotReader
from nautobot_aci_models.adapters.apic_routing import read_relay_and_inheritance, read_route_maps, read_routing_options
from nautobot_aci_models.adapters.base import RecordSet


def build_apic_records(
    root: Key,
    observations: Iterable[tuple[str, str, Attrs]],
    *,
    known_vpc_pairs: dict[tuple[int, int], int] | None = None,
    collected_classes: Iterable[str] | None = None,
) -> RecordSet:
    """Translate one APIC snapshot into intent records.

    Args:
        root: Fabric key ``["Fabric", "<slug>"]``.
        observations: ``(class name, DN, attributes)`` for every collected object.
        known_vpc_pairs: Leaf pairs that already have a protection group in Nautobot, mapped to its group ID.
        collected_classes: Classes that were read completely. Values that depend on other classes are left out
            instead of cleared. Without it, only classes that have objects count as read.

    Returns:
        Records indexed by canonical key, the record each object contributed to, and findings.
    """
    reader = SnapshotReader(root, known_vpc_pairs or {}, collected_classes)
    for cls_name, dn, attrs in observations:
        reader.by_class[cls_name][dn] = attrs
    reader.read_topology()
    reader.read_access()
    reader.read_tenants()
    read_port_overrides(reader)
    reader.read_external()
    read_management(reader)
    reader.read_contract_bindings()
    read_relay_and_inheritance(reader)
    read_route_maps(reader)
    read_routing_options(reader)
    reader.read_paths()
    read_fabric(reader)
    return reader.finish()
