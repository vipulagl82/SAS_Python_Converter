"""
phase7/manifest.py — Structured JSON manifest for the conversion project.

The manifest is the single source of truth for the state of the conversion.
Every downstream process — review queue, test harness, deployment packager,
compliance audit — reads the manifest to determine what work is needed.

Structure
---------
{
  "project": { ...project-level metadata... },
  "files": {
    "03_scoring.sas": {
      "run_order": 3,
      "role": "sas_source",
      "chunks": [ { ...chunk-level data... }, ... ],
      "summary": { ...file-level rollup... }
    }
  },
  "summary": { ...project-level rollup... }
}

Chunk-level fields (from architecture spec)
-------------------------------------------
  chunk_id, sas_source_lines, generated_python_source, input/output dataset schemas,
  confidence_score, confidence_tier, all flags, validation_status, review_status,
  reviewer, SHA256 checksums (SAS + Python), conversion_method, llm_model
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from phase4.chunk_types import Chunk, ConversionStatus, ConfidenceTier


# ---------------------------------------------------------------------------
# Manifest builders
# ---------------------------------------------------------------------------

def _chunk_manifest_entry(chunk: Chunk) -> dict:
    return {
        "chunk_id":          chunk.chunk_id,
        "kind":              chunk.kind.value,
        "proc_name":         chunk.proc_name,
        "source_lines":      f"{chunk.start_line}-{chunk.end_line}",
        "input_datasets":    chunk.input_datasets,
        "output_datasets":   chunk.output_datasets,
        "input_schemas":     [
            {"name": s.name, "columns": s.columns}
            for s in chunk.input_schemas
        ],
        # Conversion
        "status":            chunk.status.value if chunk.status else "PENDING",
        "conversion_method": chunk.conversion_method,
        "confidence_score":  round(chunk.confidence_score, 4),
        "confidence_tier":   chunk.confidence_tier.value if chunk.confidence_tier else None,
        "llm_model":         chunk.llm_model,
        "conversion_notes":  chunk.conversion_notes,
        # Complexity flags
        "flags": {
            "has_retain":           chunk.has_retain,
            "has_array":            chunk.has_array,
            "has_dynamic_vars":     chunk.has_dynamic_vars,
            "has_runtime_generated":chunk.has_runtime_generated,
            "has_passthrough_sql":  chunk.has_passthrough_sql,
            "has_double_macro_ref": chunk.has_double_macro_ref,
            "is_complex_proc":      chunk.is_complex_proc,
            "is_conditional":       chunk.is_conditional,
        },
        # Validation
        "validation_status": chunk.validation_status,
        "validation_delta":  chunk.validation_delta,
        # Review
        "review_status":     chunk.review_status,
        "reviewer":          chunk.reviewer,
        # Checksums
        "sas_sha256":        chunk.sas_sha256,
        "python_sha256":     chunk.python_sha256,
    }


def _file_manifest_entry(
    file_name: str,
    file_node: dict,
    chunks: list[Chunk],
) -> dict:
    total      = len(chunks)
    approved   = sum(1 for c in chunks if c.review_status == "APPROVED")
    rule_conv  = sum(1 for c in chunks if c.conversion_method == "rule_engine")
    llm_conv   = sum(1 for c in chunks if c.conversion_method == "llm")
    stubs      = sum(1 for c in chunks if c.conversion_method == "stub")
    validated  = sum(1 for c in chunks if c.validation_status == "PASSED")
    auto_app   = sum(1 for c in chunks if c.confidence_tier == ConfidenceTier.AUTO_APPROVED)

    avg_score = (
        sum(c.confidence_score for c in chunks) / total
        if total > 0 else 0.0
    )

    return {
        "file":       file_name,
        "run_order":  file_node.get("run_order"),
        "role":       file_node.get("role"),
        "sha256_sas": file_node.get("sha256", ""),
        "summary": {
            "total_chunks":     total,
            "rule_converted":   rule_conv,
            "llm_converted":    llm_conv,
            "stubs":            stubs,
            "auto_approved":    auto_app,
            "validated_passed": validated,
            "approved":         approved,
            "avg_confidence":   round(avg_score, 4),
        },
        "chunks": [_chunk_manifest_entry(c) for c in chunks],
    }


def build_manifest(
    graph: dict,
    all_chunks: dict[str, list[Chunk]],   # file_name → list[Chunk]
    project_name: str = "SAS Conversion Project",
    environment: str  = "UNKNOWN",
) -> dict:
    """
    Build the complete project manifest dict.

    Parameters
    ----------
    graph       : the Phase 2 dependency graph
    all_chunks  : mapping of file_name → list of converted Chunk objects
    """
    files_manifest = {}
    total_chunks    = 0
    total_rule      = 0
    total_llm       = 0
    total_stubs     = 0
    total_approved  = 0
    total_validated = 0

    for fname, chunks in all_chunks.items():
        file_node = graph.get("files", {}).get(fname, {})
        entry = _file_manifest_entry(fname, file_node, chunks)
        files_manifest[fname] = entry

        total_chunks    += len(chunks)
        total_rule      += entry["summary"]["rule_converted"]
        total_llm       += entry["summary"]["llm_converted"]
        total_stubs     += entry["summary"]["stubs"]
        total_approved  += entry["summary"]["approved"]
        total_validated += entry["summary"]["validated_passed"]

    overall_avg = (
        sum(c.confidence_score for chunks in all_chunks.values() for c in chunks)
        / max(total_chunks, 1)
    )

    deployment_blocked = any(
        c.review_status != "APPROVED"
        for chunks in all_chunks.values()
        for c in chunks
        if c.status not in (ConversionStatus.STUB,)
    )

    return {
        "schema_version": "1.0",
        "generated_at":   datetime.now(timezone.utc).isoformat(),
        "project": {
            "name":        project_name,
            "environment": environment,
            "llm_model":   "gemini-2.0-flash",
            "pipeline_version": "1.0",
        },
        "summary": {
            "total_files":        len(files_manifest),
            "total_chunks":       total_chunks,
            "rule_converted":     total_rule,
            "llm_converted":      total_llm,
            "stubs":              total_stubs,
            "approved":           total_approved,
            "validated_passed":   total_validated,
            "avg_confidence":     round(overall_avg, 4),
            "deployment_blocked": deployment_blocked,
            "llm_pct":            round(total_llm / max(total_chunks, 1) * 100, 1),
            "rule_pct":           round(total_rule / max(total_chunks, 1) * 100, 1),
        },
        "files": files_manifest,
    }


def write_manifest(manifest: dict, output_path: str):
    """Serialise the manifest to a JSON file."""
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, default=str)


def read_manifest(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def manifest_summary_text(manifest: dict) -> str:
    """Return a human-readable summary string."""
    s = manifest["summary"]
    p = manifest["project"]
    lines = [
        f"Project      : {p['name']}",
        f"Environment  : {p['environment']}",
        f"LLM model    : {p['llm_model']}",
        f"Generated    : {manifest['generated_at']}",
        "",
        f"Total chunks : {s['total_chunks']}",
        f"Rule engine  : {s['rule_converted']} ({s['rule_pct']}%)",
        f"LLM fallback : {s['llm_converted']} ({s['llm_pct']}%)",
        f"Stubs        : {s['stubs']}",
        f"Avg confidence: {s['avg_confidence']:.1%}",
        "",
        f"Validated OK : {s['validated_passed']}",
        f"Approved     : {s['approved']}",
        f"Deploy gate  : {'BLOCKED' if s['deployment_blocked'] else 'CLEAR'}",
    ]
    return "\n".join(lines)
