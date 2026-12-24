# App Overview

Nautobot already records your devices, cables, and IP addresses. This app adds the ACI layer on top: which tenant, VRF, bridge domain, and EPG a port belongs to, and which contracts apply to it.

If those terms are unfamiliar, read [ACI Concepts and Glossary](aci_concepts.md) first.

## How it works

```mermaid
flowchart TD
    P[Existing fabric<br>in APIC] -. read only .-> D
    A[Forms, Design Wizard,<br>or REST API] --> B[Preview]
    B --> C{Looks right?}
    C -- No --> A
    C -- Yes --> D[Commit to Nautobot]
    D --> E[Check for findings]
    E --> F[Export JSON or<br>controller plan]
    F --> G[You review and apply it<br>with your own tools]
```

1. **Model.** Describe the fabric with ordinary Nautobot forms, the Design Wizard, or a JSON document. If the fabric already exists, [populate it from APIC](discovery.md).
2. **Preview.** The wizard and API list every record that would be created or updated. Previewing changes nothing in your ACI inventory. Ordinary forms save immediately and skip this step.
3. **Commit.** You commit the exact plan you reviewed. If the data changed in the meantime, the commit is refused.
4. **Check.** The [Mapping Checklist](app_use_cases.md#check-a-fabric-for-problems) reports design mistakes.
5. **Export.** Download native JSON, or a plan for APIC, NDO, or Nexus Dashboard.

The last step is yours. The app produces a plan for people and tools to review. It does not deploy it.

## What you can model

Everything is under **Cisco ACI** in the navigation menu.

![Cisco ACI navigation menu, expanded](../images/navigation-menu.png)

| Menu section | Contents |
| --- | --- |
| Overview | Dashboard and Design Wizard |
| Fabrics & Paths | Fabrics, pods, APIC members, switches, links, vPC groups, FEX, access paths |
| Access | VLAN pools, domains, AAEPs, policy groups, profiles, selectors, direct ports |
| Tenants & Policy | Tenants, VRFs, bridge domains, EPGs, subnets, static bindings, contracts, ESGs |
| External Networks | L2Outs, L3Outs, external EPGs, BGP peers, route profiles |
| Multi-Site | Orchestrators, sites, schemas, templates, placements, transports, TEP pools |
| Services | Service graphs, policy-based redirect, FCoE, management EPGs, fabric policies |
| Drift & Plans | Review plans, export artifacts, findings, discovery sources and results |
| Settings | Runtime settings |

Supporting records such as switch selectors and port blocks have no menu entry. Open them by address, for example `/plugins/nautobot-aci-models/port-blocks/`.

## How it connects to the rest of Nautobot

ACI records can link to core Nautobot records. Every link is optional, so you can design first and connect inventory later. Once linked, the core page shows a Cisco ACI panel:

![Nautobot VRF page with a Cisco ACI VRF Contexts panel](../images/vrf-panel.png)

| Nautobot page | Panel shows |
| --- | --- |
| Controller | ACI fabrics and VMM controllers |
| Device | ACI fabric node or APIC member |
| Interface | Access path members |
| Tenant | ACI tenants |
| VRF | ACI VRFs (contexts) |
| VLAN | Static path bindings |
| Prefix | Gateway subnets |
| Virtual Machine | Virtual APIC members |

## Known limitations

- **Only APIC can populate Nautobot.** NDO and Nexus Dashboard can be read, but not compared or imported. See [What is imported](discovery.md#what-is-imported).
- **The Design Wizard adds one network at a time,** to ports in one fabric. Other recipes and JSON documents go through the REST API or a job.
- **APIC plans cover common tenant policy only.** See [What an APIC plan can contain](app_use_cases.md#what-an-apic-plan-can-contain).
- **Discovered records cannot be linked or edited** until you [adopt them](discovery.md#take-over-a-discovered-record).
