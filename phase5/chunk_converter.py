"""
phase5/chunk_converter.py — Orchestrates rule engine + LLM for each chunk.

For each chunk in conversion order:
  1. Apply rule engine — if full match, emit Python and score.
  2. If rule engine returns no match or partial match below threshold:
     a. If chunk has RUNTIME_GENERATED flag → emit stub directly.
     b. Otherwise → call Gemini LLM converter.
  3. Score the result and assign confidence tier.
  4. Update SharedContext with output dataset schemas for downstream chunks.
  5. Return ConversionResult for manifest assembly.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Optional

from phase4.chunk_types import Chunk, ChunkKind, ConversionStatus, ConfidenceTier, SharedContext
from phase5.rule_engine import apply_rules
from phase5.llm_converter import convert_with_llm, _build_stub
from phase5.confidence_scorer import score_chunk


# ---------------------------------------------------------------------------
# Threshold: below this rule-engine quality, fall through to LLM
# ---------------------------------------------------------------------------
RULE_ENGINE_THRESHOLD = 0.65


@dataclass
class ConversionResult:
    chunk: Chunk
    python_source: str
    status: ConversionStatus
    conversion_method: str   # "rule_engine" | "llm" | "stub"
    confidence_score: float
    confidence_tier: ConfidenceTier
    imports_needed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    llm_model: Optional[str] = None


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _infer_output_schema(chunk: Chunk, python_source: str) -> list[str]:
    """
    Best-effort column inference from the converted Python source.
    Looks for .rename(columns=...), DataFrame constructor columns, etc.
    """
    cols = []
    # Look for explicit column lists in the Python source
    for m in re.finditer(r'\[([\'"][^\'"]+[\'"](?:\s*,\s*[\'"][^\'"]+[\'"])*)\]', python_source):
        items = re.findall(r'[\'"]([^\'"]+)[\'"]', m.group(1))
        cols.extend(items)
    return list(dict.fromkeys(cols))[:50]  # deduplicate, cap at 50


def _build_imports_block(imports: set[str]) -> str:
    """Format a deduplicated, sorted set of import strings."""
    lines = sorted(imports)
    return "\n".join(lines) + "\n" if lines else ""


def convert_chunk(chunk: Chunk, ctx: SharedContext, use_llm: bool = True, llm_config=None) -> ConversionResult:
    """
    Convert a single chunk to Python.

    Parameters
    ----------
    chunk    : the chunk to convert
    ctx      : shared project context (updated in-place)
    use_llm  : if False, skip LLM and generate stubs for unmatched chunks
    """
    imports_needed: list[str] = []
    notes: list[str] = []

    # ---- Fast path: chunks that are always stubs ----
    if chunk.has_runtime_generated:
        stub = _build_stub(chunk, "CALL EXECUTE or DOSUBL — code generated at runtime")
        score, tier, reasons = score_chunk(chunk, "stub")
        _update_chunk(chunk, stub, "stub", score, tier, None)
        return ConversionResult(
            chunk=chunk,
            python_source=stub,
            status=ConversionStatus.STUB,
            conversion_method="stub",
            confidence_score=score,
            confidence_tier=tier,
            notes=["CALL EXECUTE detected — runtime-generated code requires manual implementation"],
        )

    # ---- Try rule engine ----
    rule_result = apply_rules(chunk, ctx)

    if rule_result.matched and rule_result.match_quality >= RULE_ENGINE_THRESHOLD:
        # Rule engine success
        imports_needed = rule_result.imports_needed
        notes = rule_result.notes
        full_match = rule_result.match_quality >= 0.95
        score, tier, reasons = score_chunk(chunk, "rule_engine", full_match)

        python_source = rule_result.python_source
        ctx.accumulated_imports.update(imports_needed)
        _update_output_schema(chunk, python_source, ctx)

        status = ConversionStatus.RULE_CONVERTED
        _update_chunk(chunk, python_source, "rule_engine", score, tier, None)
        
        ctx.file_history.setdefault(chunk.file_name, []).append(python_source)
        return ConversionResult(
            chunk=chunk,
            python_source=python_source,
            status=status,
            conversion_method="rule_engine",
            confidence_score=score,
            confidence_tier=tier,
            imports_needed=imports_needed,
            notes=notes + reasons,
        )

    # ---- Rule engine did not match fully — try LLM ----
    if use_llm and not chunk.has_runtime_generated:
        llm_result = convert_with_llm(chunk, ctx, llm_config=llm_config)
        python_source = llm_result.python_source
        method = "stub" if llm_result.fallback_to_stub else "llm"
        score, tier, reasons = score_chunk(chunk, method)

        ctx.accumulated_imports.update(["import pandas as pd", "import numpy as np"])
        _update_output_schema(chunk, python_source, ctx)

        status = ConversionStatus.STUB if llm_result.fallback_to_stub else ConversionStatus.LLM_CONVERTED
        _update_chunk(chunk, python_source, method, score, tier, llm_result.model_used if not llm_result.fallback_to_stub else None)

        ctx.file_history.setdefault(chunk.file_name, []).append(python_source)
        return ConversionResult(
            chunk=chunk,
            python_source=python_source,
            status=status,
            conversion_method=method,
            confidence_score=score,
            confidence_tier=tier,
            imports_needed=["import pandas as pd", "import numpy as np"],
            notes=llm_result.notes + reasons,
            llm_model=llm_result.model_used if not llm_result.fallback_to_stub else None,
        )

    # ---- No LLM and no rule match — stub ----
    stub = _build_stub(chunk, "No matching conversion rule — manual implementation required")
    score, tier, reasons = score_chunk(chunk, "stub")
    _update_chunk(chunk, stub, "stub", score, tier, None)
    
    ctx.file_history.setdefault(chunk.file_name, []).append(stub)
    return ConversionResult(
        chunk=chunk,
        python_source=stub,
        status=ConversionStatus.STUB,
        conversion_method="stub",
        confidence_score=score,
        confidence_tier=tier,
        notes=["No conversion rule matched — stub generated", *reasons],
    )


def _update_chunk(chunk: Chunk, python_source: str, method: str,
                  score: float, tier: ConfidenceTier, llm_model: Optional[str]):
    chunk.python_source = python_source
    chunk.conversion_method = method
    chunk.confidence_score = score
    chunk.confidence_tier = tier
    chunk.python_sha256 = _sha256(python_source)
    chunk.llm_model = llm_model
    chunk.status = {
        "rule_engine": ConversionStatus.RULE_CONVERTED,
        "llm":         ConversionStatus.LLM_CONVERTED,
        "stub":        ConversionStatus.STUB,
    }.get(method, ConversionStatus.PENDING)


def _update_output_schema(chunk: Chunk, python_source: str, ctx: SharedContext):
    """Register inferred output schema for downstream chunks."""
    from phase4.chunk_types import DatasetSchema
    for ds_name in chunk.output_datasets:
        cols = _infer_output_schema(chunk, python_source)
        schema = DatasetSchema(
            name=ds_name,
            columns=cols,
            source_chunk_id=chunk.chunk_id,
        )
        ctx.register_output_schema(schema)


def _convert_chunk_group_llm(group: list[Chunk], ctx: SharedContext, llm_config) -> list[ConversionResult]:
    """Combine consecutive LLM-bound chunks into a single API call to save rate limit quotas."""
    composite_source = "\n\n".join([f"/* CHUNK: {c.chunk_id} */\n" + (c.expanded_source or "") for c in group])
    
    # We will use group[0] as the representative chunk for the LLM prompt
    from phase4.chunk_types import ChunkKind, ConversionStatus
    
    rep_chunk = Chunk(
        chunk_id=group[0].chunk_id + f"_to_{len(group)}",
        file_name=group[0].file_name,
        kind=ChunkKind.PROC_STEP, # generic wrapper
        expanded_source=composite_source,
        start_line=group[0].start_line,
        end_line=group[-1].end_line,
        input_datasets=list(set([d for c in group for d in (c.input_datasets or [])])),
        output_datasets=list(set([d for c in group for d in (c.output_datasets or [])])),
        has_retain=any(c.has_retain for c in group),
        has_array=any(c.has_array for c in group),
        has_dynamic_vars=any(c.has_dynamic_vars for c in group),
        has_runtime_generated=False,
        has_passthrough_sql=any(c.has_passthrough_sql for c in group),
        is_complex_proc=any(c.is_complex_proc for c in group),
    )
    
    res = convert_chunk(rep_chunk, ctx, use_llm=True, llm_config=llm_config)
    
    out = []
    
    r0 = ConversionResult(
        chunk=group[0],
        python_source=res.python_source,
        status=res.status,
        conversion_method=res.conversion_method,
        confidence_score=res.confidence_score,
        confidence_tier=res.confidence_tier,
        imports_needed=res.imports_needed,
        notes=res.notes + [f"Grouped conversion includes {len(group)-1} subsequent chunks (to reduce LLM rate limits)"],
        llm_model=res.llm_model
    )
    # update the original first chunk properties
    group[0].python_source = res.chunk.python_source
    group[0].conversion_method = res.chunk.conversion_method
    group[0].confidence_score = res.chunk.confidence_score
    group[0].confidence_tier = res.chunk.confidence_tier
    group[0].status = res.chunk.status
    out.append(r0)
    
    for c in group[1:]:
        c.python_source = "# Merged into preceding chunk"
        c.conversion_method = "llm_grouped"
        c.confidence_score = res.confidence_score
        c.confidence_tier = res.confidence_tier
        c.status = res.status
        r = ConversionResult(
            chunk=c,
            python_source="# Merged into preceding chunk",
            status=res.status,
            conversion_method="llm_grouped",
            confidence_score=res.confidence_score,
            confidence_tier=res.confidence_tier,
            notes=["Merged into preceding chunk to save LLM API calls"]
        )
        out.append(r)
        
    return out


def convert_file(
    file_name: str,
    chunks: list[Chunk],
    ctx: SharedContext,
    use_llm: bool = True,
    llm_config=None,
) -> tuple[str, list[ConversionResult]]:
    """
    Convert all chunks for one file.

    Returns
    -------
    (assembled_python_module: str, results: list[ConversionResult])
    """
    results: list[ConversionResult] = []

    i = 0
    while i < len(chunks):
        chunk = chunks[i]
        
        # Check if this chunk passes rule engine or is a runtime execution
        rule_result = apply_rules(chunk, ctx)
        if chunk.has_runtime_generated or (rule_result.matched and rule_result.match_quality >= RULE_ENGINE_THRESHOLD) or not use_llm:
            # Handle normally via single convert_chunk
            result = convert_chunk(chunk, ctx, use_llm=use_llm, llm_config=llm_config)
            results.append(result)
            i += 1
            continue
            
        # It needs LLM! Let's peek ahead to group consecutive LLM chunks
        group = [chunk]
        j = i + 1
        while j < len(chunks):
            next_chunk = chunks[j]
            if next_chunk.has_runtime_generated or not use_llm:
                break
            next_rule = apply_rules(next_chunk, ctx)
            if next_rule.matched and next_rule.match_quality >= RULE_ENGINE_THRESHOLD:
                break
            group.append(next_chunk)
            j += 1
            
        if len(group) == 1:
            result = convert_chunk(group[0], ctx, use_llm=use_llm, llm_config=llm_config)
            results.append(result)
            i += 1
        else:
            # Group conversion
            merged_results = _convert_chunk_group_llm(group, ctx, llm_config)
            results.extend(merged_results)
            i = j

    # Assemble the Python module
    module_lines = [
        f'"""',
        f"Converted from: {file_name}",
        f"Generated by SAS→Python Pipeline — Phase 5",
        f"",
        f"IMPORTANT: This file contains auto-generated code.",
        f"All chunks marked LLM_GENERATED or REQUIRES_REVIEW must be reviewed",
        f"by a qualified developer before deployment.",
        f'"""',
        "",
    ]

    # Imports block
    all_imports = set()
    for r in results:
        all_imports.update(r.imports_needed)
    if all_imports:
        for imp in sorted(all_imports):
            module_lines.append(imp)
        module_lines.append("")
        module_lines.append("from src import config")
        module_lines.append("")

    # Converted functions
    for r in results:
        module_lines.append(r.python_source)
        module_lines.append("")

    return "\n".join(module_lines), results
