# v1.0 Release Notes

This document describes all features and changes in the `1.0` release line. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Release Overview

- Complete vendor-neutral Cisco ACI intent data model (103 intent models + 9 operational models) spanning Fabrics, Pods, Access Paths, Access Policies, Tenants/VRFs/BDs/EPGs, Contracts/ESGs/Workloads, L2Out/L3Out/Routing, Multi-Pod/Remote Leaf, Multi-Site (NDO 4.4 and Unified ND 4.2.1), Cloud/External Domains, and L4–L7 Services/FCoE/Fabric Policies.
- Zero-ORM canonical JSON codec (`nautobot-aci/intent/v1`), Draft 2020-12 JSON Schema, deterministic topological sorter, bracket-aware APIC path DN parser, and four deterministic recipe compilers (`network_segment`, `application_tiers`, `segment_to_esg`, `place_template`).
- Dry-run `ReviewPlan` previews with SHA-256 digest gates, transactional Nautobot commits, chunked streaming exports, and allowlisted vendor plan renderers (`apic-plan-v1`, `ndo-plan-v1`, `nd-plan-v1`).
- Groundwork for read-only controller discovery, not yet usable (see Known Issues): transport, staged observations, drift reporting, 2-miss stale marking, explicit `track` / `adopt` authority transitions, and batched Nautobot `ObjectMetadata` provenance stamping.
- Constance runtime settings UI with RBAC enforcement, pre-seeded unassigned `ObjectPermission` profiles, core `TemplateExtension` detail panels, formula-safe CSV exports, and registered Nautobot Jobs.

## Known Issues in 1.0.0

These are fixed after 1.0.0. Install from the current `main` branch until the next release.

- Live controller discovery cannot complete, including connection tests and scheduled collection.
- `nautobot-server migrate nautobot_aci_models zero` fails.
- Plan previews and commits do not apply per-fabric permission limits.
- Document imports ignore `null` values and links to core Nautobot records.
- Object detail pages do not show field values, and only the Design Wizard links to a trace view.

<!-- towncrier release notes start -->

## [v1.0.0] - 2026-12-23

### Added

- Initial `1.0.0` release of Nautobot ACI Models for Nautobot `>=3.1.0,<4.0.0`.

### Fixed

- Fixed an `AttributeError` when opening Export Artifact, Review Plan, Sync Run, Observation, Finding, and Core Object Alias detail pages.
