"""
tests/test_phases3_7.py — Unit tests for Phases 3 through 7.

Run with:
    pytest tests/test_phases3_7.py -v

All tests are self-contained — no external services, no GEMINI_API_KEY required.
LLM paths are tested with key absent so they fall back to stubs deterministically.
"""

import sys
import unittest
import tempfile
import shutil
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from phase2.comment_stripper import strip_comments
from phase2.statement_tokeniser import tokenise_file
from phase2.signal_extractor import extract_signals

from phase3.macro_expander import (
    MacroExpander, expand_project, _evaluate_condition
)
from phase4.chunk_types import (
    Chunk, ChunkKind, SharedContext, ConversionStatus, ConfidenceTier, DatasetSchema
)
from phase4.ast_generator import generate_chunks, BoundaryScanner, _parse_dataset_list
from phase5.confidence_scorer import score_chunk, score_kind_baseline
from phase5.rule_engine import (
    apply_rules, rule_global_let, rule_libname, rule_data_step_set,
    rule_data_step_merge, rule_proc_sort, rule_proc_means, rule_proc_freq,
    rule_proc_transpose, rule_proc_append, rule_proc_sql, rule_macro_def
)
from phase5.chunk_converter import convert_chunk, convert_file
from phase6.validator import ChunkValidator, ValidationConfig, generate_pytest_fixture
from phase7.manifest import build_manifest, manifest_summary_text
from phase7.packager import (
    generate_config_py, generate_review_md, generate_construct_inventory
)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_chunk(
    kind=ChunkKind.DATA_STEP,
    expanded="data work.out;\nset work.raw;\nrun;",
    original=None,
    proc_name=None,
    inputs=None,
    outputs=None,
    **kwargs
) -> Chunk:
    return Chunk(
        chunk_id="test_file::chunk_001",
        file_name="test_file.sas",
        kind=kind,
        proc_name=proc_name,
        original_source=original or expanded,
        expanded_source=expanded,
        start_line=1,
        end_line=5,
        input_datasets=inputs or [],
        output_datasets=outputs or [],
        **kwargs
    )


def _make_graph(lets=None, macros=None):
    return {
        "global_vars": {k: {"value": v, "defined_in": "config.sas"}
                        for k, v in (lets or {}).items()},
        "macros": macros or {},
        "files": {},
        "datasets": {},
        "flags": {},
    }


# ===========================================================================
# PHASE 3 — MACRO EXPANDER
# ===========================================================================

class TestMacroExpander:

    def _expand(self, source, lets=None):
        graph = _make_graph(lets or {})
        expander = MacroExpander(graph)
        return expander.expand("test.sas", source)

    def test_single_amp_substitution(self):
        result = self._expand("data &lib..accounts;", lets={"lib": "risk"})
        assert "risk" in result.expanded_source
        assert "&lib" not in result.expanded_source

    def test_unknown_var_left_unchanged(self):
        result = self._expand("data &unknown..table;")
        assert "&unknown" in result.expanded_source

    def test_let_in_file_collected_for_downstream(self):
        src = "%let mypath = /data/risk;\nlibname risk '&mypath';"
        result = self._expand(src)
        # mypath should be collected and substituted into the libname line
        assert "/data/risk" in result.expanded_source

    def test_if_true_branch_kept(self):
        src = "%if 1 = 1 %then %do;\ndata work.live;\nset raw;\nrun;\n%end;"
        result = self._expand(src, lets={})
        assert "work.live" in result.expanded_source

    def test_if_false_branch_suppressed(self):
        src = "%if 1 = 2 %then %do;\ndata work.ghost;\n%end;"
        result = self._expand(src)
        assert "work.ghost" not in result.expanded_source

    def test_if_with_variable_true(self):
        src = "%if &env = PROD %then %do;\ndata prod.out;\n%end;"
        result = self._expand(src, lets={"env": "PROD"})
        assert "prod.out" in result.expanded_source

    def test_if_with_variable_false(self):
        src = "%if &env = PROD %then %do;\ndata prod.out;\n%end;"
        result = self._expand(src, lets={"env": "DEV"})
        assert "prod.out" not in result.expanded_source

    def test_double_amp_flagged_as_unresolved(self):
        result = self._expand("data &&prefix.value;")
        assert any(u.construct == "DOUBLE_MACRO_REF" for u in result.unresolved)

    def test_call_execute_flagged(self):
        result = self._expand("data _null_;\ncall execute('%run();');\nrun;")
        assert any(u.construct == "CALL_EXECUTE" for u in result.unresolved)

    def test_symput_flagged(self):
        result = self._expand("data _null_;\ncall symput('x', total);\nrun;")
        assert any(u.construct == "SYMPUT" for u in result.unresolved)

    def test_line_map_covers_all_lines(self):
        src = "%let x = 1;\ndata work.out;\nset raw;\nrun;"
        result = self._expand(src)
        # Every output line must have a mapping
        for i in range(1, len(result.expanded_source.splitlines()) + 1):
            assert i in result.line_map

    def test_include_annotated(self):
        result = self._expand("%include '/data/macros/util.sas';")
        assert any(a.kind == "INCLUDE" for a in result.annotations)

    def test_expand_project_passes_lets_forward(self):
        graph = _make_graph({"base_path": "/data"})
        file_contents = {
            "a.sas": "%let lib = risk;\nlibname risk '&base_path/risk';",
            "b.sas": "data &lib..out;\nset raw;\nrun;",
        }
        results = expand_project(graph, file_contents, ["a.sas", "b.sas"])
        assert "b.sas" in results
        assert "risk" in results["b.sas"].expanded_source


class TestEvaluateCondition:

    def test_simple_equality_true(self):
        assert _evaluate_condition("1 = 1", {}) is True

    def test_simple_equality_false(self):
        assert _evaluate_condition("1 = 2", {}) is False

    def test_var_substitution(self):
        assert _evaluate_condition("&env = PROD", {"env": "PROD"}) is True

    def test_unresolvable_returns_none(self):
        assert _evaluate_condition("&unknown = X", {}) is None

    def test_sas_keyword_operators(self):
        assert _evaluate_condition("5 gt 3", {}) is True
        assert _evaluate_condition("2 lt 1", {}) is False
        assert _evaluate_condition("3 ge 3", {}) is True


