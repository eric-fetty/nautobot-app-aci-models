# External Interactions

This page describes what the app exchanges with other systems.

| System | Direction | Notes |
| --- | --- | --- |
| Nautobot core (devices, IPAM, tenants) | Links both ways inside Nautobot | Optional |
| Your scripts and pipelines | REST API in both directions | See [Automating with the REST API](api_guide.md) |
| APIC, reading | Configuration, audit log, faults, and active devices | Optional and off by default. See [Populate From an APIC](discovery.md) |
| APIC, writing | Changes that a person reviewed and deployed | Optional and off by default. See [Let People Deploy Changes](../admin/deployments.md) |
| NDO and Nexus Dashboard | Read-only | Optional and off by default. Lists what exists. Tested only with simulated responses |

The app connects to a controller only when somebody:

- runs or schedules a discovery job, or tests a source
- selects **Check now** on the What Changed page
- compares a change with the fabric, or deploys it
- opens the review of an application to retire

Nautobot and its workers need HTTPS access to the controller for this. Everything else, including designing, checking, and saving, works offline.

## Controller access

This section is for security reviewers.

- **Off by default.** Reading and writing are separate settings, and both are off. An administrator must also create a source, and choose a deployment integration for each fabric that may be changed.
- **Separate accounts.** Reading always uses the source's own integration, and writing always uses the deployment integration. Reading sends only `GET` requests, apart from the login and logout.
- **One way to write.** Only the job **ACI: Deploy Change** changes a fabric. It sends the exact objects a person reviewed, checks that person's permissions, and checks approval if you require it.
- **Credentials stay in Nautobot.** A source uses an External Integration with a Secrets Group. The app does not store or log usernames, passwords, or tokens. Attributes that look like secrets are removed from what it reads.
- **HTTPS only.** Certificates are always verified, except when Nautobot itself runs in debug mode and the integration turns verification off. See [Use a private certificate authority](discovery.md#use-a-private-certificate-authority).
- **No surprises in the address.** Redirects are refused, and so are addresses that contain credentials or query strings.
- **Bounded.** Connections time out after 5 seconds and reads after the integration's timeout. A collection stops after 15 minutes. Pages are limited to 16 MiB and 1,000 pages per class. A request that changes something is never sent twice.
- **All or nothing.** A failed or incomplete collection never creates, updates, or marks anything stale.

Give the app its own controller accounts, and do not share them with other tools.

## What a run stores

| Data | Where | Kept for |
| --- | --- | --- |
| Configuration read from the controller | Collection run and its observations | 30 days by default. After 48 hours, one snapshot per day. The newest complete run is always kept |
| What changed, when, and the APIC account that did it | Fabric events | One year |
| Records created by population | The normal ACI models, with authority **Discovered** | Until someone adopts and deletes them |
| Devices, interfaces, addresses, VLANs, and cables | Nautobot's own inventory, only if you [turn it on](discovery.md#fill-in-nautobots-own-inventory) | Until someone deletes them. The app never does |
| Which source manages a record | Discovery field ownerships, and Nautobot object metadata named `Discovered By`, `Managed By Discovery`, and `Last Discovered` | As long as the source manages the record |

Observations and events contain names, addresses, and descriptions from your fabric, and the names of APIC accounts. Limit who can view them as you would the APIC itself.
