"""Helper that proves a design survives export and import under a new root key."""

from __future__ import annotations

import json
from typing import Any

from nautobot_aci_models.services.exporter import export_intent_document
from nautobot_aci_models.services.planner import draft_change, save_design


def assert_design_can_be_copied(test: Any, user: Any, root: Any) -> None:
    """Export ``root``, import it as a new root, and compare the two exports.

    Links to Nautobot core objects are left out because their aliases are mapped per root.

    Args:
        test: Running test case.
        user: Superuser that owns the change.
        root: Fabric or Orchestrator to copy.
    """
    exported, findings = export_intent_document(user, root)
    test.assertIsNotNone(exported, [f.message for f in findings])
    for record in exported["records"]:
        record["refs"] = {name: value for name, value in record["refs"].items() if '"core":' not in json.dumps(value)}
    root_type = type(root).__name__
    renamed = json.dumps(exported).replace(
        json.dumps([root_type, root.key]), json.dumps([root_type, f"{root.key}-copy"])
    )
    expected = json.loads(renamed)

    change, findings = draft_change(user, document=expected)
    test.assertIsNotNone(change, [f"{f.record_key}: {f.message}" for f in findings])
    test.assertEqual(change.counts["create"], len(expected["records"]))
    save_design(user, change, digest=change.digest)
    copied, findings = export_intent_document(user, type(root).objects.get(key=f"{root.key}-copy"))
    test.assertIsNotNone(copied, [f.message for f in findings])
    by_key = {json.dumps(r["key"]): r for r in copied["records"]}
    for record in expected["records"]:
        with test.subTest(record=record["key"]):
            test.assertEqual(by_key.get(json.dumps(record["key"])), record)