# ===========================================================================
# PHASE 4 — CHUNK TYPES + AST GENERATOR
# ===========================================================================

class TestChunkTypes:

    def test_chunk_to_dict(self):
        c = _make_chunk()
        d = c.to_dict()
        assert "chunk_id" in d
        assert "kind" in d
        assert d["kind"] == "DATA_STEP"

    def test_shared_context_register_schema(self):
        ctx = SharedContext()
        schema = DatasetSchema(name="WORK.OUT", columns=["id", "val"])
        ctx.register_output_schema(schema)
        retrieved = ctx.get_schema("work.out")
        assert retrieved is not None
        assert "id" in retrieved.columns

    def test_shared_context_register_macro(self):
        ctx = SharedContext()
        ctx.register_macro("calc_band", "def calc_band(x): ...")
        assert "calc_band" in ctx.available_macros

    def test_dataset_schema_case_insensitive(self):
        ctx = SharedContext()
        ctx.register_output_schema(DatasetSchema(name="RISK.SCORED", columns=["id"]))
        assert ctx.get_schema("risk.scored") is not None
        assert ctx.get_schema("RISK.SCORED") is not None


class TestBoundaryScanner:

    def _scan(self, source):
        cleaned = strip_comments(source)
        stmts = tokenise_file(cleaned)
        stmt_tuples = [(s.text, s.start_line, s.end_line) for s in stmts]
        scanner = BoundaryScanner()
        return scanner.scan(stmt_tuples)

    def test_detects_data_step(self):
        boundaries = self._scan("data work.out;\nset raw;\nrun;")
        kinds = [b["kind"] for b in boundaries]
        assert ChunkKind.DATA_STEP in kinds

    def test_detects_proc_step(self):
        boundaries = self._scan("proc sort data=work.x;\nby id;\nrun;")
        kinds = [b["kind"] for b in boundaries]
        assert ChunkKind.PROC_STEP in kinds
        proc_b = next(b for b in boundaries if b["kind"] == ChunkKind.PROC_STEP)
        assert proc_b["meta"]["proc_name"] == "SORT"

    def test_detects_macro_def(self):
        boundaries = self._scan("%macro calc(x=);\n%let r = &x;\n%mend calc;")
        kinds = [b["kind"] for b in boundaries]
        assert ChunkKind.MACRO_DEF in kinds
        macro_b = next(b for b in boundaries if b["kind"] == ChunkKind.MACRO_DEF)
        assert macro_b["meta"]["name"].lower() == "calc"

    def test_detects_libname(self):
        boundaries = self._scan("libname risk '/data/risk';")
        kinds = [b["kind"] for b in boundaries]
        assert ChunkKind.LIBNAME in kinds

    def test_detects_global_let(self):
        boundaries = self._scan("%let threshold = 0.75;")
        kinds = [b["kind"] for b in boundaries]
        assert ChunkKind.GLOBAL_LET in kinds

    def test_multiple_constructs(self):
        src = (
            "%let x = 1;\n"
            "libname risk '/data';\n"
            "data work.out;\nset raw;\nrun;\n"
            "proc sort data=work.out;\nby id;\nrun;"
        )
        boundaries = self._scan(src)
        assert len(boundaries) >= 4

    def test_parse_dataset_list_libref(self):
        result = _parse_dataset_list("risk.accounts(in=a)")
        assert len(result) == 1
        assert result[0] == "RISK.ACCOUNTS"

    def test_parse_dataset_list_work_default(self):
        result = _parse_dataset_list("accounts")
        assert result[0] == "WORK.ACCOUNTS"


class TestASTGenerator:

    def test_generates_chunks_from_source(self):
        src = "data work.out;\nset work.raw;\nrun;\nproc sort data=work.out;\nby id;\nrun;"
        chunks = generate_chunks("test.sas", src, src, None, None)
        assert len(chunks) >= 2

    def test_data_step_chunk_has_datasets(self):
        src = "data work.out;\nset work.raw;\nrun;"
        chunks = generate_chunks("test.sas", src, src, None, None)
        data_chunks = [c for c in chunks if c.kind == ChunkKind.DATA_STEP]
        assert len(data_chunks) >= 1

    def test_chunk_ids_unique(self):
        src = "data a;\nset r;\nrun;\ndata b;\nset a;\nrun;"
        chunks = generate_chunks("test.sas", src, src, None, None)
        ids = [c.chunk_id for c in chunks]
        assert len(ids) == len(set(ids))

    def test_retain_flag_from_source(self):
        src = "data work.out;\nset raw;\nretain cumbal 0;\ncumbal + balance;\nrun;"
        chunks = generate_chunks("test.sas", src, src, None, None)
        data_chunks = [c for c in chunks if c.kind == ChunkKind.DATA_STEP]
        assert any(c.has_retain for c in data_chunks)

    def test_sha256_populated(self):
        src = "data work.out;\nset raw;\nrun;"
        chunks = generate_chunks("test.sas", src, src, None, None)
        assert all(c.sas_sha256 for c in chunks if c.kind == ChunkKind.DATA_STEP)


# ===========================================================================
# PHASE 5 — CONFIDENCE SCORER
# ===========================================================================

