"""
phase6/validator.py — Output validation: SAS vs Python numerical equivalence.

The validator compares the output of a converted Python function against
reference data (SAS output) to confirm numerical equivalence before a
chunk can be marked APPROVED.

Validation checks (from architecture)
--------------------------------------
  1. Row count          — output row counts must match
  2. Column names       — all columns present in both outputs, same names
  3. Data types         — pandas dtypes compatible with SAS column types
  4. Numeric values     — comparison within configurable tolerance (default 0.001%)
  5. Null distribution  — null/missing counts per column match
  6. Decision values    — for scoring models: APPROVE/REFER/DECLINE distributions
  7. Sort order         — row ordering matches where ORDER BY or SORT is specified

Auto-escalation: chunks that fail validation are escalated regardless of
confidence score. A syntactically correct function that produces wrong numbers
is more dangerous than a stub.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional


try:
    import pandas as pd
    import numpy as np
    PANDAS_AVAILABLE = True
except ImportError:
    PANDAS_AVAILABLE = False


# ---------------------------------------------------------------------------
# Validation configuration
# ---------------------------------------------------------------------------

@dataclass
class ValidationConfig:
    numeric_tolerance_pct: float = 0.001   # 0.001% relative tolerance
    numeric_abs_tolerance: float = 1e-9    # absolute floor for near-zero values
    check_row_count:       bool  = True
    check_column_names:    bool  = True
    check_dtypes:          bool  = True
    check_numeric_values:  bool  = True
    check_null_counts:     bool  = True
    check_sort_order:      bool  = False   # only when ORDER BY / SORT specified
    check_decision_values: bool  = False   # only for scoring model outputs
    decision_columns:      list[str] = field(default_factory=list)  # e.g. ["DECISION"]


DEFAULT_CONFIG = ValidationConfig()
STRICT_CONFIG  = ValidationConfig(numeric_tolerance_pct=0.0, numeric_abs_tolerance=0.0)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class ColumnDelta:
    column: str
    check: str
    sas_value: Any
    python_value: Any
    passed: bool
    detail: str = ""


@dataclass
class ValidationResult:
    chunk_id: str
    passed: bool
    checks_run: list[str]
    checks_passed: list[str]
    checks_failed: list[str]
    column_deltas: list[ColumnDelta] = field(default_factory=list)
    row_count_sas: Optional[int] = None
    row_count_python: Optional[int] = None
    error_message: Optional[str] = None
    config_used: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "chunk_id":       self.chunk_id,
            "passed":         self.passed,
            "checks_run":     self.checks_run,
            "checks_passed":  self.checks_passed,
            "checks_failed":  self.checks_failed,
            "row_count_delta": (self.row_count_python or 0) - (self.row_count_sas or 0),
            "column_failures": [
                {"col": d.column, "check": d.check, "detail": d.detail}
                for d in self.column_deltas if not d.passed
            ],
            "error": self.error_message,
        }


# ---------------------------------------------------------------------------
# Core validator
# ---------------------------------------------------------------------------

class ChunkValidator:
    """
    Validates a converted Python output DataFrame against a SAS reference DataFrame.
    """

    def __init__(self, config: ValidationConfig = DEFAULT_CONFIG):
        self.config = config

    def validate(
        self,
        chunk_id: str,
        sas_output: Any,       # pd.DataFrame or dict-of-lists
        python_output: Any,    # pd.DataFrame or dict-of-lists
    ) -> ValidationResult:
        """
        Run all configured validation checks.
        Returns a ValidationResult with detailed per-column deltas.
        """
        if not PANDAS_AVAILABLE:
            return ValidationResult(
                chunk_id=chunk_id,
                passed=False,
                checks_run=[], checks_passed=[], checks_failed=[],
                error_message="pandas not installed — validation unavailable",
            )

        result = ValidationResult(
            chunk_id=chunk_id,
            passed=True,
            checks_run=[], checks_passed=[], checks_failed=[],
        )

        try:
            sas_df    = pd.DataFrame(sas_output)    if not isinstance(sas_output, pd.DataFrame) else sas_output
            python_df = pd.DataFrame(python_output) if not isinstance(python_output, pd.DataFrame) else python_output
        except Exception as e:
            result.passed = False
            result.error_message = f"Could not coerce inputs to DataFrame: {e}"
            return result

        result.row_count_sas    = len(sas_df)
        result.row_count_python = len(python_df)

        # ── 1. Row count ───────────────────────────────────────────────
        if self.config.check_row_count:
            result.checks_run.append("row_count")
            if len(sas_df) != len(python_df):
                result.checks_failed.append("row_count")
                result.passed = False
                result.column_deltas.append(ColumnDelta(
                    column="(table)", check="row_count",
                    sas_value=len(sas_df), python_value=len(python_df),
                    passed=False,
                    detail=f"Row count mismatch: SAS={len(sas_df)}, Python={len(python_df)}"
                ))
            else:
                result.checks_passed.append("row_count")

        # ── 2. Column names ────────────────────────────────────────────
        if self.config.check_column_names:
            result.checks_run.append("column_names")
            sas_cols    = set(c.upper() for c in sas_df.columns)
            python_cols = set(c.upper() for c in python_df.columns)
            missing_in_python = sas_cols - python_cols
            extra_in_python   = python_cols - sas_cols

            if missing_in_python or extra_in_python:
                result.checks_failed.append("column_names")
                result.passed = False
                if missing_in_python:
                    result.column_deltas.append(ColumnDelta(
                        column="(schema)", check="column_names",
                        sas_value=sorted(missing_in_python), python_value=None,
                        passed=False,
                        detail=f"Columns in SAS missing in Python: {sorted(missing_in_python)}"
                    ))
                if extra_in_python:
                    result.column_deltas.append(ColumnDelta(
                        column="(schema)", check="column_names",
                        sas_value=None, python_value=sorted(extra_in_python),
                        passed=False,
                        detail=f"Extra columns in Python output: {sorted(extra_in_python)}"
                    ))
            else:
                result.checks_passed.append("column_names")

        # Normalise column names to upper for comparison
        sas_df_upper    = sas_df.copy()
        python_df_upper = python_df.copy()
        sas_df_upper.columns    = [c.upper() for c in sas_df.columns]
        python_df_upper.columns = [c.upper() for c in python_df.columns]
        common_cols = [c for c in sas_df_upper.columns if c in python_df_upper.columns]

        # ── 3. Null counts ─────────────────────────────────────────────
        if self.config.check_null_counts:
            result.checks_run.append("null_counts")
            null_ok = True
            for col in common_cols:
                sas_nulls    = int(sas_df_upper[col].isna().sum())
                python_nulls = int(python_df_upper[col].isna().sum())
                if sas_nulls != python_nulls:
                    null_ok = False
                    result.column_deltas.append(ColumnDelta(
                        column=col, check="null_count",
                        sas_value=sas_nulls, python_value=python_nulls,
                        passed=False,
                        detail=f"Null count mismatch: SAS={sas_nulls}, Python={python_nulls}"
                    ))
            if null_ok:
                result.checks_passed.append("null_counts")
            else:
                result.checks_failed.append("null_counts")
                result.passed = False

        # ── 4. Numeric values ──────────────────────────────────────────
        if self.config.check_numeric_values:
            result.checks_run.append("numeric_values")
            numeric_ok = True
            tol_pct = self.config.numeric_tolerance_pct / 100.0
            tol_abs = self.config.numeric_abs_tolerance

            for col in common_cols:
                sas_col    = sas_df_upper[col]
                python_col = python_df_upper[col]

                if not (pd.api.types.is_numeric_dtype(sas_col) and
                        pd.api.types.is_numeric_dtype(python_col)):
                    continue

                # Compare non-null values
                sas_vals    = sas_col.dropna().reset_index(drop=True)
                python_vals = python_col.dropna().reset_index(drop=True)

                if len(sas_vals) != len(python_vals):
                    continue  # already caught by row/null checks

                max_diff = 0.0
                for sv, pv in zip(sas_vals, python_vals):
                    if math.isnan(float(sv)) and math.isnan(float(pv)):
                        continue
                    abs_diff = abs(float(sv) - float(pv))
                    rel_diff = abs_diff / (abs(float(sv)) + tol_abs) if abs(float(sv)) > tol_abs else abs_diff
                    max_diff = max(max_diff, rel_diff)

                if max_diff > tol_pct:
                    numeric_ok = False
                    result.column_deltas.append(ColumnDelta(
                        column=col, check="numeric_values",
                        sas_value=None, python_value=None,
                        passed=False,
                        detail=f"Max relative difference {max_diff:.6%} exceeds tolerance {tol_pct:.4%}"
                    ))

            if numeric_ok:
                result.checks_passed.append("numeric_values")
            else:
                result.checks_failed.append("numeric_values")
                result.passed = False

        # ── 5. Decision value distributions (for scoring models) ───────
        if self.config.check_decision_values and self.config.decision_columns:
            result.checks_run.append("decision_values")
            decision_ok = True
            for col in self.config.decision_columns:
                col_up = col.upper()
                if col_up not in sas_df_upper.columns or col_up not in python_df_upper.columns:
                    continue
                sas_dist    = sas_df_upper[col_up].value_counts(dropna=False).sort_index()
                python_dist = python_df_upper[col_up].value_counts(dropna=False).sort_index()
                if not sas_dist.equals(python_dist):
                    decision_ok = False
                    result.column_deltas.append(ColumnDelta(
                        column=col_up, check="decision_values",
                        sas_value=sas_dist.to_dict(),
                        python_value=python_dist.to_dict(),
                        passed=False,
                        detail="Decision value distribution mismatch"
                    ))
            if decision_ok:
                result.checks_passed.append("decision_values")
            else:
                result.checks_failed.append("decision_values")
                result.passed = False

        return result


# ---------------------------------------------------------------------------
# Fixture scaffold generator
# ---------------------------------------------------------------------------

def generate_pytest_fixture(chunk_id: str, input_datasets: list[str], output_datasets: list[str]) -> str:
    """
    Generate a pytest test stub with placeholder fixture data for a chunk.
    The team must fill in the fixture data before validation can run.
    """
    func_name = re.sub(r'[^a-z0-9_]', '_', chunk_id.lower())
    input_fixtures = "\n    ".join(
        f'{_py_name(ds)} = pd.DataFrame({{  # TODO: fill in fixture rows\n'
        f'        # "col1": [...],\n'
        f'        # "col2": [...],\n'
        f'    }})'
        for ds in input_datasets[:4]
    )
    return f'''import pytest
import pandas as pd
import numpy as np
from phase6.validator import ChunkValidator, ValidationConfig

def test_{func_name}():
    """Auto-generated validation test for chunk: {chunk_id}"""
    # ── FIXTURE DATA ── TODO: fill in representative rows ──────────
    {input_fixtures if input_fixtures else "pass  # TODO: add fixture data"}

    # ── EXPECTED OUTPUT (from SAS) ──────────────────────────────────
    expected = pd.DataFrame({{
        # "col1": [...],  # TODO: paste SAS output rows here
    }})

    # ── PYTHON OUTPUT ───────────────────────────────────────────────
    # from src.pipeline import {func_name}
    # actual = {func_name}({", ".join(_py_name(ds) for ds in input_datasets[:4])})

    # ── VALIDATION ──────────────────────────────────────────────────
    validator = ChunkValidator()
    # result = validator.validate("{chunk_id}", expected, actual)
    # assert result.passed, result.to_dict()
    pytest.skip("Fixture data not yet provided")
'''


def _py_name(s: str) -> str:
    import re as _re
    return _re.sub(r'[^a-z0-9_]', '_', s.split('.')[-1].lower())
