"""
phase7/packager.py — Assembles the complete Python project output folder.

Output folder structure (from architecture)
--------------------------------------------
  manifest.json
  src/
    config.py              ← global %LET variables as Python constants
    macros/                ← converted macro library files
      *.py
    pipeline/              ← converted main SAS files in run order
      *.py
  tests/
    test_*.py              ← auto-generated pytest stubs
  review/
    *.md                   ← one review file per chunk requiring human review
  sas_original/            ← read-only copies of all input SAS files
    *.sas
  reports/
    dependency_graph.json
    construct_inventory.csv
    conversion_summary.html

Deployment gate
---------------
The packager checks the manifest for any unapproved chunks and writes
a deployment_gate.txt with BLOCKED / CLEAR status and details.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from phase4.chunk_types import Chunk, ConversionStatus, ConfidenceTier
from phase7.manifest import build_manifest, write_manifest, manifest_summary_text


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe_write(path: Path, content: str, encoding: str = "utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding)


def _py_module_name(sas_name: str) -> str:
    name = sas_name.replace(".sas", "").lower()
    name = re.sub(r'[^a-z0-9_]', '_', name)
    return name or "module"


# ---------------------------------------------------------------------------
# config.py generator
# ---------------------------------------------------------------------------

def generate_config_py(global_vars: dict[str, dict]) -> str:
    lines = [
        '"""',
        "src/config.py — Global project constants.",
        "Generated from %LET statements in the SAS project.",
        "DO NOT EDIT — regenerate by re-running the pipeline.",
        '"""',
        "",
        "import pandas as pd",
        "from pathlib import Path",
        "",
    ]
    for name, info in sorted(global_vars.items()):
        val = str(info.get("value", "")).strip()
        source = info.get("defined_in", "?")
        
        # 1. Parse Date constants into pd.Timestamp
        date_match = re.match(r'^[\'"](.*?)[\'"]d$', val, re.IGNORECASE)
        if date_match:
            date_str = date_match.group(1)
            py_val = f"pd.Timestamp('{date_str}')"
            
        # 2. Identify Logical/Mathematical Rules for Lambda Encapsulation
        elif re.search(r'[=<>~!^()]|\band\b|\bor\b|\bnot\b', val, re.IGNORECASE) and not re.search(r'\bdata\b|\bset\b|\bproc\b|\brun\b|\bquit\b|;', val, re.IGNORECASE):
            from phase5.rule_engine import _sas_condition_to_python
            try:
                py_expr = _sas_condition_to_python(val)
                py_val = f"lambda df: ({py_expr})"
            except Exception:
                py_val = repr(val)
                
        # 3. General Fallback
        else:
            try:
                float(val)
                py_val = val
            except (ValueError, TypeError):
                py_val = repr(val)
                
        lines.append(f"{name.upper()} = {py_val}  # from {source}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Review markdown generator
# ---------------------------------------------------------------------------

def generate_review_md(chunk: Chunk) -> str:
    tier_label = chunk.confidence_tier.value if chunk.confidence_tier else "UNKNOWN"
    method     = chunk.conversion_method or "unknown"
    flags = []
    if chunk.has_retain:         flags.append("RETAIN")
    if chunk.has_array:          flags.append("ARRAY")
    if chunk.has_dynamic_vars:   flags.append("DYNAMIC_VARIABLE")
    if chunk.has_runtime_generated: flags.append("RUNTIME_GENERATED")
    if chunk.is_complex_proc:    flags.append(f"COMPLEX_PROC_{chunk.proc_name}")

    lines = [
        f"# Review: {chunk.chunk_id}",
        "",
        "## Summary",
        f"- **File**: `{chunk.file_name}`",
        f"- **Lines**: {chunk.start_line}–{chunk.end_line}",
        f"- **Kind**: {chunk.kind.value}",
        f"- **Conversion method**: {method}",
        f"- **Confidence**: {chunk.confidence_score:.0%} ({tier_label})",
        f"- **Flags**: {', '.join(flags) or 'None'}",
        f"- **SAS SHA256**: `{chunk.sas_sha256 or 'N/A'}`",
        f"- **Python SHA256**: `{chunk.python_sha256 or 'N/A'}`",
        "",
    ]

    if method == "llm":
        lines += [
            "## ⚠️ LLM-Generated Code",
            f"> This chunk was converted by **{chunk.llm_model or 'Gemini'}**.",
            "> LLM output is never auto-approved. Review the converted Python carefully.",
            "> Verify: correct pandas logic, numerical equivalence, missing value handling.",
            "",
        ]

    if flags:
        lines += [
            "## Complexity notes",
        ]
        if chunk.has_retain:
            lines.append("- **RETAIN**: Check cumulative logic matches SAS BY-group semantics.")
        if chunk.has_array:
            lines.append("- **ARRAY**: Verify vectorisation replaces the SAS array iteration exactly.")
        if chunk.has_dynamic_vars:
            lines.append("- **DYNAMIC_VARIABLE**: SYMPUT/SYMGET logic was resolved statically; verify correctness.")
        if chunk.has_runtime_generated:
            lines.append("- **RUNTIME_GENERATED**: CALL EXECUTE stub requires full manual implementation.")
        lines.append("")

    lines += [
        "## Original SAS source",
        "```sas",
        chunk.original_source[:2000],
        "```" if len(chunk.original_source) <= 2000 else "```\n*(truncated — see sas_original/)*",
        "",
        "## Generated Python",
        "```python",
        (chunk.python_source or "# Not yet converted")[:3000],
        "```",
        "",
        "## Validation status",
        f"- Status: {chunk.validation_status or 'NOT RUN'}",
        "",
        "## Review checklist",
        "- [ ] Python logic is numerically equivalent to SAS output",
        "- [ ] All input/output column names correct",
        "- [ ] Missing value handling matches SAS (NaN, not None for numeric)",
        "- [ ] Date/datetime formats match SAS output",
        "- [ ] No hardcoded paths — all paths via config.py constants",
        "- [ ] Function signature matches the manifest",
        "",
        "## Reviewer sign-off",
        "- **Reviewer**:",
        "- **Date**:",
        "- **Decision**: APPROVED / REJECTED",
        "- **Notes**:",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# construct_inventory.csv
# ---------------------------------------------------------------------------

def generate_construct_inventory(all_chunks: dict[str, list[Chunk]]) -> str:
    rows = []
    for fname, chunks in all_chunks.items():
        for c in chunks:
            rows.append({
                "file":             fname,
                "chunk_id":         c.chunk_id,
                "kind":             c.kind.value,
                "proc_name":        c.proc_name or "",
                "lines":            f"{c.start_line}-{c.end_line}",
                "method":           c.conversion_method or "",
                "confidence":       f"{c.confidence_score:.3f}",
                "tier":             c.confidence_tier.value if c.confidence_tier else "",
                "has_retain":       str(c.has_retain),
                "has_array":        str(c.has_array),
                "has_runtime":      str(c.has_runtime_generated),
                "is_complex_proc":  str(c.is_complex_proc),
                "status":           c.status.value if c.status else "",
                "validation":       c.validation_status or "",
                "review":           c.review_status or "",
            })

    import io
    out = io.StringIO()
    if rows:
        writer = csv.DictWriter(out, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return out.getvalue()


# ---------------------------------------------------------------------------
# conversion_summary.html
# ---------------------------------------------------------------------------

def generate_summary_html(manifest: dict) -> str:
    s = manifest["summary"]
    p = manifest["project"]

    file_rows = ""
    for fname, fentry in manifest["files"].items():
        fs = fentry["summary"]
        tier_color = "#2e7d32" if fs["avg_confidence"] >= 0.9 else ("#f57c00" if fs["avg_confidence"] >= 0.6 else "#c62828")
        file_rows += f"""
        <tr>
          <td>{fname}</td>
          <td>{fentry['run_order'] or '—'}</td>
          <td>{fs['total_chunks']}</td>
          <td>{fs['rule_converted']}</td>
          <td>{fs['llm_converted']}</td>
          <td>{fs['stubs']}</td>
          <td style="color:{tier_color};font-weight:600">{fs['avg_confidence']:.0%}</td>
          <td>{fs['validated_passed']}</td>
          <td>{fs['approved']}</td>
        </tr>"""

    gate_color = "#c62828" if s["deployment_blocked"] else "#2e7d32"
    gate_text  = "🔴 BLOCKED" if s["deployment_blocked"] else "🟢 CLEAR"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>SAS→Python Conversion Summary</title>
  <style>
    body {{ font-family: Arial, sans-serif; max-width: 1200px; margin: 2rem auto; padding: 0 1rem; color: #212121; }}
    h1 {{ color: #1f4e79; border-bottom: 3px solid #2e75b6; padding-bottom: .5rem; }}
    h2 {{ color: #2e75b6; margin-top: 2rem; }}
    .metric {{ display: inline-block; background: #e3f2fd; border-radius: 8px;
               padding: .75rem 1.25rem; margin: .4rem; text-align: center; min-width: 120px; }}
    .metric .value {{ font-size: 2rem; font-weight: 700; color: #1f4e79; }}
    .metric .label {{ font-size: .75rem; color: #555; margin-top: .2rem; }}
    .gate {{ font-size: 1.3rem; font-weight: 700; color: {gate_color}; padding: 1rem;
             border: 2px solid {gate_color}; border-radius: 8px; display: inline-block; margin: 1rem 0; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 1rem; }}
    th {{ background: #1f4e79; color: white; padding: .6rem .8rem; text-align: left; font-size: .85rem; }}
    td {{ padding: .5rem .8rem; border-bottom: 1px solid #e0e0e0; font-size: .85rem; }}
    tr:hover td {{ background: #f5f5f5; }}
    footer {{ margin-top: 3rem; font-size: .75rem; color: #999; }}
  </style>
</head>
<body>
  <h1>SAS→Python Conversion Summary</h1>
  <p><strong>Project:</strong> {p['name']} &nbsp;|&nbsp;
     <strong>Environment:</strong> {p['environment']} &nbsp;|&nbsp;
     <strong>LLM:</strong> {p['llm_model']} &nbsp;|&nbsp;
     <strong>Generated:</strong> {manifest['generated_at'][:19]}</p>

  <div class="gate">{gate_text}</div>

  <h2>Project metrics</h2>
  <div>
    <div class="metric"><div class="value">{s['total_chunks']}</div><div class="label">Total chunks</div></div>
    <div class="metric"><div class="value">{s['rule_pct']}%</div><div class="label">Rule engine</div></div>
    <div class="metric"><div class="value">{s['llm_pct']}%</div><div class="label">LLM fallback</div></div>
    <div class="metric"><div class="value">{s['stubs']}</div><div class="label">Stubs</div></div>
    <div class="metric"><div class="value">{s['avg_confidence']:.0%}</div><div class="label">Avg confidence</div></div>
    <div class="metric"><div class="value">{s['validated_passed']}</div><div class="label">Validated</div></div>
    <div class="metric"><div class="value">{s['approved']}</div><div class="label">Approved</div></div>
  </div>

  <h2>File breakdown</h2>
  <table>
    <thead>
      <tr>
        <th>File</th><th>Run order</th><th>Chunks</th>
        <th>Rule</th><th>LLM</th><th>Stubs</th>
        <th>Confidence</th><th>Validated</th><th>Approved</th>
      </tr>
    </thead>
    <tbody>{file_rows}</tbody>
  </table>

  <footer>Generated by SAS→Python Conversion Pipeline v1.0 | Banking Technology Modernisation Programme</footer>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Main packager
# ---------------------------------------------------------------------------

def package_project(
    output_dir: str,
    graph: dict,
    all_chunks: dict[str, list[Chunk]],
    file_contents: dict[str, str],       # file_name → original SAS source
    conversion_order: list[str],
    project_name: str = "SAS Conversion Project",
    environment: str = "UNKNOWN",
) -> dict:
    """
    Assemble the complete output package in output_dir.

    Returns the manifest dict.
    """
    out = Path(output_dir)

    # ── manifest.json ─────────────────────────────────────────────────────
    manifest = build_manifest(graph, all_chunks, project_name, environment)
    write_manifest(manifest, str(out / "manifest.json"))

    # ── src/config.py ──────────────────────────────────────────────────────
    config_py = generate_config_py(graph.get("global_vars", {}))
    _safe_write(out / "src" / "config.py", config_py)

    # ── src/macros/*.py  and  src/pipeline/*.py ────────────────────────────
    for fname in conversion_order:
        if fname not in all_chunks:
            continue
        chunks = all_chunks[fname]
        file_node = graph.get("files", {}).get(fname, {})
        role = file_node.get("role", "sas_source")

        # Assemble the Python module
        from phase5.chunk_converter import convert_file
        # We just assemble the already-converted chunks into a module string
        module_parts = [
            f'"""',
            f"Converted from: {fname}",
            f"Role: {role}",
            f'"""',
            "",
            "import pandas as pd",
            "import numpy as np",
            "from pathlib import Path",
            "from src import config",
            "",
        ]
        for chunk in chunks:
            if chunk.python_source:
                module_parts.append(f"# chunk: {chunk.chunk_id}")
                module_parts.append(chunk.python_source)
                module_parts.append("")

        module_text = "\n".join(module_parts)
        module_name = _py_module_name(fname)
        subdir = "macros" if role == "macro_lib" else "pipeline"
        _safe_write(out / "src" / subdir / f"{module_name}.py", module_text)

        # Assemble the Clean Python module (no chunk separators, skips merged chunks)
        module_parts_clean = [
            f'"""',
            f"Converted from: {fname}",
            f"Role: {role} (Clean Version)",
            f'"""',
            "",
            "import pandas as pd",
            "import numpy as np",
            "from pathlib import Path",
            "from src import config",
            "",
        ]
        for chunk in chunks:
            if chunk.python_source:
                if str(chunk.python_source).strip().startswith("# Merged into"):
                    continue
                module_parts_clean.append(chunk.python_source)
                module_parts_clean.append("")

        module_text_clean = "\n".join(module_parts_clean)
        _safe_write(out / "src" / subdir / f"{module_name}_clean.py", module_text_clean)

    # ── tests/test_*.py ────────────────────────────────────────────────────
    from phase6.validator import generate_pytest_fixture
    for fname, chunks in all_chunks.items():
        test_lines = [
            "import pytest",
            "import pandas as pd",
            "import numpy as np",
            f"# Tests for {fname}",
            "",
        ]
        for chunk in chunks:
            test_lines.append(generate_pytest_fixture(
                chunk.chunk_id,
                chunk.input_datasets,
                chunk.output_datasets,
            ))
        test_name = _py_module_name(fname)
        _safe_write(out / "tests" / f"test_{test_name}.py", "\n".join(test_lines))

    # ── review/*.md ────────────────────────────────────────────────────────
    for fname, chunks in all_chunks.items():
        for chunk in chunks:
            needs_review = (
                chunk.confidence_tier in (ConfidenceTier.REQUIRES_REVIEW, ConfidenceTier.ESCALATED)
                or chunk.conversion_method == "llm"
                or chunk.status == ConversionStatus.STUB
            )
            if needs_review:
                safe_id = re.sub(r'[^a-z0-9_]', '_', chunk.chunk_id.lower())
                _safe_write(out / "review" / f"{safe_id}.md", generate_review_md(chunk))

    # ── sas_original/*.sas ─────────────────────────────────────────────────
    for fname, content in file_contents.items():
        _safe_write(out / "sas_original" / fname, content)

    # ── reports/ ───────────────────────────────────────────────────────────
    graph_json = json.dumps(graph, indent=2, default=str)
    _safe_write(out / "reports" / "dependency_graph.json", graph_json)
    _safe_write(out / "reports" / "construct_inventory.csv", generate_construct_inventory(all_chunks))
    _safe_write(out / "reports" / "conversion_summary.html", generate_summary_html(manifest))

    # ── deployment_gate.txt ────────────────────────────────────────────────
    gate_text = manifest_summary_text(manifest)
    _safe_write(out / "deployment_gate.txt", gate_text)

    return manifest
