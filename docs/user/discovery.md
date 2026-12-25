# Populate From an APIC

If your fabric already exists, you do not have to type it in. The app can read an APIC and create the matching records: switches, ports, VLAN pools, tenants, EPGs, contracts, L3Outs, and more.

- **It only reads.** The app logs in, reads configuration, and logs out. Changing the fabric is a [separate feature](changes.md) with its own account, and it is off by default.
- **It previews first.** The job starts in dry-run mode and tells you what it would create.
- **It leaves your work alone.** Records you made yourself are never changed. Differences are reported instead.
- **It never deletes.** Objects that disappear from the APIC are marked stale.
- **It leaves your inventory alone.** ACI records are linked to devices, VRFs, and VLANs that match exactly, but those objects are not changed. New ones are created only if you [ask for them](#fill-in-nautobots-own-inventory).

This works for APIC. The app can also read NDO and Nexus Dashboard, but it only lists what it found. It cannot compare their settings or populate from them.

## What you need

| You need | Notes |
| --- | --- |
| An APIC account | Read-only access to all security domains is enough. Do not share it with other tools |
| Network access | Nautobot *and its workers* must reach the APIC on HTTPS |
| A trusted certificate | See [Use a private certificate authority](#use-a-private-certificate-authority) |
| Nautobot permissions | Administrator permissions in this app, plus permission to run jobs and to add secrets and external integrations |

## Step 1: Store the credentials

Nautobot keeps the username and password in **Secrets**. The app never stores or logs them.

1. Go to **Secrets > Secrets** and add two secrets, one for the username and one for the password. Choose the provider your organization uses. This example reads environment variables named `APIC_USERNAME` and `APIC_PASSWORD`, which must be set for the Nautobot web server and every worker.
2. Go to **Secrets > Secrets Groups** and add a group with both secrets:

    | Access type | Secret type | Secret |
    | --- | --- | --- |
    | HTTP(S) | Username | your username secret |
    | HTTP(S) | Password | your password secret |

    ![Secrets group with an HTTP(S) username and password](../images/discovery-secrets-group.png)

!!! note "Local accounts when the APIC uses TACACS+, RADIUS, or LDAP"
    The app tries the username in the APIC's default login domain first. If the APIC answers 401, the app tries it once more as a local account. It uses the login domain named `local`, in any capitalization, or the built-in `fallback` domain if there is none.

    The first try can show up as a failed login on your authentication server each time the app connects. To avoid that, or if your local domain has another name, store the username as `apic:<domain>\<user>`. The app then uses only that domain. The APIC's login page lists the domain names.

## Step 2: Add the APIC address

Go to **Extensibility > External Integrations** and add one:

| Field | Value |
| --- | --- |
| Name | A name you will recognize, such as `North APIC` |
| Remote URL | `https://` and the APIC's name, such as `https://apic1.example.com`. Do not add a path |
| Verify SSL | Leave selected |
| Secrets Group | The group from step 1 |

![External integration for an APIC](../images/discovery-integration.png)

If the cluster has more than one APIC, add an integration for each. The app tries the others when the first cannot be reached.

## Step 3: Turn on collection and enable the jobs

Both are off until an administrator turns them on.

1. Go to **Cisco ACI > ACI Settings**, select **Enable Read-Only Controller Collection**, and save.
2. Go to **Jobs** and enable these:

    | Job | What it does |
    | --- | --- |
    | ACI: Test Read-Only Discovery Source | Logs in and reads the version |
    | ACI: Populate Fabric From Controller | Reads the APIC and creates or refreshes records |
    | ACI: Collect Read-Only Controller Snapshot | Reads and compares. Needed for schedules |

## Step 4: Add a discovery source

A discovery source connects one fabric to one APIC cluster. You do not have to add the fabric first: the APIC says what its fabric is called, and the [first connection](#where-the-fabric-comes-from) creates it.

Go to **Cisco ACI > Discovery Sources** and add a source:

| Field | Value |
| --- | --- |
| Source Name | For example, `North APIC` |
| Root Kind | `Fabric` |
| Fabric | Leave blank. Choose one only if you already [designed this fabric](app_getting_started.md) under another name |
| Adapter Profile | The APIC release, such as `Cisco APIC 6.0(x)` |
| Primary External Integration | The integration from step 2 |
| HA Peer Integrations | Integrations for the other APICs, if you added any |
| Expected Cluster / Controller Identity | Leave blank. The first connection fills in the APIC's fabric domain name, and later runs stop if a different cluster answers |
| Datasets | Leave empty to read everything population needs |

The source page lists anything still missing. When every step is done, the list goes away.

![New discovery source without a fabric, waiting for its first connection](../images/discovery-source-setup.png)

## Step 5: Test the connection

Select **Test Connection**, then **Run Job Now**. The job log should say that the source was verified, and show the APIC version. The first test also finds or creates the fabric, and links it to the source. Nothing else is imported.

If it fails, see [Troubleshooting](troubleshooting.md#discovery-problems).

### Where the fabric comes from

The first connection settles the fabric, whether you test, compare, or populate. The app looks for a fabric that is linked to the same Nautobot controller, or whose key or display name is the APIC's fabric domain name.

| In Nautobot | What happens |
| --- | --- |
| No such fabric | A new one is created. Its display name is the fabric domain name, its key is made from that name, and its status is **Active**. Release and fabric ID come from the APIC |
| Exactly one, without a discovery source | The source uses it. Nothing that you entered is changed |
| More than one, one that another source reads, or one with a different fabric ID or controller | The run stops and says which. Edit the source and choose the fabric yourself |

Population then fills in the infrastructure VLAN and AS number, and any other blank value of the fabric. It never changes a value that you entered.

Creating a fabric needs permission to add and view it. The run uses the permissions of the person who started it, or who saved the schedule.

If exactly one Nautobot controller uses the source's external integrations, the fabric is linked to it, unless either already has another link.

!!! note "Two fabrics with the same name"
    APIC suggests the same fabric name to everyone during its setup, so two of your fabrics can share it. The second source then stops with `FABRIC_IN_USE`. Add a fabric with its own key under **Cisco ACI > Fabrics**, and choose it on the second source.

## Step 6: Preview

1. On the source page, select **Populate Fabric**.
2. Leave **Dry Run** selected. To start small, enter one or two tenant names. Tenant `common` is always included because others refer to it.
3. Select **Run Job Now**.

![Populate job form with Dry Run selected](../images/discovery-populate-form.png)

The job log lists how many records of each type would be created, and a warning for anything that cannot be imported. The preview makes every change and then undoes it, so the numbers are exact as long as the APIC does not change in between. It takes about as long as the real run.

A preview never adds a fabric. If you skip step 5, the log says which fabric a real run would create or use, and nothing is kept, not even the collection run.

![Job result of a preview](../images/discovery-preview-result.png)

## Step 7: Populate

Run the job again with **Dry Run** cleared. Large fabrics take several minutes. In testing, a fabric with about 14,000 APIC objects took 8 minutes the first time and under 2 minutes after that.

Open the source page and select the newest run. It shows what was compared, what was created, and what was not imported. Every number links to the records behind it.

![Collection run with populated record counts](../images/discovery-run.png)

The new records have the authority **Discovered**, which means they follow the APIC. You can view and trace them, and [change them on the fabric](changes.md). To edit them only in Nautobot, [take them over](#take-over-a-discovered-record) first. Linking them to devices, VRFs, and VLANs works without that: see the [Mapping Checklist](app_use_cases.md#link-aci-records-to-nautobot-inventory).

The same run also starts the history on the [What Changed](what_changed.md) page.

![Fabric nodes created from the APIC](../images/discovery-nodes.png)

## Read what was not imported

A real fabric often contains leftovers and mistakes. When a record cannot be created, the app says why, once per cause, and counts everything that depended on it.

![Findings from a population run](../images/discovery-findings.png)

| Finding | Meaning | What to do |
| --- | --- | --- |
| `NOT_IMPORTED` | The object refers to something that does not exist, such as a deleted domain, breaks a rule, or needs a permission you don't have | Correct it in APIC, then populate again |
| `INCOMPLETE_ON_CONTROLLER` | The object was imported, but the APIC itself lacks something. Examples are a bridge domain whose VRF was deleted, and two untagged EPGs on one port | Correct it in APIC. It normally has a fault there too |
| `MISSING_PROTECTION_GROUP` | Ports use a vPC pair, but APIC has no vPC protection group for those two leaves. The ports were imported, and show both leaves | Create the group in APIC. If you cannot, add it under **Cisco ACI > vPC Protection Groups** with an unused group ID, then populate again |
| `UNREGISTERED_NODE` | Configuration names a switch that has not joined the fabric. A placeholder named `node-<ID>` was created so its bindings are not lost | Nothing, if the switch is planned. Its real name and serial number replace the placeholder after it joins |
| `UNSUPPORTED_CLASS` | This APIC release does not have some of the data that the app can read | Nothing |
| `CORE_NOT_LINKED` | Several Nautobot objects could fit, or one could not be created. See [Fill in Nautobot's own inventory](#fill-in-nautobots-own-inventory) | The message says what is missing. If it asks you to choose, open the fabric's [Mapping Checklist](app_use_cases.md#link-aci-records-to-nautobot-inventory) |

Findings close by themselves when a later run no longer sees the problem.

!!! note "Bindings without a domain"
    APIC does not say which domain supplies a static binding's VLAN. The app works it out from the domains on the EPG, their VLAN pools, and the port's AAEP. If nothing fits, the binding is imported with an empty **Resolving Domain**. In APIC, that EPG normally has a fault too.

## Keep it up to date

Run the populate job again whenever you like. Unchanged records are not touched and add nothing to the change log.

To do it automatically, edit the source, choose a **Collection Schedule**, and select **Populate After Collection**. The schedule runs with the permissions of the person who saved it. Hourly works well: snapshots older than 48 hours are thinned to one per day, so they stay small.

What happens to each record depends on who owns it:

| Record in Nautobot | APIC has different settings | Object is gone from APIC |
| --- | --- | --- |
| **Discovered** by this source | Updated to match | Marked stale after two complete runs. Not deleted |
| **Local**, where Nautobot is in charge | Not changed. Listed on [What Changed](what_changed.md#choose-who-is-in-charge) as a difference | Nothing |
| **Orchestrated**, or from another source | Not changed. Reported as a conflict | Nothing |

When somebody removes a setting on the APIC, such as the AAEP of a policy group, it also becomes blank in Nautobot.

To compare without updating anything, use **Compare Only**. Leave **Populate After Collection** off, because the comparison job honors it.

## Fill in Nautobot's own inventory

Population connects ACI records to Nautobot's devices, interfaces, VRFs, IP addresses, prefixes, VLANs, and cables. To change that, edit the discovery source and choose **Nautobot Inventory**:

| Setting | What happens |
| --- | --- |
| **Off** | Nothing. You can still link from the [Mapping Checklist](app_use_cases.md#link-aci-records-to-nautobot-inventory) |
| **Link existing objects** | ACI records are linked to objects that already exist, if exactly one fits. Those objects are not changed. This is the default for new sources. Existing sources keep their setting |
| **Link, create and fill in blanks** | Missing objects are also created, and blank fields are filled in |

In both modes, the app never overwrites a value, never deletes, and never guesses. When several objects fit, it asks on the [Mapping Checklist](app_use_cases.md#link-aci-records-to-nautobot-inventory) and remembers the answer:

| Object | How it is matched | What creating it needs |
| --- | --- | --- |
| APIC controller | The same external integration or address, or the devices it runs on | Never created |
| Device | Serial number. Never by name | A role for that kind of node, a location, and a device type with exactly that model name or part number |
| Interface, port channel | Device and name. `Ethernet1/7` and `eth1/7` are the same | The device. Interfaces get the type **Other**, because APIC reports only the speed in use |
| Software version | Release and platform | A platform on the device |
| VRF | A name that only one VRF in Nautobot and one in the fabric has | A namespace chosen for the ACI tenant |
| Business tenant | Name | Created only from the Mapping Checklist |
| Prefix, IP address | Exact address and mask in the namespace of the VRF | A linked VRF, or an **IPAM Namespace** on the source |
| VLAN group | Named after the controller and ACI tenant, such as `east:shop`, or only the tenant, such as `shop`. Without one, named after the fabric and pool, such as `east-servers` | Nothing. New ones are named after the controller, or the fabric if it has none, and the tenant |
| VLAN | VLAN ID in the group of the tenant or pool | Nothing. Only VLANs that ports use are created |
| Cable | Both ends are known interfaces | Neither end has a cable yet |
| Line cards, power supplies, fans, optics | Device and name | **Include Hardware Components** on the source |

Before you choose the third setting, run the job with **Dry Run** selected. The log lists what would be created, and why anything would be left out.

Everything also needs *your* permission on the Nautobot objects. If another discovery tool manages an object, its fields are not filled in.

A link stays until the APIC itself contradicts it. If a switch is replaced, for example, its record moves to the device with the new serial number.

### Decide once

Decisions from the [Mapping Checklist](app_use_cases.md#link-aci-records-to-nautobot-inventory) are stored under **Cisco ACI > Core Aliases**, and every run applies them. Scripts can add them there too:

| Core Model Label | Portable Alias | Local Core Object UUID |
| --- | --- | --- |
| `ipam.vrf` | ACI tenant and VRF, such as `shop/prod` | The VRF's UUID |
| `ipam.namespace` | `tenant:` and the ACI tenant, such as `tenant:shop` | The namespace of all VRFs of that tenant |
| `ipam.vlangroup` | `tenant:shop`, or `pool:servers` for a VLAN pool | The VLAN group's UUID |
| `tenancy.tenant` | ACI tenant, such as `shop` | The tenant's UUID |
| `dcim.device` | `node-` and the node ID, such as `node-101` | The device's UUID |

To say that nothing belongs there, select **Not Needed** and leave the UUID empty.

Addresses go to the namespace of their VRF. The others go to the source's namespace. A namespace can hold each network only once, so if two VRFs use the same network, link at least one of them.

## Take over a discovered record

Discovered records are read-only in the forms, because the next run would undo your edits. There are two ways to take over:

- **A whole tenant.** Open it, select **Who Is In Charge**, and choose **Nautobot is in charge**. See [Choose who is in charge](what_changed.md#choose-who-is-in-charge). You can switch back at any time.
- **Single records outside tenants,** such as switches and ports. Adopt them with the REST API. See [Track or adopt discovered records](api_guide.md#track-or-adopt-discovered-records).

You do not need either one to build on a record. Changes can add networks to discovered tenants and ports.

## What is imported

| Area | Imported |
| --- | --- |
| Fabric | Release, fabric ID, infrastructure VLAN, and AS number. Pods, APIC members, leaf and spine switches with their model and release, links between switches, vPC protection groups, TEP pools |
| Ports | Access paths for ports, port channels, vPCs, and FEX ports. Members of bundles that are up. Ports that are configured or shut down directly |
| Access policy | VLAN pools and blocks, domains, AAEPs and the EPGs bound to them, interface policies, policy groups (also spine and breakout), switch and interface profiles, selectors, port blocks |
| Tenants | Tenants, VRFs with route targets, bridge domains, subnets, application profiles, EPGs, EPG domains, static bindings, DHCP relay policies |
| Policy | Filters, contracts, subjects, taboo and out-of-band contracts, contract interfaces, provided, consumed, intra-EPG, and inherited contracts including vzAny, ESGs with EPG, IP, and tag selectors |
| External | L2Outs, L3Outs, external EPGs and subnets, node and interface profiles, routed interfaces with their OSPF, EIGRP, and BFD policies, addresses, BGP peers, static routes, route maps and where they apply |
| Management | In-band and out-of-band EPGs, management addresses of switches and APICs |
| Fabric policies | NTP, DNS, syslog, firmware, and maintenance policies, and the switches or pods that use them |

Aliases and descriptions are included. So are the VNIDs and policy tags (pcTag) that the APIC generates. Those are for troubleshooting. They are read-only, and never count as a difference.

**Not imported:** spine and FEX profiles, floating SVIs, micro-segmented EPGs, port overrides, L2Out interfaces, service graphs, multicast, VMM controllers, Fibre Channel VSANs, remote leaf locations, Multi-Pod and Multi-Site links, standby APICs, and endpoints. The app reads some of these for comparison and shows them as **Unverified**.

VMM domains, FEX, ESGs, OSPF and EIGRP L3Outs, contract inheritance, DHCP relay, route targets, and the actions of route maps were tested only with sample data. See the [Compatibility Matrix](../admin/compatibility_matrix.md#controller-releases).

## Use a private certificate authority

The app always checks the APIC's certificate. New APICs have a self-signed certificate, which fails that check. Either install a certificate signed by your organization's authority on the APIC, or give Nautobot the authority's certificate:

1. Copy the authority's certificate file to the same path on the Nautobot web server and every worker.
2. Edit the external integration and enter that path in **CA File Path**.

Clearing **Verify SSL** works only when Nautobot runs in debug mode, which is for development. Otherwise the run stops with `TLS_VERIFICATION_REQUIRED`, because the APIC password is sent over this connection.
