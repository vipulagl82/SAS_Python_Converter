"""
phase4/chunk_types.py — Typed chunk node definitions for the SAS AST.

After macro expansion, every top-level SAS construct becomes one Chunk.
A chunk is the unit of conversion in Phase 5 — one DATA step, one PROC call,
one macro definition, one LIBNAME, etc.

Each chunk carries enough context to be converted independently:
  - the expanded SAS source for this construct
  - input and output dataset schema hints
  - original line range for traceability
  - complexity indicators from Phase 2 signals
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class ChunkKind(str, Enum):
    DATA_STEP   = "DATA_STEP"
    PROC_STEP   = "PROC_STEP"
    MACRO_DEF   = "MACRO_DEF"
    MACRO_CALL  = "MACRO_CALL"
    LIBNAME     = "LIBNAME"
    OPTIONS     = "OPTIONS"
    GLOBAL_LET  = "GLOBAL_LET"
    INCLUDE     = "INCLUDE"
    UNKNOWN     = "UNKNOWN"


class ConversionStatus(str, Enum):
    PENDING             = "PENDING"
    RULE_CONVERTED      = "RULE_CONVERTED"
    LLM_CONVERTED       = "LLM_CONVERTED"
    STUB                = "STUB"                 # unresolvable — stub inserted
    MANUAL_REQUIRED     = "MANUAL_REQUIRED"
    APPROVED            = "APPROVED"
    REJECTED            = "REJECTED"


class ConfidenceTier(str, Enum):
    AUTO_APPROVED   = "AUTO_APPROVED"    # ≥ 90%  — rule engine, deterministic
    REQUIRES_REVIEW = "REQUIRES_REVIEW"  # 60-89% — complex constructs or LLM used
    ESCALATED       = "ESCALATED"        # < 60%  — likely manual implementation


@dataclass
class DatasetSchema:
    """Known column information for a dataset at chunk conversion time."""
    name: str                          # normalised LIBREF.DATASET
    columns: list[str] = field(default_factory=list)
    column_types: dict[str, str] = field(default_factory=dict)   # col → 'num'|'char'|'date'
    source_chunk_id: Optional[str] = None


@dataclass
class Chunk:
    """
    One top-level SAS construct — the atomic unit of conversion.

    Every chunk is self-contained: it can be converted, scored, and reviewed
    without knowledge of other chunks.
    """
    chunk_id: str                      # e.g. "03_scoring.sas::chunk_003"
    file_name: str
    kind: ChunkKind
    proc_name: Optional[str]           # set when kind == PROC_STEP; e.g. "SORT"

    # Source
    original_source: str               # unexpanded SAS text for this construct
    expanded_source: str               # macro-expanded SAS text
    start_line: int                    # original file line (1-based)
    end_line: int

    # Dataset context
    input_datasets: list[str] = field(default_factory=list)    # normalised names
    output_datasets: list[str] = field(default_factory=list)
    input_schemas: list[DatasetSchema] = field(default_factory=list)

    # Macro context
    macro_name: Optional[str] = None   # set when kind == MACRO_DEF
    macro_params: list[dict] = field(default_factory=list)

    # Complexity flags from Phase 2
    has_retain: bool = False
    has_array: bool = False
    has_dynamic_vars: bool = False
    has_runtime_generated: bool = False
    has_passthrough_sql: bool = False
    has_double_macro_ref: bool = False
    is_complex_proc: bool = False
    is_conditional: bool = False

    # Conversion output (set by Phase 5)
    python_source: Optional[str] = None
    status: ConversionStatus = ConversionStatus.PENDING
    confidence_score: float = 0.0
    confidence_tier: Optional[ConfidenceTier] = None
    conversion_method: Optional[str] = None   # "rule_engine" | "llm" | "stub"
    conversion_notes: list[str] = field(default_factory=list)
    llm_model: Optional[str] = None

    # Validation (set by Phase 6)
    validation_status: Optional[str] = None    # "PASSED" | "FAILED" | "SKIPPED"
    validation_delta: Optional[dict] = None

    # Review
    review_status: Optional[str] = None        # "APPROVED" | "REJECTED" | "PENDING"
    reviewer: Optional[str] = None

    # Checksums (set by Phase 7)
    sas_sha256: Optional[str] = None
    python_sha256: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "file": self.file_name,
            "kind": self.kind.value,
            "proc_name": self.proc_name,
            "lines": f"{self.start_line}-{self.end_line}",
            "input_datasets": self.input_datasets,
            "output_datasets": self.output_datasets,
            "has_retain": self.has_retain,
            "has_array": self.has_array,
            "has_dynamic_vars": self.has_dynamic_vars,
            "has_runtime_generated": self.has_runtime_generated,
            "is_complex_proc": self.is_complex_proc,
            "status": self.status.value,
            "confidence_score": round(self.confidence_score, 3),
            "confidence_tier": self.confidence_tier.value if self.confidence_tier else None,
            "conversion_method": self.conversion_method,
            "validation_status": self.validation_status,
            "review_status": self.review_status,
            # Source text — included so rule engine works correctly when
            # re-reading from saved AST JSON across sessions
            "original_source": self.original_source or "",
            "expanded_source": self.expanded_source or "",
            "python_source": self.python_source or "",
            "macro_name":    self.macro_name or "",
            "macro_params":  self.macro_params or [],
        }


@dataclass
class SharedContext:
    """
    Passed to every chunk conversion in Phase 5.
    Built up progressively as chunks are converted in order.
    """
    global_vars: dict[str, str] = field(default_factory=dict)
    dataset_schemas: dict[str, DatasetSchema] = field(default_factory=dict)
    available_macros: dict[str, str] = field(default_factory=dict)   # name → py signature
    accumulated_imports: set[str] = field(default_factory=set)
    used_variable_names: set[str] = field(default_factory=set)
    libname_map: dict[str, str] = field(default_factory=dict)        # SAS ref → Python path
    file_history: dict[str, list[str]] = field(default_factory=dict) # file_name → list of py strings

    def register_output_schema(self, schema: DatasetSchema):
        self.dataset_schemas[schema.name.upper()] = schema

    def get_schema(self, dataset_name: str) -> Optional[DatasetSchema]:
        return self.dataset_schemas.get(dataset_name.upper())

    def register_macro(self, name: str, python_signature: str):
        self.available_macros[name.lower()] = python_signature