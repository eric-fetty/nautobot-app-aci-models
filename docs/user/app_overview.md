# App Overview

Nautobot ACI Models adds vendor-neutral Cisco ACI intent modeling, semantic validation, read-only controller drift detection, and deterministic artifact generation to Nautobot 3.1+.

## Audience

- **Data Center Network Architects & Operators:** Model single-pod, Multi-Pod, Remote Leaf, and Multi-Site ACI fabrics offline or alongside live Nautobot DCIM/IPAM inventory.
- **Network Automation Engineers:** Preview, commit, and export deterministic `nautobot-aci/intent/v1` documents and allowlisted vendor plans (`apic-plan-v1`, `ndo-plan-v1`, `nd-plan-v1`) over REST or Jobs.
- **Security & Governance Reviewers:** Inspect end-to-end workload-to-L3Out traces, reverse contract traces, RBAC-scoped findings, and authority boundaries (`local`, `discovered`, `orchestrated`, `system`).

## Nautobot Features Used

- **Primary Models & Restricted Querysets:** All models inherit from `PrimaryModel`, supporting tags, notes, custom fields, change logging, and Nautobot `ObjectPermission` scoping.
- **Core Detail Panels (`TemplateExtension`):** Bridges `dcim.Controller`, `dcim.Device`, `dcim.Interface`, `tenancy.Tenant`, `ipam.VRF`, `ipam.VLAN`, `ipam.Prefix`, and `virtualization.VirtualMachine` to related ACI records.
- **Object Metadata Provenance:** Attaches design models to `Discovered By`, `Managed By Discovery`, and `Last Discovered` metadata types with `ACI Models: APIC`, `ACI Models: NDO`, and `ACI Models: ND` choices.
- **Jobs & Constance Settings:** Registers preview, commit, export, connection test, singleton read-only collection, and retention cleanup Jobs controlled via Nautobot Constance settings.
