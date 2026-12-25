# Frequently Asked Questions

## General

### Do I need an APIC to use this?

No. You can design and check a fabric with nothing but Nautobot.

### Can it change my fabric?

Only if an administrator [turns that on](../admin/deployments.md), and only for people who have the deploy permission. Every change is reviewed first, confirmed afterwards, and can be undone. Without that setting, the app only reads.

### Does Nautobot need to reach my APIC?

For reading and changing a fabric, yes: Nautobot and its workers need HTTPS access to it. Without a connection you can still design, check, and document fabrics.

### Can it import my existing fabric from APIC?

Yes. See [Populate From an APIC](discovery.md). You add the APIC's address and a discovery source. The app reads the fabric, shows you what it would create, and then creates it, including the fabric record itself. For other sources, write a script that converts your data to an [intent document](api_guide.md#how-documents-work).

### Will importing overwrite what I entered by hand?

No. Records you created stay as they are. If the APIC has different settings, the app reports the difference as a finding. See [Keep it up to date](discovery.md#keep-it-up-to-date).

### Why can't I edit an imported record?

Its tenant follows the APIC, so the next read would undo your edit. Use **New Change** to change it on the fabric, or [put Nautobot in charge](what_changed.md#choose-who-is-in-charge) of the tenant.

### Is it made or supported by Cisco?

No. It is an independent open-source project. Support is through [GitHub issues](https://github.com/eric-fetty/nautobot-app-aci-models/issues).

### Does it work on Nautobot 2.x?

No. It needs Nautobot 3.1 or later. See the [Compatibility Matrix](../admin/compatibility_matrix.md).

## Modeling

### Should I design network-centric or application-centric?

Either, or both in one fabric. *Network-centric* means one EPG per VLAN, which suits a migration. *Application-centric* means EPGs follow application tiers, with contracts between them. Many teams start with the first and move toward the second. The app does not make you choose.

### Can two fabrics use the same tenant names, VLANs, and IP addresses?

Yes. Every record belongs to one fabric, so names never collide. If you link to IPAM, give each fabric's VRFs their own namespace.

### What is the difference between an ACI tenant and a Nautobot tenant?

An ACI tenant is a container for policy on one fabric. A Nautobot tenant records which business unit owns something. You can link them, and one Nautobot tenant can link to many ACI tenants.

### Can I rename a fabric key?

No. The key identifies the fabric and everything in it. You can change the display name at any time, and the key stays as it is.

The key is filled in from the display name when you create the fabric, and you can type another one before you save. The same goes for the keys of orchestrators, sites, and other Multi-Site records.

### Do I have to link thousands of bindings by hand?

No. The [Mapping Checklist](app_use_cases.md#link-aci-records-to-nautobot-inventory) links everything that matches exactly in one step, and asks only about what is unclear. Links are optional, so "No match" is not an error.

## Changes

### Why is there no deploy button?

The change page says why. Usually deploying is turned off, the fabric has no deployment integration, you lack the Deployer permission, or the change contains something the app [cannot deploy](changes.md#what-can-be-deployed).

### What if somebody changes the APIC after I reviewed my change?

If it touches the same objects, the deployment stops and nothing is sent. Select **Compare again** and review the new result.

### Does undo restore everything exactly?

It restores the values that were there before. In our lab tests, a tenant was identical after an undo. It cannot restore connections that devices lost in the meantime, and it is refused if somebody has built on the change since.

### Can I approve my own change?

No, even if you are in the approver group. See [Require approval](../admin/deployments.md#require-approval).

### Can I use my own tools instead?

Yes. The [REST API](api_guide.md) returns the design of a fabric as JSON, and the exact APIC objects of a change. You can also copy the write-up of a change into a ticket.

### Where did review plans and export artifacts go?

They were replaced by changes. Plans you saved are now listed under **Changes**. To get a fabric as JSON, use the [design endpoint](api_guide.md#download-a-design).

## Administration

### Why can't I change the settings?

Everyone who is signed in can read the settings page. Changing it requires a superuser, or permission to change discovery sources. Staff status alone is not enough. See [Change settings](../admin/install.md#change-settings).

### Where are passwords stored?

Not in this app. Discovery uses Nautobot Secrets Groups. Do not put credentials in descriptions, tags, or documents.
