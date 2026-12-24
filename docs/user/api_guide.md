# Automating with the REST API

Everything the Design Wizard saves can also be created through the REST API, along with recipes and exports that have no form. The wizard shows the matching API request under **Technical details** on its review step.

The wizard's design warnings, such as a VLAN outside its pool, are not part of the API response. Use the [Mapping Checklist](app_use_cases.md#check-a-fabric-for-problems) after an API commit.

You need:

- A Nautobot API token. Create one from your user profile.
- Permissions. The Operator profile covers this workflow, including your own plans and exports. Reading other people's needs Viewer. See [Give people access](../admin/install.md#give-people-access).

All paths on this page are relative to `/api/plugins/nautobot-aci-models/`.

## The workflow

```mermaid
sequenceDiagram
    participant You
    participant App as ACI Models API
    You->>App: POST plans/preview/ (document or recipe)
    App-->>You: plan_id, digest, operations, findings
    Note over You: Review the operations
    You->>App: POST plans/{plan_id}/commit/ (digest)
    App-->>You: created, updated, and unchanged counts
    You->>App: POST exports/
    App-->>You: artifact_id, content_digest
    You->>App: GET artifacts/{artifact_id}/
    App-->>You: JSON file
```

## Example client

[aci_client.py](../examples/aci_client.py) is a small client you can run or copy from. It needs the `requests` package.

```shell
export NAUTOBOT_URL=https://nautobot.example.com
export NAUTOBOT_TOKEN=<your API token>

python aci_client.py preview east-foundation.json
python aci_client.py commit  east-foundation.json
python aci_client.py export  Fabric east intent-v1 east.json
```

!!! danger "The `commit` command does not pause for review"
    It previews and commits in one run. Run `preview` first and read the result.

??? example "Source of aci_client.py"
    ```python
    --8<-- "docs/examples/aci_client.py"
    ```

## Preview

Send exactly one of `document` or `recipe`. Previewing saves a review plan but does not change ACI inventory.

=== "Document"

    ```shell
    curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/plans/preview/" \
      -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
      -H "Content-Type: application/json" \
      -d '{
        "document": {
          "schema": "nautobot-aci/intent/v1",
          "root": ["Fabric", "lab"],
          "records": [
            {"key": ["Fabric", "lab"],
             "fields": {"display_name": "Lab", "cluster_kind": "physical", "deployment": "standard", "raw_release": "6.1(1f)"},
             "refs": {}},
            {"key": ["Pod", ["Fabric", "lab"], 1],
             "fields": {"name": "Pod 1", "kind": "physical", "mesh": "full"},
             "refs": {}}
          ]
        }
      }'
    ```

=== "Recipe"

    ```shell
    curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/plans/preview/" \
      -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
      -H "Content-Type: application/json" \
      -d '{
        "recipe": "network_segment",
        "recipe_args": {
          "fabric": "east",
          "tenant": "shop",
          "context": "blue",
          "application": "store",
          "segment": "web",
          "vid": 120,
          "domain": "phys",
          "paths": ["topology/pod-1/paths-101/pathep-[eth1/7]"],
          "gateway_mode": "external"
        }
      }'
    ```

Important fields in the response:

