# Extending the App

This page shows where to add things. [Open an issue](https://github.com/eric-fetty/nautobot-app-aci-models/issues) before you start on a larger change, so you can agree on the approach.

## How the code is organized

| Package | Responsibility | May use the Django ORM? |
| --- | --- | --- |
| `intent/` | Document format, recipes, path parsing, finding codes | No |
| `adapters/` | Reading controller responses, and turning records into APIC objects | No |
| `models/` | Database models and single-record validation | Yes |
| `services/` | Drafting, deploying, undo, approvals, history, validation, traces, discovery | Yes |
| `api/`, `views.py`, `jobs.py` | Thin entry points that call the services | Yes |

Keep `intent/` and `adapters/` free of Django imports. That lets them be tested quickly, without a database.

Tables, forms, filters, serializers, views, and routes are generated for each model from `registry_meta.py`. You will not find a hand-written form or view for each one.

## Add a field to a model

1. Add the field in `models/`, with an explicit `verbose_name`.
2. Add it to the record's entry in `RECORD_SCHEMAS` in `intent/registry.py`. Without this, imports reject the field and exports drop it.
3. Create the migration with `invoke makemigrations`. Check that it depends only on this app's previous migration, unless the field links to a core model.
4. Test that a document using the field can be drafted, saved, and downloaded unchanged.

## Add a model

Do everything above, and also:

1. Give the model an `intent_type`, and implement `get_intent_key()`. Follow a similar model in the same file.
2. Export it from `models/__init__.py`.
3. Add a `ModelRouteSpec` in `registry_meta.py`. The app refuses to start if a model has no route.
4. Map its key to fields in `_assign_key_parts_to_model()` in `services/planner.py`.
5. Add a menu entry in `navigation.py` if users will create it directly.
6. Add it to the seeded permissions in a new data migration. Do not edit a migration that has been released.

## Add a recipe

A recipe is a function that takes arguments and returns a document and a list of findings.

1. Write `compile_<name>()` in `intent/recipes.py`. It must give the same output for the same input, and must not read the database.
2. Register it in `RECIPE_COMPILERS`.
3. Add tests for a valid input, and for each input it should reject.
4. Document it in the [API guide](../user/api_guide.md#recipes).

## Add a finding code

1. Add the code to `FindingCode`, and a fix to `REMEDIATION_GUIDE`, in `intent/codes.py`.
2. Report it from `validate_fabric()` or `validate_orchestrator()` in `services/validation.py`.
3. Add it to [Troubleshooting](../user/troubleshooting.md#finding-codes).

Do not rename existing codes, because people's scripts depend on them.

## Import more from APIC

1. Add the class to a dataset in `APIC_DATASET_CLASSES` in `adapters/apic.py`. An APIC that does not know a class rejects the request and fails the run, so check that every supported release has it.
2. In `adapters/apic_records.py`, teach `resolve_key()` which record the object describes. Named tenant objects need only a line in `_CHILD_RULES`.
3. Add the fields and references in the matching `read_` method. Use `add()` for an object that describes a record, and `mention()` for one that only refers to it.
4. If the record type is new, add it to `_RECORD_TYPE_DATASETS`. List every dataset that must be read before a missing record can be called missing.
5. Add made-up objects to `tests/test_population.py`. Never paste output from a real fabric.
6. Update [What is imported](../user/discovery.md#what-is-imported).

## Deploy more to APIC

`adapters/apic_deploy.py` turns record operations into APIC objects. It has no Django code, so you can test it with plain dictionaries.

1. Map the fields in `APIC_ATTRIBUTE_MAPS` in `adapters/apic_mapping.py`. Reading and deploying share this map. A field without a mapping is reported to the user, and never dropped silently.
2. Add the class to the DN prefixes in `adapters/apic_deploy.py`, and remove whatever `why_unwritable()` says about it.
3. Add the object to `tests/fake_apic.py`, and test that a deployment and its undo leave the fake controller exactly as it was.
4. Try it on a real lab APIC. The fake cannot tell you what APIC refuses.

Then update [What can be deployed](../user/changes.md#what-can-be-deployed) and the [Compatibility Matrix](../admin/compatibility_matrix.md).

## Add a way to create changes

A service that creates changes returns record operations, or a document for `draft_change()`. Give it to `store_change_for()` in `services/deployer.py`, and send the user to the change's page. Reviewing, deploying, approval, undo, and the ticket text then work without more code. `services/retire.py` is a short example.
