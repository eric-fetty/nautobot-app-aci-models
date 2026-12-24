# App Overview

Nautobot already records your devices, cables, and IP addresses. This app adds the ACI layer on top: which tenant, VRF, bridge domain, and EPG a port belongs to, and which contracts apply to it.

If those terms are unfamiliar, read [ACI Concepts and Glossary](aci_concepts.md) first.

## What you can do with it

| You want to... | Go to |
| --- | --- |
| Find out what changed on the fabric last night, and who did it | [See What Changed](what_changed.md) |
| Connect a rack of servers from a spreadsheet | [Add many from a spreadsheet](changes.md#add-many-from-a-spreadsheet) |
| Know what breaks before you touch a bridge domain | [See what uses something](what_changed.md#see-what-uses-something) |
| Undo a change that went wrong | [Undo a change](changes.md#undo-a-change) |
| Reverse something that was done by hand on the APIC | [Put a change back](what_changed.md#put-a-change-back) |
| Build the same application at another site | [Copy an application](changes.md#copy-an-application) |
| Clean up an old application without leaving pieces behind | [Retire an application](changes.md#retire-an-application) |
| Fill in a change request | [Copy the write-up for a ticket](changes.md#copy-the-write-up-for-a-ticket) |

## How it works

```mermaid
flowchart TD
    P[Existing fabric in APIC] -- "read, on a schedule" --> N[Records in Nautobot]
    N --> A[You describe a change]
    A --> R{Review: what it affects,<br>and what is sent}
    R -- "Save" --> N
    R -- "Deploy, if allowed" --> F[APIC]
    F -- "read back and confirm" --> N
    F -. "Undo" .-> R
```

1. **Get your fabric into Nautobot.** [Populate it from APIC](discovery.md), or design one with forms, the Design Wizard, or a JSON document.
2. **Describe a change.** Use the wizard, a spreadsheet, or one of the other choices under **New Change**.
3. **Review it.** You see every record and every APIC object involved, with old and new values.
4. **Deploy it, or save it.** Deploying is off until an administrator [turns it on](../admin/deployments.md). Saving records the design in Nautobot only.
5. **Check it.** Deployed objects are read back. The [Mapping Checklist](app_use_cases.md#check-a-fabric-for-problems) finds design mistakes across the whole fabric.

Ordinary forms save to Nautobot immediately and skip the review. They never change a fabric.

## What you can model

Everything is under **Cisco ACI** in the navigation menu.

![Cisco ACI navigation menu, expanded](../images/navigation-menu.png)

| Menu section | Contents |
| --- | --- |
| Overview | Dashboard, What Changed, Changes, New Change |
| Fabrics & Paths | Fabrics, pods, APIC members, switches, links, vPC groups, FEX, access paths |
| Access | VLAN pools, domains, AAEPs, policy groups, profiles, selectors, direct ports |
| Tenants & Policy | Tenants, VRFs, bridge domains, EPGs, subnets, static bindings, contracts, ESGs |
| External Networks | L2Outs, L3Outs, external EPGs, BGP peers, route profiles |
| Multi-Site | Orchestrators, sites, schemas, templates, placements, transports, TEP pools |
| Services | Service graphs, policy-based redirect, FCoE, management EPGs, fabric policies |
| Discovery | Discovery sources and their results, findings, core aliases |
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
- **Only APIC can be changed, and only common tenant policy.** See [What can be deployed](changes.md#what-can-be-deployed).
- **Records that follow the APIC cannot be edited with the ordinary forms.** Use a change, or [put Nautobot in charge](what_changed.md#choose-who-is-in-charge) of the tenant.
