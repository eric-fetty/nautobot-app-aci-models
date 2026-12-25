# Getting Started

In this tutorial you model a small fabric named `east`, put a web server's VLAN on a switch port, check the design, and download it. You need no controller, no hardware, and no existing Nautobot data.

**You need:**

- The app [installed](../admin/install.md), and an account that can add and view ACI records. A superuser works. Otherwise you need the Operator [permission profile](../admin/install.md#give-people-access).
- A test Nautobot instance, if you have one. The tutorial creates real records.

**You will build:**

| Layer | Values |
| --- | --- |
| Fabric | `east`, one pod, one leaf switch numbered 101 |
| Port | Ethernet 1/7, allowed to use VLANs 100-199 |
| Network | Tenant `shop`, VRF `blue`, bridge domain `bd-web`, EPG `epg-web`, VLAN 120 |

## Step 1: Open the overview

Go to **Cisco ACI > ACI Overview**. With no fabrics yet, you see the first-run page:

![First-run overview page with four starting options](../images/overview-first-run.png)

If your fabric already runs, choose **Add Discovery Source** and follow [Populate From an APIC](discovery.md) instead. This tutorial designs a fabric by hand.

## Step 2: Create the foundation

The foundation is the physical side: the fabric, a switch, a port, and the VLANs allowed there. The Design Wizard in step 3 offers these records as choices, so create them first.

Choose **one** method. Both lead to the same result for this tutorial.

=== "Use the forms"

    Create these ten records in order. Each menu item has a **+** button. Leave any field not listed at its default.

    Choose the fabric first, because the other lists then show only its records. If a record you need is missing, select **+** next to the list to create it without leaving the form.

    | # | Menu item | Values |
    | --- | --- | --- |
    | 1 | Fabrics & Paths > Fabrics | Display Name `East`, Fabric Key `east` (filled in for you), APIC Release String `6.1(1f)`, APIC Cluster Kind `Physical` |
    | 2 | Fabrics & Paths > Pods | Fabric `east`, Pod ID `1`, Pod Name `Pod 1` |
    | 3 | Fabrics & Paths > Fabric Nodes | Fabric `east`, Pod `Pod 1`, Node ID `101`, Node Name `leaf-101`, Node Role `Leaf` |
    | 4 | Access > VLAN Pools | Fabric `east`, name `pool-static`, allocation `Static` |
    | 5 | Access > VLAN Blocks | Fabric `east`, VLAN pool `pool-static`, First VLAN ID `100`, Last VLAN ID `199` |
    | 6 | Access > Domains | Fabric `east`, Domain Kind `Physical`, name `phys`, VLAN Pool `pool-static` |
    | 7 | Access > AAEPs | Fabric `east`, name `servers`, Domains `phys` |
    | 8 | Access > Policy Groups | Fabric `east`, Policy Group Kind `Access Port`, name `edge`, AAEP `servers` |
    | 9 | Access > Direct Ports | Fabric `east`, Fabric Node `leaf-101`, Port Coordinates `eth1/7`, Policy Group `edge` |
    | 10 | Fabrics & Paths > Access Paths | Fabric `east`, Pod `Pod 1`, Path Kind `Physical Port`, Leaf Node `leaf-101`, Module `1`, Port `7` |

    ![Add a new ACI Fabric form filled in for the east fabric](../images/fabric-add-form.png)

=== "Load the example file"

    This is quicker and introduces the API. You need Python 3 with the `requests` package, and a Nautobot API token from your user profile.

    1. Download [east-foundation.json](../examples/east-foundation.json) and [aci_client.py](../examples/aci_client.py) to the same folder.
    2. Set your address and token:

        ```shell
        export NAUTOBOT_URL=https://nautobot.example.com
        export NAUTOBOT_TOKEN=<your API token>
        ```

    3. Draft a change from the file. No records are created yet:

        ```shell
        python aci_client.py draft east-foundation.json
        ```

        ```text
        change 6d510172-8753-4f11-bae8-659b7eb41a37: Adds 1 fabric, 1 interface profile, ...
        counts: {'create': 18, 'update': 0, 'delete': 0, 'noop': 0, 'blocked': 0}
          create  ["Fabric", "east"]
          ...
        ```

    4. Save it:

        ```shell
        python aci_client.py save east-foundation.json
        ```

    The file covers ports 1/7 to 1/10 and uses switch and interface profiles instead of a direct port. Running it again is safe: every record reports `noop`, meaning no change.

## Step 3: Add a network with the Design Wizard

Go to **Cisco ACI > New Change** and choose **Add a network**. The Design Wizard asks for the design in three short steps, then shows you everything before it saves. **Your design**, on the right, fills in as you go.

1. **Where.** Choose the fabric, the domain, and the port:

    | Field | Value |
    | --- | --- |
    | Fabric | `East (east)`, already selected if it is your only fabric |
    | Physical domain | `phys`, already selected if it is the only one |
    | Ports | `Leaf 101 · eth1/7 (Pod 1)` |

    ![Design Wizard step 1 with fabric, domain, and port chosen](../images/wizard-where.png)

2. **Network.** Select **Next**, then name the parts:

    | Field | Value |
    | --- | --- |
    | Tenant | `shop` |
    | VRF | `blue` |
    | Application profile | `store` |
    | Network name | `web` |

    A green **New** label means the wizard will create that record. **Existing** means it will use the one you already have. The bridge domain and EPG are named `bd-web` and `epg-web` for you.

    ![Design Wizard step 2 with names entered and marked as new](../images/wizard-network.png)

3. **VLAN & gateway.** Enter VLAN `120`. The page tells you which VLANs the domain allows. Leave the default gateway **Outside ACI**.

    ![Design Wizard step 3 with VLAN 120 and an outside gateway](../images/wizard-gateway.png)

4. **Review.** Select **Review the design**. You should see seven new records and no warnings. Nothing is saved yet.

    ![Design Wizard review listing seven new records](../images/wizard-review.png)

5. When the list looks right, select **Save to Nautobot**. On a fabric that is connected to an APIC, you can also select **Compare with the fabric** to [deploy it](changes.md#review-and-deploy).

The confirmation page suggests what to do next:

![Design Wizard confirmation with links to check, trace, or add another network](../images/wizard-saved.png)

??? question "The review shows a warning"
    A warning means the design can be saved but would not work yet. Each one says what is wrong and how to fix it. In this example, VLAN 250 is not in the domain's VLAN pool:

    ![Design Wizard review warning that VLAN 250 is not in the pool](../images/wizard-warning.png)

    Select **Change the design** to fix it. Your entries are kept.

??? question "The wizard has no fabric, domain, or port to choose"
    Part of the foundation is missing. The wizard says which part and links to the form that adds it. Go back to [step 2](#step-2-create-the-foundation). If the records exist, ask an administrator whether your account may view them.

!!! tip "Already know ACI?"
    Select **Expert** at the top right to see the whole form on one page. See [Work faster in Expert mode](app_use_cases.md#work-faster-in-expert-mode).

## Step 4: Check the design

On the confirmation page, select **Check the fabric**. You can also get there later from the overview: select **Mapping Checklist** next to `east`.

- **Optional Nautobot Core Inventory Links** counts records not yet linked to devices, VRFs, and VLANs. `Unmapped Draft` is normal for a new design. You can ignore it or [link them later](app_use_cases.md#link-aci-records-to-nautobot-inventory).
- **Live Semantic Validation Findings** lists real problems. You want to see "No blocking or advisory findings detected for this Fabric."

The wizard already checked this one network. The checklist checks the whole fabric, including records made with the forms or the API, so run it after any change.

## Step 5: Look at the change

Go to **Cisco ACI > Changes** and open **Add network web (VLAN 120)**. It lists what was created, and what the network affects. Select **Copy for ticket** to see the write-up you could paste into a change request.

If you used the API in step 2, you can also download the whole design as JSON:

```shell
python aci_client.py design east east.json
```

## Next steps

- [Read your real fabric from APIC](discovery.md), then [see what changed on it](what_changed.md).
- [Add many ports from a spreadsheet](changes.md#add-many-from-a-spreadsheet).
- [Add a three-tier application with contracts](app_use_cases.md#add-an-application-with-contracts) to this fabric.
- [Link ACI records to your inventory](app_use_cases.md#link-aci-records-to-nautobot-inventory).
- [Model Multi-Site](app_use_cases.md#model-multi-site).

## Sample data for development

On a disposable instance, this command creates the finished `east` example in one step:

```shell
nautobot-server generate_nautobot_aci_models_test_data
```

!!! danger "Never use `--flush` where real data exists"
    The `--flush` option first deletes ACI records belonging to any fabric whose key is `east`, including one you created yourself.
