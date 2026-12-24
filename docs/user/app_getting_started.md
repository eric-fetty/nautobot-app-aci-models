# Getting Started with Nautobot ACI Models

## Install the App

Follow the [Installation Guide](../admin/install.md) to install the package, run `nautobot-server post_upgrade`, and assign one of the pre-seeded `ObjectPermission` profiles.

## Zero-to-First-Fabric Quickstart (Offline)

No APIC, Nexus Dashboard, credentials, or pre-existing DCIM/IPAM inventory are required:

1. Open **Cisco ACI -> ACI Overview** (`/plugins/nautobot-aci-models/`).
2. Click **Create Fabric** and provide a slug key (e.g., `east`), display name (`East`), and optional APIC release (`6.1(1f)`).
3. Create **Pod 1**, Leaf **101**, VLAN Pool `pool-static` (block `100-199`), Physical Domain `phys`, AAEP `servers`, Policy Group `edge`, Switch/Port Selectors, and Access Path `topology/pod-1/paths-101/pathep-[eth1/7]`.
4. Open **Design Wizard** (`/plugins/nautobot-aci-models/wizard/`) to compile and preview the `network_segment` recipe for tenant `shop`, VRF `blue`, application `store`, segment `web`, VLAN `120`.
5. Commit the reviewed SHA-256 digest to Nautobot, then open the Fabric's **Mapping Checklist** to link optional DCIM/IPAM records when ready.

## Synthetic Lab Data (Development Only)

In a disposable development or lab database (never production), you can load the synthetic F1 fabric with:

```shell
nautobot-server generate_nautobot_aci_models_test_data
```

See [Using the App](app_use_cases.md) for REST, Python, and Multi-Site workflows.
