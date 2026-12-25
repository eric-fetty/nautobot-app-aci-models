# Using the App

Each section is a separate task. The examples continue from [Getting Started](app_getting_started.md), which creates the fabric `east`. For spreadsheets, copying, retiring, deploying, and undoing, see [Change Your Fabric](changes.md).

## Read the overview dashboard

**Cisco ACI > ACI Overview** summarizes the fabrics you are allowed to see. At the top right, the gear icon opens the settings and the book icon opens this documentation.

![Overview dashboard with two fabrics](../images/overview-populated.png)

| Tile | Meaning |
| --- | --- |
| Fabrics | Fabrics you can view |
| Unmapped Nodes | Switches not linked to a Nautobot device |
| EPGs / Bindings | EPGs, and the ports they are attached to |
| Blocking Findings | Unresolved blocking problems *saved* by a change or a discovery run |
| Stale Objects | Discovered records that are no longer on the controller |
| Template Drift | Multi-Site template placements that do not match |

!!! warning "Zero blocking findings does not mean zero problems"
    This tile does not include design problems found by the Mapping Checklist, which are worked out when you open that page. In the screenshot, `west` has a blocking problem while the tile shows 0. Always open the checklist.

## Find records in a list

Every list links to the records it mentions, both ACI records and core ones such as devices, VRFs, and VLANs. The record's own name or number opens the record itself.

**To narrow a list,** select the funnel icon. For example, to find the ports of one EPG that still have no VLAN record, open **Tenants & Policy > Static Path Bindings** and choose:

1. The fabric. The other pickers then offer only records of that fabric.
2. The tenant, then the EPG.
3. **Has Linked VLAN:** No.

| Filter | How it works |
| --- | --- |
| Related record | Choose one or more |
| Tenant, application, VRF, or L3Out | Also works where the record is only indirectly part of it. The tenant of a static binding is the tenant of its EPG |
| Has ... | Finds records with or without a related record. **Has Linked VLAN** and similar ones are about Nautobot inventory |
| Name or key | Matches the whole name. Use the search box for part of a name |
| (Contains) | Matches part of the text |
| (From) and (Until) | Limits a date, in the time zone of your Nautobot |

Use the **Advanced** tab to exclude values, or to find several numbers at once.

**To add columns,** select the gear icon at the right of the column names. All settings of a record are available except internal ones. Nautobot remembers your choice for each list.

## Check a fabric for problems

Select **Mapping Checklist** next to the fabric on the overview. The page has two parts.

![Mapping Checklist with one blocking finding](../images/mapping-checklist-findings.png)

- **Links to Nautobot objects:** which ACI records are linked to devices, VRFs, and VLANs, and [help to link the rest](#link-aci-records-to-nautobot-inventory). Links are optional, so a missing one is not an error.
- **Live Semantic Validation Findings:** problems in designs. Records discovered from a controller are not checked, but a design that reuses one of their VLANs is reported. Here, VLAN 250 is used on a port, but the VLAN pool only allows 100-199.

To fix this example, either add a VLAN block that includes 250, or change the binding to an allowed VLAN. Then reload the page. [Troubleshooting](troubleshooting.md#finding-codes) explains every code.

## Link ACI records to Nautobot inventory

Linking lets people move between a device or VRF and its ACI role. Once linked, the core page shows a Cisco ACI panel. The Mapping Checklist finds the matching objects for you, so nobody has to link thousands of bindings by hand.

![Mapping Checklist with counts for each kind of link](../images/mapping-checklist.png)

| Column | Meaning |
| --- | --- |
| Linked | Done |
| Ready to link | Exactly one object fits. [The rules](discovery.md#fill-in-nautobots-own-inventory) are the same as in discovery |
| Needs a decision | Several objects could fit, or one looks similar |
| No match | Nautobot has no such object, or something else must be linked first. Open the section to see why |
| Not applicable | Built in to ACI, Layer 2 only, or marked as not needed |

**1. Decide what is unclear.** Sections that need a decision are open. Each candidate has a reason. When two ACI tenants have VRFs with the same names, choose the namespace for one whole tenant. That usually settles the other one too.

**2. Link the rest.** Select **Preview linking all exact matches**, check the numbers, then select **Link these**. Large fabrics run as the job **ACI: Link Fabric To Nautobot Objects**, which an administrator must enable first. You can also run or schedule that job yourself. It starts as a dry run.

**3. Create what is missing, if you want to.** Open **Create what is missing**, choose the kinds of objects, and fill in the namespace, location, or roles they need. You see the result before anything is saved.

**4. Dismiss what you don't need.** Select an item, or **Mark all without a match as not needed**.

Good to know:

- VLANs are matched per ACI tenant. The bindings follow the VLAN group of their tenant, or of their VLAN pool if you link that.
- Records that follow the APIC stay read-only and keep following it. You don't have to take them over.
- Filled links and values are never replaced, and nothing is deleted. Only **Change**, next to a link, replaces that one link.
- You can still link a single record by hand: edit it and choose the Nautobot object, or create that object with the **+** next to the list. This works for records that Nautobot is in charge of.
- Decisions are remembered, and every later discovery run applies them. They are listed under **Saved decisions**. Delete one there to undo it.
- You need permission to change the ACI records and to view the Nautobot objects. Creating an object needs permission to add it, and saving a decision needs permission to add core object aliases.

!!! tip "When two fabrics reuse the same addresses"
    A namespace can hold each network only once. Put the VRFs of each fabric or tenant in a namespace of their own, then choose that namespace for the tenant on the checklist.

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

**Compare with the fabric** opens the change, where you can [deploy it](changes.md#review-and-deploy). The button appears when the fabric is connected to an APIC.

### Choose where the gateway is

| Choice | Use it when | Result |
| --- | --- | --- |
| Outside ACI | A router or firewall is the default gateway | Layer 2 bridge domain, no subnet |
| On ACI | ACI should be the default gateway | Routing enabled, plus the gateway addresses you enter, such as `192.0.2.1/24` |

!!! warning "Moving a gateway affects live traffic"
    If another router still has the same address when you deploy, both answer. Plan the cutover first.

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
3. Draft it, then save it:

    ```shell
    python aci_client.py draft application-tiers.json
    python aci_client.py save application-tiers.json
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

A contract trace lists who provides and who consumes a contract. For the ports and devices behind them, select [What Uses This?](what_changed.md#see-what-uses-something) instead.

![Contract trace showing api as provider and web as consumer](../images/trace-contract.png)

Open a contract under **Tenants & Policy > Contracts** and select **Trace contract**.

**Policy Verdict** is `configured` when the contract has at least one provider and one consumer. Otherwise it is `indeterminate`.

## Export a list to CSV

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

Old snapshots, closed findings, unused drafts, and fabric events older than a year are removed after each collection. If you do not collect on a schedule, an administrator can:

- select **Run Retention Cleanup Now** on the [settings page](../admin/install.md#change-settings), or
- enable and schedule the **ACI: Retention Cleanup** job.

Cleanup never deletes fabric designs, deployed changes, or core Nautobot records.
