# Frequently Asked Questions

## General

### Do I need an APIC to use this?

No. You can model, check, and export a fabric with nothing but Nautobot.

### Can it change my fabric?

No. The app has no feature that writes to APIC, NDO, or Nexus Dashboard. It produces plans that you review and apply with your own tools.

### Can it import my existing fabric from APIC?

Yes. See [Populate From an APIC](discovery.md). It reads the fabric, shows you what it would create, and then creates it. For other sources, write a script that converts your data to an [intent document](api_guide.md#how-documents-work).

### Will importing overwrite what I entered by hand?

No. Records you created stay as they are. If the APIC has different settings, the app reports the difference as a finding. See [Keep it up to date](discovery.md#keep-it-up-to-date).

### Why can't I edit an imported record?

It belongs to discovery, and the next run would undo your change. [Adopt it](discovery.md#take-over-a-discovered-record) to take it over.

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

No. The key identifies the fabric and everything in it. You can change the display name at any time.

### Why does the checklist say "Unmapped Draft"?

It means the record is not linked to a core Nautobot record, such as a device. Links are optional. This is not an error.

## Plans and exports

### Why can't my colleague commit my plan?

Only the person who created a plan can commit it, because permissions are checked for that person. Your colleague can preview the same input to get their own plan.

### Why did my plan expire?

Plans can be committed for 30 minutes, so you do not apply an old review to changed data. Preview again.

### Does committing a plan ever delete records?

No. Plans create and update. To delete a record, use its page or the API. Nautobot refuses if other records depend on it, so delete the dependents first.

### Can I send the APIC plan straight to my APIC?

Do not do so without review. The plan leaves out objects the app discovered, but it does not check the controller for changes since then, and it has not been tested against your fabric.

## Administration

### Why can't I change the settings?

Everyone who is signed in can read the settings page. Changing it requires a superuser, or permission to change discovery sources. Staff status alone is not enough. See [Change settings](../admin/install.md#change-settings).

### Where are passwords stored?

Not in this app. Discovery uses Nautobot Secrets Groups. Do not put credentials in descriptions, tags, or documents.
