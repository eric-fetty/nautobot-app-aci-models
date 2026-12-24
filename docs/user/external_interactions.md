# External Interactions

This page describes what the app exchanges with other systems.

| System | Direction | Notes |
| --- | --- | --- |
| Nautobot core (devices, IPAM, tenants) | Links both ways inside Nautobot | Optional |
| Your scripts and pipelines | REST API in, JSON files out | See [Automating with the REST API](api_guide.md) |
| APIC | Read-only | Optional and off by default. See [Populate From an APIC](discovery.md) |
| NDO and Nexus Dashboard | Read-only | Optional and off by default. Lists what exists. Tested only with simulated responses |
| Any controller | Configuration changes | Never. The app has no such feature |

Installing, modeling, validating, and exporting make no outside connections. The app connects to a controller only when someone runs or schedules a discovery job, or calls a discovery API endpoint.

## Controller access

This section is for security reviewers.

- **Off by default.** An administrator must turn on collection in settings, enable the jobs, and create a source.
- **Read-only.** The app logs in, reads configuration classes, and logs out. It sends only `GET` requests, apart from the login and logout.
- **Credentials stay in Nautobot.** A source uses an External Integration with a Secrets Group. The app does not store or log usernames, passwords, or tokens. Attributes that look like secrets are removed from what it reads.
- **HTTPS only.** Certificates are always verified, except when Nautobot itself runs in debug mode and the integration turns verification off. See [Use a private certificate authority](discovery.md#use-a-private-certificate-authority).
- **No surprises in the address.** Redirects are refused, and so are addresses that contain credentials or query strings.
- **Bounded.** Connections time out after 5 seconds and reads after the integration's timeout. A collection stops after 15 minutes. Pages are limited to 16 MiB and 1,000 pages per class.
- **All or nothing.** A failed or incomplete collection never creates, updates, or marks anything stale.

Give the app its own controller account with read-only access, and do not share it with other tools.

## What a run stores

| Data | Where | Kept for |
| --- | --- | --- |
| Configuration read from the controller | Collection run and its observations | Until cleanup, 30 days by default. The newest complete run is always kept |
| Records created by population | The normal ACI models, with authority **Discovered** | Until someone adopts and deletes them |
| Which source manages a record | Discovery field ownerships, and Nautobot object metadata named `Discovered By`, `Managed By Discovery`, and `Last Discovered` | As long as the source manages the record |

Observations contain names, addresses, and descriptions from your fabric. Limit who can view them as you would the APIC itself.
