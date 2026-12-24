# Install and Configure

This page is for the person who runs the Nautobot server.

## Before you start

- **Nautobot 3.1 or later** in the 3.x series, on Python 3.10 or later. Check the [Compatibility Matrix](compatibility_matrix.md).
- PostgreSQL or MySQL, whichever Nautobot already uses.
- Shell access to every server or container that runs Nautobot, its workers, and its scheduler.
- A current database backup.

You do not need a controller, credentials, or any other app to install it. To read a fabric from APIC, or change one, Nautobot *and its workers* must be able to reach the APIC on HTTPS. See [Populate From an APIC](../user/discovery.md) and [Let People Deploy Changes](deployments.md).

## Install the app

!!! note "Not on PyPI yet"
    `pip install nautobot-aci-models` does not work until a release is published there. Use one of the methods below.

### Install from GitHub

Run this as the Nautobot user, in Nautobot's Python environment, on every server:

```shell
pip install "git+https://github.com/eric-fetty/nautobot-app-aci-models.git@main"
```

`main` can change at any time. For production, replace it with a commit hash so that every server installs the same code. If you keep a `local_requirements.txt`, add the same line there without `pip install`, so that Nautobot upgrades keep the app.

This method does not include the in-app documentation, so the **Docs** link returns 404. Read the [documentation on GitHub](https://github.com/eric-fetty/nautobot-app-aci-models/blob/main/docs/index.md) instead.

### Install from a local build

Build a package that includes the documentation from a [development environment](../dev/dev_environment.md):

```shell
invoke generate-packages
```

Copy the wheel from `dist/` to each server and install it with `pip install <file>.whl`.

## Turn it on

1. Add the app to `nautobot_config.py`. If `PLUGINS` already has entries, add to the list:

    ```python
    PLUGINS = ["nautobot_aci_models"]
    ```

    Do not add anything to `PLUGINS_CONFIG`. Settings are managed in the UI.

2. Update the database and static files:

    ```shell
    nautobot-server post_upgrade
    ```

3. Restart Nautobot, the workers, and the scheduler. On a systemd install:

    ```shell
    sudo systemctl restart nautobot nautobot-worker nautobot-scheduler
    ```

    In containers, rebuild the image with the app installed, then redeploy all three.

## Check that it worked

Sign in as a superuser.

- **Apps > Installed Apps** lists **Nautobot ACI Models**.
- **Cisco ACI > ACI Overview** opens and shows the first-run page:

![First-run overview page](../images/overview-first-run.png)

## Give people access

Installing creates four permission profiles, assigned to nobody:

| Profile | Allows |
| --- | --- |
| `ACI Models - Read Only (Viewer)` | View all ACI records, changes, findings, and what changed on the fabric |
| `ACI Models - Operator (Read/Write)` | View, add, and change design records. Draft changes and save them in Nautobot. Open their own changes |
| `ACI Models - Administrator (Full Access)` | Everything except deploying, including deleting records and changing settings |
| `ACI Models - Deployer` | Deploy changes to fabrics and undo them. Give it in addition to Operator or Administrator. See [Who can do what](deployments.md#who-can-do-what) |

To assign one:

1. Open the user menu at the top right and choose **Admin**.
2. Under **Users**, open **Permissions** and select a profile.
3. Add groups or users in the assignment section, then save. Groups are easier to maintain.

Give operators the Viewer profile as well if they should see findings, the What Changed page, and other people's changes.

### Limit access to certain fabrics

Limits apply to lists, forms, record endpoints, and changes. A change is blocked if it touches a record the user may not change, and the check is repeated when it is saved or deployed.

Create your own permission rather than editing a profile, and set a constraint. This one limits fabric records to `east`:

```json
{"key": "east"}
```

Records inside a fabric need their own permission, because Nautobot does not pass a limit down from parent to child:

```json
{"fabric__key": "east"}
```

Do not also assign one of the standard profiles. Permissions add together, so the wider one wins.

## Change settings

Open **Cisco ACI > ACI Settings**, or select the gear icon on the **ACI Overview** page or next to the app in **Installed Apps**.

![Settings page](../images/settings.png)

| Setting | Default | Range | Purpose |
| --- | --- | --- | --- |
| Enable Read-Only Controller Collection | Off | | Allows the discovery jobs to connect to controllers. Leave off if you do not [read from a controller](../user/discovery.md) |
| Allow Deploying Changes to Fabrics | Off | | Lets people with the Deployer profile change fabrics. See [Let People Deploy Changes](deployments.md) |
| Require Approval Before Deploying | Off | | Deployments wait for somebody else's approval. See [Require approval](deployments.md#require-approval) |
| Enable Operational Endpoint Sampling | Off | | Allows storing sampled endpoints. Leave off |
| Keep Every Snapshot For (Hours) | 48 | 1-336 | After this, only one snapshot per day is kept |
| Snapshot & Closed Finding Retention (Days) | 30 | 1-365 | Age at which cleanup removes old discovery results and closed findings |
| Endpoint Sample Retention (Hours) | 24 | 1-24 | Lifetime of endpoint samples |
| Dashboard Page Size | 50 | 10-100 | Rows shown in dashboard tables |

Changes take effect immediately. People without permission see the same page as read-only:

![Settings page in read-only mode](../images/settings-read-only.png)

If a warning says a setting is pinned in `PLUGINS_CONFIG`, remove it from `nautobot_config.py` and restart. Until you do, the file overrides this page.

## Enable the jobs

Nautobot installs jobs disabled. Enable only the ones you need.

![Jobs list showing the ACI jobs](../images/job-list.png)

| Job | Enable it? |
| --- | --- |
| ACI: Deploy Change | Happens by itself when you [allow deploying](deployments.md) |
| ACI: Retention Cleanup | Only if you do not collect on a schedule. Collection cleans up by itself |
| ACI: Draft Change From Document | Only to draft changes from JSON documents through a job instead of the API |
| ACI: Test Read-Only Discovery Source, ACI: Populate Fabric From Controller, ACI: Collect Read-Only Controller Snapshot | Only to [read from a controller](../user/discovery.md) |

To enable one, go to **Jobs**, edit the job, select **Enabled**, and save. People also need Nautobot's permission to run jobs.

## Next step

[Read your fabric from APIC](../user/discovery.md), or send your users to [Getting Started](../user/app_getting_started.md).
