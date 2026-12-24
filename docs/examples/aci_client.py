#!/usr/bin/env python3
"""Minimal client for the Nautobot ACI Models REST API.

Requires only the ``requests`` package. No APIC or Nexus Dashboard is contacted.

    export NAUTOBOT_URL=https://nautobot.example.com
    export NAUTOBOT_TOKEN=<your API token>

    python aci_client.py preview east-foundation.json
    python aci_client.py commit  east-foundation.json
    python aci_client.py export  Fabric east intent-v1 east.json
"""

import hashlib
import json
import os
import sys
from pathlib import Path

import requests

APP_PATH = "/api/plugins/nautobot-aci-models"
TIMEOUT = (5, 120)


class AciModelsClient:
    """Small wrapper around the preview, commit, export, and model endpoints."""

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

    def preview(self, body):
        """Preview an intent document or a recipe request. Nothing is written to inventory."""
        payload = body if "recipe" in body else {"document": body}
        return self.request("POST", "plans/preview/", json=payload).json()

    def commit(self, plan):
        """Commit exactly the plan that was reviewed."""
        return self.request("POST", f"plans/{plan['plan_id']}/commit/", json={"digest": plan["digest"]}).json()

    def export(self, root_type, root_key, export_format="intent-v1"):
        """Create an export artifact, download it, and verify its checksum."""
        artifact = self.request(
            "POST", "exports/", json={"root": [root_type, root_key], "format": export_format}
        ).json()
        content = self.request("GET", f"artifacts/{artifact['artifact_id']}/").content
        if hashlib.sha256(content).hexdigest() != artifact["content_digest"]:
            raise SystemExit("Downloaded artifact does not match its published SHA-256 digest.")
        return content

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


def print_plan(plan):
    """Print a readable summary of a preview."""
    print(f"plan {plan['plan_id']} (commit before {plan['expires_at']})")
    print(f"counts: {plan['counts']}")
    for operation in plan["operations"]:
        print(f"  {operation['op']:<7} {json.dumps(operation['key'])}")
    for finding in plan["findings"]:
        print(f"  {finding['severity'].upper()} {finding['code']}: {finding['message']}")


def main(argv):
    """Run one of the documented commands."""
    if len(argv) == 2 and argv[0] in ("preview", "commit"):
        client = client_from_environment()
        plan = client.preview(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
        print_plan(plan)
        if argv[0] == "commit":
            print(f"committed: {client.commit(plan)['result']}")
    elif len(argv) == 5 and argv[0] == "export":
        content = client_from_environment().export(*argv[1:4])
        Path(argv[4]).write_bytes(content)
        print(f"wrote {len(content)} bytes to {argv[4]}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