| Field | Meaning |
| --- | --- |
| `plan_id` | Use it to commit or look up the plan |
| `digest` | Fingerprint of the plan. Send it back to commit |
| `expires_at` | Last moment you can commit, 30 minutes after the preview |
| `counts` | Totals for `create`, `update`, `noop` (no change), and `blocked` |
| `operations` | Each record, with its `before` and `after` values |
| `findings` | Problems and notices. See [finding codes](troubleshooting.md#finding-codes) |

A successful preview means the document is well formed and its references exist. It does not run design checks such as VLAN pool coverage. After you commit, open the [Mapping Checklist](app_use_cases.md#check-a-fabric-for-problems) or create a vendor plan export to run those.

### How documents work

- `root` is the fabric or orchestrator the document describes. One document covers one root.
- `key` identifies a record by its type, its parent, and its name. It is not a database ID.
- `fields` holds values, and `refs` points to other records.
- Documents **merge**. Fields you leave out keep their current value, and records you leave out are not deleted. No plan ever deletes anything.
- A `null` value clears a field or reference.
- Links to core Nautobot records, such as a device or VRF, use an alias. If the alias is not mapped to a record here, the plan is blocked with `UNRESOLVED_ALIAS`. Add the mapping under **Cisco ACI > Core Aliases**.
- Requests are limited to 10 MiB and 10,000 records.
- An orchestrator document can refer to fabrics and tenants that already exist here.

`GET intent-schema/` returns the JSON Schema. The [format reference](../dev/aci-automation.md#native-document-v1) has the full rules.

### Recipes

| Recipe | Creates | Required arguments |
| --- | --- | --- |
| `network_segment` | A bridge domain, an EPG, and one binding per port | `fabric`, `tenant`, `context`, `application`, `segment`, `vid`, `domain`, `paths` |
| `application_tiers` | EPGs, bridge domains, filters, and contracts for an application | `fabric`, `tenant`, `context`, `application`, `tiers`. Usually also `flows` |
| `segment_to_esg` | ESGs that select existing EPGs. The EPGs are not changed | `fabric`, `tenant`, `context`, `application`, `esgs` |
| `place_template` | A Multi-Site template and its placements | `orchestrator`, `template_name`, `sites`. Application templates also need `schema` and `orchestrated_tenant` |

A recipe's default settings apply only to records it creates. It changes an existing record only where you asked for it.

Recipes do not create the physical side. The fabric, domain, and access paths must already exist.

For working inputs, see [application-tiers.json](../examples/application-tiers.json) and [multi_site.py](../examples/multi_site.py). In `place_template`, an object's `kind` must be a record type such as `Context`, `BridgeDomain`, or `EndpointGroup`, not an APIC class.

## Commit

```shell
curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/plans/<plan_id>/commit/" \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"digest": "<digest>"}'
```

- Only the user who created a plan can commit it. To have someone else approve, share the preview output and have them confirm the digest.
- The commit is all or nothing. If one record fails, none are saved.
- If a record in the plan changed after the preview, the commit fails with `STALE_REVISION`. Preview again.

### Retrying safely

Add a `request_id` (any UUID you generate) to preview and commit requests. If a connection drops, resend the same request with the same ID. You get the original result, not a duplicate or an `ALREADY_COMMITTED` error.

## Export and download

```shell
curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/exports/" \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"root": ["Fabric", "east"], "format": "intent-v1"}'
```

Use the returned `artifact_id` to download the file:

```shell
curl -sS -o east.json \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/artifacts/<artifact_id>/"
```

The `content_digest` in the first response is the SHA-256 of the file, so `sha256sum east.json` should match it. Files are available for 24 hours.

Formats are `intent-v1`, `apic-plan-v1`, `ndo-plan-v1`, and `nd-plan-v1`. The first two take a `Fabric` root. For the orchestrator formats, use `["Orchestrator", "<key>"]`.

!!! tip "Keep designs in Git"
    `intent-v1` output is the same every time for an unchanged design, so a diff shows only real changes. A fabric export can be previewed again as a `document`, but links to core Nautobot records are not restored.

### Export part of a fabric

If one unsupported record blocks an APIC plan, list what you do want in `scoped_keys`:

```json
{
  "root": ["Fabric", "east"],
  "format": "apic-plan-v1",
  "scoped_keys": [
    ["EpgDomain",
      ["EndpointGroup", ["ApplicationProfile", ["AciTenant", ["Fabric", "east"], "shop"], "store"], "epg-web"],
      ["Domain", ["Fabric", "east"], "physical", "", "phys"]],
    ["StaticBinding",
      ["EndpointGroup", ["ApplicationProfile", ["AciTenant", ["Fabric", "east"], "shop"], "store"], "epg-web"],
      ["AccessPath", ["Fabric", "east"], "topology/pod-1/paths-101/pathep-[eth1/7]"]]
  ]
}
```

The export adds everything these records *depend on*, such as the EPG, bridge domain, and VRF. It does not add records that point *at* them. List gateway subnets, domain associations, and contract bindings yourself if you need them. Copy keys from the `operations` of a preview or from an `intent-v1` export.

### Reading an APIC plan

Each entry in `operations` describes one APIC object:

```json
{
  "key": "path:shop/store/epg-web/topology/pod-1/paths-101/pathep-[eth1/7]",
  "depends_on": ["epg:shop/store/epg-web"],
  "method": "POST",
  "path": "/api/node/mo/uni/tn-shop/ap-store/epg-epg-web/rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/7]].json",
  "body": {
    "fvRsPathAtt": {
      "attributes": {
        "tDn": "topology/pod-1/paths-101/pathep-[eth1/7]",
        "encap": "vlan-120",
        "mode": "regular",
        "instrImedcy": "immediate"
      }
    }
  }
}
```

This excerpt leaves out the verification fields. The plan's `warnings` list names every setting it cannot express, so read that list before you use it.

The plan contains no controller address or credentials, and it does not check what is on your APIC now. Review it and test it in a lab before you use it with your own tooling.

## Manage individual records

Every model has standard Nautobot endpoints for `GET`, `POST`, `PATCH`, and `DELETE`, with the usual filters and pagination:

```shell
curl -sS -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/static-bindings/?encap_vid=120"
```

- Endpoint names match the list page addresses, such as `fabrics/`, `tenants/`, `contexts/`, `bridge-domains/`, `endpoint-groups/`, and `contracts/`. Nautobot's API browser at `/api/docs/` lists them all.
- When you create a child record, you must also send its `fabric` or `orchestrator` ID.
- These requests save immediately, with no preview.
- `sync-runs/`, `observations/`, `ownerships/`, `findings/`, `review-plans/`, `artifacts/`, and `endpoint-samples/` are read-only.

## Populate from an APIC

Population runs as a Nautobot job, so start it with Nautobot's own jobs API. Set up the source first, as described in [Populate From an APIC](discovery.md).

```shell
curl -X POST "$NAUTOBOT_URL/api/extras/jobs/ACI:%20Populate%20Fabric%20From%20Controller/run/" \
  -H "Authorization: Token $NAUTOBOT_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"data": {"source": "<source ID>", "dryrun": true, "tenants": "shop"}}'
```

Leave out `tenants` to import all of them. Set `dryrun` to `false` to save. The response contains a `job_result` with a URL. Read it until the status is `SUCCESS`; its `result` holds the totals and the `run_id`.

## Track or adopt discovered records

| Mode | Result |
| --- | --- |
| `track` | Discovery takes over the record. It becomes read-only, and later population runs refresh it |
| `adopt` | You take over the record. It becomes local, and later runs only report differences |

Both take the values from a complete run and go through a reviewed plan:

1. List what the run found with `POST runs/{id}/adoption-preview/` and the body `{"mode": "adopt"}`. Each candidate has an `intent_key`. The response shows the first 100.
2. Send the same request with the keys you want:

    ```json
    {
      "mode": "adopt",
      "record_keys": [["AciTenant", ["Fabric", "north"], "shop"]]
    }
    ```

3. Commit the plan it returns with `POST plans/{id}/commit/` and the plan's digest, like any other plan.

## Workflow endpoints

| Method and path | Purpose | Success |
| --- | --- | --- |
| `GET intent-schema/` | JSON Schema for documents | `200` |
| `POST plans/preview/` | Preview a document or recipe | `200` |
| `GET plans/{id}/` | Read a plan and its findings | `200` |
| `POST plans/{id}/commit/` | Commit a reviewed plan | `200` |
| `POST exports/` | Create an export | `201` |
| `GET artifacts/{id}/` | Download an export | `200` |
| `POST sources/{id}/test/` | Test a discovery source | `200` |
| `POST sources/{id}/collect/` | Read the controller and compare. Responds when finished | `202` |
| `GET runs/{id}/` | Read a discovery run | `200` |
| `POST runs/{id}/adoption-preview/` | List records a run could track or adopt | `200` |

The last four need a [discovery source](discovery.md), permission to change it, and collection turned on.

[Troubleshooting](troubleshooting.md#api-errors) explains error responses.
