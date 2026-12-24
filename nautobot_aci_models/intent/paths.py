"""APIC access path DN builder and bracket-aware parser (zero ORM imports)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from nautobot_aci_models.intent.canonical import CanonicalCodecError, validate_aci_name

_ETH_RE = re.compile(r"^eth(?P<module>[1-9]\d*)/(?P<port>[1-9]\d*)(?:/(?P<subport>[1-9]\d*))?$")
_POD_RE = re.compile(r"^pod-(?P<pod>[1-9]\d*)$")
_PATHS_RE = re.compile(r"^paths-(?P<node>[1-9]\d*)$")
_PROTPATHS_RE = re.compile(r"^protpaths-(?P<node_a>[1-9]\d*)-(?P<node_b>[1-9]\d*)$")
_EXTPATHS_RE = re.compile(r"^extpaths-(?P<fex>[1-9]\d*)$")


@dataclass(frozen=True)
class ParsedAccessPath:
    """Structured representation of a canonical APIC access path target DN."""

    pod_number: int
    kind: str  # port | pc | vpc | fex
    node_id: int | None = None
    peer_node_id: int | None = None
    fex_id: int | None = None
    module: int | None = None
    port: int | None = None
    subport: int | None = None
    bundle_name: str = ""

    @property
    def canonical_dn(self) -> str:
        """Build the canonical APIC path target DN string.

        Returns:
            Canonical path DN such as ``topology/pod-1/paths-101/pathep-[eth1/7]``.
        """
        return build_access_path_dn(self)


def split_dn_segments(dn: str) -> list[str]:
    """Split an APIC Distinguished Name on ``/`` while respecting bracket nesting depth.

    Never splits slashes inside ``[...]`` segments, including nested relation DNs
    such as ``uni/tn-shop/ap-store/epg-web/rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/7]]``.

    Args:
        dn: Distinguished name string.

    Returns:
        Ordered list of top-level DN segments.
    """
    if not isinstance(dn, str) or not dn.strip() or dn != dn.strip():
        raise CanonicalCodecError("DN must be a non-empty trimmed string.")
    segments: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in dn:
        if ch == "[":
            depth += 1
            current.append(ch)
        elif ch == "]":
            depth -= 1
            if depth < 0:
                raise CanonicalCodecError(f"Unbalanced closing bracket in DN '{dn}'.")
            current.append(ch)
        elif ch == "/" and depth == 0:
            seg = "".join(current)
            if not seg:
                raise CanonicalCodecError(f"Empty segment in DN '{dn}'.")
            segments.append(seg)
            current = []
        else:
            current.append(ch)
    if depth != 0:
        raise CanonicalCodecError(f"Unbalanced opening bracket in DN '{dn}'.")
    tail = "".join(current)
    if not tail:
        raise CanonicalCodecError(f"Trailing slash or empty segment in DN '{dn}'.")
    segments.append(tail)
    return segments


def extract_rspath_target(relation_dn: str) -> str:
    """Extract the inner target path DN from a nested ``rspathAtt-[...]`` DN.

    Args:
        relation_dn: Full or relative ``fvRsPathAtt`` DN.

    Returns:
        Extracted inner target path DN.
    """
    segments = split_dn_segments(relation_dn)
    last = segments[-1]
    if not (last.startswith("rspathAtt-[") and last.endswith("]")):
        raise CanonicalCodecError(f"DN '{relation_dn}' does not end with a valid rspathAtt-[...] segment.")
    inner = last[len("rspathAtt-[") : -1]
    if not inner:
        raise CanonicalCodecError(f"Empty rspathAtt target in DN '{relation_dn}'.")
    return inner


def build_access_path_dn(path: ParsedAccessPath) -> str:
    """Build a canonical APIC target path DN from a ``ParsedAccessPath``.

    Args:
        path: Structured access path fields.

    Returns:
        Canonical target path DN string.
    """
    if path.pod_number < 1:
        raise CanonicalCodecError("pod_number must be a positive integer.")

    if path.kind == "port":
        if path.node_id is None or path.module is None or path.port is None:
            raise CanonicalCodecError("Physical port path requires node_id, module, and port.")
        if path.peer_node_id is not None or path.fex_id is not None or path.bundle_name:
            raise CanonicalCodecError("Physical port path cannot set peer_node_id, fex_id, or bundle_name.")
        coord = f"eth{path.module}/{path.port}" + (f"/{path.subport}" if path.subport else "")
        return f"topology/pod-{path.pod_number}/paths-{path.node_id}/pathep-[{coord}]"

    if path.kind == "fex":
        if path.node_id is None or path.fex_id is None or path.module is None or path.port is None:
            raise CanonicalCodecError("FEX path requires node_id, fex_id, module, and port.")
        if path.peer_node_id is not None or path.bundle_name:
            raise CanonicalCodecError("FEX path cannot set peer_node_id or bundle_name.")
        coord = f"eth{path.module}/{path.port}" + (f"/{path.subport}" if path.subport else "")
        return f"topology/pod-{path.pod_number}/paths-{path.node_id}/extpaths-{path.fex_id}/pathep-[{coord}]"

    if path.kind == "pc":
        if path.node_id is None or not path.bundle_name:
            raise CanonicalCodecError("Port-channel path requires node_id and bundle_name.")
        if path.peer_node_id is not None or path.fex_id is not None or path.module is not None or path.port is not None:
            raise CanonicalCodecError("Port-channel path cannot set peer_node_id, fex_id, or port coordinates.")
        name = validate_aci_name(path.bundle_name, "bundle_name")
        return f"topology/pod-{path.pod_number}/paths-{path.node_id}/pathep-[{name}]"

    if path.kind == "vpc":
        if path.node_id is None or path.peer_node_id is None or not path.bundle_name:
            raise CanonicalCodecError("vPC path requires node_id, peer_node_id, and bundle_name.")
        if path.node_id == path.peer_node_id:
            raise CanonicalCodecError("vPC path requires two distinct leaf node IDs.")
        if path.fex_id is not None or path.module is not None or path.port is not None:
            raise CanonicalCodecError("vPC path cannot set fex_id or port coordinates.")
        low, high = sorted((path.node_id, path.peer_node_id))
        name = validate_aci_name(path.bundle_name, "bundle_name")
        return f"topology/pod-{path.pod_number}/protpaths-{low}-{high}/pathep-[{name}]"

    raise CanonicalCodecError(f"Unsupported access path kind '{path.kind}'.")


def parse_access_path_dn(dn: str) -> ParsedAccessPath:
    """Parse a canonical APIC access path target DN into a ``ParsedAccessPath``.

    Supports:
    - ``topology/pod-1/paths-101/pathep-[eth1/7]`` (and breakout ``eth1/7/1``)
    - ``topology/pod-1/paths-101/pathep-[pc-db]``
    - ``topology/pod-1/protpaths-101-102/pathep-[vpc-db]``
    - ``topology/pod-1/paths-101/extpaths-110/pathep-[eth1/7]``

    Args:
        dn: Target path DN string.

    Returns:
        Structured ``ParsedAccessPath``.
    """
    segments = split_dn_segments(dn)
    if len(segments) not in (4, 5) or segments[0] != "topology":
        raise CanonicalCodecError(f"Invalid access path DN '{dn}'.")

    pod_match = _POD_RE.match(segments[1])
    if not pod_match:
        raise CanonicalCodecError(f"Invalid pod segment '{segments[1]}' in DN '{dn}'.")
    pod_number = int(pod_match.group("pod"))

    pathep_seg = segments[-1]
    if not (pathep_seg.startswith("pathep-[") and pathep_seg.endswith("]")):
        raise CanonicalCodecError(f"Invalid pathep segment '{pathep_seg}' in DN '{dn}'.")
    ep_value = pathep_seg[len("pathep-[") : -1]
    if not ep_value or "[" in ep_value or "]" in ep_value:
        raise CanonicalCodecError(f"Invalid pathep value '{ep_value}' in DN '{dn}'.")

    if len(segments) == 5:
        paths_match = _PATHS_RE.match(segments[2])
        fex_match = _EXTPATHS_RE.match(segments[3])
        eth_match = _ETH_RE.match(ep_value)
        if not (paths_match and fex_match and eth_match):
            raise CanonicalCodecError(f"Invalid FEX access path DN '{dn}'.")
        return ParsedAccessPath(
            pod_number=pod_number,
            kind="fex",
            node_id=int(paths_match.group("node")),
            fex_id=int(fex_match.group("fex")),
            module=int(eth_match.group("module")),
            port=int(eth_match.group("port")),
            subport=int(eth_match.group("subport")) if eth_match.group("subport") else None,
        )

    prot_match = _PROTPATHS_RE.match(segments[2])
    if prot_match:
        node_a = int(prot_match.group("node_a"))
        node_b = int(prot_match.group("node_b"))
        if node_a >= node_b:
            raise CanonicalCodecError(f"vPC protpaths must be ordered ascending distinct node IDs in '{dn}'.")
        if _ETH_RE.match(ep_value):
            raise CanonicalCodecError(f"vPC pathep must be a bundle policy group name, not '{ep_value}'.")
        return ParsedAccessPath(
            pod_number=pod_number,
            kind="vpc",
            node_id=node_a,
            peer_node_id=node_b,
            bundle_name=validate_aci_name(ep_value, "bundle_name"),
        )

    paths_match = _PATHS_RE.match(segments[2])
    if not paths_match:
        raise CanonicalCodecError(f"Invalid paths segment '{segments[2]}' in DN '{dn}'.")
    node_id = int(paths_match.group("node"))

    eth_match = _ETH_RE.match(ep_value)
    if eth_match:
        return ParsedAccessPath(
            pod_number=pod_number,
            kind="port",
            node_id=node_id,
            module=int(eth_match.group("module")),
            port=int(eth_match.group("port")),
            subport=int(eth_match.group("subport")) if eth_match.group("subport") else None,
        )

    return ParsedAccessPath(
        pod_number=pod_number,
        kind="pc",
        node_id=node_id,
        bundle_name=validate_aci_name(ep_value, "bundle_name"),
    )


def describe_access_path(dn: str) -> str:
    """Describe an access path DN the way an engineer would say it.

    Args:
        dn: Target path DN string.

    Returns:
        Label such as ``Leaf 101 · eth1/7 (Pod 1)``, or ``dn`` unchanged if it is not a valid access path.
    """
    try:
        path = parse_access_path_dn(dn)
    except CanonicalCodecError:
        return dn
    if path.kind == "vpc":
        target = f"Leaves {path.node_id} + {path.peer_node_id} · vPC {path.bundle_name}"
    elif path.kind == "pc":
        target = f"Leaf {path.node_id} · Port channel {path.bundle_name}"
    else:
        port = f"eth{path.module}/{path.port}" + (f"/{path.subport}" if path.subport else "")
        fex = f"FEX {path.fex_id} · " if path.kind == "fex" else ""
        target = f"Leaf {path.node_id} · {fex}{port}"
    return f"{target} (Pod {path.pod_number})"
