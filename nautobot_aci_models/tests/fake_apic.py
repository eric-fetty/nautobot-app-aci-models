"""In-memory APIC that follows the rules confirmed on a real 6.0 controller."""

from __future__ import annotations

import copy
from typing import Any

from nautobot_aci_models.adapters.apic_deploy import ancestors, class_of
from nautobot_aci_models.services.transport import ChangeRejectedError, TransportError


class FakeApic:
    """Stores objects by DN and applies each request completely or not at all."""

    def __init__(self, objects: dict[str, dict[str, str]] | None = None) -> None:
        """Start with some existing objects."""
        self.objects = {dn: dict(attributes) for dn, attributes in (objects or {}).items()}
        self.sent: list[dict[str, Any]] = []
        self.audit: list[dict[str, str]] = []
        self.endpoints: dict[str, list[dict[str, str]]] = {}
        self.faults: dict[str, list[dict[str, Any]]] = {}
        # "before" loses contact without applying the request, "after" applies it first.
        self.lose_contact = ""
        self.reject = ""
        self.unreadable = False
        self.before_send = lambda: None

    def close(self) -> None:
        """End the session."""

    def read_objects(self, dns: list[str]) -> dict[str, dict[str, str] | None]:
        """Return current attributes."""
        if self.unreadable:
            raise TransportError("TIMEOUT", "Controller request timed out.")
        return {dn: {"dn": dn, **self.objects[dn]} if dn in self.objects else None for dn in dns}

    def read_tree(self, dn: str) -> dict[str, Any] | None:
        """Return an object with everything below it, without DNs, as APIC does."""
        if dn not in self.objects:
            return None
        children = [other for other in self.objects if ancestors(other) and ancestors(other)[-1] == dn]
        return {
            class_of(dn): {
                "attributes": {"dn": "", **self.objects[dn]},
                "children": [self.read_tree(child) for child in children],
            }
        }

    def read_related(self, dn: str, query: str) -> list[dict[str, Any]]:
        """Return learned endpoints, or prepared faults."""
        if "faults" in query:
            return self.faults.get(dn, [])
        if "rsp-subtree=full" in query:
            return [self.read_tree(dn)] if dn in self.objects else []
        return [{"fvCEp": {"attributes": item}} for item in self.endpoints.get(dn, [])]

    def read_audit_log(self, since: str, until: str = "") -> list[dict[str, str]]:
        """Return prepared audit records."""
        del since, until
        return self.audit

    def send(self, path: str, body: dict[str, Any]) -> None:
        """Apply one request."""
        del path
        self.before_send()
        self.sent.append(copy.deepcopy(body))
        if self.reject:
            raise ChangeRejectedError("REJECTED", self.reject)
        if self.lose_contact == "before":
            raise TransportError("TIMEOUT", "Controller request timed out.")
        state = copy.deepcopy(self.objects)
        self._apply(state, body, "uni")
        self.objects = state
        if self.lose_contact == "after":
            raise TransportError("TIMEOUT", "Controller request timed out.")

    def _apply(self, state: dict[str, dict[str, str]], node: dict[str, Any], parent: str) -> None:
        cls, content = next(iter(node.items()))
        if next(iter(content)) != "attributes":
            raise ChangeRejectedError("REJECTED", "Attributes are missing, they must be specified first.")
        attributes = dict(content["attributes"])
        dn = attributes.pop("dn", "") or self._name(cls, attributes, parent)
        status = attributes.pop("status", "")
        if status == "deleted":
            for other in [item for item in state if item == dn or dn in ancestors(item)]:
                del state[other]
            return
        if status == "created" and dn in state:
            raise ChangeRejectedError("REJECTED", f"object {dn} already exists.")
        if status == "modified" and dn not in state:
            raise ChangeRejectedError("REJECTED", f"object not found: {dn}")
        state.setdefault(dn, {}).update(attributes)
        for child in content.get("children", []):
            self._apply(state, child, dn)

    @staticmethod
    def _name(vendor_class: str, attributes: dict[str, str], parent: str) -> str:
        """Work out the DN of a restored child from its naming attribute."""
        names = {
            "fvAEPg": lambda: f"epg-{attributes['name']}",
            "fvSubnet": lambda: f"subnet-[{attributes['ip']}]",
            "fvRsPathAtt": lambda: f"rspathAtt-[{attributes['tDn']}]",
            "fvRsDomAtt": lambda: f"rsdomAtt-[{attributes['tDn']}]",
            "fvRsBd": lambda: "rsbd",
            "fvRsCtx": lambda: "rsctx",
            "fvRsProv": lambda: f"rsprov-{attributes['tnVzBrCPName']}",
            "fvRsCons": lambda: f"rscons-{attributes['tnVzBrCPName']}",
            "vzSubj": lambda: f"subj-{attributes['name']}",
            "vzEntry": lambda: f"e-{attributes['name']}",
            "vzRsSubjFiltAtt": lambda: f"rssubjFiltAtt-{attributes['tnVzFilterName']}",
        }
        return f"{parent}/{names[vendor_class]()}"
