"""
phase5/confidence_scorer.py — Deterministic confidence scoring rubric.

Every chunk receives a score in [0, 1] computed from a fixed rubric based on:
  - Which construct types are present
  - Whether dynamic references exist
  - Whether the rule engine matched fully or partially
  - Whether LLM was invoked

The score drives the review gate:
  ≥ 0.90 — AUTO_APPROVED  (rule engine, deterministic, full match)
  0.60–0.89 — REQUIRES_REVIEW  (complex constructs or LLM used)
  < 0.60  — ESCALATED  (likely requires manual implementation)

NOTE: LLM-generated output is NEVER auto-approved regardless of score.
"""

from __future__ import annotations

from phase4.chunk_types import Chunk, ChunkKind, ConfidenceTier


# ---------------------------------------------------------------------------
# Score table — (deduction, label)
# ---------------------------------------------------------------------------

_BASE_SCORE = 1.00

_DEDUCTIONS = [
    # Method penalties
    ("llm_used",            0.20, "LLM fallback invoked"),
    ("stub",                0.50, "Converted to stub — manual implementation required"),
    ("partial_match",       0.10, "Rule engine partial match only"),

    # Construct complexity
    ("has_retain",          0.08, "RETAIN statement — BY group logic may differ from pandas"),
    ("has_array",           0.10, "ARRAY construct — vectorisation semantics need review"),
    ("has_dynamic_vars",    0.15, "SYMPUT/SYMGET — variables set/read from DATA step values"),
    ("has_runtime_gen",     0.40, "CALL EXECUTE or DOSUBL — runtime-generated code, stub inserted"),
    ("has_passthrough_sql", 0.15, "PROC SQL passthrough to external DB — requires SQLAlchemy"),
    ("has_double_macro",    0.12, "&&double macro reference — resolution may be runtime-dependent"),
    ("is_complex_proc",     0.20, "Complex PROC (LOGISTIC/REG/GLM/IML/FCMP etc.) — statistical semantics differ; LLM path"),

    # Context penalties
    ("is_conditional",      0.05, "Chunk is inside a %IF conditional branch"),
    ("dynamic_datasets",    0.12, "Dataset names contain macro variables"),
    ("unresolved_includes", 0.08, "File contains %INCLUDE with unresolved path"),
]

_DEDUCTION_KEYS = {d[0] for d in _DEDUCTIONS}


def score_chunk(
    chunk: Chunk,
    method: str,            # "rule_engine" | "llm" | "stub"
    full_rule_match: bool = True,
) -> tuple[float, ConfidenceTier, list[str]]:
    """
    Compute confidence score, tier, and justification list for a chunk.

    Returns
    -------
    (score: float, tier: ConfidenceTier, reasons: list[str])
    """
    score = _BASE_SCORE
    reasons: list[str] = []

    # --- Method deductions ---
    if method == "stub":
        score -= 0.50
        reasons.append("Converted to stub — manual implementation required")
    elif method == "llm":
        score -= 0.20
        reasons.append("LLM fallback invoked")
    elif not full_rule_match:
        score -= 0.10
        reasons.append("Rule engine partial match only")

    # --- Complexity deductions ---
    if chunk.has_retain:
        score -= 0.08
        reasons.append("RETAIN statement present")
    if chunk.has_array:
        score -= 0.10
        reasons.append("ARRAY construct present")
    if chunk.has_dynamic_vars:
        score -= 0.15
        reasons.append("SYMPUT/SYMGET dynamic variable assignment")
    if chunk.has_runtime_generated:
        score -= 0.40
        reasons.append("CALL EXECUTE / DOSUBL runtime-generated code")
    if chunk.has_passthrough_sql:
        score -= 0.15
        reasons.append("PROC SQL passthrough to external database")
    if chunk.has_double_macro_ref:
        score -= 0.12
        reasons.append("&&double macro reference — may be runtime-dependent")
    if chunk.is_complex_proc:
        score -= 0.20
        reasons.append(f"Complex PROC {chunk.proc_name} — statistical library semantics differ")
    if chunk.is_conditional:
        score -= 0.05
        reasons.append("Chunk is inside a conditional %IF block")

    score = max(0.0, min(1.0, score))

    # --- Tier classification ---
    if method == "stub" or method == "llm":
        # LLM and stub: never AUTO_APPROVED
        # Statistical model procs (LOGISTIC/REG/GLM etc.) are ALWAYS ESCALATED when
        # converted by LLM — they require expert model risk management review.
        if chunk.is_complex_proc and method == "llm":
            tier = ConfidenceTier.ESCALATED
        else:
            tier = ConfidenceTier.REQUIRES_REVIEW if score >= 0.60 else ConfidenceTier.ESCALATED
    elif score >= 0.90:
        tier = ConfidenceTier.AUTO_APPROVED
    elif score >= 0.60:
        tier = ConfidenceTier.REQUIRES_REVIEW
    else:
        tier = ConfidenceTier.ESCALATED

    return round(score, 3), tier, reasons


def score_kind_baseline(kind: ChunkKind, proc_name: str | None = None) -> float:
    """
    Return the expected baseline confidence for a chunk kind/proc combination.
    Used to estimate project-wide conversion confidence before detailed scoring.
    """
    baselines = {
        ChunkKind.GLOBAL_LET: 0.98,
        ChunkKind.LIBNAME:    0.96,
        ChunkKind.OPTIONS:    0.95,
        ChunkKind.INCLUDE:    0.90,
        ChunkKind.MACRO_CALL: 0.88,
        ChunkKind.MACRO_DEF:  0.88,
        ChunkKind.DATA_STEP:  0.85,
        ChunkKind.PROC_STEP:  0.80,
        ChunkKind.UNKNOWN:    0.50,
    }
    base = baselines.get(kind, 0.75)

    if kind == ChunkKind.PROC_STEP and proc_name:
        proc_scores = {
            # ── Deterministic rule engine procs ───────────────────────────
            "SORT":       0.96, "PRINT":     0.90, "CONTENTS":  0.88,
            "MEANS":      0.90, "SUMMARY":   0.90, "FREQ":      0.90,
            "TABULATE":   0.80, "TRANSPOSE": 0.88, "APPEND":    0.92,
            "DATASETS":   0.85, "FORMAT":    0.80, "SQL":       0.88,
            "IMPORT":     0.85, "EXPORT":    0.85,
            # ── LLM path — statistical model fitting ──────────────────────
            # These always go through LLM and always require human review.
            # Baseline capped at 0.45 max (LLM path deducts further −0.20).
            "LOGISTIC":     0.45, "HPLOGISTIC":   0.45,
            "REG":          0.45, "HPREG":        0.45,
            "GLM":          0.40, "GENMOD":       0.40,
            "MIXED":        0.40, "NLMIXED":      0.35,
            "SURVEYLOGISTIC":0.40,"SURVEYREG":    0.40,
            "QUANTREG":     0.40, "LIFEREG":      0.40, "PHREG": 0.40,
            # ── LLM path — scoring and sampling ──────────────────────────
            "SCORE":        0.50, "SURVEYSELECT": 0.55,
            "NPAR1WAY":     0.55, "HPBIN":        0.55, "RANK":  0.65,
            "CORR":         0.70, "UNIVARIATE":   0.70,
            # ── Complex / rarely converted ────────────────────────────────
            "FCMP":    0.55, "IML":     0.45, "OPTMODEL": 0.40,
            "REPORT":  0.55, "GPLOT":   0.50, "SGPLOT":   0.55,
            "HTTP":    0.60, "GROOVY":  0.30,
        }
        base = proc_scores.get(proc_name.upper(), base)

    return base