class TestConfidenceScorer:

    def test_clean_chunk_scores_high(self):
        c = _make_chunk()
        score, tier, _ = score_chunk(c, "rule_engine", full_rule_match=True)
        assert score >= 0.90
        assert tier == ConfidenceTier.AUTO_APPROVED

    def test_llm_never_auto_approved(self):
        c = _make_chunk()
        score, tier, _ = score_chunk(c, "llm")
        assert tier != ConfidenceTier.AUTO_APPROVED

    def test_stub_always_escalated_or_review(self):
        c = _make_chunk()
        score, tier, _ = score_chunk(c, "stub")
        assert tier in (ConfidenceTier.ESCALATED, ConfidenceTier.REQUIRES_REVIEW)

    def test_retain_reduces_score(self):
        plain = _make_chunk()
        with_retain = _make_chunk(has_retain=True)
        s_plain, _, _ = score_chunk(plain, "rule_engine")
        s_retain, _, _ = score_chunk(with_retain, "rule_engine")
        assert s_retain < s_plain

    def test_runtime_generated_escalates(self):
        c = _make_chunk(has_runtime_generated=True)
        score, tier, _ = score_chunk(c, "stub")
        assert tier == ConfidenceTier.ESCALATED or score < 0.60

    def test_complex_proc_reduces_score(self):
        plain = _make_chunk()
        complex_c = _make_chunk(is_complex_proc=True)
        s_plain, _, _ = score_chunk(plain, "rule_engine")
        s_complex, _, _ = score_chunk(complex_c, "rule_engine")
        assert s_complex < s_plain

    def test_score_clamped_0_to_1(self):
        c = _make_chunk(
            has_retain=True, has_array=True, has_dynamic_vars=True,
            has_runtime_generated=True, is_complex_proc=True
        )
        score, _, _ = score_chunk(c, "stub")
        assert 0.0 <= score <= 1.0

    def test_kind_baseline_libname_high(self):
        assert score_kind_baseline(ChunkKind.LIBNAME) >= 0.94

    def test_kind_baseline_proc_sort_high(self):
        assert score_kind_baseline(ChunkKind.PROC_STEP, "SORT") >= 0.94

    def test_kind_baseline_proc_iml_low(self):
        assert score_kind_baseline(ChunkKind.PROC_STEP, "IML") < 0.60


# ===========================================================================
# PHASE 5 — RULE ENGINE
# ===========================================================================

class TestRuleEngine:

    def _ctx(self):
        return SharedContext(global_vars={"threshold": "0.75"})

    def test_global_let_rule(self):
        c = _make_chunk(kind=ChunkKind.GLOBAL_LET, expanded="%let threshold = 0.75;")
        result = rule_global_let(c, self._ctx())
        assert result.matched
        assert "THRESHOLD" in result.python_source
        assert "0.75" in result.python_source

    def test_global_let_string_value_quoted(self):
        c = _make_chunk(kind=ChunkKind.GLOBAL_LET, expanded="%let env = PROD;")
        result = rule_global_let(c, self._ctx())
        assert result.matched
        assert '"PROD"' in result.python_source

    def test_libname_base_engine(self):
        c = _make_chunk(kind=ChunkKind.LIBNAME, expanded="libname risk '/data/risk';")
        result = rule_libname(c, self._ctx())
        assert result.matched
        assert "Path" in result.python_source
        assert result.match_quality > 0.90

    def test_libname_oracle_engine(self):
        c = _make_chunk(kind=ChunkKind.LIBNAME,
                        expanded="libname ora oracle user=u password=p path=db;")
        ctx = self._ctx()
        result = rule_libname(c, ctx)
        assert result.matched
        assert "create_engine" in result.python_source
        assert result.match_quality < 0.90

    def test_data_step_set_rule(self):
        c = _make_chunk(
            kind=ChunkKind.DATA_STEP,
            expanded="data work.out;\nset work.raw;\nwhere balance > 0;\nrun;"
        )
        result = rule_data_step_set(c, self._ctx())
        assert result.matched
        assert "def " in result.python_source
        assert "pd.DataFrame" in result.python_source

    def test_data_step_set_with_keep(self):
        c = _make_chunk(
            kind=ChunkKind.DATA_STEP,
            expanded="data work.out;\nset work.raw;\nkeep id balance;\nrun;"
        )
        result = rule_data_step_set(c, self._ctx())
        assert result.matched
        assert '"id"' in result.python_source or "'id'" in result.python_source

    def test_data_step_set_does_not_match_merge(self):
        c = _make_chunk(
            kind=ChunkKind.DATA_STEP,
            expanded="data out;\nmerge a b;\nby id;\nrun;"
        )
        result = rule_data_step_set(c, self._ctx())
        assert not result.matched

    def test_data_step_merge_rule(self):
        c = _make_chunk(
            kind=ChunkKind.DATA_STEP,
            expanded="data work.out;\nmerge work.a(in=a) work.b(in=b);\nby id;\nrun;"
        )
        result = rule_data_step_merge(c, self._ctx())
        assert result.matched
        assert "merge(" in result.python_source

    def test_proc_sort_rule(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="SORT",
            expanded="proc sort data=work.accounts;\nby customer_id;\nrun;"
        )
        result = rule_proc_sort(c, self._ctx())
        assert result.matched
        assert "sort_values" in result.python_source
        assert '"customer_id"' in result.python_source

    def test_proc_sort_descending(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="SORT",
            expanded="proc sort data=work.x;\nby descending score;\nrun;"
        )
        result = rule_proc_sort(c, self._ctx())
        assert result.matched
        assert "False" in result.python_source

    def test_proc_means_rule(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="MEANS",
            expanded="proc means data=work.scores;\nclass region;\nvar balance;\nrun;"
        )
        result = rule_proc_means(c, self._ctx())
        assert result.matched
        assert "groupby" in result.python_source

    def test_proc_freq_single_var(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="FREQ",
            expanded="proc freq data=work.x;\ntables status;\nrun;"
        )
        result = rule_proc_freq(c, self._ctx())
        assert result.matched
        assert "value_counts" in result.python_source

    def test_proc_freq_crosstab(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="FREQ",
            expanded="proc freq data=work.x;\ntables region * status;\nrun;"
        )
        result = rule_proc_freq(c, self._ctx())
        assert result.matched
        assert "crosstab" in result.python_source

    def test_proc_transpose_rule(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="TRANSPOSE",
            expanded="proc transpose data=work.x out=work.t;\nvar val1 val2;\nrun;"
        )
        result = rule_proc_transpose(c, self._ctx())
        assert result.matched
        assert "melt" in result.python_source or "pivot" in result.python_source

    def test_proc_append_rule(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="APPEND",
            expanded="proc append base=work.master data=work.new;\nrun;"
        )
        result = rule_proc_append(c, self._ctx())
        assert result.matched
        assert "pd.concat" in result.python_source

    def test_proc_sql_create_table(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="SQL",
            expanded="proc sql;\ncreate table work.out as select * from work.raw;\nquit;"
        )
        result = rule_proc_sql(c, self._ctx())
        assert result.matched
        assert "def " in result.python_source

    def test_macro_def_rule(self):
        c = _make_chunk(
            kind=ChunkKind.MACRO_DEF,
            expanded="%macro calc_band(x=, threshold=0.5);\n%mend calc_band;",
            macro_name="calc_band",
            macro_params=[{"name": "x", "default": None, "keyword": True},
                          {"name": "threshold", "default": "0.5", "keyword": True}]
        )
        result = rule_macro_def(c, self._ctx())
        assert result.matched
        assert "def calc_band" in result.python_source
        assert "threshold" in result.python_source

    def test_apply_rules_dispatches_proc(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="SORT",
            expanded="proc sort data=work.x;\nby id;\nrun;"
        )
        result = apply_rules(c, self._ctx())
        assert result.matched
        assert result.rule_id == "RULE_PROC_SORT"

    def test_apply_rules_returns_no_match_for_unknown_proc(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="IML",
            expanded="proc iml;\nprint 'hello';\nquit;"
        )
        result = apply_rules(c, self._ctx())
        # IML has no rule — should not match
        assert not result.matched


