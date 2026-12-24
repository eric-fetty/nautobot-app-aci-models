# Using the App

Each section is a separate task. The examples continue from [Getting Started](app_getting_started.md), which creates the fabric `east`.

## Read the overview dashboard

**Cisco ACI > ACI Overview** summarizes the fabrics you are allowed to see. At the top right, the gear icon opens the settings and the book icon opens this documentation.

![Overview dashboard with two fabrics](../images/overview-populated.png)

| Tile | Meaning |
| --- | --- |
| Fabrics | Fabrics you can view |
| Unmapped Nodes | Switches not linked to a Nautobot device |
| EPGs / Bindings | EPGs, and the ports they are attached to |
| Blocking Findings | Unresolved blocking problems *saved* by a plan or a discovery run |
| Stale Objects | Discovered records that are no longer on the controller |
| Template Drift | Multi-Site template placements that do not match |

!!! warning "Zero blocking findings does not mean zero problems"
    This tile does not include design problems found by the Mapping Checklist, which are worked out when you open that page. In the screenshot, `west` has a blocking problem while the tile shows 0. Always open the checklist.

## Check a fabric for problems

Select **Mapping Checklist** next to the fabric on the overview. The page has two parts.

![Mapping Checklist with one blocking finding](../images/mapping-checklist-findings.png)

- **Optional Nautobot Core Inventory Links:** progress on linking to core records. Unmapped items are not errors.
- **Live Semantic Validation Findings:** problems in designs. Records discovered from a controller are not checked, but a design that reuses one of their VLANs is reported. Here, VLAN 250 is used on a port, but the VLAN pool only allows 100-199.

