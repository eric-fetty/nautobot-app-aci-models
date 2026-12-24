# Nautobot ACI Models

An unofficial, Apache-2.0 open-source [Nautobot](https://nautobot.com/) App for vendor-neutral **Cisco ACI** intent modeling, read-only reconciliation, drift reporting, and deterministic automation artifact rendering.

> **Trademarks:** Cisco, APIC, Nexus Dashboard, and Nexus Dashboard Orchestrator are trademarks of Cisco Systems, Inc. This project is an independent community app and is not affiliated with or endorsed by Cisco.

## Overview

Nautobot ACI Models lets network engineers model planned and existing Cisco ACI fabrics directly inside Nautobot 3.1+ with zero external controller, credential, or plugin prerequisites:

- **Multi-Fabric & Multi-Pod Modeling:** Model independent APIC policy domains with overlapping names, VLANs, and address spaces, plus Multi-Pod IPN, Back-to-Back Multi-Pod (APIC 5.2(3)+), and Remote Leaf topologies.
- **Composable Network-Centric & Application-Centric Recipes:** Start with one port, one VLAN, one EPG, one Bridge Domain, and one VRF (`network_segment`), then layer multi-tier contracts (`application_tiers`), micro-EPGs, ESGs (`segment_to_esg`), L2Out/L3Out routing, L4–L7 service graphs with PBR, FCoE, and Multi-Site templates (`place_template`).
- **Deterministic Intent & Safe Workflows:** Portable JSON intent (`nautobot-aci/intent/v1` with Draft 2020-12 schema), dry-run `ReviewPlan` previews with SHA-256 digest gates, transactional Nautobot commits, and allowlisted vendor plan renderers (`apic-plan-v1`, `ndo-plan-v1`, `nd-plan-v1`).
- **Read-Only Controller Discovery & Drift:** Administrator-bound `ExternalIntegration` + `SecretsGroup` collection with staged observations, normalized drift classification, 2-miss stale marking (never auto-pruning), and explicit field-scoped `track` / `adopt` transitions.
- **Nautobot Core Bridging:** Optional links and `TemplateExtension` panels on `dcim.Controller`, `dcim.Device`, `dcim.Interface`, `tenancy.Tenant`, `ipam.VRF`, `ipam.VLAN`, `ipam.Prefix`, and `virtualization.VirtualMachine`.

## Quick Start

1. Install and enable `"nautobot_aci_models"` in `PLUGINS` (no `PLUGINS_CONFIG` required).
2. Run `nautobot-server post_upgrade` and restart Nautobot web, worker, and scheduler services.
3. Assign one of the pre-seeded unassigned `ObjectPermission` profiles (`ACI Models - Read Only (Viewer)`, `Operator`, or `Administrator`).
4. Open **Cisco ACI -> ACI Overview** to create a fabric offline, run the **Design Wizard**, or connect a read-only discovery source.

## Documentation

- [User Guide](user/app_overview.md) — Architecture overview, zero-to-first-fabric tutorial, and common workflows.
- [Administrator Guide](admin/install.md) — Installation, Constance settings, compatibility matrix, upgrade, and uninstall.
- [Developer Guide](dev/aci-plan.md) — Data model invariants, automation contract, acceptance fixtures, and contribution workflow.
- [Release Notes](admin/release_notes/index.md) — Version history and changelog.