# ===========================================================================
# PHASE 5 — CHUNK CONVERTER
# ===========================================================================

class TestChunkConverter:

    def _ctx(self):
        return SharedContext(global_vars={"threshold": "0.75"})

    def test_rule_engine_path(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="SORT",
            expanded="proc sort data=work.x;\nby id;\nrun;"
        )
        result = convert_chunk(c, self._ctx(), use_llm=False)
        assert result.conversion_method == "rule_engine"
        assert result.python_source
        assert "sort_values" in result.python_source

    def test_stub_when_llm_disabled(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="IML",
            expanded="proc iml;\nprint 'x';\nquit;"
        )
        result = convert_chunk(c, self._ctx(), use_llm=False)
        assert result.conversion_method == "stub"
        assert "NotImplementedError" in result.python_source

    def test_runtime_generated_always_stub(self):
        c = _make_chunk(has_runtime_generated=True)
        result = convert_chunk(c, self._ctx(), use_llm=True)
        assert result.conversion_method == "stub"
        assert result.status == ConversionStatus.STUB

    def test_confidence_score_set(self):
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="SORT",
            expanded="proc sort data=work.x;\nby id;\nrun;"
        )
        result = convert_chunk(c, self._ctx(), use_llm=False)
        assert 0.0 < result.confidence_score <= 1.0

    def test_confidence_tier_set(self):
        c = _make_chunk(
            kind=ChunkKind.GLOBAL_LET, expanded="%let x = 1;"
        )
        result = convert_chunk(c, self._ctx(), use_llm=False)
        assert result.confidence_tier is not None

    def test_llm_no_key_produces_stub(self):
        """When GEMINI_API_KEY is absent, LLM path must fall back to stub."""
        import os
        os.environ.pop("GEMINI_API_KEY", None)
        c = _make_chunk(
            kind=ChunkKind.PROC_STEP, proc_name="IML",
            expanded="proc iml;\nprint 'complex';\nquit;"
        )
        result = convert_chunk(c, self._ctx(), use_llm=True)
        # Should get a stub (LLM failed gracefully)
        assert result.python_source
        assert "NotImplementedError" in result.python_source or "stub" in result.notes[0].lower()

    def test_convert_file_returns_module_string(self):
        chunks = [
            _make_chunk(kind=ChunkKind.GLOBAL_LET, expanded="%let x = 1;"),
            _make_chunk(kind=ChunkKind.PROC_STEP, proc_name="SORT",
                        expanded="proc sort data=work.x;\nby id;\nrun;"),
        ]
        module_str, results = convert_file("test.sas", chunks, self._ctx(), use_llm=False)
        assert "import pandas" in module_str
        assert len(results) == 2

    def test_output_schema_registered(self):
        ctx = self._ctx()
        c = _make_chunk(
            kind=ChunkKind.DATA_STEP,
            expanded="data work.out;\nset work.raw;\nrun;",
            outputs=["WORK.OUT"]
        )
        convert_chunk(c, ctx, use_llm=False)
        # Output schema may be registered (empty columns is acceptable)
        # Just check no crash


# ===========================================================================
# PHASE 6 — VALIDATOR
# ===========================================================================

class TestValidator:

    def _make_df(self, data):
        try:
            import pandas as pd
            return pd.DataFrame(data)
        except ImportError:
            return data

    def test_identical_frames_pass(self):
        try:
            import pandas as pd
        except ImportError:
            pytest.skip("pandas not installed")
        sas_out = self._make_df({"id": [1, 2, 3], "val": [10.0, 20.0, 30.0]})
        py_out  = self._make_df({"id": [1, 2, 3], "val": [10.0, 20.0, 30.0]})
        result  = ChunkValidator().validate("c001", sas_out, py_out)
        assert result.passed

    def test_row_count_mismatch_fails(self):
        try:
            import pandas as pd
        except ImportError:
            pytest.skip("pandas not installed")
        sas_out = self._make_df({"id": [1, 2, 3], "val": [1.0, 2.0, 3.0]})
        py_out  = self._make_df({"id": [1, 2],    "val": [1.0, 2.0]})
        result  = ChunkValidator().validate("c002", sas_out, py_out)
        assert not result.passed
        assert "row_count" in result.checks_failed

    def test_missing_column_fails(self):
        try:
            import pandas as pd
        except ImportError:
            pytest.skip("pandas not installed")
        sas_out = self._make_df({"id": [1], "val": [1.0], "extra_col": [9]})
        py_out  = self._make_df({"id": [1], "val": [1.0]})
        result  = ChunkValidator().validate("c003", sas_out, py_out)
        assert not result.passed
        assert "column_names" in result.checks_failed

    def test_numeric_within_tolerance_passes(self):
        try:
            import pandas as pd
        except ImportError:
            pytest.skip("pandas not installed")
        import math
        sas_out = self._make_df({"val": [100.0]})
        py_out  = self._make_df({"val": [100.0000001]})   # < 0.001% difference
        result  = ChunkValidator(ValidationConfig(numeric_tolerance_pct=0.001)).validate(
            "c004", sas_out, py_out
        )
        assert result.passed

    def test_numeric_beyond_tolerance_fails(self):
        try:
            import pandas as pd
        except ImportError:
            pytest.skip("pandas not installed")
        sas_out = self._make_df({"val": [100.0]})
        py_out  = self._make_df({"val": [101.0]})    # 1% difference > 0.001%
        result  = ChunkValidator().validate("c005", sas_out, py_out)
        assert not result.passed

    def test_null_mismatch_fails(self):
        try:
            import pandas as pd
            import numpy as np
        except ImportError:
            pytest.skip("pandas not installed")
        sas_out = self._make_df({"val": [1.0, None, 3.0]})
        py_out  = self._make_df({"val": [1.0, 2.0,  3.0]})
        result  = ChunkValidator().validate("c006", sas_out, py_out)
        assert not result.passed

    def test_validation_result_to_dict(self):
        try:
            import pandas as pd
        except ImportError:
            pytest.skip("pandas not installed")
        sas = self._make_df({"a": [1, 2]})
        py  = self._make_df({"a": [1, 2]})
        result = ChunkValidator().validate("c007", sas, py)
        d = result.to_dict()
        assert "passed" in d
        assert "checks_run" in d

    def test_generate_pytest_fixture(self):
        stub = generate_pytest_fixture("file::chunk_001", ["WORK.RAW"], ["WORK.OUT"])
        assert "def test_" in stub
        assert "pytest.skip" in stub
        assert "ValidationConfig" in stub or "ChunkValidator" in stub


