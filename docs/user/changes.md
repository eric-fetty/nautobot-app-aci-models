# Change Your Fabric

A *change* is one reviewed piece of work, such as adding a network, moving a port, or removing an old application. You describe what you want, see exactly what would happen, and then deploy it to the APIC or save it in Nautobot only.

Go to **Cisco ACI > New Change** and pick what you want to do:

![New Change page with four choices](../images/new-change.png)

| Choice | Use it to |
| --- | --- |
| [Add a network](app_use_cases.md#add-another-network) | Put one VLAN on one or more ports, step by step |
| [Add many from a spreadsheet](#add-many-from-a-spreadsheet) | Connect a rack of servers, or create dozens of networks at once |
| [Copy an application](#copy-an-application) | Build the same application on another fabric or in another tenant |
| [Retire an application](#retire-an-application) | Remove an application and everything only it uses |

Scripts can create changes too. See [Automating with the REST API](api_guide.md).

!!! note "No APIC connected, or deploying is turned off?"
    Everything on this page still works, except deploying. You can save the design in Nautobot and [copy the write-up for a ticket](#copy-the-write-up-for-a-ticket). To deploy from Nautobot, an administrator must [turn it on](../admin/deployments.md).

## Review and deploy

Every choice ends on the same page.

![Draft change ready to deploy](../images/change-draft.png)

1. **Read what it affects.** The page names the EPGs, ports, and connected devices the change reaches. It points out effects that are easy to miss, such as a gateway that moves.
2. **Read what is sent.** Nautobot reads the APIC and lists every object it would add, change, or remove, with old and new values. If something stands in the way, the page says what, and there is no deploy button.
3. **Select Deploy now.** If your organization requires approval, the button says **Request approval** instead. To run it during a maintenance window, open **Deploy later** and choose a time.
4. **Refresh the page to see the result.** Most changes take less than a minute.

While deploying, Nautobot:

- checks again that nothing changed on the fabric since you reviewed it, and stops if it did
- sends one request per tenant, which the APIC applies completely or not at all
- reads every object back, and only then updates Nautobot
- waits a few seconds for new faults, and shows them

![Deployed change with every object confirmed](../images/change-deployed.png)

### What the status means

| Status | Is it on the fabric? | What you can do |
| --- | --- | --- |
| **Draft** | No | Compare, deploy, or save. Unused drafts are deleted after 24 hours |
| **Awaiting Approval** | No | Wait, or cancel it |
| **Scheduled** | Not yet | Wait, or cancel it |
| **Deploying** | In progress | Wait |
| **Deployed** | Yes, and confirmed | Undo it |
| **Failed** | No. Nothing was changed | Read the reason, fix it, and compare again |
| **Partly Deployed** | Some of it. The page marks each object | Undo the part that worked |
| **Outcome Unknown** | Contact was lost while sending | Wait a few minutes, then select **Check outcome**. Nautobot reads the fabric to find out |
| **Denied** | No | Request approval again |
| **Canceled** | No | Deploy it again |
| **Saved In Nautobot Only** | No | Nothing more |
| **Undone** | No longer | Nothing more |

Find all of them under **Cisco ACI > Changes**. You always see your own. To see other people's, you need the Viewer profile, and access to the fabric.

### Undo a change

Open the deployed change and select **Undo**. This drafts the reverse change, which you review and deploy like any other. It puts back the values that were there before. If the change removed something, undo restores all of it, including settings this app does not model.

Undo is refused if somebody has built on the change since, for example by adding a contract to an EPG it created. The page names what is in the way.

### Copy the write-up for a ticket

Select **Copy for ticket** at any time. You get the summary, impact, risks, steps, checks, and rollback as text, ready to paste into a change request. To add your ticket number, use **Edit title and reason** first.

![Ticket text with a copy button](../images/change-ticket.png)

### Save in Nautobot only

This records the design without touching the fabric. Use it to plan ahead, or when somebody else configures the APIC. You cannot use it to edit records that [follow the APIC](what_changed.md#choose-who-is-in-charge), because the next read would overwrite them.

## Add many from a spreadsheet

1. Choose the fabric. Then fill in the values that most rows share: the physical domain, tenant, VRF, and application.
2. Copy the cells in Excel and paste them into **Rows**, or choose a CSV file.
3. Select **Check rows**. Every row says what it will do, or what is wrong with it.
4. Fix problems in the table on the page, then select **Check again**.
5. Select **Review as one change**.

![Spreadsheet rows with two problems to fix](../images/bulk-check.png)

| Column | Notes |
| --- | --- |
| `port` | Required. See the next table |
| `network` | Required. The EPG name, with or without `epg-` in front |
| `vlan` | Needed once for a new network. An existing network uses the VLAN it already has |
| `gateway` | For new networks that ACI should route, such as `192.0.2.1/24` |
| `tenant`, `vrf`, `application` | Only for rows that differ from the shared values |
| `tagging` | `trunk` (the default), `access`, or `native` |

A header row is optional if the columns are in this order: port, network, vlan, tenant, vrf, application, gateway, tagging. One change can have up to 1,000 rows.

You can write a port in any of these ways:

| You type | It finds |
| --- | --- |
| `101 1/8`, `101/1/8`, or `leaf-101 eth1/8` | Port 1/8 on leaf 101 |
| `web-vpc` | The vPC or port channel with that name |
| `server12 eno1` | The leaf port that `server12` is cabled to in Nautobot |

## Copy an application

This copies an application profile with its EPGs, bridge domains, gateways, contracts, and filters. The original does not change.

1. Choose the application, and the fabric, tenant, and name for the copy.
2. Fill in what is different in the new place. Matching names are filled in for you. Leave a port blank to skip it, or a gateway blank to leave it out.
3. Select **Review as a change**.

![Mapping the ports, VLANs, and gateways of a copy](../images/copy-mapping.png)

Anything the app cannot deploy, such as an ESG, is listed so that you can add it yourself.

## Retire an application

1. Choose the application, or a single EPG in it.
2. Read the lists. They show what will be removed, what stays because something else uses it, and which devices the APIC still sees on it.
3. Type the name to confirm, and select **Review as a change**.

![Lists of what is removed and what stays](../images/retire.png)

VRFs always stay. Nothing is removed until you deploy the change, and you can undo it afterwards. Retiring needs permission to delete ACI records, which Operators do not have.

## What can be deployed

| Can be deployed | Cannot be deployed |
| --- | --- |
| Tenants, VRFs, bridge domains, gateway subnets | Anything in the tenants `common`, `infra`, and `mgmt` |
| Application profiles, standard EPGs, physical domain links | Micro-EPGs, ESGs, VMM domain links |
| Static port assignments: ports, port channels, vPCs | Access policy, such as switch profiles, VLAN pools, and AAEPs |
| Standard contracts, and filters with TCP or UDP rules | One-way or taboo contracts, and contracts on L3Outs or vzAny |
| | L2Outs, L3Outs, routing, service graphs |
| | Objects that an orchestrator manages. Change those in NDO or Nexus Dashboard |

A change that contains something from the right column is blocked, and the page names the record. You can still save it in Nautobot. Settings the app does not model are never overwritten.
