# Architecture Decision Records

These are the main design choices, why they were made, and what they cost. The [design records](aci-plan.md) have the full detail.

## 1. The app never writes to a controller

**Decision:** The app produces plans. It has no code that changes APIC, NDO, or Nexus Dashboard.

**Why:** A mistake in a documentation tool should not cause an outage. It also means the app never needs write credentials.

**Cost:** Users need their own way to apply a plan.

## 2. Changes are previewed, then committed by digest

**Decision:** The wizard and workflow API save a review plan first. A commit must include that plan's SHA-256 digest, come from the same user, and happen within 30 minutes. It is refused if the data has changed since the preview.

**Why:** What gets saved is exactly what was reviewed.

**Cost:** An extra step. Nautobot's standard forms and model endpoints do not use this process.

## 3. Records are identified by structured keys, not database IDs

**Decision:** Each record has a key built from its type, parent, and name, such as `["Pod", ["Fabric", "east"], 1]`. A SHA-256 digest of the key is stored and used for lookups.

**Why:** Documents can move between Nautobot instances, and two fabrics can reuse the same names. The digest also behaves the same on PostgreSQL and MySQL, which treat upper and lower case differently.

**Cost:** Names that are part of a key cannot be changed after creation.

## 4. The intent and adapter code does not use Django

**Decision:** `intent/` and `adapters/` contain no database code.

**Why:** They can be tested without a database, and their output depends only on their input.

**Cost:** Field definitions exist in both the Django model and the record schema, and must be kept in step.

## 5. Views, forms, and serializers are generated

**Decision:** `registry_meta.py` lists every model. Its table, form, filters, serializer, and views are generated from that list.

**Why:** The app has more than 100 models. Generating these keeps them consistent and avoids thousands of lines of repeated code.

**Cost:** The classes are harder to find by searching, and pages are generic unless they are customized.

## 6. Unsupported designs block a vendor plan

**Decision:** If a plan would need something the adapter does not support, no plan is produced.

**Why:** A partial plan that looks complete is more dangerous than an error.

**Cost:** One unsupported record blocks a whole fabric. A [scoped export](../user/api_guide.md#export-part-of-a-fabric) is the way around it.

## 7. Settings live in the UI

**Decision:** Settings use Nautobot's Constance system, not `PLUGINS_CONFIG`.

**Why:** Administrators can change them without editing files or restarting.

**Cost:** They are stored in the database, so they are not tracked with your configuration files.

## 8. Discovery creates records it owns, and invents nothing

**Decision:** Population creates records with the authority `discovered` and refreshes only those. It never changes a local record or deletes anything. If an object refers to something the controller does not have, it is skipped and reported.

There are two exceptions, because real fabrics need them:

- A switch that configuration names but that has not joined the fabric becomes a placeholder. Its node ID is known, and without it every binding on that switch would be lost.
- A discovered static binding can have no domain. APIC accepts that, although it raises a fault. Local designs still require one.

**Why:** People must be able to trust both halves: that their own design is safe, and that discovered records describe the controller. A made-up vPC group ID or VRF would break that.

**Cost:** A fabric with leftovers imports incompletely until someone fixes it. The findings say what to fix.

## 9. One translation from APIC to intent

**Decision:** `adapters/apic_records.py` turns a whole snapshot into intent records. Population, drift comparison, and track or adopt all use its output.

**Why:** Most records combine several APIC objects, and some values, such as a binding's domain, can only be worked out from the rest of the snapshot. Separate translations would disagree.

**Cost:** The snapshot is held in memory. A fabric with 14,000 objects takes about a second.
