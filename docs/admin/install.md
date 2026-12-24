# Installing and Configuring Nautobot ACI Models

## Prerequisites

- Nautobot `>=3.1.0,<4.0.0` on Python `3.10` – `3.14`.
- Supported database backends: PostgreSQL and MySQL.
- No external controller, API credential, third-party plugin, or sample inventory is required to install or model fabrics offline.

Please review the [Compatibility Matrix](compatibility_matrix.md) for feature and controller profile evidence.

## Install Guide

Install from PyPI (or an internal artifact registry):

```shell
pip install nautobot-aci-models
```

Enable the app in `nautobot_config.py` (no `PLUGINS_CONFIG` entries are required; runtime settings are managed in Nautobot Constance):

```python
PLUGINS = ["nautobot_aci_models"]
```

Run Nautobot post-upgrade and restart services:

```shell
nautobot-server post_upgrade
sudo systemctl restart nautobot nautobot-worker nautobot-scheduler
```

## Permissions

The initial data migration creates three **unassigned** `ObjectPermission` records:

| Permission Profile | Capabilities |
| --- | --- |
| `ACI Models - Read Only (Viewer)` | View visible ACI topology, policy, redacted findings, and permitted exports. |
| `ACI Models - Operator (Read/Write)` | Create and update local design records and `CoreAlias` mappings without modifying global settings or sources. |
| `ACI Models - Administrator (Full Access)` | Full CRUD access and administrative source/settings/plan operations. |

Assign permissions to users or groups explicitly in Nautobot Admin. Staff status alone never grants write access to settings or sources.

## Runtime Configuration (Constance)

Open **Apps -> Installed Apps -> Nautobot ACI Models** (gear icon) or navigate to `/plugins/nautobot-aci-models/settings/`.

| Setting | Default | Bounds | Description |
| --- | --- | --- | --- |
| `collection_enabled` | `False` | Boolean | Enable read-only controller collection jobs. |
| `endpoint_sampling` | `False` | Boolean | Opt-in bounded operational endpoint sample cache (excluded from intent exports). |
| `snapshot_retention_days` | `30` | `1–365` | Days to retain superseded observation snapshots and resolved findings. |
| `sample_retention_hours` | `24` | `1–24` | Hours to retain optional endpoint samples before expiration. |
| `dashboard_page_size` | `50` | `10–100` | Default page size for dashboard previews and paginated lists. |
