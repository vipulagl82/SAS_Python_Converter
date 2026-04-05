"""
phase2/graph_assembler.py — Build the project dependency graph from signals.

Takes the flat list of signals produced by SignalExtractor (across all files)
and assembles them into a structured dependency graph:

  Nodes  : files, datasets, macros, global_vars
  Edges  : directional dependency relationships

The graph is a plain Python dict — no graph library needed.
The assembler also flags unresolved references (macros called but never defined,
datasets read that are never produced, etc.).

Graph schema
------------
{
  "files": {
    "03_scoring.sas": {
      "run_order": 3,
      "role": "sas_source",
      "produces": ["work.scored"],
      "consumes": ["work.clean_accounts"],
      "calls_macros": ["calc_band"],
      "defines_macros": ["local_helper"],
      "includes": ["utils/common.sas"],
      "libnames": {"risk": "/data/risk/current"},
      "signals": [...],        # all signals from this file
      "flags": [],
    }
  },
  "macros": {
    "calc_band": {
      "defined_in": "risk_bands.sas",
      "called_by": ["03_scoring.sas"],
      "params": [...],
      "is_nested": False,
    }
  },
  "datasets": {
    "work.clean_accounts": {
      "produced_by": "02_prep.sas",
      "consumed_by": ["03_scoring.sas"],
      "is_dynamic": False,
      "schema": [],             # populated in later phases
    }
  },
  "global_vars": {
    "threshold": {
      "value": "0.75",
      "defined_in": "global_params.sas",
      "used_by": [],
    }
  },
  "flags": {
    "unresolved_macros": [...],
    "dynamic_datasets": [...],
    "runtime_generated": [...],
    "complex_constructs": [...],
    "external_databases": [...],
    "passthrough_sql": [...],
    "double_macro_refs": [...],
  }
}
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from phase2.signal_extractor import Signal, SignalFlag, SignalType


# ---------------------------------------------------------------------------
# Dataset name normalisation
# ---------------------------------------------------------------------------

def normalise_dataset_name(raw: str) -> str:
    """
    Normalise a SAS dataset name to 'LIBREF.DATASET' (upper case).
    Default libref is WORK if none given.
    """
    raw = raw.strip().upper()
    # Strip dataset options like (in=a) or (keep=x y)
    raw = re.sub(r'\s*\(.*\)', '', raw).strip()
    if '.' in raw:
        parts = raw.split('.', 1)
        return f"{parts[0]}.{parts[1]}"
    return f"WORK.{raw}"


def is_dynamic_name(name: str) -> bool:
    return bool(re.search(r'&', name))


# ---------------------------------------------------------------------------
# Assembler
# ---------------------------------------------------------------------------

class GraphAssembler:
    """
    Consumes Signal objects (across all files) and builds the project graph.

    Usage
    -----
        assembler = GraphAssembler()
        for file_entry, signals in all_file_signals:
            assembler.add_file(file_entry, signals)
        graph = assembler.build()
    """

    def __init__(self):
        self._file_signals: list[tuple[dict, list[Signal]]] = []

    def add_file(self, file_info: dict, signals: list[Signal]):
        """
        Register signals from one file.

        file_info must have at least: path (str), run_order (int|None), role (str)
        """
        self._file_signals.append((file_info, signals))

    def build(self) -> dict:
        """Assemble and return the complete project graph."""
        graph = {
            "files": {},
            "macros": {},
            "datasets": {},
            "global_vars": {},
            "flags": {
                "unresolved_macros": [],
                "dynamic_datasets": [],
                "runtime_generated": [],
                "complex_constructs": [],
                "external_databases": [],
                "passthrough_sql": [],
                "double_macro_refs": [],
                "format_catalogs": [],
            },
        }

        # Pass 1: Initialise file nodes and populate definitions
        for file_info, signals in self._file_signals:
            fname = file_info.get("name", file_info.get("path", "unknown"))
            fpath = file_info.get("path", fname)

            node = {
                "path": fpath,
                "name": fname,
                "run_order": file_info.get("run_order"),
                "role": file_info.get("role", "sas_source"),
                "produces": [],
                "consumes": [],
                "calls_macros": [],
                "defines_macros": [],
                "includes": [],
                "libnames": {},
                "filenames": {},
                "global_vars_set": [],
                "local_vars_set": [],
                "options": [],
                "flags": [],
                "construct_counts": defaultdict(int),
                "signal_count": len(signals),
            }
            graph["files"][fname] = node

            for sig in signals:
                self._process_signal_pass1(sig, fname, graph, node)

        # Pass 2: Resolve cross-file references and build edges
        self._resolve_references(graph)

        # Pass 3: Flag anomalies
        self._flag_anomalies(graph)

        # Pass 4: Aggregate project-wide libnames for inventory classifier
        project_libnames: dict = {}
        for fname, fnode in graph["files"].items():
            for ref, path in fnode.get("libnames", {}).items():
                ref_upper = ref.upper()
                if ref_upper not in project_libnames:
                    project_libnames[ref_upper] = {
                        "path": path,
                        "engine": None,
                        "defined_in": fname,
                    }
        # Enrich with engine info from external_databases flag
        for flag in graph["flags"].get("external_databases", []):
            ref = flag.get("ref", "").upper()
            if ref:
                if ref not in project_libnames:
                    project_libnames[ref] = {
                        "path": flag.get("path"),
                        "engine": flag.get("engine"),
                        "defined_in": flag.get("file"),
                    }
                else:
                    project_libnames[ref]["engine"] = flag.get("engine")
        graph["libnames"] = project_libnames

        return graph

    def _process_signal_pass1(
        self,
        sig: Signal,
        fname: str,
        graph: dict,
        node: dict,
    ):
        """Register definitions and raw references from a single signal."""
        st = sig.signal_type
        vals = sig.values

        # ---- Macro definitions ----
        if st == SignalType.MACRO_DEFINE:
            name = vals.get("name", "").lower()
            if name:
                if name not in graph["macros"]:
                    graph["macros"][name] = {
                        "defined_in": fname,
                        "called_by": [],
                        "params": vals.get("params", []),
                        "param_count": vals.get("param_count", 0),
                        "is_nested": SignalFlag.NESTED_MACRO in sig.flags,
                    }
                if name not in node["defines_macros"]:
                    node["defines_macros"].append(name)

        # ---- Macro calls ----
        elif st == SignalType.MACRO_CALL:
            name = vals.get("name", "").lower()
            if name and name not in node["calls_macros"]:
                node["calls_macros"].append(name)

        # ---- Dataset writes (DATA step) ----
        elif st == SignalType.DATA_STEP_BEGIN:
            for ds in vals.get("output_datasets", []):
                raw_name = ds.get("name", "")
                if not raw_name or raw_name.upper() == "_NULL_":
                    continue
                if is_dynamic_name(raw_name):
                    graph["flags"]["dynamic_datasets"].append({
                        "template": raw_name,
                        "file": fname,
                        "line": sig.start_line,
                    })
                    node["flags"].append(f"DYNAMIC_DATASET:{raw_name}")
                    continue
                norm = normalise_dataset_name(raw_name)
                if norm not in node["produces"]:
                    node["produces"].append(norm)
                if norm not in graph["datasets"]:
                    graph["datasets"][norm] = {
                        "produced_by": fname,
                        "consumed_by": [],
                        "is_dynamic": False,
                        "schema": [],
                    }

        # ---- Dataset reads (SET / MERGE / UPDATE) ----
        elif st in (SignalType.DATA_SET, SignalType.DATA_MERGE,
                    SignalType.DATA_UPDATE, SignalType.DATA_MODIFY):
            for ds in vals.get("input_datasets", []):
                raw_name = ds.get("name", "")
                if not raw_name:
                    continue
                if is_dynamic_name(raw_name):
                    graph["flags"]["dynamic_datasets"].append({
                        "template": raw_name,
                        "file": fname,
                        "line": sig.start_line,
                    })
                    continue
                norm = normalise_dataset_name(raw_name)
                if norm not in node["consumes"]:
                    node["consumes"].append(norm)

        # ---- PROC SQL creates ----
        elif st == SignalType.PROC_SQL_CREATE:
            raw_name = vals.get("output_dataset", "")
            if raw_name and not is_dynamic_name(raw_name):
                norm = normalise_dataset_name(raw_name)
                if norm not in node["produces"]:
                    node["produces"].append(norm)
                if norm not in graph["datasets"]:
                    graph["datasets"][norm] = {
                        "produced_by": fname,
                        "consumed_by": [],
                        "is_dynamic": False,
                        "schema": [],
                    }
            for inp in vals.get("input_datasets", []):
                if inp and not is_dynamic_name(inp):
                    norm = normalise_dataset_name(inp)
                    if norm not in node["consumes"]:
                        node["consumes"].append(norm)

        # ---- PROC SQL selects ----
        elif st == SignalType.PROC_SQL_SELECT:
            for inp in vals.get("input_datasets", []):
                if inp and not is_dynamic_name(inp):
                    norm = normalise_dataset_name(inp)
                    if norm not in node["consumes"]:
                        node["consumes"].append(norm)

        # ---- PROC reads (data= option) ----
        elif st == SignalType.PROC_BEGIN:
            inp = vals.get("input_dataset")
            if inp and not is_dynamic_name(inp):
                norm = normalise_dataset_name(inp)
                if norm not in node["consumes"]:
                    node["consumes"].append(norm)
            out = vals.get("output_dataset")
            if out and not is_dynamic_name(out):
                norm = normalise_dataset_name(out)
                if norm not in node["produces"]:
                    node["produces"].append(norm)
            proc_name = vals.get("proc_name", "")
            node["construct_counts"][f"PROC_{proc_name}"] += 1
            if vals.get("is_complex"):
                graph["flags"]["complex_constructs"].append({
                    "type": f"PROC_{proc_name}",
                    "file": fname,
                    "line": sig.start_line,
                })

        # ---- PROC APPEND ----
        elif st == SignalType.PROC_APPEND_BASE:
            base = vals.get("base_dataset", "")
            data = vals.get("data_dataset", "")
            if base and not is_dynamic_name(base):
                norm = normalise_dataset_name(base)
                if norm not in node["produces"]:
                    node["produces"].append(norm)
            if data and not is_dynamic_name(data):
                norm = normalise_dataset_name(data)
                if norm not in node["consumes"]:
                    node["consumes"].append(norm)

        # ---- Global %LET ----
        elif st == SignalType.MACRO_LET:
            var_name = vals.get("name", "")
            scope = vals.get("scope", "GLOBAL")
            if scope == "GLOBAL" and var_name:
                if var_name not in graph["global_vars"]:
                    graph["global_vars"][var_name] = {
                        "value": vals.get("value", ""),
                        "defined_in": fname,
                        "used_by": [],
                    }
                    node["global_vars_set"].append(var_name)
            else:
                node["local_vars_set"].append(var_name)

        # ---- LIBNAME ----
        elif st == SignalType.LIBNAME:
            ref = vals.get("ref", "")
            path = vals.get("path", "")
            if ref:
                node["libnames"][ref] = path
            if SignalFlag.EXTERNAL_DB in sig.flags:
                graph["flags"]["external_databases"].append({
                    "ref": ref,
                    "engine": vals.get("engine", ""),
                    "file": fname,
                    "line": sig.start_line,
                })

        # ---- FILENAME ----
        elif st == SignalType.FILENAME:
            ref = vals.get("ref", "")
            path = vals.get("path", "")
            if ref:
                node["filenames"][ref] = path

        # ---- %INCLUDE ----
        elif st == SignalType.MACRO_INCLUDE:
            path = vals.get("path", "")
            if path and path not in node["includes"]:
                node["includes"].append(path)

        # ---- CALL EXECUTE ----
        elif st == SignalType.CALL_EXECUTE:
            graph["flags"]["runtime_generated"].append({
                "type": "CALL_EXECUTE",
                "file": fname,
                "line": sig.start_line,
                "argument": vals.get("argument", ""),
            })
            node["flags"].append("RUNTIME_GENERATED")

        # ---- CALL SYMPUT / SYMPUTX / SYMGET ----
        elif st in (SignalType.CALL_SYMPUT, SignalType.CALL_SYMPUTX, SignalType.SYMGET):
            node["flags"].append(f"DYNAMIC_VARIABLE:{vals.get('variable', '')}")

        # ---- DOUBLE MACRO REF ----
        elif st == SignalType.DOUBLE_MACRO_REF:
            graph["flags"]["double_macro_refs"].append({
                "refs": vals.get("references", []),
                "file": fname,
                "line": sig.start_line,
            })

        # ---- PROC SQL PASSTHROUGH ----
        elif st in (SignalType.PROC_SQL_CONNECT, SignalType.PROC_SQL_EXECUTE):
            graph["flags"]["passthrough_sql"].append({
                "type": st.value,
                "file": fname,
                "line": sig.start_line,
            })

        # ---- DATA step complexity flags ----
        elif st == SignalType.DATA_RETAIN:
            node["construct_counts"]["RETAIN"] += 1
        elif st == SignalType.DATA_ARRAY:
            node["construct_counts"]["ARRAY"] += 1
            if SignalFlag.COMPLEX_ARRAY in sig.flags:
                graph["flags"]["complex_constructs"].append({
                    "type": "ARRAY_DYNAMIC_DIM",
                    "file": fname,
                    "line": sig.start_line,
                })

        # ---- OPTIONS ----
        elif st == SignalType.OPTIONS_STMT:
            node["options"].append(sig.start_line)

        # ---- FORMAT catalog ----
        elif st == SignalType.PROC_FORMAT_VALUE:
            graph["flags"]["format_catalogs"].append({
                "format": vals.get("format_name", ""),
                "file": fname,
                "line": sig.start_line,
            })

        # ---- DOSUBL ----
        elif st == SignalType.DOSUBL:
            graph["flags"]["runtime_generated"].append({
                "type": "DOSUBL",
                "file": fname,
                "line": sig.start_line,
            })

    def _resolve_references(self, graph: dict):
        """Connect macro calls to definitions, dataset reads to writes."""

        # Resolve macro calls
        for fname, fnode in graph["files"].items():
            for macro_name in fnode["calls_macros"]:
                if macro_name in graph["macros"]:
                    macro_node = graph["macros"][macro_name]
                    if fname not in macro_node["called_by"]:
                        macro_node["called_by"].append(fname)
                else:
                    # Unresolved — flag it
                    graph["flags"]["unresolved_macros"].append({
                        "macro": macro_name,
                        "called_from": fname,
                    })

        # Resolve dataset reads to their producers
        for fname, fnode in graph["files"].items():
            for ds_name in fnode["consumes"]:
                if ds_name in graph["datasets"]:
                    ds_node = graph["datasets"][ds_name]
                    if fname not in ds_node["consumed_by"]:
                        ds_node["consumed_by"].append(fname)
                else:
                    # External source — create a placeholder
                    graph["datasets"][ds_name] = {
                        "produced_by": "EXTERNAL",
                        "consumed_by": [fname],
                        "is_dynamic": False,
                        "schema": [],
                    }

    def _flag_anomalies(self, graph: dict):
        """Cross-check for suspicious patterns."""
        for fname, fnode in graph["files"].items():
            # Dataset produced by multiple files
            for ds_name in fnode["produces"]:
                if ds_name in graph["datasets"]:
                    existing_producer = graph["datasets"][ds_name]["produced_by"]
                    if existing_producer != fname and existing_producer != "EXTERNAL":
                        fnode["flags"].append(
                            f"DATASET_PRODUCED_TWICE:{ds_name}"
                        )


# ---------------------------------------------------------------------------
# Convenience
# ---------------------------------------------------------------------------

def assemble_graph(
    file_signal_pairs: list[tuple[dict, list[Signal]]]
) -> dict:
    """
    Convenience function — assemble a graph from (file_info, signals) pairs.

    file_info should contain: name, path, run_order, role
    """
    assembler = GraphAssembler()
    for file_info, signals in file_signal_pairs:
        assembler.add_file(file_info, signals)
    return assembler.build()
