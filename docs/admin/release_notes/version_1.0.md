# v1.0 Release Notes

This document describes all features and changes in the `1.0` release line. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Release Overview

- Complete vendor-neutral Cisco ACI intent data model (103 intent models + 9 operational models) spanning Fabrics, Pods, Access Paths, Access Policies, Tenants/VRFs/BDs/EPGs, Contracts/ESGs/Workloads, L2Out/L3Out/Routing, Multi-Pod/Remote Leaf, Multi-Site (NDO 4.4 and Unified ND 4.2.1), Cloud/External Domains, and L4–L7 Services/FCoE/Fabric Policies.
- Zero-ORM canonical JSON codec (`nautobot-aci/intent/v1`), Draft 2020-12 JSON Schema, deterministic topological sorter, bracket-aware APIC path DN parser, and four deterministic recipe compilers (`network_segment`, `application_tiers`, `segment_to_esg`, `place_template`).
- Dry-run `ReviewPlan` previews with SHA-256 digest gates, transactional Nautobot commits, chunked streaming exports, and allowlisted vendor plan renderers (`apic-plan-v1`, `ndo-plan-v1`, `nd-plan-v1`).
- Read-only controller discovery transport, staged observations, drift reporting, 2-miss stale marking, explicit `track` / `adopt` authority transitions, and batched Nautobot `ObjectMetadata` provenance stamping.
- Constance runtime settings UI with RBAC enforcement, pre-seeded unassigned `ObjectPermission` profiles, core `TemplateExtension` detail panels, formula-safe CSV exports, and registered Nautobot Jobs.

## [v1.0.0] - 2026-12-23

### Added

- Initial `1.0.0` release of Nautobot ACI Models for Nautobot `>=3.1.0,<4.0.0`.
