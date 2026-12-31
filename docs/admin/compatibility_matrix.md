# Compatibility Matrix

## Nautobot and Python

| App version | Nautobot | Python |
| --- | --- | --- |
| 1.0.x | 3.1.0 up to, not including, 4.0 | 3.11 to 3.14 |

These are the versions the package lets you install on. Not every combination is tested. The project's automated tests are set up for these:

| Nautobot | Python | Database |
| --- | --- | --- |
| 3.1.0 | 3.11 | PostgreSQL |
| Latest stable | 3.11 | PostgreSQL |
| Latest stable | 3.12 | PostgreSQL |
| Latest stable | 3.14 | PostgreSQL and MySQL |

Check the [latest test results](https://github.com/eric-fetty/nautobot-app-aci-models/actions/workflows/ci.yml) before you upgrade, and try other combinations on a copy first. [Issue #2](https://github.com/eric-fetty/nautobot-app-aci-models/issues/2) tracks wider testing.

## ACI features

You can create, edit, check, and download every feature below as a design. The last column says whether the app can also change it on an APIC.

| Feature | Deploy to APIC |
| --- | --- |
| Tenants, VRFs, bridge domains, subnets, standard EPGs | Yes |
| Static bindings on physical domains | Yes |
| Standard contracts with TCP or UDP filters | Yes |
| Fabrics, pods, switches, VLAN pools, domains, AAEPs, policy groups, profiles, and selectors | No. Must exist already |
| Micro-EPGs, ESGs, taboo contracts, one-way contracts | No |
| L2Out, L3Out, routing, shared services | No |
| Service graphs, policy-based redirect, FCoE, SR-MPLS | No |
| Multi-Pod, Remote Leaf, and Multi-Site templates | No |
| Cloud sites, Virtual Pod, and Virtual Edge | No. Kept as records only |

## Controller releases

### Changing a fabric

| Product | Releases | How it was tested |
| --- | --- | --- |
| APIC | 6.0(9d) | Networks, spreadsheets, copies, retirements, reversals, approvals, and undo on a live lab fabric, with an administrator account |
| APIC | 6.1(x), 6.2(x) | Simulated responses only |
| NDO, Nexus Dashboard | | Not supported |

Try it on a lab fabric or an unused tenant first.

### Reading from a controller

| Product | Releases | How it was tested |
| --- | --- | --- |
| APIC | 6.0(9d) | Read and populated from a live lab fabric with about 14,000 objects, including 9,000 static bindings. Nautobot inventory was linked and created from the same fabric |
| APIC | 6.1(x), 6.2(x) | Sample data only |
| NDO, Nexus Dashboard | 4.4(x), 4.2.1 | Simulated responses only. Cannot populate |

The lab fabric had no VMM domains, FEX, ESGs, OSPF or EIGRP L3Outs, inherited contracts, DHCP relay, route targets, or route maps that change routes, and used password login with a self-signed certificate. Those features, token login, failover between APICs, and private certificate authorities were tested only with sample data. Preview before you rely on them.
