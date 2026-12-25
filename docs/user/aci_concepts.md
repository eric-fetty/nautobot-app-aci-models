# ACI Concepts and Glossary

This page explains the ACI ideas you need to use the app. It is not a full ACI course. If you already work with ACI, skip to [Names that differ from APIC](#names-that-differ-from-apic).

## The big picture

In a traditional network, you configure each switch. In ACI, you describe the network once on a controller called **APIC**, and it configures the switches. A set of switches managed by one APIC cluster is a **fabric**.

ACI separates two questions:

- **What is physically connected?** Switches, ports, and the VLANs allowed on them. ACI calls this *access policy*.
- **Who may talk to whom?** Applications, networks, and security rules. ACI calls this *tenant policy*.

A server works only when both halves meet at the same port and VLAN.

```mermaid
flowchart TD
    subgraph tenant [Tenant policy: who may talk]
        V[VRF] --- B[Bridge domain] --- E[EPG]
    end
    subgraph access [Access policy: what is connected]
        P[Switch port] --- G[Policy group] --- A[AAEP] --- D[Domain] --- L[VLAN pool]
    end
    E -- "static binding with a VLAN" --> P
    E -- "must use this domain" --> D
```

## Tenant policy

Read this list from the outside in. Each item lives inside the one before it, except where noted.

| Term | What it is | Closest traditional equivalent |
| --- | --- | --- |
| **Tenant** | A container for one team's or customer's networks and policy | Administrative boundary |
| **VRF** | A separate routing table. Called a *context* in APIC's object model and in this app's API | VRF |
| **Bridge domain (BD)** | A Layer 2 segment. Belongs to one VRF | VLAN, without the VLAN number |
| **Subnet** | A gateway address on a bridge domain | SVI address |
| **Application profile** | A folder that groups related EPGs | None |
| **Endpoint group (EPG)** | A set of servers treated the same way. Sits in an application profile and uses one bridge domain | Port group or security zone |
| **Contract** | The traffic allowed between EPGs. One side *provides* it, and the other *consumes* it | Access list |
| **Endpoint security group (ESG)** | A security group that can span bridge domains in one VRF | Security group |
| **L3Out** | A routed connection to networks outside the fabric | Routed uplink |

!!! tip "Which way does a contract point?"
    The server that offers the service is the provider. If web servers call an API, the API **provides** the contract and the web tier **consumes** it.

## Access policy

These records answer "may this VLAN be used on this port?"

| Term | What it is |
| --- | --- |
| **VLAN pool** | A list of VLAN ranges. *Static* pools are for VLANs you assign by hand |
| **Domain** | Ties a VLAN pool to a type of connection, such as physical servers |
| **AAEP** | Attachable Access Entity Profile. Lists the domains allowed on a group of ports |
| **Policy group** | Port settings, plus a link to one AAEP |
| **Port selector / direct port** | Two ways to apply a policy group to a switch port |
| **Access path** | One attachment point: a port, port channel, or vPC |
| **Static binding** | Puts an EPG on an access path with a specific VLAN |

If any link in this chain is missing, the app reports [`NO_DOMAIN_PATH`](troubleshooting.md#no_domain_path).

## Physical layout

| Term | What it is |
| --- | --- |
| **Leaf** | A switch that servers and routers plug into |
| **Spine** | A switch that connects leaves to each other |
| **Pod** | A group of leaves and spines. Small fabrics have one |
| **Multi-Pod** | Several pods, one APIC cluster, joined by an inter-pod network (IPN) |
| **Multi-Site** | Several independent fabrics coordinated by an orchestrator, joined by an inter-site network (ISN) |
| **NDO / Nexus Dashboard** | Cisco products that orchestrate Multi-Site policy |
| **TEP** | Tunnel endpoint. An address the fabric uses internally |
| **vPC** | One logical link from a server to two leaves |
| **FEX** | A fabric extender: remote ports attached to a leaf |
| **DN** | Distinguished name. APIC's unique path for an object |

An access path DN looks like this:

```text
topology/pod-1/paths-101/pathep-[eth1/7]
         pod 1      leaf 101      port 1/7
```

## Terms this app adds

| Term | Meaning |
| --- | --- |
| **Intent** | What you want the fabric to look like, as recorded in Nautobot |
| **Fabric key** | A short, permanent name such as `east`. It is made from the display name, and cannot be changed later |
| **Intent document** | A JSON file that describes a fabric. The format is called `nautobot-aci/intent/v1` |
| **Recipe** | A shortcut that expands a few inputs into many records |
| **Change** | One reviewed piece of work, from draft to deployed. See [Change Your Fabric](changes.md) |
| **Deploy** | Send a change to the APIC. **Save** only records it in Nautobot |
| **Digest** | A SHA-256 fingerprint of a change. It proves that what is saved or sent is what you reviewed |
| **Follow the APIC / Nautobot is in charge** | Who wins when somebody changes the APIC by hand. See [Choose who is in charge](what_changed.md#choose-who-is-in-charge) |
| **Finding** | A problem or notice reported by the app. See [Troubleshooting](troubleshooting.md) |
| **Authority** | Who owns a record. See below |

**Authority values:** `local` records are yours to edit. `discovered` records follow the APIC. A change can edit them, but only by deploying to the fabric. `orchestrated` and `system` records belong to an orchestrator or to ACI itself, and cannot be changed here.

## Names that differ from APIC

| In this app | APIC class | Note |
| --- | --- | --- |
| VRF (Context) | `fvCtx` | The API calls it `Context` and uses `/contexts/` |
| Endpoint Group | `fvAEPg` | |
| Bridge Domain | `fvBD` | |
| Static Path Binding | `fvRsPathAtt` | |
| AAEP | `infraAttEntityP` | |
| ACI Tenant | `fvTenant` | Separate from a Nautobot *Tenant*, which records business ownership. You can link the two |

The [data model reference](../dev/aci-model.md) lists every model and its rules.
