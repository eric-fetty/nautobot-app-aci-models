# Nautobot ACI Models

An unofficial, open-source [Nautobot](https://nautobot.com/) app for running **Cisco ACI** fabrics. Read your fabric from APIC, see what changed and who did it, and make reviewed changes that you can undo. It also works offline, for designing a fabric before it exists.

![Cisco ACI Overview dashboard listing two fabrics](docs/images/overview-populated.png)

> **Trademarks:** Cisco, APIC, Nexus Dashboard, and Nexus Dashboard Orchestrator are trademarks of Cisco Systems, Inc. This is an independent community project. It is not affiliated with or endorsed by Cisco.

## What it does

- **Shows what changed.** A timeline of every change on the fabric, in plain words, with who made it. Reverse any of them with one click and a review.
- **Connects servers in bulk.** Paste ports and networks from a spreadsheet, fix problems on the page, and deploy them as one change.
- **Tells you what a change breaks.** Every change lists the EPGs, ports, and connected devices it reaches, before anything happens.
- **Undoes.** Every deployed change can be reversed.
- **Copies and retires applications.** Build the same application at another site, or remove one without leaving pieces behind.
- **Finds design mistakes.** For example, a VLAN that is missing from its pool, or a port with no path to its domain.
- **Keeps ACI next to your inventory.** More than 100 record types, from switches and access policy to contracts, L3Outs, and Multi-Site, linked to your devices, VRFs, and VLANs.
- **Stays read-only until you say otherwise.** Changing fabrics is off by default. You can require approval, with Nautobot's own job approvals.

Reading or changing a fabric requires that Nautobot and its workers can reach the APIC over HTTPS.

## Quick start

You need Nautobot 3.1 or later. The app is not published on PyPI yet, so install it from GitHub:

```shell
pip install "git+https://github.com/eric-fetty/nautobot-app-aci-models.git@main"
```

Add it to `nautobot_config.py`:

```python
PLUGINS = ["nautobot_aci_models"]
```

Then run `nautobot-server post_upgrade`, restart the Nautobot services, and open **Cisco ACI > ACI Overview**. The [installation guide](docs/admin/install.md) covers permissions and settings.

## Documentation

| If you want to... | Read |
| --- | --- |
| Learn the ACI terms used here | [ACI Concepts and Glossary](docs/user/aci_concepts.md) |
| Build your first fabric, step by step | [Getting Started](docs/user/app_getting_started.md) |
| Import a fabric you already have | [Populate From an APIC](docs/user/discovery.md) |
| See what changed, and who did it | [See What Changed](docs/user/what_changed.md) |
| Add, copy, or retire networks, and undo | [Change Your Fabric](docs/user/changes.md) |
| Allow deployments, and require approval | [Let People Deploy Changes](docs/admin/deployments.md) |
| Do another task in the UI | [Using the App](docs/user/app_use_cases.md) |
| Script it | [Automating with the REST API](docs/user/api_guide.md) |
| Fix an error or finding | [Troubleshooting](docs/user/troubleshooting.md) |
| Install, upgrade, or remove the app | [Administrator Guide](docs/admin/install.md) |
| Contribute | [Contributing](docs/dev/contributing.md) |

## Getting help

Open a [GitHub issue](https://github.com/eric-fetty/nautobot-app-aci-models/issues) for bugs, questions, and feature requests. Remove real hostnames, addresses, and credentials before you post. For a suspected vulnerability, see [Reporting a security problem](docs/dev/contributing.md#reporting-a-security-problem).

Licensed under [Apache-2.0](LICENSE).
