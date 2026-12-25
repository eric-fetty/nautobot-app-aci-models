# Troubleshooting

Find your symptom below. If the app showed a code in capital letters, go to [Finding codes](#finding-codes) or [API errors](#api-errors).

## Common problems

### The Cisco ACI menu is missing or nearly empty

Your account has no ACI permissions. Ask an administrator to assign a [permission profile](../admin/install.md#give-people-access). Nautobot does not grant any when the app is installed.

### The wizard has nothing to choose from

The Design Wizard offers only records that already exist and that you may view. If a list is empty:

- **The records may not exist yet.** You need a fabric, a physical domain, and at least one access path. See [step 2 of the tutorial](app_getting_started.md#step-2-create-the-foundation). With a fabric chosen, you can also create the domain and paths with the **+** next to each list.
- **Your account may not be able to view them.** Ask an administrator for the Operator profile.

### The wizard says nothing was saved or sent

The message gives the reason. Usually somebody edited a record in your design after you reviewed it. Your entries are kept, so select **Review the design** to continue.

### There is no deploy button

The change page says why. See [Why is there no deploy button?](faq.md#why-is-there-no-deploy-button)

### A deployment failed

Nothing was changed. The page shows the reason in the APIC's own words. Common ones:

| The page says | What to do |
| --- | --- |
| The fabric changed after review | Somebody edited the same objects, or something inside an object you are removing. Select **Compare again** and check the new result |
| The APIC refused it: ... | Correct what the message names, then compare again |
| ... isn't on the APIC. If Nautobot still lists it, read the fabric again | Nautobot is out of date. Run the populate job, then draft the change again |
| ... already exists on the APIC with different settings | Read the fabric again, so that the change edits the object instead of adding it |

If the page says **Outcome Unknown**, contact was lost while sending. Wait a few minutes, then select **Check outcome**. An APIC that is busy can still finish the request, so the app does not call it failed before five minutes have passed.

### A deployment worked, but the APIC raised a fault

The change page lists faults that appeared right after the change. The most common is `F0467` with "Invalid Path Configuration". It means the port is not allowed to use the domain. Check the port's policy group and AAEP, as in [NO_DOMAIN_PATH](#no_domain_path).

### A deployment stays on Deploying

Its worker may have been stopped. After 25 minutes, the page offers **Check outcome**, which reads the fabric and settles it. Until then, other deployments to the same fabric wait.

### A deployment stays on Scheduled

The job has not started. Check that a Nautobot worker is running. For a deployment with a start time, or one that was approved, check that the Nautobot scheduler (Celery Beat) is running too.

### I cannot open a change

You get `404 Not Found`. You can open the changes you created. To open other people's, you need the Viewer profile as well. Unused drafts are deleted after 24 hours.

### I cannot edit, link, or delete a record

It follows a controller, so it is read-only in the forms. Use [New Change](changes.md), or [take it over](discovery.md#take-over-a-discovered-record) first.

The same applies to bulk actions. Lists that hold only read-only records have no **Edit Selected** or **Delete Selected** button. If you select a mix for bulk edit, the read-only records are left out, and a message says how many.

### What Changed does not say who did it

The change was found by comparing two reads, not in the audit log. Either the audit log no longer had it, or the APIC account may not read it. Collect more often, and check the message on the page.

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
| `UNAUTHORIZED` | The APIC refused the login, both in its default login domain and as a local account | Check the username and password. For any other login domain, put it in the username, as `apic:<domain>\<user>` |
| `TIMEOUT`, `CONNECTION_ERROR` | The APIC could not be reached, or its certificate was not trusted | Test from the worker, not from your computer. See [Use a private certificate authority](discovery.md#use-a-private-certificate-authority) |
| `TLS_VERIFICATION_REQUIRED` | The integration turns certificate checks off | Turn **Verify SSL** back on and set **CA File Path** |
| `IDENTITY_MISMATCH` | A different cluster answered | Check the address. If the cluster was replaced or renamed on purpose, clear the source's expected identity |
| `FABRIC_AMBIGUOUS` | More than one fabric in Nautobot could be this APIC's | Edit the source and choose the fabric. The job log names them |
| `FABRIC_IN_USE` | The matching fabric already has a discovery source | Use that source. If this is another fabric with the same name, add a fabric by hand and choose it on the source |
| `FABRIC_MISMATCH` | A fabric has this APIC's name, but another fabric ID or controller | Edit the source and choose the right fabric, or correct the fabric |
| `FABRIC_FORBIDDEN` | You may not add or view this APIC's fabric | Ask an administrator to run the job once, or to choose the fabric on the source |
| `FABRIC_UNKNOWN`, `FABRIC_INVALID` | The APIC's fabric domain name is missing or cannot be used | Add a fabric by hand and choose it on the source |
| `INCOMPLETE_RESULT`, `COUNT_DRIFT` | The configuration changed during the read | Run the job again |
| `DEADLINE_EXCEEDED` | The read took more than 15 minutes | Read fewer datasets, or run it when the APIC is less busy |

**The job says collection is turned off.** An administrator must select **Enable Read-Only Controller Collection** in the settings.

**It works on the host but times out in Docker.** A Docker network on the worker's host may use the same address range as your APIC. Compare `docker network inspect` with the APIC's address, and remove or renumber the network that overlaps.

## Finding codes

A finding has a severity:

| Severity | Meaning |
| --- | --- |
| Error | The input is invalid and was rejected |
| Blocking | The change cannot be saved or deployed, or the design would not work |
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

### Problems with releases and links

| Code | What it means | What to do |
| --- | --- | --- |
| `UNSUPPORTED_PROFILE` | The fabric's release or cluster kind is not recognized or not supported | Edit the fabric. Set **APIC Release String** in Cisco's format, such as `6.1(1f)`, and **APIC Cluster Kind** to its real value |
| `UNVERIFIED_FEATURE` | The design uses a combination that was not tested, such as an unusual mix of L3Out protocols | Keep it as documentation, or test it in a lab |
| `UNRESOLVED_ALIAS` | A core link in a document is not mapped here | Create a Core Alias, or remove the link |

### Problems with discovery

See [Read what was not imported](discovery.md#read-what-was-not-imported) for the usual fixes.

| Code | What it means |
| --- | --- |
| `NOT_IMPORTED` | Records could not be created. The message gives the reason |
| `UNREGISTERED_NODE` | Configuration names a switch that has not joined the fabric |
| `INCOMPLETE_ON_CONTROLLER` | Records were created, but the APIC lacks something they refer to. The message says what |
| `UNSUPPORTED_CLASS` | The APIC release does not have some of the data that the app can read |
| `CORE_NOT_LINKED` | A Nautobot object, such as a device or VLAN, could not be linked or created. The message gives the reason |
| `MISSING_PROTECTION_GROUP` | Ports use a vPC pair that has no protection group. They show both leaves instead |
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
| `403` | `FORBIDDEN` | You lack a permission. The message says which |
| `403` | `COLLECTION_DISABLED` | Discovery is turned off in settings |
| `404` | `NOT_FOUND` | It does not exist, or you are not allowed to see it |
| `403`, `409` | `FABRIC_FORBIDDEN`, `FABRIC_IN_USE`, and other `FABRIC_` codes | A discovery source could not be given a fabric. See [Discovery problems](#discovery-problems) |
| `409` | `STALE_REVISION` | Records changed after you drafted the change. Draft it again |
| `409` | `DIGEST_MISMATCH` | The digest is not the one from the latest review. Read the change again |
| `409` | `CHANGE_BLOCKED` | The change has blockers. Read `blockers` and `findings` |
| `409` | `DEPLOY_REQUIRED` | The change edits records that follow the APIC, so it must be deployed instead of saved |
| `409` | `NOT_CONNECTED` | The fabric has no active APIC source |
| `409` | `NOTHING_TO_DO` | The fabric already matches |
| `409` | `ALREADY_SAVED`, `ALREADY_USED`, `ALREADY_UNDONE` | The change was used earlier. No action needed |
| `409` | `FABRIC_BUSY` | Another deployment to this fabric is running. Try again when it ends |
| `409` | `APPROVAL_NOT_CONFIGURED`, `JOB_DISABLED` | An administrator must fix the [deployment settings](../admin/deployments.md) |
| `409` | `REQUEST_ID_CONFLICT` | You reused a `request_id` with different input. Generate a new one |
| `413` | `PAYLOAD_TOO_LARGE` | The request is over 10 MiB. Split it |
| `502` | `TIMEOUT`, `CONNECTION_ERROR`, and others | The controller could not be read. See [Discovery problems](#discovery-problems) |

## Get more help

If this page does not solve it, open a [GitHub issue](https://github.com/eric-fetty/nautobot-app-aci-models/issues) with:

- the app, Nautobot, and Python versions,
- the code and message,
- the smallest document or steps that show the problem.

Replace real hostnames, addresses, and tenant names first. Never include tokens or passwords.
