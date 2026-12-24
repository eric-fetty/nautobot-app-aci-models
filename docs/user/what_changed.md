# See What Changed

**Cisco ACI > What Changed** answers the first question of every outage: what changed, when, and who did it?

![What Changed page listing recent changes](../images/what-changed.png)

Each line is one thing that happened on the fabric, in plain words. Changes deployed from Nautobot link to the change. Everything else shows the APIC account that made it.

- Narrow it down by time, tenant, person, or action, or search for a VLAN, port, or name.
- Open **Details** to see every old and new value.
- The pages of tenants, applications, EPGs, bridge domains, VRFs, contracts, and filters show their own recent changes.

## Where the information comes from

| Source | Tells you | When |
| --- | --- | --- |
| The APIC audit log | What, when, and who | Each time the fabric is read, or when somebody selects **Check now** |
| Comparing two reads | What, but not who. Shown as "or shortly before" | Each full read, for anything the audit log missed |

You need a [discovery source](discovery.md) for the fabric. Give it a schedule so that the history has no gaps, because the APIC keeps only a limited number of audit records. The first read goes back up to 30 days. Nautobot keeps events for a year.

If the app cannot read the audit log, the page says so. Check that the APIC account may read it.

## Put a change back

Select **Put it back** next to a change. The app drafts the reverse of just that one change, and you [review and deploy it](changes.md#review-and-deploy) like any other.

The button is missing when:

- the change was deployed from Nautobot. Open it and use [Undo](changes.md#undo-a-change) instead.
- the app [cannot deploy](changes.md#what-can-be-deployed) that kind of object, or does not model that setting.

A removed object can be restored only if Nautobot had read it before it was removed.

## Choose who is in charge

Each ACI tenant has one of two settings. Open the tenant and select **Who Is In Charge**.

![Choice between following the APIC and Nautobot in charge](../images/tenant-control.png)

| Setting | When somebody changes the APIC by hand |
| --- | --- |
| **Follow the APIC** | Nautobot updates itself the next time it populates from the fabric. Imported tenants start this way |
| **Nautobot is in charge** | Nautobot keeps your design, and lists the difference at the top of **What Changed** |

You can deploy changes to a tenant either way.

For each difference in a tenant where Nautobot is in charge, you can:

- **Accept it.** The design in Nautobot changes to match the fabric. The fabric is not touched.
- **Put it back.** The fabric changes to match the design in Nautobot.

![A difference between the design and the APIC](../images/drift.png)

Both draft a change for you to review first.

!!! tip "Where to begin"
    Leave a tenant on **Follow the APIC** while people still configure it by hand. Switch it over once its changes go through Nautobot.

## See what uses something

Before you touch a shared object, open it and select **What Uses This?** It lists the EPGs, ports, and connected devices that rely on it. The button is on tenants, applications, EPGs, bridge domains, VRFs, contracts, filters, domains, and VLAN pools.

![What uses a bridge domain](../images/impact.png)

Connected devices come from the cables recorded in Nautobot. The list shows what is configured, not live traffic.
