#!/usr/bin/env python3
"""Minimal client for the Nautobot ACI Models REST API.

Requires only the ``requests`` package. Only ``deploy`` changes a fabric, and only when an administrator allows it.

    export NAUTOBOT_URL=https://nautobot.example.com
    export NAUTOBOT_TOKEN=<your API token>

    python aci_client.py draft  east-foundation.json
    python aci_client.py save   east-foundation.json
    python aci_client.py deploy <change ID>
    python aci_client.py design east east.json
"""

import json
import os
import sys
import time
from pathlib import Path

import requests

APP_PATH = "/api/plugins/nautobot-aci-models"
TIMEOUT = (5, 120)
WAITING = ("awaiting_approval", "scheduled", "deploying")


class AciModelsClient:
    """Small wrapper around the change, design, and model endpoints."""

    def __init__(self, url, token):
        """Prepare an authenticated session for one Nautobot instance."""
        self.base = url.rstrip("/") + APP_PATH
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Token {token}"

    def request(self, method, path, **kwargs):
        """Send a request and stop with the server's explanation if it is rejected."""
        response = self.session.request(method, f"{self.base}/{path}", timeout=TIMEOUT, **kwargs)
        if not response.ok:
            raise SystemExit(f"{method} {path} failed with HTTP {response.status_code}:\n{response.text}")
        return response

    def draft(self, body):
        """Draft a change from an intent document or a recipe request. No records are changed."""
        payload = body if "recipe" in body or "document" in body else {"document": body}
        return self.request("POST", "changes/", json=payload).json()

    def save(self, change):
        """Save exactly what was reviewed in Nautobot. The fabric is not changed."""
        return self.request("POST", f"changes/{change['id']}/save-design/", json={"digest": change["digest"]}).json()

    def prepare(self, change_id):
        """Compare a draft with the live fabric, and return exactly what would be sent."""
        return self.request("POST", f"changes/{change_id}/prepare/").json()

    def deploy(self, change):
        """Queue the deployment of exactly what ``prepare`` returned."""
        payload = {"digest": change["deploy_digest"]}
        return self.request("POST", f"changes/{change['id']}/deploy/", json=payload).json()

    def wait(self, change_id, seconds=600):
        """Wait until a deployment has finished."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            change = self.request("GET", f"changes/{change_id}/").json()
            if change["status"] not in WAITING:
                return change
            time.sleep(5)
        raise SystemExit(f"Change {change_id} is still {change['status']}.")

    def design(self, fabric_key, **filters):
        """Return the design of one fabric as an intent document."""
        fabric = self.get("fabrics", key=fabric_key)
        return self.request("GET", f"fabrics/{fabric['id']}/design/", params=filters).json()

    def get(self, endpoint, **filters):
        """Return the single object matching ``filters`` from a model endpoint."""
        results = self.request("GET", f"{endpoint}/", params=filters).json()["results"]
        if len(results) != 1:
            raise SystemExit(f"Expected exactly one match in {endpoint}/ for {filters}, found {len(results)}.")
        return results[0]

    def create(self, endpoint, **fields):
        """Create one object through a model endpoint."""
        return self.request("POST", f"{endpoint}/", json=fields).json()


def client_from_environment():
    """Build a client from NAUTOBOT_URL and NAUTOBOT_TOKEN."""
    try:
        return AciModelsClient(os.environ["NAUTOBOT_URL"], os.environ["NAUTOBOT_TOKEN"])
    except KeyError as missing:
        raise SystemExit(f"Set the {missing} environment variable first.") from None


def print_change(change):
    """Print a readable summary of a draft."""
    print(f"change {change['id']}: {change['title']}")
    print(f"counts: {change['counts']}")
    for operation in change["operations"]:
        print(f"  {operation['op']:<7} {json.dumps(operation['key'])}")
    for finding in change["findings"]:
        print(f"  {finding['severity'].upper()} {finding['code']}: {finding['message']}")


def deploy(client, change_id):
    """Show what would be sent to the fabric, ask, then deploy it and wait for the result."""
    change = client.prepare(change_id)
    for operation in change["device_operations"]:
        print(f"  {operation['action']:<7} {operation['dn']}")
    for blocker in change["blockers"]:
        print(f"  BLOCKED: {blocker}")
    if change["blockers"] or not change["device_operations"]:
        raise SystemExit("There is nothing that can be deployed.")
    if input("Send this to the fabric? Type yes: ") != "yes":
        raise SystemExit("Nothing was sent.")
    client.deploy(change)
    change = client.wait(change_id)
    print(f"{change['status']}: {change['result'].get('error') or 'done'}")


def main(argv):
    """Run one of the documented commands."""
    if len(argv) == 2 and argv[0] in ("draft", "save"):
        client = client_from_environment()
        change = client.draft(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
        print_change(change)
        if argv[0] == "save":
            print(f"saved: {client.save(change)['result']}")
    elif len(argv) == 2 and argv[0] == "deploy":
        deploy(client_from_environment(), argv[1])
    elif len(argv) == 3 and argv[0] == "design":
        design = client_from_environment().design(argv[1])
        Path(argv[2]).write_text(json.dumps(design, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {len(design['records'])} records to {argv[2]}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
