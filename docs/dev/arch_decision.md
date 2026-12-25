# Architecture Decision Records

These are the main design choices, why they were made, and what they cost. The [design records](aci-plan.md) have the full detail.

## 1. The app writes to APIC only through reviewed changes

**Decision:** One job, `AciDeployChangeJob`, can change an APIC. It sends the exact objects a person reviewed, one all-or-nothing request per tenant, and reads them back. It is off by default, and needs a separate write account and its own permission. NDO and Nexus Dashboard are never changed.

This replaces the original decision that the app never writes to a controller, and exports plans instead.

**Why:** Exported plans left the hard part to people: downloading a file, and writing a script to apply it. Nobody could undo a change, or tell whether it had worked. A narrow, checked write path is safer than many home-made ones.

**Cost:** The app now holds write credentials, by reference, on installations that use this. It covers common tenant policy only.

## 2. What is saved or sent is exactly what was reviewed

**Decision:** Every change starts as a stored draft. Saving requires its SHA-256 digest. Deploying requires a second digest over the APIC objects and the live values they were compared with. The affected objects are read again right before sending, and any difference stops the deployment.

**Why:** A review means nothing if the data can change afterwards. The digest is also what an approver approves.

**Cost:** An extra step. Nautobot's standard forms and model endpoints do not use this process, and never change a fabric.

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

**Keys:** Nautobot's `AutoSlugField` fills a slug while saving, which is too late here, because a record's identity is computed from its key and checked before that. `fill_key()` in `models/base.py` therefore does it during validation, by the same rules. The form has its own script for the same reason: Nautobot's suggests `a1_east` where the server makes `1-east`, and does not work in inline forms.

**Cost:** The classes are harder to find by searching, and pages are generic unless they are customized.

## 6. Unsupported objects block a deployment

**Decision:** A change that contains something the app cannot write is not deployed at all.

**Why:** Half a change that looks complete is more dangerous than an error.

**Cost:** One unsupported record blocks the whole change. Split it, or save it in Nautobot and do that part by hand.

## 7. Settings live in the UI

**Decision:** Settings use Nautobot's Constance system, not `PLUGINS_CONFIG`.

**Why:** Administrators can change them without editing files or restarting.

**Cost:** They are stored in the database, so they are not tracked with your configuration files.

## 8. Discovery creates records it owns, and invents nothing

**Decision:** Population creates records with the authority `discovered` and refreshes only those. It never changes a local record or deletes anything. If an object refers to something the controller does not have, it is skipped and reported.

There are exceptions, because real fabrics need them:

- A switch that configuration names but that has not joined the fabric becomes a placeholder. Its node ID is known, and without it every binding on that switch would be lost.
- A discovered record can lack what the APIC accepts it without: the VRF of a bridge domain or L3Out, the domain of a binding or L3Out, or the protection group of a vPC path. A finding says so. Local designs still require all of them.
- The fabric record belongs to people, so discovery only fills in its blank fields.

**Why:** People must be able to trust both halves: that their own design is safe, and that discovered records describe the controller. A made-up vPC group ID or VRF would break that.

**Cost:** A fabric with leftovers imports incompletely until someone fixes it. The findings say what to fix.

## 9. One translation from APIC to intent

**Decision:** `adapters/apic_records.py` turns a whole snapshot into intent records. Population, drift comparison, and track or adopt all use its output.

**Why:** Most records combine several APIC objects, and some values, such as a binding's domain, can only be worked out from the rest of the snapshot. Separate translations would disagree.

**Cost:** The snapshot is held in memory. A fabric with 14,000 objects takes about a second.

## 10. Undo stores real values, not a recipe

**Decision:** A change stores the live values it replaces. For anything it removes, it stores the complete configuration of the object and everything below it. Undo sends those values back.

**Why:** Working out the opposite of a change from the design would lose every setting the app does not model.

**Cost:** Changes that remove large applications take more space. Objects with passwords cannot be removed, because APIC never returns them.

## 11. Nautobot changes only after the fabric is confirmed

**Decision:** Records are updated after the objects were read back, and only those that were confirmed. If contact is lost, the change is marked as unknown until the fabric has been read.

**Why:** Nautobot must describe what is on the fabric, not what somebody hoped would be there.

**Cost:** A deployment takes a few seconds longer.

## 12. Approval uses Nautobot's job approvals

**Decision:** Deployments that need approval are scheduled jobs with an approval workflow definition that the app creates. The job checks the approval again when it runs, and does not count the requester's own.

**Why:** Administrators already know that system, and can add groups and stages without this app. The second check matters because jobs can also be started from code.

**Cost:** Approvals follow Nautobot's rules for scheduled jobs, such as one definition per job.

## 13. Discovery may fill in Nautobot's inventory, but only when asked

**Decision:** Each discovery source has a setting for Nautobot's own objects: off, link, or link and fill. It starts as off. Only exact matches count, blank fields are filled in but nothing is overwritten, and nothing is deleted. VRFs and tenants are linked only through a mapping that a person made.

**Why:** Devices and addresses often come from another source of truth, so writing to them must be a choice. Discovered records are read-only, so without this nobody could link them to a device.

**Cost:** What discovery filled in earlier counts as an entry too. After an upgrade, a device keeps its old software version, and a finding says that it runs another one.

## 14. A field is blank only if it is blank on the APIC

**Decision:** `adapters/apic_coverage.py` lists every field and class that discovery does not import, with the reason. A test fails when something is neither imported nor listed. A setting that is removed on the APIC becomes blank in Nautobot, but only if the run read the class that would carry it.

**Why:** Earlier versions ignored settings silently, so people could not tell a missing value from a blank one.

**Cost:** Adding a field takes one more decision. Runs have to record which classes they read, because releases differ.

## 15. The first connection gives a source its fabric

**Decision:** An APIC source can be saved without a fabric. Its first verified connection links the fabric that is clearly the same, or creates one, and remembers the cluster's identity. It takes no fabric that another source reads, and does not choose between two. A dry run creates nothing: it reads the APIC, does the first run in a transaction, and undoes it.

**Why:** The APIC already states its fabric's name, release, and ID. Asking people to type them first was extra work, and invited mistakes.

**Cost:** Everything that reads a source has to expect one without a fabric. Fabrics that share the APIC's default name need one manual step. A run that stops for such a reason stores no names, because people who may not see those fabrics can open the run. The names are in the job log.