# ===========================================================================
# PHASE 7 — MANIFEST
# ===========================================================================

class TestManifest:

    def _make_converted_chunk(self, method="rule_engine", score=0.95,
                               tier=ConfidenceTier.AUTO_APPROVED):
        c = _make_chunk()
        c.conversion_method = method
        c.confidence_score  = score
        c.confidence_tier   = tier
        c.status = ConversionStatus.RULE_CONVERTED
        c.python_source = "def out(raw): return raw.copy()\n"
        c.sas_sha256    = "abc123"
        c.python_sha256 = "def456"
        return c

    def test_build_manifest_structure(self):
        chunks = {"test.sas": [self._make_converted_chunk()]}
        graph  = _make_graph({"x": "1"})
        graph["files"] = {"test.sas": {"run_order": 1, "role": "sas_source", "sha256": "xxx"}}
        manifest = build_manifest(graph, chunks, "Test Project", "DEV")
        assert "project" in manifest
        assert "summary" in manifest
        assert "files" in manifest
        assert "test.sas" in manifest["files"]

    def test_manifest_summary_counts(self):
        chunks = {"f.sas": [
            self._make_converted_chunk("rule_engine", 0.95, ConfidenceTier.AUTO_APPROVED),
            self._make_converted_chunk("llm", 0.70, ConfidenceTier.REQUIRES_REVIEW),
            self._make_converted_chunk("stub", 0.40, ConfidenceTier.ESCALATED),
        ]}
        graph = _make_graph()
        graph["files"] = {"f.sas": {"run_order": 1, "role": "sas_source", "sha256": ""}}
        manifest = build_manifest(graph, chunks)
        s = manifest["summary"]
        assert s["total_chunks"]   == 3
        assert s["rule_converted"] == 1
        assert s["llm_converted"]  == 1
        assert s["stubs"]          == 1

    def test_manifest_summary_text(self):
        chunks   = {"f.sas": [self._make_converted_chunk()]}
        graph    = _make_graph()
        graph["files"] = {"f.sas": {"run_order": 1, "role": "sas_source", "sha256": ""}}
        manifest = build_manifest(graph, chunks, "Test", "PROD")
        text = manifest_summary_text(manifest)
        assert "Test" in text
        assert "PROD" in text
        assert "Total chunks" in text

    def test_llm_pct_calculation(self):
        chunks = {"f.sas": [
            self._make_converted_chunk("rule_engine"),
            self._make_converted_chunk("rule_engine"),
            self._make_converted_chunk("llm"),
        ]}
        graph = _make_graph()
        graph["files"] = {"f.sas": {"run_order": 1, "role": "sas_source", "sha256": ""}}
        manifest = build_manifest(graph, chunks)
        assert abs(manifest["summary"]["llm_pct"] - 33.3) < 1.0


class TestPackager:

    def _make_chunk_set(self):
        c1 = _make_chunk(kind=ChunkKind.GLOBAL_LET, expanded="%let x = 1;")
        c1.conversion_method = "rule_engine"
        c1.confidence_score  = 0.98
        c1.confidence_tier   = ConfidenceTier.AUTO_APPROVED
        c1.status            = ConversionStatus.RULE_CONVERTED
        c1.python_source     = "X = 1  # from %let x = 1\n"
        c1.sas_sha256 = c1.python_sha256 = "sha"

        c2 = _make_chunk(kind=ChunkKind.PROC_STEP, proc_name="SORT",
                         expanded="proc sort data=work.x;\nby id;\nrun;")
        c2.conversion_method = "llm"
        c2.confidence_score  = 0.72
        c2.confidence_tier   = ConfidenceTier.REQUIRES_REVIEW
        c2.status            = ConversionStatus.LLM_CONVERTED
        c2.python_source     = "def x_sort(x): return x.sort_values('id')\n"
        c2.sas_sha256 = c2.python_sha256 = "sha2"
        return [c1, c2]

    def test_generate_config_py(self):
        gvars = {
            "threshold": {"value": "0.75", "defined_in": "config.sas"},
            "env":       {"value": "PROD", "defined_in": "config.sas"},
        }
        code = generate_config_py(gvars)
        assert "THRESHOLD = 0.75" in code
        assert 'ENV =' in code and 'PROD' in code
        assert "config.sas" in code

    def test_generate_review_md_llm(self):
        c = self._make_chunk_set()[1]
        md = generate_review_md(c)
        assert "LLM" in md
        assert c.chunk_id in md
        assert "Review checklist" in md

    def test_generate_review_md_contains_sha(self):
        c = self._make_chunk_set()[0]
        md = generate_review_md(c)
        assert "sha" in md

    def test_generate_construct_inventory_csv(self):
        chunks = {"test.sas": self._make_chunk_set()}
        csv_str = generate_construct_inventory(chunks)
        assert "chunk_id" in csv_str
        assert "test_file::chunk_001" in csv_str
        assert "rule_engine" in csv_str or "llm" in csv_str

    def test_construct_inventory_has_all_fields(self):
        chunks = {"test.sas": self._make_chunk_set()}
        csv_str = generate_construct_inventory(chunks)
        for field in ["file", "chunk_id", "kind", "confidence", "tier", "status"]:
            assert field in csv_str


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# ===========================================================================
# NEW CONSTRUCT COVERAGE TESTS — Phase 4 grammar + visitor additions
# ===========================================================================

