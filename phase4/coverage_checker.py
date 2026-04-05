"""
phase4/coverage_checker.py — SAS grammar and visitor coverage checker.

TWO complementary checks run together:

  CHECK A — Auto-scan (self-maintaining)
  ────────────────────────────────────────
  Reads every parser rule from SAS.g4, derives the ANTLR4 Context class
  name, and verifies antlr_parser.py has a handler for it.
  This check needs NO manual maintenance: add a rule to the grammar and
  the checker automatically flags if the visitor handler is missing.

  CHECK B — Semantic registry (forward-looking)
  ─────────────────────────────────────────────
  A curated list of SAS constructs that SHOULD be in the grammar — including
  ones not yet there. Each entry has a priority and a test snippet. This
  check answers: "Are we missing any SAS constructs important for banking?"

Usage
─────
  python -m phase4.coverage_checker              # both checks
  python -m phase4.coverage_checker --check a    # grammar→visitor only
  python -m phase4.coverage_checker --check b    # semantic registry only
  python -m phase4.coverage_checker --priority CRITICAL HIGH
  python -m phase4.coverage_checker --test       # also run parse snippets

Exit codes:  0 = no CRITICAL gaps   1 = gaps found
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

_PHASE4_DIR   = Path(__file__).parent
_GRAMMAR_FILE = _PHASE4_DIR / "SAS.g4"
_VISITOR_FILE = _PHASE4_DIR / "antlr_parser.py"


# ─────────────────────────────────────────────────────────────────────────────
# CHECK A  —  Auto-scan: SAS.g4 → antlr_parser.py
# ─────────────────────────────────────────────────────────────────────────────

# Rules that are pure structural wrappers needing no dedicated handler.
# The visitor handles them by recursing into their children.
STRUCTURAL_RULES = {
    "program", "statement", "dataStepBody", "dataStepStatement",
    "macroBody", "macroBodyStatement", "genericProcBody",
    "procOptions", "datasetList", "datasetRef", "datasetListWithOptions",
    "datasetRefWithOptions", "datasetOptions", "datasetOption",
    "expression", "stringLiteral", "anyTokens", "anyToken",
    "formatSpec", "sqlSelectBody", "sqlFromClause", "sqlWhereClause",
    "sqlExprList", "sqlElseClause", "sqlSelect", "macroParams", "macroParam",
    "macroArgs", "macroArg", "procMeansBody", "procFreqBody",
    "procTransposeBody", "procDatasetsBody", "procFormatBody",
    "runStmt", "quitStmt", "emptyStmt",
}

# Rules with low conversion value — handled by generic fallback (return None
# in the visitor, which means the parent node handles them implicitly).
# These are valid grammar rules but not worth adding explicit visitor handlers for.
LOW_VALUE_RULES = {
    "attribStmt",    # ATTRIB: sets variable metadata — maps to df.attrs, low priority
    "fileStmt",      # FILE: target for PUT — not converted, no output value
    "putStmt",       # PUT: writes to log — maps to print() or logging, not model code
    "linkStmt",      # LINK/RETURN: legacy flow control, almost never in banking SAS
    "gotoStmt",      # GOTO: legacy flow control
    "stopStmt",      # STOP: stops DATA step — maps to break or return
    "returnStmt",    # RETURN from LINK — legacy
}

# Rules covered by our generic startswith("Proc") visitor pattern.
GENERIC_PROC_RULES = {
    "procSort", "procSql", "procMeans", "procFreq", "procTranspose",
    "procAppend", "procDatasets", "procFormat", "procImport", "procExport",
    "procGeneric", "procStep",
    "procMeansStmt", "procFreqStmt", "procTransposeStmt",
    "procDatasetsStmt", "genericStmt", "valueStmt",
}

# Macro rules handled by specific patterns in the visitor.
MACRO_HANDLER_MAP = {
    "macroIf":      "MacroIfContext",
    "macroDo":      "MacroDoContext",
    "macroLet":     "GlobalLetStmtContext",
    "globalLetStmt":"GlobalLetStmtContext",
    "macroCall":    "MacroCallContext",
    "macroGlobal":  "MacroGlobalContext",
    "macroLocal":   "MacroLocalContext",
    "macroPut":     "MacroPutContext",
    "macroReturn":  "MacroReturnContext",
    "macroAbort":   "MacroAbortContext",
}


@dataclass
class GrammarRule:
    rule_name:       str
    ctx_class:       str
    line_number:     int
    is_structural:   bool = False
    is_generic_proc: bool = False
    has_visitor:     bool = False


def extract_grammar_rules() -> list[GrammarRule]:
    """Parse SAS.g4 and return every parser rule (lowercase-first = parser rule)."""
    if not _GRAMMAR_FILE.exists():
        return []
    content = _GRAMMAR_FILE.read_text(encoding="utf-8")
    rules = []
    for m in re.finditer(r'^([a-z][A-Za-z0-9_]*)\s*\n?\s*:', content, re.MULTILINE):
        name = m.group(1)
        line = content[:m.start()].count('\n') + 1
        ctx  = name[0].upper() + name[1:] + "Context"
        rules.append(GrammarRule(
            rule_name       = name,
            ctx_class       = ctx,
            line_number     = line,
            is_structural   = name in STRUCTURAL_RULES,
            is_generic_proc = name in GENERIC_PROC_RULES,
        ))
    return rules


def _visitor_handles(rule: GrammarRule, visitor_text: str) -> bool:
    """Return True if the visitor has a handler for this grammar rule."""
    if rule.is_structural or rule.is_generic_proc:
        return True

    # Low-value rules: handled by generic fallback — no dedicated handler needed
    if rule.rule_name in LOW_VALUE_RULES:
        return True

    ctx = rule.ctx_class
    name = rule.rule_name

    # Explicit equality check
    if f'ctx_name == "{ctx}"' in visitor_text:
        return True
    if f"ctx_name == '{ctx}'" in visitor_text:
        return True

    # Tuple membership: ctx_name in ("Foo", "Bar")
    if f'"{ctx}"' in visitor_text and 'ctx_name in' in visitor_text:
        return True

    # Known macro handler patterns
    if name in MACRO_HANDLER_MAP:
        return MACRO_HANDLER_MAP[name] in visitor_text

    return False


def run_check_a() -> tuple[list[GrammarRule], list[GrammarRule]]:
    """Auto-scan: extract rules from SAS.g4, verify each is in antlr_parser.py."""
    rules = extract_grammar_rules()
    if not _VISITOR_FILE.exists():
        return rules, []

    visitor_text = _VISITOR_FILE.read_text(encoding="utf-8")
    for rule in rules:
        rule.has_visitor = _visitor_handles(rule, visitor_text)

    gaps = [r for r in rules if not r.has_visitor]
    return rules, gaps


# ─────────────────────────────────────────────────────────────────────────────
# CHECK B  —  Semantic registry: important SAS constructs
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class SASConstruct:
    id:              str
    category:        str
    grammar_keyword: str   # keyword/rule expected in SAS.g4
    visitor_ctx:     str   # Context class expected in antlr_parser.py
    test_snippet:    str
    priority:        str   # CRITICAL / HIGH / MEDIUM / LOW
    notes:           str  = ""
    in_grammar:      bool = False
    in_visitor:      bool = False


REGISTRY: list[SASConstruct] = [
    # DATA STEP statements
    SASConstruct("DS_SET",      "DataStep","setStmt",    "SetStmtContext",
        "data work.out;\n  set work.raw;\nrun;","CRITICAL"),
    SASConstruct("DS_MERGE",    "DataStep","mergeStmt",  "MergeStmtContext",
        "data work.out;\n  merge work.a work.b;\n  by id;\nrun;","CRITICAL"),
    SASConstruct("DS_BY",       "DataStep","byStmt",     "ByStmtContext",
        "data work.out;\n  set work.raw;\n  by account_id;\nrun;","CRITICAL"),
    SASConstruct("DS_WHERE",    "DataStep","whereStmt",  "WhereStmtContext",
        "data work.out;\n  set work.raw;\n  where balance > 0;\nrun;","CRITICAL"),
    SASConstruct("DS_KEEP",     "DataStep","keepStmt",   "KeepStmtContext",
        "data work.out;\n  set work.raw;\n  keep id balance;\nrun;","CRITICAL"),
    SASConstruct("DS_DROP",     "DataStep","dropStmt",   "DropStmtContext",
        "data work.out;\n  set work.raw;\n  drop internal_flag;\nrun;","CRITICAL"),
    SASConstruct("DS_RENAME",   "DataStep","renameStmt", "RenameStmtContext",
        "data work.out;\n  set work.raw;\n  rename acct_id = account_id;\nrun;","CRITICAL"),
    SASConstruct("DS_RETAIN",   "DataStep","retainStmt", "RetainStmtContext",
        "data work.out;\n  set work.raw;\n  retain cum_bal 0;\nrun;","CRITICAL"),
    SASConstruct("DS_ARRAY",    "DataStep","arrayStmt",  "ArrayStmtContext",
        "data work.out;\n  set work.raw;\n  array cols{3} c1 c2 c3;\nrun;","CRITICAL"),
    SASConstruct("DS_IF",       "DataStep","ifStmt",     "IfStmtContext",
        "data work.out;\n  set work.raw;\n  if balance>0 then flag=1;\n  else flag=0;\nrun;","CRITICAL"),
    SASConstruct("DS_DO",       "DataStep","doStmt",     "DoStmtContext",
        "data work.out;\n  set work.raw;\n  do i=1 to 3;\n    x=i*2;\n  end;\nrun;","CRITICAL"),
    SASConstruct("DS_ASSIGN",   "DataStep","assignStmt", "AssignStmtContext",
        "data work.out;\n  set work.raw;\n  util = balance/credit_limit;\nrun;","CRITICAL"),
    SASConstruct("DS_CALL_EXE", "DataStep","callStmt",   "CallStmtContext",
        "data _null_;\n  call execute('%run_macro()');\nrun;","CRITICAL"),
    SASConstruct("DS_CALL_SPT", "DataStep","callStmt",   "CallStmtContext",
        "data _null_;\n  call symput('v', total);\nrun;","CRITICAL"),
    SASConstruct("DS_LABEL",    "DataStep","labelStmt",  "LabelStmtContext",
        "data work.out;\n  set work.raw;\n  label balance = 'Account Balance';\nrun;","HIGH"),
    SASConstruct("DS_LENGTH",   "DataStep","lengthStmt", "LengthStmtContext",
        "data work.out;\n  set work.raw;\n  length name $ 50;\nrun;","HIGH"),
    SASConstruct("DS_FORMAT",   "DataStep","formatStmt", "_FORMAT_CTX_",
        "data work.out;\n  set work.raw;\n  format balance comma12.2;\nrun;","HIGH"),
    SASConstruct("DS_SELECT",   "DataStep","selectStmt", "SelectStmtContext",
        "data work.out;\n  set work.raw;\n  select(grade);\n    when('A') score=4;\n    otherwise score=0;\n  end;\nrun;","HIGH"),
    SASConstruct("DS_OUTPUT",   "DataStep","outputStmt", "OutputStmtContext",
        "data work.a work.b;\n  set work.raw;\n  if flag=1 then output work.a;\n  else output work.b;\nrun;","HIGH"),
    SASConstruct("DS_DELETE",   "DataStep","deleteStmt", "DeleteStmtContext",
        "data work.out;\n  set work.raw;\n  if dpd>=90 then delete;\nrun;","HIGH"),
    SASConstruct("DS_INFILE",   "DataStep","infileStmt", "InfileStmtContext",
        "data work.out;\n  infile '/data/file.csv' dsd firstobs=2;\n  input id balance;\nrun;","HIGH"),
    SASConstruct("DS_SUM_STMT", "DataStep","sumStatement","SumStatementContext",
        "data work.out;\n  set work.raw;\n  retain total 0;\n  total + balance;\nrun;",
        "HIGH","var+expr accumulator — very common in banking SAS"),
    SASConstruct("DS_ARRAY_TMP","DataStep","TEMP_KEYWORD","ArrayStmtContext",
        "data work.out;\n  array woe{5} _temporary_ (0.1 0.2 0.4 0.8 1.6);\n  set work.raw;\nrun;",
        "HIGH","_TEMPORARY_ arrays are in-memory lookup tables"),
    # PROC steps — all use procGeneric fallback, which is correct
    SASConstruct("PROC_SORT",   "ProcStep","procSort",   "_PROC_GENERIC_",
        "proc sort data=work.out;\n  by account_id;\nrun;","CRITICAL"),
    SASConstruct("PROC_SQL",    "ProcStep","procSql",    "_PROC_GENERIC_",
        "proc sql;\n  create table work.out as select * from work.raw;\nquit;","CRITICAL"),
    SASConstruct("PROC_MEANS",  "ProcStep","procMeans",  "_PROC_GENERIC_",
        "proc means data=work.out;\n  class region;\n  var balance;\nrun;","CRITICAL"),
    SASConstruct("PROC_FREQ",   "ProcStep","procFreq",   "_PROC_GENERIC_",
        "proc freq data=work.out;\n  tables status;\nrun;","CRITICAL"),
    SASConstruct("PROC_TRANSP", "ProcStep","procTranspose","_PROC_GENERIC_",
        "proc transpose data=work.out out=work.t;\n  var val;\nrun;","CRITICAL"),
    SASConstruct("PROC_APPEND", "ProcStep","procAppend", "_PROC_GENERIC_",
        "proc append base=work.master data=work.new;\nrun;","CRITICAL"),
    SASConstruct("PROC_DSETS",  "ProcStep","procDatasets","_PROC_GENERIC_",
        "proc datasets library=work;\n  delete temp;\nrun;","CRITICAL"),
    SASConstruct("PROC_LOGIST", "ProcStep","procGeneric","_PROC_GENERIC_",
        "proc logistic data=work.dev;\n  model default_flag(event='1') = score util;\nrun;",
        "CRITICAL","Core PD model — procGeneric fallback"),
    SASConstruct("PROC_REG",    "ProcStep","procGeneric","_PROC_GENERIC_",
        "proc reg data=work.dev;\n  model ccf = util score mob;\nrun;","CRITICAL"),
    SASConstruct("PROC_SCORE",  "ProcStep","procGeneric","_PROC_GENERIC_",
        "proc score data=work.features score=work.params out=work.scored type=parms;\nrun;",
        "CRITICAL","Applies stored model to portfolio"),
    SASConstruct("PROC_RANK",   "ProcStep","procGeneric","_PROC_GENERIC_",
        "proc rank data=work.out out=work.ranked groups=10;\n  var score;\n  ranks decile;\nrun;",
        "HIGH","WoE decile binning"),
    SASConstruct("PROC_FORMAT", "ProcStep","procFormat", "_PROC_GENERIC_",
        "proc format;\n  value $grade 'A'-'C'='PASS' other='FAIL';\nrun;","HIGH"),
    SASConstruct("PROC_IMPORT", "ProcStep","procImport", "_PROC_GENERIC_",
        "proc import datafile='/data/in.csv' out=work.raw dbms=csv replace;\nrun;","HIGH"),
    SASConstruct("PROC_FCMP",   "ProcStep","procGeneric","_PROC_GENERIC_",
        "proc fcmp outlib=work.funcs.custom;\n  function woe(pb, pg);\n    return(log(pb/pg));\n  endsub;\nrun;",
        "HIGH","User-defined WoE functions"),
    # SQL
    SASConstruct("SQL_JOIN",    "ProcSQL","sqlJoinClause","SqlJoinClauseContext",
        "proc sql;\n  create table out as select a.id,b.score from work.a a inner join work.b b on a.id=b.id;\nquit;",
        "CRITICAL"),
    SASConstruct("SQL_GROUPBY", "ProcSQL","sqlGroupByClause","SqlGroupByClauseContext",
        "proc sql;\n  create table out as select region,count(*) as n from work.raw group by region;\nquit;",
        "CRITICAL"),
    SASConstruct("SQL_CASE",    "ProcSQL","sqlCaseExpr", "SqlCaseExprContext",
        "proc sql;\n  create table out as select id,case when score>=700 then 'GOOD' else 'BAD' end as grade from work.raw;\nquit;",
        "CRITICAL"),
    SASConstruct("SQL_HAVING",  "ProcSQL","sqlHavingClause","SqlHavingClauseContext",
        "proc sql;\n  create table out as select region,count(*) as n from work.raw group by region having count(*)>100;\nquit;",
        "HIGH"),
    # Macro
    SASConstruct("MACRO_LET",   "Macro","macroLet",  "_MACRO_LET_",
        "%let threshold = 0.75;","CRITICAL"),
    SASConstruct("MACRO_IF",    "Macro","macroIf",   "MacroIfContext",
        "%if &env = PROD %then %do;\nlibname out '/prod';\n%end;","CRITICAL"),
    SASConstruct("MACRO_DO",    "Macro","macroDo",   "MacroDoContext",
        "%do i=1 %to 5;\n  %put iteration &i;\n%end;","HIGH"),
    SASConstruct("MACRO_SFUNC", "Macro","PERCENT",   "_MACRO_CALL_",
        "%let today = %sysfunc(today(), date9.);","HIGH"),
    SASConstruct("DOUBLE_AMP",  "Macro","MACRO_REF", "_DOUBLE_AMP_",
        "data work.&&lib..out;\n  set raw.table;\nrun;","CRITICAL"),
    # Top-level
    SASConstruct("LIBNAME",     "Top-level","libnameStmt","LibnameStmtContext",
        "libname risk '/data/risk';","CRITICAL"),
    SASConstruct("INCLUDE",     "Top-level","includeStmt","IncludeStmtContext",
        "%include '/data/macros/utils.sas';","CRITICAL"),
    # Advanced / special
    SASConstruct("DATE_LIT",    "Advanced","DATE_LITERAL","_FORMAT_CTX_",
        "data work.out;\n  set work.raw;\n  where obs_dt = '31DEC2023'd;\nrun;",
        "CRITICAL","SAS date literals"),
    SASConstruct("SPECIAL_MISS","Advanced","SPECIAL_MISSING","SpecialMissingContext",
        "data work.out;\n  set work.raw;\n  if x=.A then x=.;\nrun;",
        "HIGH",".A-.Z special missing values"),
    SASConstruct("BETWEEN_AND", "Advanced","BETWEEN","WhereStmtContext",
        "data work.out;\n  set work.raw;\n  where dpd between 30 and 89;\nrun;",
        "HIGH","BETWEEN operator — very common in DPD banding"),
    SASConstruct("DATETIME_LIT","Advanced","DATETIME_LITERAL","_FORMAT_CTX_",
        "data work.out;\n  set work.raw;\n  where ts > '01JAN2024:00:00:00'dt;\nrun;",
        "HIGH","SAS datetime literals"),
    SASConstruct("ODS_OUTPUT",  "Advanced","ODS","_PROC_GENERIC_",
        "ods output ParameterEstimates=work.params;\nproc logistic data=work.dev;\n  model y=x;\nrun;",
        "MEDIUM","Captures PROC output as datasets"),
]


def _reg_in_grammar(keyword: str, grammar_text: str) -> bool:
    return bool(re.search(r'\b' + re.escape(keyword.upper()) + r'\b', grammar_text.upper()))


def _reg_in_visitor(ctx: str, visitor_text: str) -> bool:
    sentinels = {
        "_PROC_GENERIC_": lambda v: "startswith" in v and "endswith" in v,
        "_FORMAT_CTX_":   lambda v: "FormatStmtContext" in v,
        "_MACRO_CALL_":   lambda v: "MacroCallContext" in v,
        "_DOUBLE_AMP_":   lambda v: "DoubleAmpMacroRef" in v,
        "_MACRO_LET_":    lambda v: "GlobalLetStmtContext" in v,
    }
    if ctx in sentinels:
        return sentinels[ctx](visitor_text)
    return (f'ctx_name == "{ctx}"' in visitor_text or
            f"ctx_name == '{ctx}'" in visitor_text or
            (f'"{ctx}"' in visitor_text and "ctx_name in" in visitor_text))


def run_check_b(priorities: list[str] = None) -> list[SASConstruct]:
    grammar_text = _GRAMMAR_FILE.read_text(encoding="utf-8") if _GRAMMAR_FILE.exists() else ""
    visitor_text = _VISITOR_FILE.read_text(encoding="utf-8") if _VISITOR_FILE.exists() else ""
    results = []
    for c in REGISTRY:
        if priorities and c.priority not in priorities:
            continue
        rc = SASConstruct(**c.__dict__)
        rc.in_grammar = _reg_in_grammar(c.grammar_keyword, grammar_text)
        rc.in_visitor = _reg_in_visitor(c.visitor_ctx, visitor_text)
        results.append(rc)
    return results


# ─────────────────────────────────────────────────────────────────────────────
# REPORTS
# ─────────────────────────────────────────────────────────────────────────────

def print_check_a(all_rules: list[GrammarRule], gaps: list[GrammarRule]) -> int:
    n_total   = len(all_rules)
    n_struct  = sum(1 for r in all_rules if r.is_structural)
    n_generic = sum(1 for r in all_rules if r.is_generic_proc)
    n_gaps    = len(gaps)
    print(f"\n{'='*70}")
    print(f"  CHECK A — Grammar → Visitor  (auto-scan, self-maintaining)")
    print(f"{'='*70}")
    print(f"  Rules in SAS.g4       : {n_total}")
    print(f"  Structural wrappers   : {n_struct}  (no handler needed)")
    print(f"  Generic proc pattern  : {n_generic}  (covered by startswith/endswith)")
    print(f"  Explicit handlers     : {n_total - n_struct - n_generic - n_gaps}")
    print(f"  Missing handlers      : {n_gaps}")
    if gaps:
        print(f"\n  Grammar rules WITHOUT a visitor handler:")
        print(f"    {'Rule':<38}  {'Context class':<38}  L#")
        print(f"    {'-'*38}  {'-'*38}  ---")
        for g in sorted(gaps, key=lambda x: x.line_number):
            print(f"    {g.rule_name:<38}  {g.ctx_class:<38}  {g.line_number}")
    else:
        print(f"\n  ✓ Every grammar rule has a visitor handler")
    return n_gaps


def print_check_b(results: list[SASConstruct]) -> int:
    total   = len(results)
    covered = sum(1 for c in results if c.in_grammar and c.in_visitor)
    print(f"\n{'='*70}")
    print(f"  CHECK B — Semantic registry  (SAS language completeness)")
    print(f"{'='*70}")
    print(f"  Constructs in registry : {total}")
    print(f"  Fully covered          : {covered}  ({covered/max(total,1):.0%})")
    critical_gaps = 0
    for priority in ("CRITICAL","HIGH","MEDIUM","LOW"):
        pg = [c for c in results if c.priority == priority]
        if not pg:
            continue
        gaps = [c for c in pg if not (c.in_grammar and c.in_visitor)]
        ok   = len(pg) - len(gaps)
        icon = "✓" if not gaps else ("⚠" if priority in ("MEDIUM","LOW") else "✗")
        print(f"\n  {icon} {priority:10s}  {ok}/{len(pg)} covered")
        if gaps:
            critical_gaps += len(gaps) if priority == "CRITICAL" else 0
            print(f"    {'Construct':<28}  Gram  Visit  Notes")
            print(f"    {'-'*28}  ----  -----  {'-'*38}")
            for c in gaps:
                g = "✓" if c.in_grammar else "✗"
                v = "✓" if c.in_visitor else "✗"
                print(f"    {c.id:<28}  {g:>4}  {v:>5}  {c.notes[:45]}")
    return critical_gaps


def run_snippet_tests(results: list[SASConstruct]):
    print(f"\n{'='*70}")
    print(f"  SNIPPET TESTS")
    print(f"{'='*70}")
    sys.path.insert(0, str(_PHASE4_DIR.parent))
    try:
        from phase4.ast_generator import generate_chunks
    except ImportError as e:
        print(f"  Cannot import pipeline: {e}")
        return
    passed = failed = 0
    for c in results:
        if not c.test_snippet:
            continue
        try:
            chunks = generate_chunks(f"_test_{c.id}.sas", c.test_snippet,
                                     c.test_snippet, None, None)
            if chunks:
                passed += 1
            else:
                failed += 1
                print(f"  ✗ {c.id}: 0 chunks generated")
        except Exception as exc:
            failed += 1
            print(f"  ✗ {c.id}: {exc}")
    total = passed + failed
    icon  = "✓" if not failed else "✗"
    print(f"\n  {icon} {passed}/{total} snippets parsed successfully")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="SAS grammar coverage checker")
    ap.add_argument("--check",    nargs="*", choices=["a","b"], default=["a","b"])
    ap.add_argument("--test",     action="store_true")
    ap.add_argument("--priority", nargs="*",
                    choices=["CRITICAL","HIGH","MEDIUM","LOW"], default=None)
    args = ap.parse_args()

    checks = args.check or ["a","b"]
    total_critical = 0

    if "a" in checks:
        all_rules, gaps = run_check_a()
        total_critical += print_check_a(all_rules, gaps)

    if "b" in checks:
        results = run_check_b(priorities=args.priority)
        total_critical += print_check_b(results)
        if args.test:
            run_snippet_tests(results)

    print(f"\n{'='*70}")
    if total_critical:
        print(f"  EXIT 1 — {total_critical} CRITICAL gap(s)")
    else:
        print(f"  EXIT 0 — all CRITICAL checks passed ✓")
    print(f"{'='*70}\n")
    sys.exit(1 if total_critical else 0)


# ─────────────────────────────────────────────────────────────────────────────
# BACKWARD-COMPATIBILITY API (used by tests written against the old interface)
# ─────────────────────────────────────────────────────────────────────────────

def check_coverage(run_tests: bool = False, priorities: list = None):
    """Compatibility wrapper — returns the registry-based (Check B) results."""
    return run_check_b(priorities=priorities)


def print_report(results, verbose: bool = False) -> int:
    """Compatibility wrapper — prints Check B report and returns critical gap count."""
    return print_check_b(results)
