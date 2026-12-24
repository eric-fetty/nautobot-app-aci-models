# Nautobot ACI Models

An unofficial, open-source [Nautobot](https://nautobot.com/) app for documenting and designing **Cisco ACI** fabrics. Model what your fabric should look like, check it for mistakes, and export reviewable plans. A controller is optional: the app can read an existing fabric from APIC, or work entirely offline.

![Cisco ACI Overview dashboard listing two fabrics](docs/images/overview-populated.png)

> **Trademarks:** Cisco, APIC, Nexus Dashboard, and Nexus Dashboard Orchestrator are trademarks of Cisco Systems, Inc. This is an independent community project. It is not affiliated with or endorsed by Cisco.

## What it does

- **Models ACI in Nautobot.** Fabrics, pods, switches, access policies, tenants, VRFs, bridge domains, EPGs, contracts, L3Outs, Multi-Pod, and Multi-Site, alongside your existing DCIM and IPAM records.
- **Imports existing fabrics.** Reads an APIC and creates the matching records. It previews first, never changes your own records, and reports what it could not import.
- **Previews before it saves.** The Design Wizard and REST API show every record a change would create. You commit exactly what you reviewed.
- **Finds design mistakes.** For example, a VLAN that is missing from its pool, or a port with no path to its domain.
- **Exports portable files.** Native JSON for backup and Git, plus APIC, NDO, and Nexus Dashboard plans for human review.
- **Never writes to a controller.** There is no code path that pushes configuration to APIC, NDO, or Nexus Dashboard.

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
| Do a specific task in the UI | [Using the App](docs/user/app_use_cases.md) |
| Script it | [Automating with the REST API](docs/user/api_guide.md) |
| Fix an error or finding | [Troubleshooting](docs/user/troubleshooting.md) |
| Install, upgrade, or remove the app | [Administrator Guide](docs/admin/install.md) |
| Contribute | [Contributing](docs/dev/contributing.md) |

## Getting help

Open a [GitHub issue](https://github.com/eric-fetty/nautobot-app-aci-models/issues) for bugs, questions, and feature requests. Remove real hostnames, addresses, and credentials before you post. For a suspected vulnerability, see [Reporting a security problem](docs/dev/contributing.md#reporting-a-security-problem).

Licensed under [Apache-2.0](LICENSE).
