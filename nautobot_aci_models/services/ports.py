"""Find fabric ports from whatever people type: leaf and port, a vPC name, or a Nautobot device and interface."""

from __future__ import annotations

import re
from typing import Any

from nautobot.dcim.models import Interface

from nautobot_aci_models.choices import PathKindChoices
from nautobot_aci_models.models import AccessPath, Fabric, FabricNode, PathMember
from nautobot_aci_models.permissions import restrict_queryset

_LEAF_PORT = re.compile(
    r"^(?:leaf|node|switch)?[\s\-_]*(?P<node>\d{3,4})[\s/:,\-]+(?:port\s*)?(?:ethernet|eth|e)?\s*(?P<port>\d+/\d+(?:/\d+)?)$",
    re.IGNORECASE,
)
_PORT = re.compile(r"^(?:port\s*)?(?:ethernet|eth|e)?\s*(?P<port>\d+/\d+(?:/\d+)?)$", re.IGNORECASE)


class PortResolver:
    """Resolve port names on one fabric, loading its ports once."""

    def __init__(self, user: Any, fabric: Fabric) -> None:
        """Index the fabric's ports by leaf and port, bundle name and path.

        Args:
            user: Requesting user; only ports and devices they may view are found.
            fabric: Fabric to search.
        """
        self.user = user
        self.by_port: dict[tuple[int, str], AccessPath] = {}
        self.by_bundle: dict[str, list[AccessPath]] = {}
        self.by_path: dict[str, AccessPath] = {}
        paths = restrict_queryset(AccessPath.objects.filter(fabric=fabric), user)
        for path in paths.select_related("node", "protection_group__node_a", "protection_group__node_b"):
            self.by_path[path.path_key] = path
            if path.kind == PathKindChoices.PORT and path.node_id:
                port = f"{path.module}/{path.port}" + (f"/{path.subport}" if path.subport else "")
                self.by_port[(path.node.node_id, port)] = path
            elif path.bundle_name:
                self.by_bundle.setdefault(path.bundle_name.lower(), []).append(path)
        self.nodes: dict[str, int] = {}
        for node in FabricNode.objects.filter(fabric=fabric).select_related("device"):
            for name in (node.name, node.device.name if node.device_id else ""):
                if name:
                    self.nodes[name.lower()] = node.node_id

    def find(self, text: str) -> tuple[AccessPath | None, str]:
        """Return the port that a person described.

        Args:
            text: Such as ``101 1/8``, ``leaf-101 eth1/8``, ``web-vpc`` or ``server12 eno1``.

        Returns:
            The port, or ``None`` and the reason.
        """
        text = " ".join(text.split())
        if not text:
            return None, "Enter a port."
        if text in self.by_path:
            return self.by_path[text], ""
        match = _LEAF_PORT.match(text)
        if match:
            return self._on_leaf(int(match["node"]), match["port"])
        bundles = self.by_bundle.get(text.lower(), [])
        if len(bundles) == 1:
            return bundles[0], ""
        if bundles:
            return None, f"'{text}' exists on more than one leaf pair. Enter its APIC path instead."
        device, _, interface = text.rpartition(" ")
        if not device:
            return None, f"'{text}' isn't a known port, port channel or vPC on this fabric."
        port = _PORT.match(interface)
        if port and device.lower() in self.nodes:
            return self._on_leaf(self.nodes[device.lower()], port["port"])
        return self._behind_device(device, interface)

    def _on_leaf(self, node_id: int, port: str) -> tuple[AccessPath | None, str]:
        path = self.by_port.get((node_id, port))
        if path is not None:
            return path, ""
        if not any(node == node_id for node, _port in self.by_port):
            return None, f"Leaf {node_id} isn't on this fabric, or has no known ports."
        return None, f"Leaf {node_id} has no port {port}."

    def _behind_device(self, device: str, interface: str) -> tuple[AccessPath | None, str]:
        """Follow the cable from a server or switch interface recorded in Nautobot."""
        found = restrict_queryset(
            Interface.objects.filter(device__name__iexact=device, name__iexact=interface), self.user
        ).first()
        if found is None:
            return None, f"There is no interface {interface} on a device called {device}."
        ends = [found, getattr(found, "connected_endpoint", None)]
        members = PathMember.objects.filter(interface__in=[end.pk for end in ends if isinstance(end, Interface)])
        paths = {member.path_id: member.path for member in members.select_related("path")}
        known = [path for path in paths.values() if path.path_key in self.by_path]
        # A bundle member belongs to the bundle, never to its own port.
        bundles = [path for path in known if path.kind not in (PathKindChoices.PORT, PathKindChoices.FEX)]
        chosen = bundles or known
        if len(chosen) == 1:
            return chosen[0], ""
        if chosen:
            return None, f"{device} {interface} leads to more than one port. Enter the leaf and port instead."
        return None, f"{device} {interface} isn't cabled to a port on this fabric in Nautobot."
