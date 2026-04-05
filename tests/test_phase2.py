"""
tests/test_phase2.py — Unit tests for all Phase 2 components.

Run with:
    pytest tests/test_phase2.py -v
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from phase2.comment_stripper import strip_comments
from phase2.statement_tokeniser import tokenise_file, tokenise
from phase2.context_stack import ContextStack, ContextType
from phase2.signal_extractor import (
    extract_signals, SignalType, SignalFlag,
    SignalExtractor, parse_dataset_list
)
from phase2.graph_assembler import assemble_graph, normalise_dataset_name
from phase2.topological_sort import topological_sort


# ===========================================================================
# COMMENT STRIPPER
# ===========================================================================

class TestCommentStripper:

    def test_removes_block_comment(self):
        src = "data x; /* this is a comment */ set y; run;"
        result = strip_comments(src)
        assert "this is a comment" not in result
        assert "data x" in result
        assert "set y" in result

    def test_removes_multiline_block_comment(self):
        src = "data x;\n/* line1\n   line2 */\nset y;\nrun;"
        result = strip_comments(src)
        assert "line1" not in result
        assert "set y" in result

    def test_removes_line_comment(self):
        src = "* This is a line comment;\ndata x; set y; run;"
        result = strip_comments(src)
        assert "This is a line comment" not in result
        assert "data x" in result

    def test_removes_macro_comment(self):
        src = "%* macro comment;\n%let x = 1;"
        result = strip_comments(src)
        assert "macro comment" not in result
        assert "%let x = 1" in result

    def test_does_not_strip_inside_single_quoted_string(self):
        src = "data x; str = '/* not a comment */'; run;"
        result = strip_comments(src)
        assert "not a comment" in result

    def test_does_not_strip_inside_double_quoted_string(self):
        src = 'data x; s = "/* not a comment */"; run;'
        result = strip_comments(src)
        assert "not a comment" in result

    def test_inline_star_arithmetic_not_comment(self):
        src = "data x; y = a * b; run;"
        result = strip_comments(src)
        assert "a * b" in result

    def test_preserves_newlines_for_line_numbering(self):
        src = "line1;\n/* comment */\nline3;"
        result = strip_comments(src)
        assert result.count('\n') == src.count('\n')

    def test_empty_input(self):
        assert strip_comments("") == ""

    def test_nested_comment_not_supported_gracefully(self):
        # SAS does not support nested block comments — just check it doesn't crash
        src = "data x; /* outer /* inner */ still outer */ set y; run;"
        result = strip_comments(src)
        assert isinstance(result, str)

    def test_line_comment_ends_at_semicolon(self):
        src = "* comment text;\ndata ok; set ok; run;"
        result = strip_comments(src)
        assert "data ok" in result

    def test_multiple_block_comments(self):
        # Use distinctive strings that won't appear in surrounding SAS keywords
        src = "/* COMMENT_ALPHA */ data /* COMMENT_BETA */ x; /* COMMENT_GAMMA */ set y; run;"
        result = strip_comments(src)
        assert "COMMENT_ALPHA" not in result
        assert "COMMENT_BETA" not in result
        assert "COMMENT_GAMMA" not in result
        assert "data" in result
        assert "set y" in result


# ===========================================================================
# STATEMENT TOKENISER
# ===========================================================================

class TestStatementTokeniser:

    def _tokenise(self, src: str):
        return tokenise_file(strip_comments(src))

    def test_splits_simple_statements(self):
        src = "%let x = 1; %let y = 2; %let z = 3;"
        stmts = self._tokenise(src)
        assert len(stmts) == 3

    def test_multi_line_statement(self):
        src = "data work.out;\n    set risk.accounts;\n    where balance > 0;\nrun;"
        stmts = self._tokenise(src)
        texts = [s.text for s in stmts]
        assert any("data work.out" in t for t in texts)
        assert any("set risk.accounts" in t for t in texts)
        assert any("where balance > 0" in t for t in texts)

    def test_semicolon_in_quoted_string_not_split(self):
        src = "data x; str = 'one; two; three'; run;"
        stmts = self._tokenise(src)
        # Should be 3 statements: data, str=, run
        str_stmt = next((s for s in stmts if "str =" in s.text), None)
        assert str_stmt is not None
        assert "one; two; three" in str_stmt.text

    def test_preserves_line_numbers(self):
        src = "line1;\nline2;\nline3;"
        stmts = self._tokenise(src)
        assert stmts[0].start_line == 1
        assert stmts[1].start_line == 2
        assert stmts[2].start_line == 3

    def test_skips_empty_statements(self):
        src = ";; %let x = 1; ;;"
        stmts = self._tokenise(src)
        assert len([s for s in stmts if s.text.strip()]) == 1

    def test_normalises_internal_whitespace(self):
        src = "data   work.out  ;"
        stmts = self._tokenise(src)
        assert stmts[0].text == "data work.out"

    def test_datalines_marked(self):
        src = "data x;\nset y;\ndatalines;\n1 2 3\n;\nrun;"
        stmts = tokenise(strip_comments(src))
        dl_stmts = [s for s in stmts if s.is_datalines]
        assert len(dl_stmts) >= 1


# ===========================================================================
# CONTEXT STACK
# ===========================================================================

class TestContextStack:

    def test_starts_at_top_level(self):
        stack = ContextStack()
        assert stack.current_type() == ContextType.TOP_LEVEL

    def test_macro_define_pushes(self):
        stack = ContextStack()
        stack.update("%macro test_macro(x=, y=)")
        assert stack.current_type() == ContextType.MACRO_BODY
        assert stack.current_macro_name() == "test_macro"

    def test_mend_pops_macro(self):
        stack = ContextStack()
        stack.update("%macro test_macro")
        stack.update("%mend test_macro")
        assert stack.current_type() == ContextType.TOP_LEVEL

    def test_data_step_pushes(self):
        stack = ContextStack()
        stack.update("data work.accounts")
        assert stack.current_type() == ContextType.DATA_STEP

    def test_run_pops_data_step(self):
        stack = ContextStack()
        stack.update("data work.accounts")
        stack.update("set risk.raw")
        stack.update("run")
        assert stack.current_type() == ContextType.TOP_LEVEL

    def test_proc_sql_pushes_sql_type(self):
        stack = ContextStack()
        stack.update("proc sql")
        assert stack.current_type() == ContextType.PROC_SQL

    def test_quit_pops_proc(self):
        stack = ContextStack()
        stack.update("proc sql")
        stack.update("quit")
        assert stack.current_type() == ContextType.TOP_LEVEL

    def test_inside_macro_detection(self):
        stack = ContextStack()
        assert not stack.inside_macro()
        stack.update("%macro my_macro")
        assert stack.inside_macro()
        stack.update("%mend")
        assert not stack.inside_macro()

    def test_nested_macro(self):
        stack = ContextStack()
        stack.update("%macro outer")
        stack.update("%macro inner")
        assert stack.macro_depth() == 2
        stack.update("%mend inner")
        assert stack.macro_depth() == 1
        stack.update("%mend outer")
        assert stack.macro_depth() == 0

    def test_macro_if_push_pop(self):
        stack = ContextStack()
        stack.update("%macro m")
        stack.update("%if &x = 1 %then %do")
        assert stack.inside_conditional()
        stack.update("%end")
        assert not stack.inside_conditional()

    def test_data_step_inside_macro(self):
        stack = ContextStack()
        stack.update("%macro gen_data")
        stack.update("data work.out")
        assert stack.inside_macro()
        assert stack.inside_data_step()

    def test_snapshot_is_serialisable(self):
        stack = ContextStack()
        stack.update("%macro m")
        stack.update("data work.out")
        snap = stack.snapshot()
        assert isinstance(snap, list)
        assert all(isinstance(f, dict) for f in snap)


# ===========================================================================
# SIGNAL EXTRACTOR
# ===========================================================================

class TestSignalExtractor:

    def _extract(self, src: str) -> list:
        cleaned = strip_comments(src)
        stmts = tokenise_file(cleaned)
        signals, _ = extract_signals(stmts, "test.sas")
        return signals

    def _signal_types(self, signals) -> set:
        return {s.signal_type for s in signals}

    def test_macro_define(self):
        sigs = self._extract("%macro calc(x=, y=);\n%mend calc;")
        types = self._signal_types(sigs)
        assert SignalType.MACRO_DEFINE in types
        define_sig = next(s for s in sigs if s.signal_type == SignalType.MACRO_DEFINE)
        assert define_sig.values["name"] == "calc"
        assert define_sig.values["param_count"] == 2

    def test_macro_call(self):
        sigs = self._extract("%macro m; %mend m;\n%m(x=1);")
        calls = [s for s in sigs if s.signal_type == SignalType.MACRO_CALL]
        assert len(calls) >= 1
        assert calls[0].values["name"].lower() == "m"

    def test_global_let(self):
        sigs = self._extract("%let threshold = 0.75;")
        lets = [s for s in sigs if s.signal_type == SignalType.MACRO_LET]
        assert len(lets) == 1
        assert lets[0].values["name"] == "threshold"
        assert lets[0].values["value"] == "0.75"
        assert lets[0].values["scope"] == "GLOBAL"

    def test_local_let_inside_macro(self):
        sigs = self._extract("%macro m;\n%let x = 1;\n%mend m;")
        lets = [s for s in sigs if s.signal_type == SignalType.MACRO_LET]
        local_lets = [l for l in lets if l.values.get("scope") == "LOCAL"]
        assert len(local_lets) >= 1

    def test_data_step_begin(self):
        sigs = self._extract("data work.out;\nset risk.raw;\nrun;")
        begins = [s for s in sigs if s.signal_type == SignalType.DATA_STEP_BEGIN]
        assert len(begins) == 1
        ds = begins[0].values["output_datasets"][0]
        assert "work" in ds["name"].lower() or "out" in ds["name"].lower()

    def test_data_set(self):
        sigs = self._extract("data work.out;\nset risk.accounts;\nrun;")
        sets = [s for s in sigs if s.signal_type == SignalType.DATA_SET]
        assert len(sets) == 1
        assert sets[0].values["input_datasets"][0]["name"].lower() in ("risk.accounts",)

    def test_data_merge(self):
        sigs = self._extract("data out;\nmerge work.a(in=a) work.b(in=b);\nby id;\nrun;")
        merges = [s for s in sigs if s.signal_type == SignalType.DATA_MERGE]
        assert len(merges) == 1
        assert len(merges[0].values["input_datasets"]) >= 1

    def test_proc_begin(self):
        sigs = self._extract("proc sort data=work.accounts;\nby id;\nrun;")
        procs = [s for s in sigs if s.signal_type == SignalType.PROC_BEGIN]
        assert len(procs) == 1
        assert procs[0].values["proc_name"] == "SORT"
        assert procs[0].values["input_dataset"] is not None

    def test_proc_sql_create(self):
        src = "proc sql;\ncreate table work.out as select * from work.raw;\nquit;"
        sigs = self._extract(src)
        creates = [s for s in sigs if s.signal_type == SignalType.PROC_SQL_CREATE]
        assert len(creates) == 1
        assert "work.out" in creates[0].values["output_dataset"].lower()

    def test_libname(self):
        sigs = self._extract("libname risk '/data/risk';")
        libnames = [s for s in sigs if s.signal_type == SignalType.LIBNAME]
        assert len(libnames) == 1
        assert libnames[0].values["ref"] == "RISK"

    def test_call_execute_flagged(self):
        src = "data _null_;\ncall execute('%run_seg(seg=' || x || ');');\nrun;"
        sigs = self._extract(src)
        ce = [s for s in sigs if s.signal_type == SignalType.CALL_EXECUTE]
        assert len(ce) == 1
        assert SignalFlag.RUNTIME_GENERATED in ce[0].flags

    def test_call_symput_flagged(self):
        src = "data _null_;\ncall symput('maxbal', put(total, best12.));\nrun;"
        sigs = self._extract(src)
        sp = [s for s in sigs if s.signal_type == SignalType.CALL_SYMPUT]
        assert len(sp) == 1
        assert SignalFlag.DYNAMIC_VARIABLE in sp[0].flags

    def test_double_macro_ref(self):
        sigs = self._extract("data work.out;\n  x = &&prefix.value;\nrun;")
        dm = [s for s in sigs if s.signal_type == SignalType.DOUBLE_MACRO_REF]
        assert len(dm) >= 1
        assert SignalFlag.DOUBLE_MACRO_REF in dm[0].flags

    def test_retain(self):
        src = "data out;\nset raw;\nretain cumbal 0;\ncumbal + balance;\nrun;"
        sigs = self._extract(src)
        retains = [s for s in sigs if s.signal_type == SignalType.DATA_RETAIN]
        assert len(retains) == 1

    def test_array(self):
        src = "data out;\nset raw;\narray cols{5} c1-c5;\nrun;"
        sigs = self._extract(src)
        arrays = [s for s in sigs if s.signal_type == SignalType.DATA_ARRAY]
        assert len(arrays) == 1

    def test_include(self):
        sigs = self._extract("%include '/data/macros/util.sas';")
        includes = [s for s in sigs if s.signal_type == SignalType.MACRO_INCLUDE]
        assert len(includes) == 1
        assert "util.sas" in includes[0].values["path"]

    def test_proc_means(self):
        src = "proc means data=work.scores;\nclass customer_id;\nvar balance;\nrun;"
        sigs = self._extract(src)
        assert any(s.signal_type == SignalType.PROC_BEGIN and
                   s.values["proc_name"] == "MEANS" for s in sigs)
        assert any(s.signal_type == SignalType.PROC_MEANS_CLASS for s in sigs)
        assert any(s.signal_type == SignalType.PROC_MEANS_VAR for s in sigs)

    def test_dynamic_dataset_flagged(self):
        src = "data work.out;\nset &lib..accounts;\nrun;"
        sigs = self._extract(src)
        sets = [s for s in sigs if s.signal_type == SignalType.DATA_SET]
        assert len(sets) >= 1
        assert any(SignalFlag.DYNAMIC_DATASET in s.flags or
                   SignalFlag.DYNAMIC in s.flags for s in sets)

    def test_macro_global_decl(self):
        sigs = self._extract("%global run_date threshold;")
        g_decls = [s for s in sigs if s.signal_type == SignalType.MACRO_GLOBAL_DECL]
        assert len(g_decls) == 1
        assert "run_date" in g_decls[0].values["variables"]

    def test_inside_macro_flag(self):
        src = "%macro m;\ndata work.out;\nset raw;\nrun;\n%mend m;"
        sigs = self._extract(src)
        data_begins = [s for s in sigs if s.signal_type == SignalType.DATA_STEP_BEGIN]
        assert all(SignalFlag.INSIDE_MACRO in s.flags for s in data_begins)

    def test_proc_format_value(self):
        src = "proc format;\nvalue $riskfmt 'H'='High' 'L'='Low';\nrun;"
        sigs = self._extract(src)
        fmts = [s for s in sigs if s.signal_type == SignalType.PROC_FORMAT_VALUE]
        assert len(fmts) >= 1
        assert SignalFlag.FORMAT_CATALOG in fmts[0].flags

    def test_options_sasautos(self):
        sigs = self._extract("options sasautos=('/data/macros' '/data/shared');")
        sa = [s for s in sigs if s.signal_type == SignalType.OPTIONS_SASAUTOS]
        assert len(sa) >= 1

    def test_sas_builtins_not_macro_calls(self):
        # %sysfunc, %eval etc should NOT produce MACRO_CALL signals
        src = "data x; x = %sysfunc(today()); run;"
        sigs = self._extract(src)
        macro_calls = [s for s in sigs if s.signal_type == SignalType.MACRO_CALL]
        call_names = [s.values.get("name", "").lower() for s in macro_calls]
        assert "sysfunc" not in call_names
        assert "eval" not in call_names


# ===========================================================================
# GRAPH ASSEMBLER
# ===========================================================================

class TestGraphAssembler:

    def _build_graph(self, file_sas_pairs: list[tuple[str, str]]) -> dict:
        pairs = []
        for fname, src in file_sas_pairs:
            cleaned = strip_comments(src)
            stmts = tokenise_file(cleaned)
            signals, _ = extract_signals(stmts, fname)
            fi = {"name": fname, "path": fname, "run_order": None, "role": "sas_source"}
            pairs.append((fi, signals))
        return assemble_graph(pairs)

    def test_dataset_producer_registered(self):
        graph = self._build_graph([("a.sas", "data work.out; set work.raw; run;")])
        assert "WORK.OUT" in graph["datasets"]
        assert graph["datasets"]["WORK.OUT"]["produced_by"] == "a.sas"

    def test_dataset_consumer_registered(self):
        graph = self._build_graph([
            ("a.sas", "data work.out; run;"),
            ("b.sas", "data work.final; set work.out; run;"),
        ])
        assert "b.sas" in graph["datasets"].get("WORK.OUT", {}).get("consumed_by", [])

    def test_macro_definition_registered(self):
        graph = self._build_graph([("macros.sas", "%macro calc(x=); %mend calc;")])
        assert "calc" in graph["macros"]
        assert graph["macros"]["calc"]["defined_in"] == "macros.sas"

    def test_unresolved_macro_flagged(self):
        graph = self._build_graph([("a.sas", "%undefined_macro(x=1);")])
        unresolved = [f["macro"] for f in graph["flags"]["unresolved_macros"]]
        assert "undefined_macro" in unresolved

    def test_global_var_registered(self):
        graph = self._build_graph([("cfg.sas", "%let threshold = 0.75;")])
        assert "threshold" in graph["global_vars"]
        assert graph["global_vars"]["threshold"]["value"] == "0.75"

    def test_call_execute_flagged(self):
        src = "data _null_;\ncall execute('%run(x=1);');\nrun;"
        graph = self._build_graph([("a.sas", src)])
        rt = graph["flags"]["runtime_generated"]
        assert any(f["type"] == "CALL_EXECUTE" for f in rt)

    def test_normalise_dataset_name_work(self):
        assert normalise_dataset_name("accounts") == "WORK.ACCOUNTS"

    def test_normalise_dataset_name_libref(self):
        assert normalise_dataset_name("risk.scored") == "RISK.SCORED"

    def test_external_db_flagged(self):
        src = "libname ora oracle user=u password=p path=dbpath;"
        graph = self._build_graph([("a.sas", src)])
        ext = graph["flags"]["external_databases"]
        assert len(ext) >= 1
        assert any(f["engine"] == "ORACLE" for f in ext)


# ===========================================================================
# TOPOLOGICAL SORT
# ===========================================================================

class TestTopologicalSort:

    def _make_graph(self, file_specs: list[dict]) -> dict:
        """
        Build a minimal graph from specs like:
        {"name": "a.sas", "produces": ["WORK.A"], "consumes": [], "run_order": 1, ...}
        """
        files = {}
        datasets = {}
        for spec in file_specs:
            name = spec["name"]
            files[name] = {
                "run_order": spec.get("run_order"),
                "role": "sas_source",
                "produces": spec.get("produces", []),
                "consumes": spec.get("consumes", []),
                "defines_macros": spec.get("defines_macros", []),
                "calls_macros": spec.get("calls_macros", []),
                "includes": [],
                "flags": [],
            }
        # Build dataset nodes
        for spec in file_specs:
            for ds in spec.get("produces", []):
                datasets[ds] = {"produced_by": spec["name"], "consumed_by": []}
        for spec in file_specs:
            for ds in spec.get("consumes", []):
                if ds in datasets:
                    if spec["name"] not in datasets[ds]["consumed_by"]:
                        datasets[ds]["consumed_by"].append(spec["name"])
        return {"files": files, "datasets": datasets, "macros": {}, "flags": {}}

    def test_simple_linear_order(self):
        graph = self._make_graph([
            {"name": "a.sas", "produces": ["WORK.A"]},
            {"name": "b.sas", "produces": ["WORK.B"], "consumes": ["WORK.A"]},
            {"name": "c.sas", "consumes": ["WORK.B"]},
        ])
        plan = topological_sort(graph)
        order = plan.order
        assert order.index("a.sas") < order.index("b.sas")
        assert order.index("b.sas") < order.index("c.sas")

    def test_independent_files_all_present(self):
        graph = self._make_graph([
            {"name": "a.sas"},
            {"name": "b.sas"},
            {"name": "c.sas"},
        ])
        plan = topological_sort(graph)
        assert set(plan.order) == {"a.sas", "b.sas", "c.sas"}

    def test_cycle_detected(self):
        graph = self._make_graph([
            {"name": "a.sas", "produces": ["WORK.A"], "consumes": ["WORK.B"]},
            {"name": "b.sas", "produces": ["WORK.B"], "consumes": ["WORK.A"]},
        ])
        plan = topological_sort(graph)
        assert len(plan.cycles) > 0
        assert not plan.is_valid()

    def test_run_order_tiebreak(self):
        graph = self._make_graph([
            {"name": "c.sas", "run_order": 3},
            {"name": "a.sas", "run_order": 1},
            {"name": "b.sas", "run_order": 2},
        ])
        plan = topological_sort(graph)
        assert plan.order.index("a.sas") < plan.order.index("b.sas")
        assert plan.order.index("b.sas") < plan.order.index("c.sas")

    def test_all_files_in_output(self):
        graph = self._make_graph([
            {"name": "x.sas", "produces": ["WORK.X"]},
            {"name": "y.sas", "produces": ["WORK.Y"], "consumes": ["WORK.X"]},
            {"name": "z.sas", "consumes": ["WORK.Y"]},
        ])
        plan = topological_sort(graph)
        assert len(plan.order) == 3

    def test_empty_graph(self):
        plan = topological_sort({"files": {}, "datasets": {}, "macros": {}, "flags": {}})
        assert plan.order == []
        assert plan.is_valid()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