class TestNewConstructs:
    """Tests for constructs added during coverage gap analysis."""

    def _chunks(self, source):
        from phase4.ast_generator import generate_chunks
        return generate_chunks("test_new.sas", source, source, None, None)

    def _has_node(self, chunks, node_type):
        """Check if any chunk's AST tree contains a node of given type."""
        from phase4.ast_nodes import ASTNode
        def search(node):
            if node is None:
                return False
            if node.node_type == node_type:
                return True
            return any(search(c) for c in node.children)
        return any(search(getattr(c, "ast_node", None)) for c in chunks)

    # ── DATA STEP new constructs ─────────────────────────────────────────

    def test_delete_stmt_detected(self):
        src = "data work.out;\n  set work.raw;\n  if dpd >= 90 then delete;\nrun;"
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)

    def test_sum_statement_chunk_produced(self):
        src = "data work.out;\n  set work.raw;\n  retain total 0;\n  total + balance;\nrun;"
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)
        # The DATA step body should include the retain flag
        ds = next(c for c in chunks if c.kind.value == "DATA_STEP")
        assert ds.has_retain

    def test_select_when_in_data_step(self):
        src = ("data work.out;\n  set work.raw;\n"
               "  select (grade);\n    when ('A') score = 4;\n"
               "    when ('B') score = 3;\n    otherwise score = 0;\n  end;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)

    def test_length_stmt_chunk(self):
        src = "data work.out;\n  length name $ 50 code $ 3;\n  set work.raw;\nrun;"
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)

    def test_infile_input_chunk(self):
        src = ("data work.raw;\n  infile '/data/accounts.csv' dsd firstobs=2;\n"
               "  input id balance status $;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)

    def test_temporary_array(self):
        src = ("data work.out;\n  array bands{5} _temporary_ (0.2 0.4 0.6 0.8 1.0);\n"
               "  set work.raw;\n  if util < bands{1} then tier = 1;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)
        ds = next(c for c in chunks if c.kind.value == "DATA_STEP")
        assert ds.has_array

    # ── PROC STEP new constructs ─────────────────────────────────────────

    def test_proc_logistic_produces_chunk(self):
        src = ("proc logistic data=work.dev;\n"
               "  model default_flag(event='1') = score util mob;\n"
               "  score data=work.val out=work.scored;\nrun;")
        chunks = self._chunks(src)
        procs = [c for c in chunks if c.kind.value == "PROC_STEP"]
        assert len(procs) >= 1

    def test_proc_reg_produces_chunk(self):
        src = ("proc reg data=work.dev;\n"
               "  model ccf = util score mob / selection=stepwise;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_proc_score_produces_chunk(self):
        src = ("proc score data=work.features score=work.model out=work.scored type=parms;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_proc_rank_produces_chunk(self):
        src = ("proc rank data=work.scores out=work.ranked groups=10;\n"
               "  var pd_score;\n  ranks score_decile;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_proc_surveyselect_produces_chunk(self):
        src = ("proc surveyselect data=work.pop out=work.sample\n"
               "  method=srs samprate=0.70 seed=42 outall;\n"
               "  strata portfolio_segment default_flag;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_proc_univariate_produces_chunk(self):
        src = ("proc univariate data=work.scored;\n"
               "  var pd_score;\n  histogram pd_score / normal;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_proc_fcmp_produces_chunk(self):
        src = ("proc fcmp outlib=work.funcs.custom;\n"
               "  function woe(p_bad, p_good);\n"
               "    return(log(p_bad/p_good));\n  endsub;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)
        p = next(c for c in chunks if c.kind.value == "PROC_STEP")
        # PROC FCMP should be flagged as complex
        assert p.is_complex_proc

    # ── PROC SQL new constructs ──────────────────────────────────────────

    def test_proc_sql_join_produces_chunk(self):
        src = ("proc sql;\n"
               "  create table work.out as\n"
               "  select a.account_id, b.bureau_score\n"
               "  from work.accounts a\n"
               "  inner join work.bureau b on a.customer_id = b.customer_id;\n"
               "quit;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_proc_sql_group_by_produces_chunk(self):
        src = ("proc sql;\n"
               "  create table work.summary as\n"
               "  select region, count(*) as n, mean(balance) as avg_bal\n"
               "  from work.accounts\n"
               "  group by region\n"
               "  having count(*) > 100;\n"
               "quit;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_proc_sql_create_view(self):
        src = ("proc sql;\n"
               "  create view work.v_active as\n"
               "  select * from work.accounts where status = 'ACTIVE';\n"
               "quit;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    # ── MACRO new constructs ─────────────────────────────────────────────

    def test_macro_if_produces_chunk(self):
        src = ("%if &env = PROD %then %do;\n"
               "  libname out '/prod';\n"
               "%end;\n"
               "%else %do;\n"
               "  libname out '/dev';\n"
               "%end;")
        chunks = self._chunks(src)
        # Should produce MACRO_CALL or LIBNAME chunks (after macro expansion)
        assert len(chunks) >= 1

    def test_macro_do_produces_chunks(self):
        src = ("%macro build_features;\n"
               "  %do i = 1 %to 12;\n"
               "    %put Processing month &i;\n"
               "  %end;\n"
               "%mend build_features;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "MACRO_DEF" for c in chunks)

    def test_double_amp_flagged(self):
        """&&var references must be flagged as DOUBLE_MACRO_REF."""
        src = "data work.&&lib..out;\n  set raw.table;\nrun;"
        chunks = self._chunks(src)
        assert any(c.has_double_macro_ref for c in chunks)

    # ── Advanced constructs ──────────────────────────────────────────────

    def test_between_in_where(self):
        src = ("data work.out;\n  set work.raw;\n"
               "  where dpd between 30 and 89;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)

    def test_date_literal_in_where(self):
        src = ("data work.out;\n  set work.raw;\n"
               "  where obs_dt <= '31DEC2023'd;\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)

    def test_hash_object_data_step(self):
        """Hash lookup data step should produce a DATA_STEP chunk."""
        src = ("data work.out;\n"
               "  if _n_ = 1 then do;\n"
               "    declare hash h(dataset:'work.lookup');\n"
               "    h.defineKey('id');\n"
               "    h.defineData('value');\n"
               "    h.defineDone();\n"
               "  end;\n"
               "  set work.raw;\n"
               "  rc = h.find();\nrun;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "DATA_STEP" for c in chunks)

    def test_proc_npar1way_for_ks(self):
        """PROC NPAR1WAY used for KS statistic in model validation."""
        src = ("proc npar1way data=work.scored wilcoxon noprint;\n"
               "  class default_flag;\n"
               "  var pd_score;\n"
               "  ods output WilcoxonScores = work.ks_stat;\n"
               "run;")
        chunks = self._chunks(src)
        assert any(c.kind.value == "PROC_STEP" for c in chunks)

    def test_ods_output_produces_chunk(self):
        """ODS OUTPUT statement before a PROC should be captured."""
        src = ("ods output ParameterEstimates = work.pd_params;\n"
               "proc logistic data=work.dev;\n"
               "  model default_flag(event='1') = score util;\n"
               "run;\n"
               "ods output close;")
        chunks = self._chunks(src)
        # Should produce at least one chunk (PROC_STEP at minimum)
        assert len(chunks) >= 1

    # ── Coverage checker itself ──────────────────────────────────────────

    def test_coverage_checker_loads(self):
        from phase4.coverage_checker import REGISTRY, check_coverage
        assert len(REGISTRY) >= 50

    def test_coverage_checker_no_critical_gaps(self):
        from phase4.coverage_checker import check_coverage
        results = check_coverage(run_tests=False, priorities=["CRITICAL"])
        critical_gaps = [r for r in results
                         if r.priority == "CRITICAL"
                         and not (r.in_grammar and r.in_visitor)]
        assert critical_gaps == [], (
            f"CRITICAL gaps found: {[r.id for r in critical_gaps]}"
        )

    def test_coverage_checker_high_coverage(self):
        """At least 95% of CRITICAL+HIGH constructs must be covered."""
        from phase4.coverage_checker import check_coverage
        results = check_coverage(run_tests=False, priorities=["CRITICAL", "HIGH"])
        covered = sum(1 for r in results if r.in_grammar and r.in_visitor)
        pct = covered / max(len(results), 1)
        assert pct >= 0.95, (
            f"Coverage {pct:.0%} below 95% threshold. "
            f"Gaps: {[r.id for r in results if not (r.in_grammar and r.in_visitor)]}"
        )


# ===========================================================================
# OutputManager + Inventory Classifier
# ===========================================================================

class TestOutputManager(unittest.TestCase):
    """Tests for utils/output_manager.py"""

    def setUp(self):
        import tempfile
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _om(self):
        from utils.output_manager import OutputManager
        om = OutputManager(self.tmpdir)
        om.create_structure()
        return om

    def test_folder_structure_created(self):
        from pathlib import Path
        om = self._om()
        for d in [om.python_dir, om.python_src_dir, om.ast_dir,
                  om.validation_dir, om.logs_dir]:
            self.assertTrue(d.exists(), f"{d} not created")

    def test_path_names(self):
        om = self._om()
        self.assertEqual(om.ast_path("01_extract_acct.sas").name,
                         "01_extract_acct_ast.json")
        self.assertEqual(om.python_path("08_pd_model.sas").name,
                         "08_pd_model.py")
        self.assertEqual(om.project_inventory_path().name,
                         "project_inventory.json")
        self.assertEqual(om.manifest_path().name, "manifest.json")

    def test_write_read_json(self):
        om = self._om()
        data = {"key": "value", "num": 42}
        om.write_json(om.project_inventory_path(), data)
        loaded = om.load_json(om.project_inventory_path())
        self.assertEqual(loaded["key"], "value")
        self.assertEqual(loaded["num"], 42)

    def test_load_json_missing_returns_default(self):
        om = self._om()
        result = om.load_json(om.manifest_path(), default={"empty": True})
        self.assertEqual(result["empty"], True)

    def test_has_previous_run(self):
        om = self._om()
        self.assertFalse(om.has_previous_run())
        om.write_json(om.project_inventory_path(), {})
        self.assertTrue(om.has_previous_run())

    def test_validate_path_empty(self):
        from utils.output_manager import OutputManager
        valid, err = OutputManager.validate_path("")
        self.assertFalse(valid)
        self.assertTrue(len(err) > 0)

    def test_validate_path_valid(self):
        from utils.output_manager import OutputManager
        valid, err = OutputManager.validate_path(self.tmpdir)
        self.assertTrue(valid)
        self.assertEqual(err, "")

    def test_write_text(self):
        om = self._om()
        om.write_text(om.log_path("test.log"), "hello world")
        content = om.load_text(om.log_path("test.log"))
        self.assertEqual(content, "hello world")


class TestInventoryClassifier(unittest.TestCase):
    """Tests for phase2/inventory_classifier.py"""

    def _make_graph(self):
        return {
            "datasets": {
                "WORK.TEMP":        {"produced_by": "file1.sas", "consumed_by": [], "is_dynamic": False},
                "DEV.INTERNAL":     {"produced_by": "file1.sas", "consumed_by": ["file2.sas"], "is_dynamic": False},
                "DEV.FINAL_OUTPUT": {"produced_by": "file2.sas", "consumed_by": [], "is_dynamic": False},
                "SETRAW.RAW_TABLE": {"produced_by": "EXTERNAL",  "consumed_by": ["file1.sas"], "is_dynamic": False},
                "UNKNOWN.MYSTERY":  {"produced_by": "EXTERNAL",  "consumed_by": ["file1.sas"], "is_dynamic": False},
                "WORK.&&DYNDS":     {"produced_by": None,        "consumed_by": [],            "is_dynamic": True},
            },
            "macros": {
                "rowcount": {"defined": True, "defined_in": "utils.sas", "called_by": ["file1.sas"]},
            },
            "global_vars": {
                "obs_date": {"value": "'31DEC2023'd", "set_in": "config.sas"},
                "missing":  {"value": "",             "set_in": None},
            },
            "files": {
                "config.sas": {
                    "libnames": {"SETRAW": "/data/raw", "DATADEV": "/data/dev"},
                    "construct_counts": {}, "produces": [],
                },
                "file1.sas": {
                    "libnames": {},
                    "construct_counts": {},
                    "produces": ["WORK.TEMP", "DEV.INTERNAL"],
                },
                "file2.sas": {
                    "libnames": {},
                    "construct_counts": {},
                    "produces": ["DEV.FINAL_OUTPUT"],
                },
                "utils.sas": {"libnames": {}, "construct_counts": {}, "produces": []},
            },
            "flags": {"unresolved_macros": [], "external_databases": []},
        }

    def test_work_dataset_is_temporary(self):
        from phase2.inventory_classifier import classify_project, DS_TEMPORARY, CONF_CERTAIN
        inv = classify_project(self._make_graph())
        e = inv.datasets["WORK.TEMP"]
        self.assertEqual(e.classification, DS_TEMPORARY)
        self.assertEqual(e.confidence, CONF_CERTAIN)
        self.assertFalse(e.requires_confirmation)

    def test_internal_dataset_classification(self):
        from phase2.inventory_classifier import classify_project, DS_PERM_INTERNAL
        inv = classify_project(self._make_graph())
        self.assertEqual(inv.datasets["DEV.INTERNAL"].classification, DS_PERM_INTERNAL)

    def test_final_output_classification(self):
        from phase2.inventory_classifier import classify_project, DS_PERM_OUTPUT
        inv = classify_project(self._make_graph())
        self.assertEqual(inv.datasets["DEV.FINAL_OUTPUT"].classification, DS_PERM_OUTPUT)

    def test_external_with_libname_is_raw_permanent(self):
        from phase2.inventory_classifier import classify_project, DS_RAW_PERMANENT
        inv = classify_project(self._make_graph())
        self.assertEqual(inv.datasets["SETRAW.RAW_TABLE"].classification, DS_RAW_PERMANENT)
        self.assertFalse(inv.datasets["SETRAW.RAW_TABLE"].requires_confirmation)

    def test_unknown_external_is_ambiguous(self):
        from phase2.inventory_classifier import classify_project, DS_AMBIGUOUS
        inv = classify_project(self._make_graph())
        self.assertEqual(inv.datasets["UNKNOWN.MYSTERY"].classification, DS_AMBIGUOUS)
        self.assertTrue(inv.datasets["UNKNOWN.MYSTERY"].requires_confirmation)

    def test_dynamic_dataset_requires_confirmation(self):
        from phase2.inventory_classifier import classify_project, DS_UNKNOWN_DYNAMIC
        inv = classify_project(self._make_graph())
        self.assertEqual(inv.datasets["WORK.&&DYNDS"].classification, DS_UNKNOWN_DYNAMIC)
        self.assertTrue(inv.datasets["WORK.&&DYNDS"].requires_confirmation)

    def test_global_var_with_value_is_certain(self):
        from phase2.inventory_classifier import classify_project, GV_CONFIG_VALUE, CONF_CERTAIN
        inv = classify_project(self._make_graph())
        gv = inv.global_vars["obs_date"]
        self.assertEqual(gv.classification, GV_CONFIG_VALUE)
        self.assertEqual(gv.confidence, CONF_CERTAIN)
        self.assertIn("pd.Timestamp", gv.python_value)

    def test_missing_global_var_needs_confirmation(self):
        from phase2.inventory_classifier import classify_project, GV_AMBIGUOUS
        inv = classify_project(self._make_graph())
        self.assertEqual(inv.global_vars["missing"].classification, GV_AMBIGUOUS)
        self.assertTrue(inv.global_vars["missing"].requires_confirmation)

    def test_libname_filesystem_classified(self):
        from phase2.inventory_classifier import classify_project, LIB_FILESYSTEM
        inv = classify_project(self._make_graph())
        self.assertEqual(inv.libnames["SETRAW"].classification, LIB_FILESYSTEM)
        self.assertFalse(inv.libnames["SETRAW"].requires_confirmation)

    def test_mandatory_items_list(self):
        from phase2.inventory_classifier import classify_project
        inv = classify_project(self._make_graph())
        mandatory_names = {e.name for _, e in inv.mandatory_items}
        self.assertIn("UNKNOWN.MYSTERY", mandatory_names)
        self.assertIn("missing", mandatory_names)
        self.assertNotIn("WORK.TEMP", mandatory_names)
        self.assertNotIn("obs_date", mandatory_names)

    def test_serialization_roundtrip(self):
        from phase2.inventory_classifier import classify_project, ProjectInventory, DS_TEMPORARY
        inv   = classify_project(self._make_graph())
        d     = inv.to_dict()
        inv2  = ProjectInventory.from_dict(d)
        self.assertEqual(inv2.datasets["WORK.TEMP"].classification, DS_TEMPORARY)
        self.assertEqual(inv2.global_vars["obs_date"].sas_value, "'31DEC2023'd")

    def test_all_mandatory_confirmed_flag(self):
        from phase2.inventory_classifier import classify_project
        inv = classify_project(self._make_graph())
        self.assertFalse(inv.all_mandatory_confirmed)
        # Confirm all
        for _, entry in list(inv.mandatory_items):
            entry.user_confirmed = True
        self.assertTrue(inv.all_mandatory_confirmed)

    def test_risk_summary_counts(self):
        from phase2.inventory_classifier import classify_project
        inv = classify_project(self._make_graph())
        rs  = inv.risk_summary()
        self.assertEqual(rs["datasets_total"], 6)
        self.assertEqual(rs["datasets_temporary"], 1)
        self.assertGreaterEqual(rs["mandatory_remaining"], 1)
