# Troubleshooting

Find your symptom below. If the app showed a code in capital letters, go to [Finding codes](#finding-codes) or [API errors](#api-errors).

## Common problems

### The Cisco ACI menu is missing or nearly empty

Your account has no ACI permissions. Ask an administrator to assign a [permission profile](../admin/install.md#give-people-access). Nautobot does not grant any when the app is installed.

### The wizard has nothing to choose from

The Design Wizard offers only records that already exist and that you may view. If a list is empty:

- **The records may not exist yet.** You need a fabric, a physical domain, and at least one access path. See [step 2 of the tutorial](app_getting_started.md#step-2-create-the-foundation).
- **Your account may not be able to view them.** Ask an administrator for the Operator profile.

### The wizard says nothing was saved

The message gives the reason. The most common are:

- **Records changed after the preview.** Someone edited a record in your design. Review it again.
- **The 30 minutes ran out.** Review the design again.

Your entries are kept, so select **Review the design** to continue.

### I cannot open a plan or export

You get `404 Not Found`. Operators can open only the plans and exports they created. To open other people's, you need the Viewer profile as well. Exports and plans are also removed after 24 hours.

### I cannot edit, link, or delete a record

It was discovered from a controller, so it is read-only. [Adopt it](discovery.md#take-over-a-discovered-record) first.

### A job succeeded but there is no file

The export was blocked. Open the job result and read `findings`.

### A job cannot be run

Nautobot installs new jobs disabled. An administrator must [enable it](../admin/install.md#enable-the-jobs). If a job stays pending, check that a Nautobot worker is running.

### The Docs link in Nautobot returns 404

Installing directly from GitHub does not include the built documentation. Read it on GitHub, or build it as described in [Install and Configure](../admin/install.md#install-from-a-local-build).

### Discovery problems

The source page shows the last error, and the job log has the detail.

| Code | Meaning | What to do |
| --- | --- | --- |
| `MISSING_SECRETS` | The integration has no secrets group, or the group has no username and password for HTTP(S) | Check [step 1](discovery.md#step-1-store-the-credentials). The secret types must be **Username** and **Password** |
| `SECRET_PROVIDER_ERROR` | Nautobot could not read a secret | Set the variable, file, or vault entry on the web server *and* every worker, then restart them |
| `UNAUTHORIZED` | The APIC refused the login | Check the account. A login domain other than the default goes in the username, as `apic:<domain>\<user>` |
| `TIMEOUT`, `CONNECTION_ERROR` | The APIC could not be reached, or its certificate was not trusted | Test from the worker, not from your computer. See [Use a private certificate authority](discovery.md#use-a-private-certificate-authority) |
| `TLS_VERIFICATION_REQUIRED` | The integration turns certificate checks off | Turn **Verify SSL** back on and set **CA File Path** |
| `IDENTITY_MISMATCH` | A different cluster answered | Check the address and the source's expected identity |
| `INCOMPLETE_RESULT`, `COUNT_DRIFT` | The configuration changed during the read | Run the job again |
| `DEADLINE_EXCEEDED` | The read took more than 15 minutes | Read fewer datasets, or run it when the APIC is less busy |

**The job says collection is turned off.** An administrator must select **Enable Read-Only Controller Collection** in the settings.

**It works on the host but times out in Docker.** A Docker network on the worker's host may use the same address range as your APIC. Compare `docker network inspect` with the APIC's address, and remove or renumber the network that overlaps.

## Finding codes

A finding has a severity:

| Severity | Meaning |
| --- | --- |
| Error | The input is invalid and was rejected |
| Blocking | Saved, but it blocks a plan commit or a vendor export |
| Warning | Likely to cause trouble. Does not block |
| Advisory / Info | Worth knowing |

### Problems with input

| Code | What it means | What to do |
| --- | --- | --- |
| `INVALID_RECORD` | A field has the wrong type, format, or range, or a recipe argument is missing | Correct the field named in the message |
| `INVALID_PATH` | The access path DN is not in a form APIC uses | Use, for example, `topology/pod-1/paths-101/pathep-[eth1/7]` |
| `MISSING_REFERENCE` | The input refers to a record that does not exist | Create that record first, or add it to the document |
| `DUPLICATE_KEY` | The same record appears twice in a document | Remove one |
| `CYCLE_DETECTED` | Records depend on each other in a loop | Remove one of the dependencies |
| `CROSS_SCOPE` | A record refers to something in another fabric | Use a record from the same fabric |
| `REDACTED_SECRET` | A document contains what looks like a credential | Remove it. Never store secrets in ACI records |

### Problems with permissions and ownership

| Code | What it means | What to do |
| --- | --- | --- |
| `READ_ONLY_AUTHORITY` | You lack permission for this record type, or something else owns the record. The message says which | Ask for the Operator profile, or make the change in the system that owns the record |
| `OWNERSHIP_CONFLICT` | An orchestrator already manages this object | Change it in the orchestrator template |

### Problems with the design

#### NO_DOMAIN_PATH

The EPG, port, and VLAN do not connect. This is the most common design finding. ACI needs every link in this chain:

```mermaid
flowchart LR
    E[EPG] --> D[Domain] --> P[VLAN pool] --> B[Block that includes the VLAN]
    A[Access path] --> G[Policy group] --> X[AAEP] --> D
```

Check them in this order:

1. The EPG is associated with the domain that the static binding uses.
2. A port selector or direct port applies a policy group to that switch port.
3. The policy group has an AAEP, and the AAEP includes the domain.
4. The domain has a VLAN pool.
5. The pool has a static block that includes the VLAN.

The finding message says which step failed.

#### Other design codes

| Code | What it means | What to do |
| --- | --- | --- |
| `VLAN_CONFLICT` | Two EPGs use the same VLAN in a way that conflicts, or a VLAN matches the fabric's infrastructure VLAN | Change one VLAN |
| `PORT_CONFLICT` | Two policy groups apply to one port | Keep one selector or direct port |
| `AMBIGUOUS_DOMAIN` | More than one domain could apply | Choose the domain on the binding |
| `INCOMPLETE_TOPOLOGY` | Something is unfinished, such as a vPC missing a member, or several pods with no inter-pod network | Add the missing record |
| `TEP_OVERLAP` | Two TEP address pools overlap | Use separate ranges |
| `UNENFORCED_CONTEXT` | A VRF allows all traffic without contracts | Confirm that this is intended |
| `SHARED_SERVICE_GAP` | A service shared between VRFs is missing a contract side or a shared subnet flag | Add what the message names |
| `GATEWAY_CUTOVER_REQUIRED` | The change moves a default gateway into ACI | Confirm that a cutover is planned |
| `ACTIVE_WORKLOAD_VLAN_CHANGE` | Container or virtual workloads use this VLAN | Coordinate before changing it |
| `MIGRATION_ADVISORY` | A migration step needs review | Read the message before changing production |
| `VSAN_CONFLICT` | A storage VSAN is outside its pool or conflicts with another | Correct the VSAN |
| `CORE_MISMATCH` | A linked Nautobot record disagrees with the ACI record | Correct one, or change the link |

### Problems with Multi-Site

| Code | What it means | What to do |
| --- | --- | --- |
| `UNREACHABLE_SITE` | A stretched template covers sites with no EVPN connection | Add a site connection with EVPN routing |
| `MISSING_PREREQUISITE` | A template depends on another that is not placed on the same site | Place the other template there first |

### Problems with vendor export

| Code | What it means | What to do |
| --- | --- | --- |
| `UNSUPPORTED_PROFILE` | The fabric's release or cluster kind is not set, not recognized, or not supported | Edit the fabric. Set **APIC Release String** in Cisco's format, such as `6.1(1f)`, and **APIC Cluster Kind** to its real value |
| `UNVERIFIED_FEATURE` | The design uses something vendor plans do not cover, such as an L3Out or a vPC group. See [What an APIC plan can contain](app_use_cases.md#what-an-apic-plan-can-contain) | Use `intent-v1`, or [export part of the fabric](api_guide.md#export-part-of-a-fabric) |
| `UNRESOLVED_ALIAS` | A core link in a document is not mapped here | Create a Core Alias, or remove the link |

### Problems with discovery

See [Read what was not imported](discovery.md#read-what-was-not-imported) for the usual fixes.

| Code | What it means |
| --- | --- |
| `NOT_IMPORTED` | Records could not be created. The message gives the reason |
| `UNREGISTERED_NODE` | Configuration names a switch that has not joined the fabric |
| `MISSING_PROTECTION_GROUP` | Ports use a vPC pair that has no protection group |
| `CONFIG_DRIFT` | A record of yours differs from the controller |
| `PARTIAL_SNAPSHOT` | A run did not finish. The last complete result is kept |
| `STALE_OBJECT` | A tracked object was missing from two complete runs |
| `STALE_BASELINE` | The last complete result is too old |
| `UNKNOWN_REMOTE_CLASS` | The controller returned an object type the app does not model |
| `CAPACITY_ADVISORY` | Check the design against Cisco's published scale limits |

## API errors

Rejected requests include a `code` and `message`, or a list of `findings`. Invalid form-style input returns the usual Nautobot field errors.

| Status | Code | Meaning and fix |
| --- | --- | --- |
| `400` | `INVALID_RECORD` | The input is not valid. Read `findings` or `message` |
| `400` | `EXPORT_BLOCKED` | The export has blocking findings. Fix those first |
| `403` | `FORBIDDEN` | You lack permission, or someone else created the plan |
| `403` | `COLLECTION_DISABLED` | Discovery is turned off in settings |
| `404` | `NOT_FOUND` | It does not exist, or you are not allowed to see it |
| `409` | `STALE_REVISION` | Data changed after the preview. Preview again |
| `409` | `PLAN_EXPIRED` | More than 30 minutes have passed. Preview again |
| `409` | `PLAN_BLOCKED` | The plan has blocked operations. Read its findings |
| `409` | `DIGEST_MISMATCH` | The digest is not the one from this plan's preview |
| `409` | `ALREADY_COMMITTED` | The plan was committed earlier. No action needed |
| `409` | `REQUEST_ID_CONFLICT` | You reused a `request_id` with different input. Generate a new one |
| `410` | `PLAN_EXPIRED`, `ARTIFACT_EXPIRED` | More than 24 hours have passed. Preview or export again |
| `413` | `PAYLOAD_TOO_LARGE` | The request is over 10 MiB. Split it |

## Get more help

If this page does not solve it, open a [GitHub issue](https://github.com/eric-fetty/nautobot-app-aci-models/issues) with:

- the app, Nautobot, and Python versions,
- the code and message,
- the smallest document or steps that show the problem.

Replace real hostnames, addresses, and tenant names first. Never include tokens or passwords.
