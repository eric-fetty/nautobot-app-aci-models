# Compatibility Matrix

Nautobot ACI Models follows [Semantic Versioning](https://semver.org/). Optional fields are added in minor releases; breaking schema or API changes occur only in major releases with migration guidance.

## Nautobot & Python Support

| Nautobot ACI Models Version | Nautobot First Support Version | Nautobot Last Support Version | Python Versions |
| --- | --- | --- | --- |
| 1.0.x | 3.1.0 | 3.9999 | 3.10 – 3.14 |

## Feature & Controller Support Matrix

Support levels are scoped by fixture and release evidence: **Model** (CRUD + validation + lossless `intent-v1`), **Read** (fixture-tested read-only observation), **Render** (allowlisted reviewable vendor plan), **Inventory** (preserved associations, blocked from vendor rendering). Direct controller write-back (`apply`) is intentionally out of scope for v1.0.0.

| Feature / Topology | Profile / Release | Model | Read | Render | Apply | Fixtures & Notes |
| --- | --- | --- | --- | --- | --- | --- |
| Single-Pod & Multi-Fabric | APIC 6.1(x), 6.2(x) | Yes | Yes | Allowlisted Tenant/Policy | No | F0, F1, F2, F3 |
| Multi-Pod (IPN & Back-to-Back) | APIC 5.2(3)+ (B2B), 6.1(x) | Yes | Yes | Inventory | No | F4; B2B gated to 2 pods + OSPF |
| Remote Leaf & Resiliency | APIC 6.1(x) | Yes | Yes | Inventory | No | F4; hardware eligibility verified per release |
| Multi-Site Templates (NDO) | NDO 4.4(x) | Yes | Yes | Allowlisted Templates | No | F5; separate from Unified ND |
| Unified Nexus Dashboard | ND 4.2.1 | Yes | Yes | Allowlisted Templates | No | F5; distinct OpenAPI paths |
| Mini ACI & Virtual APIC | APIC 6.1(x) | Yes | Yes | Gated by form factor | No | F6; Mini requires 1 physical + 2 virtual |
| Legacy Virtual Pod / Edge | APIC 6.x | Inventory | Inventory | Blocked | No | F6; EOL migration advisory |
| Cloud Sites (CNC / AWS / Azure / GCP) | NDO / ND | Inventory | Inventory | Blocked | No | F6; no fabricated physical nodes |
| L2Out, L3Out, Service Graphs, PBR, FCoE, SR-MPLS | APIC 6.1(x) | Yes | Yes | Inventory | No | F7; secrets never persisted |
