# Compatibility Matrix

## Nautobot and Python

| App version | Nautobot | Python |
| --- | --- | --- |
| 1.0.x | 3.1.0 up to, not including, 4.0 | 3.10 to 3.14 |

These are the versions the package lets you install on. Not every combination is tested. The project's automated tests are set up for these:

| Nautobot | Python | Database |
| --- | --- | --- |
| 3.1.0 | 3.10 | PostgreSQL |
| Latest stable | 3.10 | PostgreSQL |
| Latest stable | 3.14 | PostgreSQL and MySQL |

Check the [latest test results](https://github.com/eric-fetty/nautobot-app-aci-models/actions/workflows/ci.yml) before you upgrade, and try other combinations on a copy first. [Issue #2](https://github.com/eric-fetty/nautobot-app-aci-models/issues/2) tracks wider testing.

## ACI features

- **Model:** create, edit, validate, and export as native JSON.
- **Vendor plan:** included in `apic-plan-v1`, `ndo-plan-v1`, or `nd-plan-v1` exports.

| Feature | Model | Vendor plan |
| --- | --- | --- |
| Tenants, VRFs, bridge domains, subnets, standard EPGs | Yes | APIC |
| Static bindings on physical domains | Yes | APIC |
| Standard contracts with simple TCP or UDP filters | Yes | APIC |
| Fabrics, pods, switches, VLAN pools, domains, AAEPs, policy groups, profiles, and selectors | Yes | Not included. Assumed to exist |
| APIC members, vPC groups, FEX, node links, interface policies | Yes | No. Blocks the plan |
| Micro-EPGs, ESGs, taboo contracts, one-way contracts | Yes | No. Blocks the plan |
| L2Out, L3Out, routing, shared services | Yes | No. Blocks the plan |
| Service graphs, policy-based redirect, FCoE, SR-MPLS | Yes | No. Blocks the plan |
| Multi-Pod and Remote Leaf | Yes | No. Transports and TEP pools block the plan |
| Multi-Site application templates | Yes | NDO and Nexus Dashboard |
| Cloud sites | Record only | No |
| Virtual Pod and Virtual Edge (retired by Cisco) | Record only | No |

To export the supported part of a design that contains a blocking feature, [limit the export](../user/api_guide.md#export-part-of-a-fabric).

## Controller releases

Vendor plans were built and tested with sample data for these releases, not against live controllers:

| Product | Releases |
| --- | --- |
| APIC | 6.1(x), 6.2(x) |
| Nexus Dashboard Orchestrator | 4.4(x) |
| Nexus Dashboard (unified) | 4.2.1 |

You can model fabrics on other releases. Test any vendor plan in a lab before you rely on it.

### Reading from a controller

| Product | Releases | How it was tested |
| --- | --- | --- |
| APIC | 6.0(9d) | Read and populated from a live lab fabric with about 14,000 objects, including 9,000 static bindings |
| APIC | 6.1(x), 6.2(x) | Sample data only |
| NDO, Nexus Dashboard | 4.4(x), 4.2.1 | Simulated responses only. Cannot populate |

The lab fabric had no VMM domains, FEX, ESGs, or OSPF or EIGRP L3Outs, and used password login with a self-signed certificate. Those features, token login, failover between APICs, and private certificate authorities were tested only with sample data. Preview before you rely on them.
