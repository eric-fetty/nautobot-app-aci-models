# Automating with the REST API

Scripts can do what the pages under **New Change** do: draft a change, read exactly what would be sent, deploy it, and undo it. The Design Wizard shows the matching API request under **Technical details** on its review step.

The wizard's design warnings, such as a VLAN outside its pool, are not part of the API response. Use the [Mapping Checklist](app_use_cases.md#check-a-fabric-for-problems) as well.

You need:

- A Nautobot API token. Create one from your user profile.
- Permissions. The Operator profile covers drafting and saving. Deploying also needs the Deployer profile. See [Who can do what](../admin/deployments.md#who-can-do-what).

All paths on this page are relative to `/api/plugins/nautobot-aci-models/`.

## The workflow

```mermaid
sequenceDiagram
    participant You
    participant App as ACI Models API
    participant APIC
    You->>App: POST changes/ (document or recipe)
    App-->>You: id, digest, operations, findings
    alt Save in Nautobot only
        You->>App: POST changes/{id}/save-design/ (digest)
    else Deploy to the fabric
        You->>App: POST changes/{id}/prepare/
        App->>APIC: read
        App-->>You: device_operations, blockers, deploy_digest
        Note over You: Review what is sent
        You->>App: POST changes/{id}/deploy/ (deploy_digest)
        App->>APIC: send, then read back
        You->>App: GET changes/{id}/ until it is done
    end
```

## Example client

[aci_client.py](../examples/aci_client.py) is a small client you can run or copy from. It needs the `requests` package.

```shell
export NAUTOBOT_URL=https://nautobot.example.com
export NAUTOBOT_TOKEN=<your API token>

python aci_client.py draft  east-foundation.json
python aci_client.py save   east-foundation.json
python aci_client.py deploy <change ID>
python aci_client.py design east east.json
```

`save` drafts and saves in one run, so run `draft` first and read the result. `deploy` shows what would be sent, and asks before it sends anything.

??? example "Source of aci_client.py"
    ```python
    --8<-- "docs/examples/aci_client.py"
    ```

## Draft a change

Send exactly one of `document` or `recipe`. You can add `title`, `reason`, and `ticket_number`. No records are changed yet.

=== "Document"

    ```shell
    curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/changes/" \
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
    curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/changes/" \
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
| `id` | Use it in every later request |
| `digest` | Fingerprint of the draft. Send it back to save |
| `counts` | Totals for `create`, `update`, `delete`, `noop` (no change), and `blocked` |
| `operations` | Each record, with its `before` and `after` values |
| `findings` | Problems and notices. See [finding codes](troubleshooting.md#finding-codes) |

An accepted draft is well formed, and everything it refers to exists. Unused drafts are deleted after 24 hours.

### How documents work

- `root` is the fabric or orchestrator the document describes. One document covers one root.
- `key` identifies a record by its type, its parent, and its name. It is not a database ID.
- `fields` holds values, and `refs` points to other records.
- Documents **merge**. Fields you leave out keep their current value, and records you leave out are not deleted. A document never deletes anything.
- A `null` value clears a field or reference.
- Links to core Nautobot records, such as a device or VRF, use an alias. If the alias is not mapped to a record here, the change is blocked with `UNRESOLVED_ALIAS`. Add the mapping under **Cisco ACI > Core Aliases**.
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

## Deploy a change

First, compare it with the fabric:

```shell
curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/changes/<id>/prepare/" \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}"
```

| Field | Meaning |
| --- | --- |
| `device_operations` | Every APIC object that would be added, changed, or deleted, with `was` and `set` values |
| `blockers` | Reasons it cannot be deployed. Empty when it can |
| `warnings` | Worth reading first, such as objects that another tool manages |
| `deploy_digest` | Fingerprint of exactly what would be sent |

Then deploy it:

```shell
curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/changes/<id>/deploy/" \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"digest": "<deploy_digest>", "start_time": "2027-01-15T22:00:00Z"}'
```

Leave out `start_time` to deploy now. The response arrives before the deployment finishes, with the status `scheduled` or `awaiting_approval`. Read the change until its `status` is something else. `result` then holds the outcome of each object, new faults, and the reason if it failed. [What the status means](changes.md#what-the-status-means) lists every status.

To reverse it, send `POST changes/{id}/undo/`. This returns a new draft, which you prepare and deploy the same way.

## Save a change in Nautobot only

```shell
curl -sS -X POST "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/changes/<id>/save-design/" \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"digest": "<digest>"}'
```

- Only the user who drafted a change can save it.
- It is all or nothing. If one record fails, none are saved.
- If a record changed after the draft, the request fails with `STALE_REVISION`. Draft it again.
- Records that follow the APIC cannot be edited this way. Deploy the change instead.

### Retrying safely

Add a `request_id` (any UUID you generate) to draft and save requests. If a connection drops, resend the same request with the same ID. You get the original result, not a duplicate. A deployment never runs twice: a second `deploy` request for the same change is refused.

## Download a design

```shell
curl -sS -o east.json \
  -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/fabrics/<fabric ID>/design/"
