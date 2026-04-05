"""
phase2/topological_sort.py — Topological sort of the project dependency graph.

Produces the conversion order: a sequence of filenames where every file
appears after all files it depends on. This is the order in which files
must be converted (Phase 5) — macro libraries first, upstream data files
next, downstream analytics files last.

Algorithm: Kahn's algorithm (iterative BFS).
  - O(V + E) — suitable for large banking projects.
  - Produces a stable, deterministic order (sorted alphabetically among
    nodes with equal priority).
  - Detects and reports all cycles (rare but possible in macro libraries).

The sort respects run_order as a tie-breaker: when multiple files are
available at the same "depth" in the graph, they are ordered by their
original run_order number, then alphabetically.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ConversionPlan:
    """Result of topological sort."""
    order: list[str]                  # filenames in conversion order
    cycles: list[list[str]]           # detected circular dependency chains
    level_map: dict[str, int]         # filename → topological depth level
    warnings: list[str] = field(default_factory=list)

    def is_valid(self) -> bool:
        return len(self.cycles) == 0

    def summary(self) -> dict:
        return {
            "total_files": len(self.order),
            "has_cycles": len(self.cycles) > 0,
            "cycle_count": len(self.cycles),
            "depth_levels": max(self.level_map.values(), default=0) + 1 if self.level_map else 0,
            "warnings": self.warnings,
        }


def topological_sort(graph: dict) -> ConversionPlan:
    """
    Produce a valid conversion order from the project dependency graph.

    Parameters
    ----------
    graph : the graph dict produced by GraphAssembler.build()

    Returns
    -------
    ConversionPlan
    """
    files = graph.get("files", {})
    if not files:
        return ConversionPlan(order=[], cycles=[], level_map={})

    # ---- Build adjacency: file A depends on file B if A consumes a dataset B produces ----
    # We need: for each file, which files must precede it?
    dataset_producer: dict[str, str] = {}  # dataset_name → filename
    for ds_name, ds_node in graph.get("datasets", {}).items():
        producer = ds_node.get("produced_by", "EXTERNAL")
        if producer != "EXTERNAL":
            dataset_producer[ds_name] = producer

    macro_definer: dict[str, str] = {}   # macro_name → filename
    for macro_name, macro_node in graph.get("macros", {}).items():
        definer = macro_node.get("defined_in", "")
        if definer:
            macro_definer[macro_name] = definer

    # Prerequisite map: filename → set of filenames it depends on
    prereqs: dict[str, set[str]] = {fname: set() for fname in files}

    for fname, fnode in files.items():
        # Dataset dependencies
        for ds_name in fnode.get("consumes", []):
            producer = dataset_producer.get(ds_name)
            if producer and producer != fname and producer in files:
                prereqs[fname].add(producer)

        # Macro dependencies
        for macro_name in fnode.get("calls_macros", []):
            definer = macro_definer.get(macro_name)
            if definer and definer != fname and definer in files:
                prereqs[fname].add(definer)

        # %INCLUDE dependencies
        for inc_path in fnode.get("includes", []):
            # Match by filename part
            import os
            inc_name = os.path.basename(inc_path)
            for other_fname in files:
                if other_fname == inc_name or other_fname.endswith(inc_name):
                    if other_fname != fname:
                        prereqs[fname].add(other_fname)

    # ---- Kahn's algorithm ----
    # in_degree[fname] = number of files that fname depends on (that haven't been emitted yet)
    in_degree: dict[str, int] = {fname: len(deps) for fname, deps in prereqs.items()}

    # reverse map: when a file is emitted, who becomes unblocked?
    dependents: dict[str, list[str]] = defaultdict(list)
    for fname, deps in prereqs.items():
        for dep in deps:
            dependents[dep].append(fname)

    # Priority queue: files with in_degree == 0, ordered by (run_order, name)
    def sort_key(fname: str) -> tuple:
        run_ord = files[fname].get("run_order") or 9999
        return (run_ord, fname)

    ready: deque[str] = deque(sorted(
        [f for f, d in in_degree.items() if d == 0],
        key=sort_key
    ))

    conversion_order: list[str] = []
    level_map: dict[str, int] = {}
    emitted: set[str] = set()

    while ready:
        fname = ready.popleft()
        conversion_order.append(fname)
        emitted.add(fname)

        # Set depth level
        my_level = max(
            (level_map.get(p, -1) for p in prereqs[fname]),
            default=-1
        ) + 1
        level_map[fname] = my_level

        # Unblock dependents
        newly_ready = []
        for dependent in dependents[fname]:
            if dependent in emitted:
                continue
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                newly_ready.append(dependent)

        # Add newly ready files in priority order
        for f in sorted(newly_ready, key=sort_key):
            ready.append(f)

    # ---- Cycle detection ----
    remaining = set(files.keys()) - emitted
    cycles: list[list[str]] = []
    if remaining:
        # Find all cycles among remaining nodes using DFS
        cycles = _find_cycles(remaining, prereqs)

    # Append remaining nodes at the end (best-effort — they are in a cycle)
    warnings = []
    for f in sorted(remaining, key=sort_key):
        if f not in emitted:
            conversion_order.append(f)
            level_map[f] = max(level_map.values(), default=-1) + 1
    if remaining:
        warnings.append(
            f"{len(remaining)} file(s) are in circular dependency chains: "
            f"{', '.join(sorted(remaining))}. Manual resolution required."
        )

    return ConversionPlan(
        order=conversion_order,
        cycles=cycles,
        level_map=level_map,
        warnings=warnings,
    )


def _find_cycles(
    nodes: set[str],
    prereqs: dict[str, set[str]],
) -> list[list[str]]:
    """Find all cycles in the subgraph formed by `nodes` using DFS."""
    cycles: list[list[str]] = []
    visited: set[str] = set()
    rec_stack: set[str] = set()
    path: list[str] = []

    def dfs(node: str) -> bool:
        """Return True if we found a cycle from this node."""
        visited.add(node)
        rec_stack.add(node)
        path.append(node)

        for neighbour in sorted(prereqs.get(node, set())):
            if neighbour not in nodes:
                continue
            if neighbour not in visited:
                if dfs(neighbour):
                    return True
            elif neighbour in rec_stack:
                # Found a cycle — extract it from path
                cycle_start = path.index(neighbour)
                cycles.append(path[cycle_start:] + [neighbour])
                return True

        path.pop()
        rec_stack.discard(node)
        return False

    for node in sorted(nodes):
        if node not in visited:
            dfs(node)

    return cycles


def conversion_plan_to_table(plan: ConversionPlan, files: dict) -> list[dict]:
    """
    Format the conversion plan as a list of row dicts for display.
    """
    rows = []
    for idx, fname in enumerate(plan.order, start=1):
        fnode = files.get(fname, {})
        level = plan.level_map.get(fname, 0)
        rows.append({
            "conversion_order": idx,
            "file": fname,
            "role": fnode.get("role", "?"),
            "run_order": fnode.get("run_order", "—"),
            "depth_level": level,
            "produces": len(fnode.get("produces", [])),
            "consumes": len(fnode.get("consumes", [])),
            "defines_macros": len(fnode.get("defines_macros", [])),
            "calls_macros": len(fnode.get("calls_macros", [])),
            "flags": "; ".join(fnode.get("flags", [])) or "—",
        })
    return rows