To fix this example, either add a VLAN block that includes 250, or change the binding to an allowed VLAN. Then reload the page. [Troubleshooting](troubleshooting.md#finding-codes) explains every code.

## Link ACI records to Nautobot inventory

Linking lets people move between a device or VRF and its ACI role. Create the core record first, then edit the ACI record. Records imported from a controller are read-only, so [adopt them](api_guide.md#track-or-adopt-discovered-records) before you link them.

| To link | Edit this ACI record | Set this field |
| --- | --- | --- |
| An APIC controller | Fabric | Controller |
| A leaf or spine switch | Fabric Node | DCIM Device |
| A business tenant | ACI Tenant | Business Tenant |
| A VRF | VRF (Context) | IPAM VRF |
| A VLAN | Static Path Binding | IPAM VLAN |
| A gateway prefix | Gateway Subnet | IPAM Prefix |
| A switch interface | Path Member | DCIM Interface |

The core page then shows a Cisco ACI panel, and the checklist marks the item as mapped:

![Mapping Checklist with most items mapped](../images/mapping-checklist.png)

!!! tip "When two fabrics reuse the same addresses"
    Create a separate Nautobot namespace for each ACI VRF. The checklist suggests the pattern `aci-<fabric>-<tenant>-<context>`, for example `aci-east-shop-blue`.

## Add another network

Use the Design Wizard as in [step 3 of the tutorial](app_getting_started.md#step-3-add-a-network-with-the-design-wizard). To stay in the same tenant, VRF, and application, select **Add another network** on the confirmation page. The wizard fills them in for you.

You can choose several ports. They all get the same VLAN.

### Read the review

| Label | Meaning |
| --- | --- |
| **New** | The record will be created |
| **Change** | A record you already have will be edited. The old and new values are shown |
| **No change** | The record already exists exactly as shown |
| **Blocked** | The record cannot be used or changed, for example because the name is taken in another VRF. The message above the table says why |

The wizard keeps the settings of records you already have. It changes only what you chose: the VLAN, routing when you choose **On ACI**, and any port options you set.

The review also warns about designs that would not work:

- the VLAN is not in the domain's VLAN pool
- another EPG on the same leaf already uses the VLAN
- the VLAN is the fabric's infrastructure VLAN
- the port is not set up to use the domain
- you chose a gateway outside ACI, but the bridge domain is already routed by ACI

Warnings do not stop you from saving, because you may plan to finish the rest later.

### Choose where the gateway is

| Choice | Use it when | Result |
| --- | --- | --- |
| Outside ACI | A router or firewall is the default gateway | Layer 2 bridge domain, no subnet |
| On ACI | ACI should be the default gateway | Routing enabled, plus the gateway addresses you enter, such as `192.0.2.1/24` |

!!! warning "Moving a gateway affects live traffic"
    The app only records your intent. Moving a real gateway into ACI needs its own change plan.

### Work faster in Expert mode

Select **Expert** at the top right of the wizard. Your browser remembers the choice.

![Design Wizard in Expert mode with all fields on one page](../images/wizard-expert.png)

Expert mode shows the same form on one page, without the explanations. It adds APIC class names, and the review shows each record's APIC DN.

These options are open in Expert mode. In Guided mode, open **Use my own object names** or **Port options**.

| Option | Default |
| --- | --- |
| Bridge domain name | `bd-<network name>` |
| EPG name | `epg-<network name>` |
| VLAN tagging | Trunk for a new port assignment. An existing one keeps its setting |
| Deployment timing | Immediate for a new port assignment. An existing one keeps its setting |

To repeat a design from a script, open **Technical details** on the review. It shows the same request for the [REST API](api_guide.md).

## Add an application with contracts

The `application_tiers` recipe creates several EPGs and the contracts between them. It is available through the API.

This example builds web, API, and database tiers. The web tier may reach the API on TCP 8443, and the API may reach the database on TCP 5432. Nothing allows web to reach the database directly.

```mermaid
flowchart LR
    web -- "TCP 8443" --> api -- "TCP 5432" --> db
```

1. Finish [step 2 of the tutorial](app_getting_started.md#step-2-create-the-foundation) using the example file, which creates the ports this recipe needs.
2. Download [application-tiers.json](../examples/application-tiers.json) next to `aci_client.py`.
3. Preview it, then commit it:

    ```shell
    python aci_client.py preview application-tiers.json
    python aci_client.py commit application-tiers.json
    ```

The new attachments appear under **Tenants & Policy > Static Path Bindings**:

![Static Path Bindings list](../images/static-binding-list.png)

The recipe turns on routing for its bridge domains but does not create gateway addresses. Add those under **Tenants & Policy > Gateway Subnets**.

## Trace a port to its network

A workload trace follows one static binding from the port to its domain, EPG, bridge domain, VRF, gateways, and L3Outs.

![Workload trace for VLAN 130 on port 1/8](../images/trace-workload.png)

To open one, go to **Tenants & Policy > Static Path Bindings**, open the binding, and select **Trace workload path**. After you save a network in the Design Wizard, you can also select **Trace the path**.

The trace shows configured relationships. It does not test whether traffic is forwarded.

## See what a contract affects

A contract trace lists who provides and who consumes a contract. Check it before you change one.

![Contract trace showing api as provider and web as consumer](../images/trace-contract.png)

Open a contract under **Tenants & Policy > Contracts** and select **Trace contract**.

**Policy Verdict** is `configured` when the contract has at least one provider and one consumer. Otherwise it is `indeterminate`.

## Export a fabric

| Format | Use it for |
| --- | --- |
| `intent-v1` | Backup, version control, or copying a design to another Nautobot |
| `apic-plan-v1` | Reviewing the APIC objects a fabric design needs |
| `ndo-plan-v1` | Reviewing Multi-Site templates for NDO |
| `nd-plan-v1` | Reviewing Multi-Site templates for Nexus Dashboard |

**From the API:** see [Export and download](api_guide.md#export-and-download).

**From the UI:**

1. Go to **Jobs** and find **ACI: Export Intent or Vendor Plan**. An administrator must [enable it](../admin/install.md#enable-the-jobs) first.
2. Choose a fabric or an orchestrator, and a format. Then run it.
3. Read the result data. If `artifact_id` is empty, the export was blocked and `findings` says why.
4. In the same browser, open `/api/plugins/nautobot-aci-models/artifacts/<artifact_id>/` to get the file.

!!! warning "A blocked export still shows as a successful job"
    The job status means the job ran, not that it produced a file. Check `artifact_id`.

Files stay available for 24 hours. **Drift & Plans > Export Artifacts** lists them:

![Export Artifacts list](../images/artifact-list.png)

### What an APIC plan can contain

An APIC plan covers tenants, VRFs, bridge domains, gateway subnets, application profiles, standard EPGs, physical domain associations, static bindings, simple TCP or UDP filters, and standard contracts.

Every other record in the fabric falls into one of two groups:

| Treatment | Records |
| --- | --- |
| **Left out,** and assumed to exist on APIC already | Fabrics, pods, fabric nodes, access paths and path members, VLAN pools and blocks, domains, AAEPs, policy groups, switch and interface profiles, selectors and their blocks, direct ports |
| **Blocks the whole plan** | Everything else. Common examples are L3Outs, ESGs, APIC members, vPC protection groups, FEX, node links, interface policies, and Multi-Pod transports |

A blocked export reports `UNVERIFIED_FEATURE` and names each record. Most production fabrics contain at least one of these.

To export the supported part, [limit the export to specific records](api_guide.md#export-part-of-a-fabric).

### Export a list to CSV

Open `/plugins/nautobot-aci-models/csv/<name>/`, where `<name>` is the last part of a list page's address, such as `static-bindings`. Cells that a spreadsheet could run as a formula are neutralized. Each file is limited to 5,000 rows. For more, use the REST API.

## Model Multi-Site

Multi-Site joins independent fabrics under an orchestrator. In this app, an orchestrator has *sites*, each site points to one fabric, and *templates* are placed on sites.

```mermaid
flowchart TD
    O[Orchestrator: global] --> E[Site: east] --> EF[Fabric: east]
    O --> W[Site: west] --> WF[Fabric: west]
    O --> S[Schema: commerce] --> T[Template: routing]
    T -- placement --> E
    T -- placement --> W
    E <-- "EVPN site connection" --> W
```

Create the records in this order, using the **Multi-Site** menu or the API:

1. An **orchestrator**. Choose NDO or Nexus Dashboard as the manager.
2. One **site** per fabric.
3. An **orchestrated tenant**, and a **tenant placement** that connects it to the ACI tenant in each fabric. These two have no menu entry. Open `/plugins/nautobot-aci-models/orchestrated-tenants/` and `/plugins/nautobot-aci-models/tenant-placements/`.
4. A **site connection** between each pair of sites, with EVPN routing. Only stretched templates need this.
5. The **schema, template, and placements**. The `place_template` recipe creates all three.

[multi_site.py](../examples/multi_site.py) does all five steps. It needs `aci_client.py` in the same folder, and fabrics `east` and `west` that each have a tenant named `shop`. The result:

![Template Site Placements list with one template on two sites](../images/placement-list.png)

| Template mode | Meaning | EVPN connection needed |
| --- | --- | --- |
| Multi-Fabric (Stretched) | One policy shared across sites | Yes, between every pair of sites |
| Autonomous | The same template deployed separately at each site | No |
| Site-Local | Belongs to one site | No |

## Clean up old data

Plans, exports, old discovery results, and closed findings are removed only when cleanup runs. It is **not** scheduled for you. An administrator can:

- select **Run Retention Cleanup Now** on the [settings page](../admin/install.md#change-settings), or
- enable and schedule the **ACI: Retention Cleanup** job.

Cleanup never deletes fabric designs or core Nautobot records.
