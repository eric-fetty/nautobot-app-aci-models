#!/usr/bin/env python3
"""Register two existing fabrics as Multi-Site members and place a stretched template on both.

Prerequisites: fabrics ``east`` and ``west`` already exist and each contains an ACI tenant ``shop``.
Uses the same NAUTOBOT_URL and NAUTOBOT_TOKEN environment variables as ``aci_client.py``.
"""

from aci_client import client_from_environment, print_change


def main():
    """Build the orchestrator, sites, tenant placements, and one stretched template."""
    client = client_from_environment()

    orchestrator = client.create(
        "orchestrators", key="global", display_name="Global Orchestrator", manager="ndo", version="4.4(1)"
    )
    tenant = client.create("orchestrated-tenants", orchestrator=orchestrator["id"], key="shop", policy_name="shop")

    sites = []
    for number, fabric_key in enumerate(("east", "west"), start=1):
        fabric = client.get("fabrics", key=fabric_key)
        site = client.create(
            "sites",
            orchestrator=orchestrator["id"],
            key=fabric_key,
            display_name=fabric["display_name"],
            site_number=number,
            kind="aci",
            fabric=fabric["id"],
        )
        local_tenant = client.get("tenants", fabric=fabric["id"], name="shop")
        client.create(
            "tenant-placements",
            orchestrator=orchestrator["id"],
            orchestrated_tenant=tenant["id"],
            site=site["id"],
            local_tenant=local_tenant["id"],
        )
        sites.append(site)

    # A stretched (multi_fabric) template needs an EVPN connection between its sites.
    client.create(
        "site-connections",
        orchestrator=orchestrator["id"],
        site_a=sites[0]["id"],
        site_b=sites[1]["id"],
        routing="evpn",
    )

    change = client.draft(
        {
            "recipe": "place_template",
            "recipe_args": {
                "orchestrator": "global",
                "schema": "commerce",
                "orchestrated_tenant": "shop",
                "template_name": "routing",
                "family": "application",
                "mode": "multi_fabric",
                "sites": ["east", "west"],
                "objects": [{"kind": "Context", "relative_key": "blue", "definition": {"name": "blue"}}],
            },
        }
    )
    print_change(change)
    print(f"saved: {client.save(change)['result']}")


if __name__ == "__main__":
    main()
