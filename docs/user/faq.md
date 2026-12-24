# Frequently Asked Questions

## Does Nautobot ACI Models push changes to APIC or Nexus Dashboard automatically?

No. Version `1.0.0` is strictly offline modeling, read-only controller discovery, drift reporting, and deterministic artifact rendering (`intent-v1`, `apic-plan-v1`, `ndo-plan-v1`, `nd-plan-v1`). No model save or Celery task writes to a controller.

## Can I model multiple fabrics with overlapping tenant names, VLANs, and IP prefixes?

Yes. Every fabric-scoped object carries an immutable `fabric` foreign key and case-sensitive canonical key digest. Overlapping IPv4/IPv6 prefixes map cleanly to separate Nautobot IPAM `Namespace` and `VRF` records.

## Why are my settings read-only on `/plugins/nautobot-aci-models/settings/`?

Any authenticated user can inspect runtime Constance settings in read-only mode. Modifying settings requires either superuser status or explicit change permission on `nautobot_aci_models.Source` (staff status alone is never treated as authorization).

## Why is a Multi-Site stretched template blocked during export?

Stretched `multi_fabric` templates spanning multiple sites require an explicit EVPN `SiteConnection` between participating sites and prerequisite `TenantPlacement` / dependent `Template` placements on every target site. Autonomous templates do not require an ISN.

## Does read-only discovery delete objects missing from a snapshot?

Never. Partial or failed snapshots preserve the previous complete baseline without changing miss counters. Two consecutive complete misses in the identical scope mark a tracked `Ownership` record stale and emit a `STALE_OBJECT` finding without deleting intent.
