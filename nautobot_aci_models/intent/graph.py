"""Deterministic topological graph sort, cycle detection, and dependency closure (zero ORM imports)."""

from __future__ import annotations

import heapq
from collections import defaultdict
from typing import Any

from nautobot_aci_models.intent.canonical import canonical_json_bytes
from nautobot_aci_models.intent.codes import FindingCode, FindingItem, FindingSeverity
from nautobot_aci_models.intent.registry import extract_record_dependencies


class DependencyCycleError(ValueError):
    """Raised when a dependency graph contains a cycle."""

    def __init__(self, cycle_keys: list[list[Any]]) -> None:
        """Initialize with the participating cycle keys."""
        self.cycle_keys = cycle_keys
        super().__init__(f"Dependency cycle detected involving {len(cycle_keys)} record(s): {cycle_keys}")


def sort_records_topologically(
    records: list[dict[str, Any]],
    *,
    external_keys: set[bytes] | None = None,
    allow_missing_external: bool = False,
) -> tuple[list[dict[str, Any]], list[FindingItem]]:
    """Order intent records deterministically by topological layer, then canonical key bytes.

    Guarantees identical byte order regardless of input record ordering. Detects
    missing internal references and cycles explicitly.

    Args:
        records: List of normalized intent record dicts.
        external_keys: Optional set of canonical key bytes known to exist outside this batch.
        allow_missing_external: If True, references not in ``records`` or ``external_keys``
            are ignored rather than flagged as missing.

    Returns:
        Tuple ``(ordered_records, findings)``.
    """
    ext = external_keys or set()
    by_key: dict[bytes, dict[str, Any]] = {}
    findings: list[FindingItem] = []

    for rec in records:
        kb = canonical_json_bytes(rec["key"])
        by_key[kb] = rec

    in_degree: dict[bytes, int] = {kb: 0 for kb in by_key}
    dependents: dict[bytes, list[bytes]] = defaultdict(list)

    for kb, rec in by_key.items():
        for dep_key in extract_record_dependencies(rec):
            dep_b = canonical_json_bytes(dep_key)
            if dep_b in by_key:
                in_degree[kb] += 1
                dependents[dep_b].append(kb)
            elif dep_b not in ext and not allow_missing_external:
                findings.append(
                    FindingItem(
                        code=FindingCode.MISSING_REFERENCE,
                        severity=FindingSeverity.ERROR,
                        record_key=rec["key"],
                        message=f"Referenced record {dep_key} is missing from the document and database.",
                    )
                )

    # Layer-by-layer Kahn's algorithm with deterministic canonical byte ordering within each layer.
    current_layer: list[bytes] = sorted(kb for kb, deg in in_degree.items() if deg == 0)
    ordered: list[dict[str, Any]] = []

    while current_layer:
        next_layer_heap: list[bytes] = []
        for kb in current_layer:
            ordered.append(by_key[kb])
            for child_kb in dependents.get(kb, ()):
                in_degree[child_kb] -= 1
                if in_degree[child_kb] == 0:
                    heapq.heappush(next_layer_heap, child_kb)
        current_layer = []
        while next_layer_heap:
            current_layer.append(heapq.heappop(next_layer_heap))

    if len(ordered) != len(by_key):
        remaining = sorted(kb for kb, deg in in_degree.items() if deg > 0)
        cycle_keys = [by_key[kb]["key"] for kb in remaining]
        findings.append(
            FindingItem(
                code=FindingCode.CYCLE_DETECTED,
                severity=FindingSeverity.ERROR,
                record_key=cycle_keys[0],
                message=f"Dependency cycle detected among {len(cycle_keys)} record(s): {cycle_keys}.",
            )
        )
        return [], findings

    return ordered, findings


def resolve_dependency_closure(
    all_records: list[dict[str, Any]],
    target_keys: list[list[Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[FindingItem]]:
    """Compute the transitive dependency closure for ``target_keys`` and sort topologically.

    Args:
        all_records: Complete universe of accessible normalized records.
        target_keys: Optional subset of keys to export; ``None`` exports all records.

    Returns:
        Tuple ``(ordered_closure_records, findings)``.
    """
    by_key = {canonical_json_bytes(r["key"]): r for r in all_records}
    if target_keys is None:
        return sort_records_topologically(all_records)

    selected: dict[bytes, dict[str, Any]] = {}
    findings: list[FindingItem] = []
    stack: list[list[Any]] = list(target_keys)

    while stack:
        key = stack.pop()
        kb = canonical_json_bytes(key)
        if kb in selected:
            continue
        rec = by_key.get(kb)
        if rec is None:
            findings.append(
                FindingItem(
                    code=FindingCode.MISSING_REFERENCE,
                    severity=FindingSeverity.BLOCKING,
                    record_key=key,
                    message=f"Required dependency {key} is missing or not visible to the caller.",
                )
            )
            continue
        selected[kb] = rec
        for dep_key in extract_record_dependencies(rec):
            dep_b = canonical_json_bytes(dep_key)
            if dep_b not in selected:
                stack.append(dep_key)

    if any(f.is_blocking for f in findings):
        return [], findings

    return sort_records_topologically(list(selected.values()))


def detect_graph_cycles(edges: list[tuple[str, str]]) -> list[list[str]]:
    """Detect directed cycles in a generic string-node adjacency graph.

    Used for ``TemplateDependency``, ``ContractInheritance``, and ``ServiceGraph`` edges.

    Args:
        edges: List of ``(source, target)`` directed edges.

    Returns:
        List of cycles (each represented as an ordered list of node IDs); empty if acyclic.
    """
    adj: dict[str, list[str]] = defaultdict(list)
    nodes: set[str] = set()
    for src, dst in edges:
        adj[src].append(dst)
        nodes.add(src)
        nodes.add(dst)

    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    path: list[str] = []
    cycles: list[list[str]] = []

    def _dfs(node: str) -> None:
        state[node] = 1
        path.append(node)
        for nxt in sorted(adj.get(node, ())):
            st = state.get(nxt, 0)
            if st == 1:
                idx = path.index(nxt)
                cycles.append(path[idx:] + [nxt])
            elif st == 0:
                _dfs(nxt)
        path.pop()
        state[node] = 2

    for n in sorted(nodes):
        if state.get(n, 0) == 0:
            _dfs(n)
    return cycles