```

The response is an intent document with every record that Nautobot is in charge of, plus anything those records rely on.

| Parameter | Effect |
| --- | --- |
| `tenant=shop` | Only this ACI tenant |
| `include_discovered=true` | Also include records that follow the APIC |

For Multi-Site, use `orchestrators/<id>/design/`.

!!! tip "Keep designs in Git"
    The output is the same every time for an unchanged design, so a diff shows only real changes. You can send the file back as a `document`. Links to core Nautobot records need core aliases to be restored.

## Manage individual records

Every model has standard Nautobot endpoints for `GET`, `POST`, `PATCH`, and `DELETE`, with the usual filters and pagination:

```shell
curl -sS -H "Authorization: Token ${NAUTOBOT_TOKEN}" \
  "${NAUTOBOT_URL}/api/plugins/nautobot-aci-models/static-bindings/?encap_vid=120"
```

- Filters for related records accept an ID or a name, as in `?fabric=east&tenant=shop`. Names can repeat across fabrics, so add the fabric or use IDs. `null` finds records without one.
- `tenant`, `application`, `context`, `bridge_domain`, and `l3out` also work on records that only belong to them through a parent, such as static bindings.
- `has_device`, `has_vrf`, `has_vlan`, `has_controller`, `has_software_version`, `has_interface`, `has_prefix`, and `has_ip_address` tell whether a record is linked to Nautobot inventory, on record types that have such a link.
- Endpoint names match the list page addresses, such as `fabrics/`, `tenants/`, `contexts/`, `bridge-domains/`, `endpoint-groups/`, and `contracts/`. Nautobot's API browser at `/api/docs/` lists them all.
- When you create a child record, you must also send its `fabric` or `orchestrator` ID.
- `key` is optional. Without it, the key is made from the name: `East DC 1.0` becomes `east-dc-1-0`, and a second one becomes `east-dc-1-0-2`. Send your own key if you may repeat the request, because a repeated key is refused.
- `status` of a fabric or orchestrator is optional and defaults to `Active`.
- These requests save to Nautobot immediately, with no review. They never change a fabric, and are refused for records that follow a controller.
- `sync-runs/`, `observations/`, `ownerships/`, `findings/`, `fabric-events/`, and `endpoint-samples/` are read-only.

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

Both take the values from a complete run and go through a reviewed change:

1. List what the run found with `POST runs/{id}/adoption-preview/` and the body `{"mode": "adopt"}`. Each candidate has an `intent_key`. The response shows the first 100.
2. Send the same request with the keys you want:

    ```json
    {
      "mode": "adopt",
      "record_keys": [["AciTenant", ["Fabric", "north"], "shop"]]
    }
    ```

3. Save the change it returns with `POST changes/{id}/save-design/` and its digest.

To take over a whole tenant, it is easier to [put Nautobot in charge](what_changed.md#choose-who-is-in-charge) of it on its page.

## Workflow endpoints

| Method and path | Purpose | Success |
| --- | --- | --- |
| `GET intent-schema/` | JSON Schema for documents | `200` |
| `POST changes/` | Draft a change from a document or recipe | `200` |
| `GET changes/`, `GET changes/{id}/` | List changes, or read one with its result | `200` |
| `POST changes/{id}/prepare/` | Compare a draft with the fabric | `200` |
| `POST changes/{id}/deploy/` | Queue the deployment, or request approval | `200` |
| `POST changes/{id}/withdraw/` | Cancel a deployment that has not started | `200` |
| `POST changes/{id}/check-outcome/` | Find out what happened after contact was lost | `200` |
| `POST changes/{id}/undo/` | Draft the reverse of a deployed change | `200` |
| `POST changes/{id}/save-design/` | Save a draft in Nautobot only | `200` |
| `GET changes/{id}/ticket/` | Write-up for a ticket, in Markdown | `200` |
| `GET fabric-events/` | What changed on the fabric, with filters | `200` |
| `GET fabrics/{id}/design/`, `GET orchestrators/{id}/design/` | Download a design | `200` |
| `POST sources/{id}/test/` | Test a discovery source. The first test finds or creates its fabric, and returns its key | `200` |
| `POST sources/{id}/collect/` | Read the controller and compare. Responds when finished | `202` |
| `GET runs/{id}/` | Read a discovery run | `200` |
| `POST runs/{id}/adoption-preview/` | List records a run could track or adopt | `200` |

The last four need a [discovery source](discovery.md), permission to change it, and collection turned on.

[Troubleshooting](troubleshooting.md#api-errors) explains error responses.
