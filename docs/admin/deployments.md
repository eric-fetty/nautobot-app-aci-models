# Let People Deploy Changes

Out of the box, the app never changes a fabric. This page explains how to allow it, who can do it, and what stands between a mistake and your network. For the user's side, see [Change Your Fabric](../user/changes.md).

## Before you start

- **Network access.** Nautobot *and its workers* must reach the APIC on HTTPS (TCP 443). Without that, no feature that reads or changes a fabric works. If Nautobot runs in the cloud, you need a private connection to your management network.
- **A discovery source** that has read the fabric. See [Populate From an APIC](../user/discovery.md).
- **A trusted certificate** on the APIC. See [Use a private certificate authority](../user/discovery.md#use-a-private-certificate-authority).

## Turn it on

1. **Create a second APIC account** that may write tenant policy, and keep the read-only account for discovery. Reading can then never change anything, and the APIC audit log shows which account did what. Limit the account to the security domains Nautobot should manage.
2. **Add the account to Nautobot** as a secrets group and an external integration, exactly as in [steps 1 and 2 of discovery](../user/discovery.md#step-1-store-the-credentials).
3. **Edit the discovery source** and choose the new integration as **Deployment Integration**. A fabric without one stays read-only, so you can start with a single fabric.
4. **Open Cisco ACI > ACI Settings,** select **Allow Deploying Changes to Fabrics**, and save. This also enables the job **ACI: Deploy Change**.
5. **Give people the permission profile** `ACI Models - Deployer`, in addition to Operator.

To stop every deployment, clear the setting. Changes that are already waiting are refused when their time comes.

!!! tip "Start small"
    Try it on a lab fabric or an unused tenant first. Deploy a network, undo it, and compare the tenant on the APIC.

## Who can do what

| Profile | Draft and review | Save in Nautobot | Deploy and undo | Retire applications |
| --- | --- | --- | --- | --- |
| Viewer | No | No | No | No |
| Operator | Yes | Yes | No | No |
| Operator and Deployer | Yes | Yes | Yes | No |
| Administrator | Yes | Yes | No | Only as a draft |
| Administrator and Deployer | Yes | Yes | Yes | Yes |

The Administrator profile does not include deploying. That is on purpose: only the Deployer profile and superusers can change a fabric.

To limit somebody to certain fabrics, create your own permission with the action `deploy` on changes, and add a constraint such as `{"fabric__key": "lab"}`.

## Require approval

Select **Require Approval Before Deploying** in the settings. The app uses Nautobot's own job approvals, and sets them up for you:

| It creates | Name | What you do with it |
| --- | --- | --- |
| A group for approvers | `ACI Change Approvers` | Add people. It starts empty |
| An approval workflow definition | `ACI: Approve Fabric Changes` | Edit it if you want another group, more approvals, or more stages |
| Permissions to answer these requests | `ACI Models - Approver (...)` | Nothing. Any group you choose in the definition gets them |

The settings page links to the definition, and warns you while a group has no members.

**Deploy now** then becomes **Request approval**. Approvers find requests under **Approvals**, where **Review the ACI change** opens the full details. After the last approval, the deployment starts, or waits for its scheduled time.

![Approval request with a link to the change](../images/approval-request.png)

- **Nobody can approve their own change.** Nautobot itself allows this. The app does not count approvals from the person who created or requested the change, and refuses to deploy without somebody else's.
- **An approval covers one exact version.** If the change or the fabric is different afterwards, the deployment stops.
- **Your edits are kept.** Turning the setting off and on again does not reset the definition.
- **If somebody deletes the definition,** deployments stop instead of running without approval. Turn the setting off and on to create it again.

Approvers can see the names of all fabrics, and every change that was submitted for deployment. To limit an approver group to certain fabrics, add constraints to those permissions. Give approvers the Viewer profile too if they should open the EPGs and ports a change mentions.

## What protects the fabric

| Risk | Protection |
| --- | --- |
| The change does something unexpected | Every object is listed before you deploy. What is sent is exactly what was reviewed |
| Somebody else changed the fabric in the meantime | The affected objects, and everything inside objects that will be removed, are read again right before sending. Any difference stops the deployment |
| A request fails halfway | The APIC applies each request completely or not at all. The app sends one per tenant, or a few for a very large change, and stops at the first refusal |
| Contact is lost | Nothing is sent twice. The app reads the fabric to find out what happened |
| The APIC accepts it, but it does not work | Every object is read back, and new faults are shown with the change |
| It was a bad idea | Undo restores what was there before |
| Two people deploy at once | Deployments to one fabric take turns |
| Settings this app does not know | They are never sent, so they keep their values |
| Shared or orchestrated objects | The tenants `common`, `infra`, and `mgmt`, and objects managed by an orchestrator, are never changed |

These checks cannot tell you whether a design is a good idea, and they cannot see traffic. Keep using maintenance windows for risky work.

## What is stored

A change keeps what was sent, the values before and after, who created and deployed it, and the job that ran it. Nautobot's approval records and change log keep the rest. Changes that were deployed or saved are not deleted by cleanup.

The app does not store or log controller passwords. It refuses to remove an object that contains a password, because the APIC never reveals it, so undo could not restore it.
