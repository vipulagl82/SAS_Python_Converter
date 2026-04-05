"""
phase2/signal_extractor.py — Exhaustive SAS signal extraction.

This module is the core of Phase 2. For every statement in every file it
extracts all signals (macro defs, dataset reads/writes, variable assignments,
proc calls, etc.) with their full context.

Signal design principles
------------------------
- One statement can produce MULTIPLE signals (e.g. a PROC MEANS statement
  produces both a PROC_BEGIN signal and a DATASET_READ signal for the input).
- Every signal records: type, values, file, line range, context stack snapshot,
  inside_macro flag, and a flag list for edge cases.
- Patterns use re module only — no external dependencies.
- Built-in SAS macro names are never mistaken for user macro calls.
- When a value contains a macro reference (&var), it is recorded as-is AND
  flagged as DYNAMIC.

Signal categories (80+ patterns)
----------------------------------
  MACRO_*       : macro language constructs
  DATA_*        : DATA step statements
  PROC_*        : procedure calls and sub-statements
  LIBNAME_*     : library and fileref assignments
  OPTIONS_*     : SAS options
  CALL_*        : CALL routines (execute, symput, etc.)
  SYSTEM_*      : system-level constructs
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

from phase2.context_stack import ContextStack, ContextType
from phase2.statement_tokeniser import Statement


# ---------------------------------------------------------------------------
# Signal type enum
# ---------------------------------------------------------------------------

class SignalType(str, Enum):
    # ---- Macro language ----
    MACRO_DEFINE         = "MACRO_DEFINE"
    MACRO_END            = "MACRO_END"
    MACRO_CALL           = "MACRO_CALL"
    MACRO_LET            = "MACRO_LET"           # %let (global or local)
    MACRO_GLOBAL_DECL    = "MACRO_GLOBAL_DECL"   # %global var1 var2
    MACRO_LOCAL_DECL     = "MACRO_LOCAL_DECL"    # %local var1 var2
    MACRO_INCLUDE        = "MACRO_INCLUDE"        # %include 'path'
    MACRO_IF             = "MACRO_IF"
    MACRO_ELSE           = "MACRO_ELSE"
    MACRO_DO             = "MACRO_DO"
    MACRO_DO_ITER        = "MACRO_DO_ITER"
    MACRO_END_DO         = "MACRO_END_DO"
    MACRO_PUT            = "MACRO_PUT"
    MACRO_RETURN         = "MACRO_RETURN"
    MACRO_ABORT          = "MACRO_ABORT"
    MACRO_SYSFUNC        = "MACRO_SYSFUNC"
    MACRO_EVAL           = "MACRO_EVAL"
    MACRO_SYSEVALF       = "MACRO_SYSEVALF"
    MACRO_WINDOW         = "MACRO_WINDOW"
    MACRO_DISPLAY        = "MACRO_DISPLAY"
    MACRO_SYSCALL        = "MACRO_SYSCALL"
    MACRO_COPY           = "MACRO_COPY"

    # ---- DATA step ----
    DATA_STEP_BEGIN      = "DATA_STEP_BEGIN"
    DATA_STEP_END        = "DATA_STEP_END"
    DATA_SET             = "DATA_SET"             # set lib.name
    DATA_MERGE           = "DATA_MERGE"           # merge lib.a lib.b
    DATA_UPDATE          = "DATA_UPDATE"          # update lib.name
    DATA_MODIFY          = "DATA_MODIFY"          # modify lib.name
    DATA_OUTPUT          = "DATA_OUTPUT"          # output lib.name
    DATA_RETAIN          = "DATA_RETAIN"
    DATA_ARRAY           = "DATA_ARRAY"
    DATA_BY              = "DATA_BY"
    DATA_WHERE           = "DATA_WHERE"
    DATA_KEEP            = "DATA_KEEP"
    DATA_DROP            = "DATA_DROP"
    DATA_RENAME          = "DATA_RENAME"
    DATA_LENGTH          = "DATA_LENGTH"
    DATA_FORMAT          = "DATA_FORMAT"
    DATA_INFORMAT        = "DATA_INFORMAT"
    DATA_LABEL           = "DATA_LABEL"
    DATA_ATTRIB          = "DATA_ATTRIB"
    DATA_INPUT           = "DATA_INPUT"           # INPUT (raw data reader)
    DATA_INFILE          = "DATA_INFILE"
    DATA_FILE_STMT       = "DATA_FILE_STMT"       # FILE (output)
    DATA_PUT             = "DATA_PUT"             # PUT (writing data)
    DATA_LINK            = "DATA_LINK"
    DATA_GOTO            = "DATA_GOTO"
    DATA_SELECT          = "DATA_SELECT"
    DATA_DO              = "DATA_DO"
    DATA_DO_WHILE        = "DATA_DO_WHILE"
    DATA_DO_UNTIL        = "DATA_DO_UNTIL"
    DATA_DO_ITER         = "DATA_DO_ITER"
    DATA_IF              = "DATA_IF"
    DATA_ASSIGNMENT      = "DATA_ASSIGNMENT"      # var = expression

    # ---- PROC steps ----
    PROC_BEGIN           = "PROC_BEGIN"
    PROC_END             = "PROC_END"

    # Common proc sub-signals
    PROC_SQL_CREATE      = "PROC_SQL_CREATE"
    PROC_SQL_INSERT      = "PROC_SQL_INSERT"
    PROC_SQL_SELECT      = "PROC_SQL_SELECT"
    PROC_SQL_DROP        = "PROC_SQL_DROP"
    PROC_SQL_ALTER       = "PROC_SQL_ALTER"
    PROC_SQL_CONNECT     = "PROC_SQL_CONNECT"
    PROC_SQL_EXECUTE     = "PROC_SQL_EXECUTE"

    PROC_SORT_BY         = "PROC_SORT_BY"
    PROC_MEANS_VAR       = "PROC_MEANS_VAR"
    PROC_MEANS_CLASS     = "PROC_MEANS_CLASS"
    PROC_MEANS_OUTPUT    = "PROC_MEANS_OUTPUT"
    PROC_FREQ_TABLES     = "PROC_FREQ_TABLES"
    PROC_TRANSPOSE_VAR   = "PROC_TRANSPOSE_VAR"
    PROC_TRANSPOSE_BY    = "PROC_TRANSPOSE_BY"
    PROC_TABULATE_TABLE  = "PROC_TABULATE_TABLE"
    PROC_REPORT_DEFINE   = "PROC_REPORT_DEFINE"
    PROC_FORMAT_VALUE    = "PROC_FORMAT_VALUE"
    PROC_FCMP_FUNCTION   = "PROC_FCMP_FUNCTION"
    PROC_IMPORT_FILE     = "PROC_IMPORT_FILE"
    PROC_EXPORT_FILE     = "PROC_EXPORT_FILE"
    PROC_DATASETS_DELETE = "PROC_DATASETS_DELETE"
    PROC_DATASETS_RENAME = "PROC_DATASETS_RENAME"
    PROC_APPEND_BASE     = "PROC_APPEND_BASE"
    PROC_HTTP_URL        = "PROC_HTTP_URL"

    # ---- Library / file assignments ----
    LIBNAME              = "LIBNAME"
    LIBNAME_CLEAR        = "LIBNAME_CLEAR"
    FILENAME             = "FILENAME"
    FILENAME_CLEAR       = "FILENAME_CLEAR"

    # ---- Options ----
    OPTIONS_STMT         = "OPTIONS_STMT"
    OPTIONS_SASAUTOS     = "OPTIONS_SASAUTOS"
    OPTIONS_MLOGIC       = "OPTIONS_MLOGIC"       # debugging options

    # ---- CALL routines (complex / dynamic) ----
    CALL_EXECUTE         = "CALL_EXECUTE"
    CALL_SYMPUT          = "CALL_SYMPUT"
    CALL_SYMPUTX         = "CALL_SYMPUTX"
    CALL_SET             = "CALL_SET"
    CALL_VNAME           = "CALL_VNAME"
    CALL_MISSING         = "CALL_MISSING"
    CALL_STREAMINIT      = "CALL_STREAMINIT"

    # ---- System functions used as statements ----
    SYMGET               = "SYMGET"
    RESOLVE_FUNC         = "RESOLVE_FUNC"
    DOSUBL               = "DOSUBL"

    # ---- Dynamic reference flags ----
    DOUBLE_MACRO_REF     = "DOUBLE_MACRO_REF"     # &&var
    DYNAMIC_DATASET      = "DYNAMIC_DATASET"      # dataset name contains &
    RUNTIME_GENERATED    = "RUNTIME_GENERATED"    # CALL EXECUTE
    DYNAMIC_VARIABLE     = "DYNAMIC_VARIABLE"     # SYMPUT/SYMGET


# ---------------------------------------------------------------------------
# Signal flags
# ---------------------------------------------------------------------------

class SignalFlag(str, Enum):
    DYNAMIC             = "DYNAMIC"            # contains &macro_var reference
    DOUBLE_MACRO_REF    = "DOUBLE_MACRO_REF"   # contains &&
    RUNTIME_GENERATED   = "RUNTIME_GENERATED"  # CALL EXECUTE
    DYNAMIC_VARIABLE    = "DYNAMIC_VARIABLE"   # SYMPUT / SYMGET
    DYNAMIC_DATASET     = "DYNAMIC_DATASET"    # dataset name has &
    UNRESOLVED_MACRO    = "UNRESOLVED_MACRO"   # macro call with no definition
    CONDITIONAL         = "CONDITIONAL"        # inside %IF block
    INSIDE_MACRO        = "INSIDE_MACRO"       # inside %macro body
    COMPLEX_RETAIN      = "COMPLEX_RETAIN"     # retain with BY group
    COMPLEX_ARRAY       = "COMPLEX_ARRAY"      # array with dynamic bounds
    NESTED_MACRO        = "NESTED_MACRO"       # macro inside macro
    PASSTHROUGH_SQL     = "PASSTHROUGH_SQL"    # PROC SQL CONNECT/EXECUTE
    EXTERNAL_DB         = "EXTERNAL_DB"        # libname to Oracle/DB2/etc
    HASH_OBJECT         = "HASH_OBJECT"        # hash object in DATA step
    FORMAT_CATALOG      = "FORMAT_CATALOG"     # PROC FORMAT value statement
    PROC_FCMP            = "PROC_FCMP"          # custom function compilation


# ---------------------------------------------------------------------------
# Signal dataclass
# ---------------------------------------------------------------------------

@dataclass
class Signal:
    """One extracted signal from one statement."""
    signal_type: SignalType
    file_path: str
    start_line: int
    end_line: int
    context_snapshot: list[dict]     # stack at time of extraction
    inside_macro: bool
    values: dict                     # type-specific extracted data
    flags: list[SignalFlag] = field(default_factory=list)
    raw_statement: str = ""

    def to_dict(self) -> dict:
        return {
            "type": self.signal_type.value,
            "file": self.file_path,
            "lines": f"{self.start_line}-{self.end_line}",
            "context": " > ".join(c["type"] for c in self.context_snapshot) or "TOP_LEVEL",
            "inside_macro": self.inside_macro,
            "values": self.values,
            "flags": [f.value for f in self.flags],
        }


# ---------------------------------------------------------------------------
# SAS built-in macro names — never treated as user macro calls
# ---------------------------------------------------------------------------

SAS_BUILTIN_MACROS = frozenset({
    "if", "then", "else", "do", "end", "let", "put", "sysfunc", "eval",
    "str", "nrstr", "quote", "unquote", "nrquote", "bquote", "nrbquote",
    "upcase", "lowcase", "qupcase", "qlowcase",
    "substr", "qsubstr", "index", "length", "scan", "qscan",
    "left", "trim", "qleft", "qtrim", "compress",
    "word", "words", "verify", "reverse",
    "syslexr", "symexist", "symglobl", "symlocal",
    "sysget", "sysevalf", "syscall",
    "getvarc", "getvarn", "varname", "vartype", "varnum",
    "open", "close", "fetch", "attrn", "attrc", "exist", "dsexist",
    "pathname", "fileexist", "fopen", "fclose", "fread", "fget",
    "catt", "cat", "catq", "cats", "catx",
    "abs", "int", "ceil", "floor", "round", "mod",
    "max", "min", "sum", "mean", "std", "var",
    "log", "log2", "log10", "exp", "sqrt", "sign",
    "sin", "cos", "tan", "arsin", "arcos", "atan",
    "missing", "nmiss", "n",
    "input", "put", "date", "time", "datetime", "today",
    "datepart", "timepart", "year", "month", "day", "hour", "minute", "second",
    "mdy", "hms", "yrdif", "datdif",
    "lag", "dif", "first", "last",
    "prxchange", "prxmatch", "prxparse",
    "coalescec", "coalesce", "ifn", "ifc",
    "byte", "rank", "char",
    "translate", "tranwrd",
    "resolve", "dosubl",
    "mopen", "mlength",
    "sysrc", "sysmsg",
    "return", "abort", "global", "local", "window", "display",
    "copy", "include", "macro", "mend",
})

# Proc names that are NOT complex (well-understood, high-confidence conversion)
SIMPLE_PROC_NAMES = frozenset({
    "SORT", "PRINT", "CONTENTS", "MEANS", "SUMMARY", "FREQ", "TABULATE",
    "TRANSPOSE", "APPEND", "COPY", "DATASETS", "DELETE", "CATALOG",
    "FORMAT", "TEMPLATE",
})

# Proc names that are complex (lower confidence, need LLM or manual)
COMPLEX_PROC_NAMES = frozenset({
    "FCMP", "IML", "OPTMODEL", "LP", "NLMIXED", "LIFEREG", "LIFETEST",
    "PHREG", "SURVEYREG", "SURVEYMEANS", "SURVEYFREQ", "SURVEYLOGISTIC",
    "REPORT", "GPLOT", "SGPLOT", "SGPANEL", "SGSCATTER",
    "HTTP", "FTP", "GROOVY", "PYTHON", "JAVA",
    "SAS2MXLSX", "EXPORT", "IMPORT",
    "PRINTTO", "ODSTEXT", "ODSRTF", "ODSPDF",
})


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

_MACRO_REF_RE = re.compile(r'&{1,2}\w+\.?')
_DOUBLE_AMP_RE = re.compile(r'&&\w+')


def has_macro_ref(text: str) -> bool:
    return bool(_MACRO_REF_RE.search(text))


def has_double_amp(text: str) -> bool:
    return bool(_DOUBLE_AMP_RE.search(text))


def flag_if_dynamic(text: str, flags: list[SignalFlag]):
    if has_double_amp(text):
        if SignalFlag.DOUBLE_MACRO_REF not in flags:
            flags.append(SignalFlag.DOUBLE_MACRO_REF)
    if has_macro_ref(text):
        if SignalFlag.DYNAMIC not in flags:
            flags.append(SignalFlag.DYNAMIC)


def parse_dataset_list(text: str) -> list[dict]:
    """
    Parse a list of SAS dataset references, e.g.:
      "work.a (in=a) work.b (keep=x y)"
    Returns list of dicts with keys: name, libref, dataset, options, is_dynamic
    """
    results = []
    # Split on whitespace sequences that are NOT inside parentheses
    parts = re.split(r'\s+(?![^(]*\))', text.strip())
    i = 0
    while i < len(parts):
        part = parts[i].strip()
        if not part or part.startswith('('):
            i += 1
            continue

        # Collect options that follow in parens
        options = ""
        if i + 1 < len(parts) and parts[i + 1].strip().startswith('('):
            opts_parts = []
            j = i + 1
            depth = 0
            while j < len(parts):
                opts_parts.append(parts[j])
                depth += parts[j].count('(') - parts[j].count(')')
                j += 1
                if depth <= 0:
                    break
            options = ' '.join(opts_parts)
            i = j
        else:
            i += 1

        # Parse libref.dataset or just dataset
        m = re.match(r'^([\w&.]+)\.([\w&]+)$', part)
        if m:
            libref, ds = m.group(1), m.group(2)
        else:
            libref, ds = "WORK", part

        # Check for special dataset names
        is_dynamic = has_macro_ref(part)
        results.append({
            "name": part,
            "libref": libref.upper(),
            "dataset": ds,
            "options": options,
            "is_dynamic": is_dynamic,
        })

    return results


def extract_dataset_names_from_sql(sql_text: str) -> list[str]:
    """Extract table references from a SQL statement."""
    names = []
    # FROM clause
    for m in re.finditer(
        r'\bfrom\s+([\w&.]+(?:\s*,\s*[\w&.]+)*)',
        sql_text, re.IGNORECASE
    ):
        for name in re.split(r'\s*,\s*', m.group(1)):
            n = name.strip()
            if n:
                names.append(n)
    # JOIN
    for m in re.finditer(
        r'\bjoin\s+([\w&.]+)',
        sql_text, re.IGNORECASE
    ):
        names.append(m.group(1).strip())
    # UPDATE
    for m in re.finditer(
        r'\bupdate\s+([\w&.]+)',
        sql_text, re.IGNORECASE
    ):
        names.append(m.group(1).strip())
    # INSERT INTO
    for m in re.finditer(
        r'\binsert\s+into\s+([\w&.]+)',
        sql_text, re.IGNORECASE
    ):
        names.append(m.group(1).strip())
    return [n for n in names if n and not n.upper().startswith('SELECT')]


# ---------------------------------------------------------------------------
# Signal extractor class
# ---------------------------------------------------------------------------

class SignalExtractor:
    """
    Extracts all signals from a sequence of Statement objects.

    Usage
    -----
        extractor = SignalExtractor(file_path="src/03_scoring.sas")
        signals = extractor.extract(statements)
    """

    def __init__(self, file_path: str):
        self.file_path = file_path
        self.stack = ContextStack()
        self.signals: list[Signal] = []

    def extract(self, statements: list[Statement]) -> list[Signal]:
        """Process all statements and return extracted signals."""
        self.signals = []
        for stmt in statements:
            if stmt.is_datalines:
                continue
            # Update context stack FIRST (so current_context is correct)
            self.stack.update(stmt.text, stmt.start_line)
            # Then extract all applicable signals from this statement
            self._extract_from_statement(stmt)
        return self.signals

    def _make_signal(
        self,
        signal_type: SignalType,
        stmt: Statement,
        values: dict,
        flags: Optional[list[SignalFlag]] = None,
    ) -> Signal:
        return Signal(
            signal_type=signal_type,
            file_path=self.file_path,
            start_line=stmt.start_line,
            end_line=stmt.end_line,
            context_snapshot=self.stack.snapshot(),
            inside_macro=self.stack.inside_macro(),
            values=values,
            flags=flags or [],
            raw_statement=stmt.text,
        )

    def _emit(self, sig: Signal):
        # Add INSIDE_MACRO and CONDITIONAL flags automatically
        if sig.inside_macro and SignalFlag.INSIDE_MACRO not in sig.flags:
            sig.flags.append(SignalFlag.INSIDE_MACRO)
        if self.stack.inside_conditional() and SignalFlag.CONDITIONAL not in sig.flags:
            sig.flags.append(SignalFlag.CONDITIONAL)
        self.signals.append(sig)

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def _extract_from_statement(self, stmt: Statement):
        """Route a statement to all applicable extractors."""
        t = stmt.text.strip()

        # Order matters — more specific patterns before generic
        self._try_macro_define(stmt, t)
        self._try_macro_end(stmt, t)
        self._try_macro_let(stmt, t)
        self._try_macro_global_local(stmt, t)
        self._try_macro_include(stmt, t)
        self._try_macro_if(stmt, t)
        self._try_macro_do(stmt, t)
        self._try_macro_put(stmt, t)
        self._try_macro_return_abort(stmt, t)
        self._try_macro_sysfunc(stmt, t)
        self._try_macro_eval(stmt, t)
        self._try_macro_call(stmt, t)  # must be AFTER all other %xxx checks

        self._try_data_step_begin(stmt, t)
        self._try_data_step_end(stmt, t)
        self._try_data_set(stmt, t)
        self._try_data_merge(stmt, t)
        self._try_data_update_modify(stmt, t)
        self._try_data_output(stmt, t)
        self._try_data_retain(stmt, t)
        self._try_data_array(stmt, t)
        self._try_data_by(stmt, t)
        self._try_data_where(stmt, t)
        self._try_data_keep_drop(stmt, t)
        self._try_data_rename(stmt, t)
        self._try_data_length(stmt, t)
        self._try_data_format_informat(stmt, t)
        self._try_data_label(stmt, t)
        self._try_data_attrib(stmt, t)
        self._try_data_infile(stmt, t)
        self._try_data_input(stmt, t)
        self._try_data_file_stmt(stmt, t)
        self._try_data_put(stmt, t)
        self._try_data_link_goto(stmt, t)
        self._try_data_select(stmt, t)
        self._try_data_do(stmt, t)
        self._try_data_if(stmt, t)

        self._try_proc_begin(stmt, t)
        self._try_proc_end(stmt, t)
        self._try_proc_sql_stmts(stmt, t)
        self._try_proc_sort_by(stmt, t)
        self._try_proc_means_stmts(stmt, t)
        self._try_proc_freq_tables(stmt, t)
        self._try_proc_transpose_stmts(stmt, t)
        self._try_proc_tabulate(stmt, t)
        self._try_proc_report(stmt, t)
        self._try_proc_format_value(stmt, t)
        self._try_proc_fcmp_function(stmt, t)
        self._try_proc_import_export(stmt, t)
        self._try_proc_datasets_stmts(stmt, t)
        self._try_proc_append(stmt, t)
        self._try_proc_http(stmt, t)

        self._try_libname(stmt, t)
        self._try_filename(stmt, t)
        self._try_options(stmt, t)

        self._try_call_routines(stmt, t)
        self._try_symget_resolve(stmt, t)
        self._try_double_macro_ref(stmt, t)

    # ------------------------------------------------------------------
    # Macro language extractors
    # ------------------------------------------------------------------

    def _try_macro_define(self, stmt: Statement, t: str):
        m = re.match(
            r'^%macro\s+(\w+)\s*(?:\(([^)]*)\))?\s*(/\s*\w+)?',
            t, re.IGNORECASE
        )
        if not m:
            return
        name = m.group(1)
        params_raw = m.group(2) or ""
        # Parse params: may be positional or keyword (name=default)
        params = []
        for p in re.split(r',', params_raw):
            p = p.strip()
            if '=' in p:
                pname, pdefault = p.split('=', 1)
                params.append({"name": pname.strip(), "default": pdefault.strip(), "keyword": True})
            elif p:
                params.append({"name": p, "default": None, "keyword": False})

        flags: list[SignalFlag] = []
        if self.stack.macro_depth() > 0:
            flags.append(SignalFlag.NESTED_MACRO)

        self._emit(self._make_signal(SignalType.MACRO_DEFINE, stmt, {
            "name": name,
            "params": params,
            "param_count": len(params),
        }, flags))

    def _try_macro_end(self, stmt: Statement, t: str):
        if re.match(r'^%mend\b', t, re.IGNORECASE):
            m = re.match(r'^%mend\s*(\w+)?', t, re.IGNORECASE)
            self._emit(self._make_signal(SignalType.MACRO_END, stmt, {
                "name": m.group(1) if m and m.group(1) else "",
            }))

    def _try_macro_let(self, stmt: Statement, t: str):
        m = re.match(r'^%let\s+(\w+)\s*=\s*(.*)', t, re.IGNORECASE | re.DOTALL)
        if not m:
            return
        var_name = m.group(1)
        value = m.group(2).strip()
        is_global = not self.stack.inside_macro()
        flags: list[SignalFlag] = []
        flag_if_dynamic(value, flags)

        self._emit(self._make_signal(
            SignalType.MACRO_LET, stmt,
            {
                "name": var_name,
                "value": value,
                "scope": "GLOBAL" if is_global else "LOCAL",
                "owning_macro": self.stack.current_macro_name(),
            },
            flags
        ))

    def _try_macro_global_local(self, stmt: Statement, t: str):
        for keyword, stype in (
            (r'^%global\b', SignalType.MACRO_GLOBAL_DECL),
            (r'^%local\b', SignalType.MACRO_LOCAL_DECL),
        ):
            if re.match(keyword, t, re.IGNORECASE):
                vars_str = re.sub(r'^%\w+\s+', '', t, flags=re.IGNORECASE).strip()
                var_names = [v.strip() for v in vars_str.split() if v.strip()]
                self._emit(self._make_signal(stype, stmt, {"variables": var_names}))

    def _try_macro_include(self, stmt: Statement, t: str):
        m = re.match(r'^%include\s+(.+)', t, re.IGNORECASE)
        if not m:
            return
        raw_path = m.group(1).strip().strip("'\"")
        flags: list[SignalFlag] = []
        flag_if_dynamic(raw_path, flags)
        self._emit(self._make_signal(
            SignalType.MACRO_INCLUDE, stmt,
            {"path": raw_path, "is_conditional": self.stack.inside_conditional()},
            flags
        ))

    def _try_macro_if(self, stmt: Statement, t: str):
        if re.match(r'^%if\b', t, re.IGNORECASE):
            m = re.match(r'^%if\s+(.*?)\s*%then', t, re.IGNORECASE | re.DOTALL)
            condition = m.group(1).strip() if m else t
            flags: list[SignalFlag] = []
            flag_if_dynamic(condition, flags)
            self._emit(self._make_signal(SignalType.MACRO_IF, stmt, {
                "condition": condition,
            }, flags))

        elif re.match(r'^%else\b', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.MACRO_ELSE, stmt, {}))

    def _try_macro_do(self, stmt: Statement, t: str):
        if re.match(r'^%do\s+\w+\s*=', t, re.IGNORECASE):
            m = re.match(r'^%do\s+(\w+)\s*=\s*(.+?)\s*%to\s*(.+?)(?:\s*%by\s*(.+))?$',
                         t, re.IGNORECASE)
            if m:
                self._emit(self._make_signal(SignalType.MACRO_DO_ITER, stmt, {
                    "var": m.group(1),
                    "from": m.group(2).strip(),
                    "to": m.group(3).strip(),
                    "by": m.group(4).strip() if m.group(4) else "1",
                }))
        elif re.match(r'^%do\b', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.MACRO_DO, stmt, {}))
        elif re.match(r'^%end\b', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.MACRO_END_DO, stmt, {}))

    def _try_macro_put(self, stmt: Statement, t: str):
        if re.match(r'^%put\b', t, re.IGNORECASE):
            m = re.match(r'^%put\s*(.*)', t, re.IGNORECASE | re.DOTALL)
            msg = m.group(1).strip() if m else ""
            self._emit(self._make_signal(SignalType.MACRO_PUT, stmt, {"message": msg}))

    def _try_macro_return_abort(self, stmt: Statement, t: str):
        if re.match(r'^%return\b', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.MACRO_RETURN, stmt, {}))
        elif re.match(r'^%abort\b', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.MACRO_ABORT, stmt, {}))

    def _try_macro_sysfunc(self, stmt: Statement, t: str):
        for pat in (r'%sysfunc\s*\(', r'%qsysfunc\s*\('):
            for m in re.finditer(pat, t, re.IGNORECASE):
                # Extract function name
                rest = t[m.end():]
                fn_m = re.match(r'(\w+)\s*[\(,]', rest)
                fn_name = fn_m.group(1) if fn_m else ""
                self._emit(self._make_signal(SignalType.MACRO_SYSFUNC, stmt, {
                    "function": fn_name,
                }))

    def _try_macro_eval(self, stmt: Statement, t: str):
        for keyword, stype in (
            (r'%eval\s*\(', SignalType.MACRO_EVAL),
            (r'%sysevalf\s*\(', SignalType.MACRO_SYSEVALF),
        ):
            if re.search(keyword, t, re.IGNORECASE):
                self._emit(self._make_signal(stype, stmt, {}))

    def _try_macro_call(self, stmt: Statement, t: str):
        """Detect user-defined macro calls: %name or %name(args)."""
        # Must start with % and NOT be a known built-in keyword
        m = re.match(r'^%(\w+)\s*(\(.*)?', t, re.IGNORECASE)
        if not m:
            return
        name = m.group(1).lower()
        if name in SAS_BUILTIN_MACROS:
            return
        # Also skip the macro keywords already handled above
        if name in {"macro", "mend", "let", "global", "local", "include",
                    "if", "else", "do", "end", "put", "return", "abort",
                    "sysfunc", "qsysfunc", "eval", "sysevalf", "window",
                    "display", "syscall", "copy"}:
            return

        args_raw = m.group(2) or ""
        # Parse keyword and positional args
        args: list[dict] = []
        if args_raw.startswith('('):
            inner = args_raw[1:].rstrip(')')
            for arg in re.split(r',', inner):
                arg = arg.strip()
                if '=' in arg:
                    k, v = arg.split('=', 1)
                    args.append({"name": k.strip(), "value": v.strip(), "keyword": True})
                elif arg:
                    args.append({"name": None, "value": arg, "keyword": False})

        flags: list[SignalFlag] = []
        if self.stack.macro_depth() > 0:
            flags.append(SignalFlag.INSIDE_MACRO)

        self._emit(self._make_signal(
            SignalType.MACRO_CALL, stmt,
            {"name": m.group(1), "args": args},
            flags
        ))

    # ------------------------------------------------------------------
    # DATA step extractors
    # ------------------------------------------------------------------

    def _try_data_step_begin(self, stmt: Statement, t: str):
        m = re.match(r'^data\s+(.+)', t, re.IGNORECASE)
        if not m:
            return
        ds_str = m.group(1).strip()
        if ds_str.upper() == "_NULL_" or ds_str.upper().startswith("_NULL_"):
            datasets = [{"name": "_NULL_", "libref": "WORK", "dataset": "_NULL_",
                         "options": "", "is_dynamic": False}]
        else:
            datasets = parse_dataset_list(ds_str)

        flags: list[SignalFlag] = []
        for ds in datasets:
            if ds["is_dynamic"]:
                flags.append(SignalFlag.DYNAMIC_DATASET)
                break
        flag_if_dynamic(ds_str, flags)

        self._emit(self._make_signal(
            SignalType.DATA_STEP_BEGIN, stmt,
            {"output_datasets": datasets, "raw": ds_str},
            flags
        ))

    def _try_data_step_end(self, stmt: Statement, t: str):
        if re.match(r'^run\s*$', t, re.IGNORECASE) and self.stack.inside_data_step():
            self._emit(self._make_signal(SignalType.DATA_STEP_END, stmt, {}))

    def _try_data_set(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^set\s+(.+)', t, re.IGNORECASE)
        if not m:
            return
        datasets = parse_dataset_list(m.group(1))
        flags: list[SignalFlag] = []
        for ds in datasets:
            if ds["is_dynamic"]:
                flags.append(SignalFlag.DYNAMIC_DATASET)
                break
        self._emit(self._make_signal(
            SignalType.DATA_SET, stmt,
            {"input_datasets": datasets},
            flags
        ))

    def _try_data_merge(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^merge\s+(.+)', t, re.IGNORECASE)
        if not m:
            return
        datasets = parse_dataset_list(m.group(1))
        flags: list[SignalFlag] = []
        for ds in datasets:
            if ds["is_dynamic"]:
                flags.append(SignalFlag.DYNAMIC_DATASET)
                break
        self._emit(self._make_signal(
            SignalType.DATA_MERGE, stmt,
            {"input_datasets": datasets},
            flags
        ))

    def _try_data_update_modify(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        for keyword, stype in (
            (r'^update\s+', SignalType.DATA_UPDATE),
            (r'^modify\s+', SignalType.DATA_MODIFY),
        ):
            m = re.match(keyword + r'(.+)', t, re.IGNORECASE)
            if m:
                datasets = parse_dataset_list(m.group(1))
                self._emit(self._make_signal(stype, stmt, {"datasets": datasets}))

    def _try_data_output(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^output\s*(.*)', t, re.IGNORECASE)
        if m:
            ds_str = m.group(1).strip()
            datasets = parse_dataset_list(ds_str) if ds_str else []
            self._emit(self._make_signal(
                SignalType.DATA_OUTPUT, stmt, {"datasets": datasets}
            ))

    def _try_data_retain(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^retain\s+(.+)', t, re.IGNORECASE)
        if not m:
            return
        vars_str = m.group(1).strip()
        flags: list[SignalFlag] = []
        # Heuristic: if the enclosing data step also has a BY statement → complex
        # (We can't know here, but we flag RETAIN for the assembler to check)
        self._emit(self._make_signal(
            SignalType.DATA_RETAIN, stmt,
            {"variables_raw": vars_str},
            flags
        ))

    def _try_data_array(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(
            r'^array\s+(\w+)\s*\{([^}]*)\}\s*(.*)$|'
            r'^array\s+(\w+)\s+\[([^\]]*)\]\s*(.*)$|'
            r'^array\s+(\w+)\s+(\w+)\s*(.*)',
            t, re.IGNORECASE
        )
        if not m:
            return
        # Extract array name and dimension
        array_name = (m.group(1) or m.group(4) or m.group(7) or "").strip()
        dimension = (m.group(2) or m.group(5) or m.group(8) or "").strip()
        rest = (m.group(3) or m.group(6) or m.group(9) or "").strip()

        flags: list[SignalFlag] = []
        if has_macro_ref(dimension):
            flags.append(SignalFlag.COMPLEX_ARRAY)
            flags.append(SignalFlag.DYNAMIC)

        self._emit(self._make_signal(
            SignalType.DATA_ARRAY, stmt,
            {"name": array_name, "dimension": dimension, "elements": rest},
            flags
        ))

    def _try_data_by(self, stmt: Statement, t: str):
        if not (self.stack.inside_data_step() or self.stack.inside_proc()):
            return
        m = re.match(r'^by\s+(.+)', t, re.IGNORECASE)
        if m:
            vars_str = m.group(1).strip()
            vars_list = vars_str.split()
            descending = [v for v in vars_list if v.upper() == "DESCENDING"]
            by_vars = [v for v in vars_list if v.upper() not in ("DESCENDING", "NOTSORTED")]
            self._emit(self._make_signal(
                SignalType.DATA_BY, stmt,
                {"variables": by_vars, "descending_vars": descending},
            ))

    def _try_data_where(self, stmt: Statement, t: str):
        if not (self.stack.inside_data_step() or self.stack.inside_proc()):
            return
        m = re.match(r'^where\s+(.+)', t, re.IGNORECASE)
        if m:
            condition = m.group(1).strip()
            flags: list[SignalFlag] = []
            flag_if_dynamic(condition, flags)
            self._emit(self._make_signal(
                SignalType.DATA_WHERE, stmt,
                {"condition": condition},
                flags
            ))

    def _try_data_keep_drop(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        for keyword, stype in (
            (r'^keep\s+', SignalType.DATA_KEEP),
            (r'^drop\s+', SignalType.DATA_DROP),
        ):
            m = re.match(keyword + r'(.+)', t, re.IGNORECASE)
            if m:
                vars_list = m.group(1).strip().split()
                self._emit(self._make_signal(stype, stmt, {"variables": vars_list}))

    def _try_data_rename(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^rename\s+(.+)', t, re.IGNORECASE)
        if not m:
            return
        pairs = {}
        for pm in re.finditer(r'(\w+)\s*=\s*(\w+)', m.group(1)):
            pairs[pm.group(1)] = pm.group(2)
        self._emit(self._make_signal(SignalType.DATA_RENAME, stmt, {"renames": pairs}))

    def _try_data_length(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^length\s+(.+)', t, re.IGNORECASE)
        if not m:
            return
        # Parse: var1 $n var2 $m ... or var1 n var2 m
        raw = m.group(1).strip()
        vars_info: list[dict] = []
        for vm in re.finditer(r'(\w+)\s+(\$?\d+|\$\w+)', raw):
            vars_info.append({
                "name": vm.group(1),
                "type": "char" if vm.group(2).startswith("$") else "num",
                "length": vm.group(2).lstrip("$"),
            })
        self._emit(self._make_signal(SignalType.DATA_LENGTH, stmt, {"variables": vars_info}))

    def _try_data_format_informat(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        for keyword, stype in (
            (r'^format\s+', SignalType.DATA_FORMAT),
            (r'^informat\s+', SignalType.DATA_INFORMAT),
        ):
            m = re.match(keyword + r'(.+)', t, re.IGNORECASE)
            if m:
                raw = m.group(1).strip()
                self._emit(self._make_signal(stype, stmt, {"raw": raw}))

    def _try_data_label(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^label\s+(.+)', t, re.IGNORECASE | re.DOTALL)
        if not m:
            return
        labels = {}
        for lm in re.finditer(r"(\w+)\s*=\s*['\"]([^'\"]*)['\"]", m.group(1)):
            labels[lm.group(1)] = lm.group(2)
        self._emit(self._make_signal(SignalType.DATA_LABEL, stmt, {"labels": labels}))

    def _try_data_attrib(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        if re.match(r'^attrib\b', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.DATA_ATTRIB, stmt, {"raw": t}
            ))

    def _try_data_infile(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^infile\s+(.+)', t, re.IGNORECASE)
        if m:
            path_raw = m.group(1).strip().split()[0].strip("'\"")
            flags: list[SignalFlag] = []
            flag_if_dynamic(path_raw, flags)
            self._emit(self._make_signal(
                SignalType.DATA_INFILE, stmt,
                {"path": path_raw, "options_raw": m.group(1).strip()},
                flags
            ))

    def _try_data_input(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        # Must start with INPUT and NOT be a function call
        if re.match(r'^input\s+\w', t, re.IGNORECASE) and not re.search(r'\(', t[:10]):
            raw = re.sub(r'^input\s+', '', t, flags=re.IGNORECASE).strip()
            self._emit(self._make_signal(
                SignalType.DATA_INPUT, stmt, {"raw": raw}
            ))

    def _try_data_file_stmt(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^file\s+(.+)', t, re.IGNORECASE)
        if m and not re.match(r'^file\s+(print|log)\b', t, re.IGNORECASE):
            path_raw = m.group(1).strip().split()[0].strip("'\"")
            self._emit(self._make_signal(
                SignalType.DATA_FILE_STMT, stmt, {"path": path_raw}
            ))

    def _try_data_put(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        if re.match(r'^put\s+', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.DATA_PUT, stmt, {"raw": t}
            ))

    def _try_data_link_goto(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        m = re.match(r'^link\s+(\w+)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(SignalType.DATA_LINK, stmt, {"label": m.group(1)}))
        m = re.match(r'^goto\s+(\w+)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(SignalType.DATA_GOTO, stmt, {"label": m.group(1)}))

    def _try_data_select(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        if re.match(r'^select\s*\(', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.DATA_SELECT, stmt, {"raw": t}))

    def _try_data_do(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        if re.match(r'^do\s+while\s*\(', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.DATA_DO_WHILE, stmt, {"raw": t}))
        elif re.match(r'^do\s+until\s*\(', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.DATA_DO_UNTIL, stmt, {"raw": t}))
        elif re.match(r'^do\s+\w+\s*=', t, re.IGNORECASE):
            m = re.match(r'^do\s+(\w+)\s*=\s*(.+)', t, re.IGNORECASE)
            self._emit(self._make_signal(SignalType.DATA_DO_ITER, stmt, {
                "var": m.group(1) if m else "",
                "range": m.group(2) if m else t,
            }))
        elif re.match(r'^do\s*;', t, re.IGNORECASE):
            self._emit(self._make_signal(SignalType.DATA_DO, stmt, {}))

    def _try_data_if(self, stmt: Statement, t: str):
        if not self.stack.inside_data_step():
            return
        if re.match(r'^if\s+', t, re.IGNORECASE):
            m = re.match(r'^if\s+(.+?)\s+then', t, re.IGNORECASE)
            condition = m.group(1).strip() if m else ""
            self._emit(self._make_signal(
                SignalType.DATA_IF, stmt, {"condition": condition}
            ))

    # ------------------------------------------------------------------
    # PROC extractors
    # ------------------------------------------------------------------

    def _try_proc_begin(self, stmt: Statement, t: str):
        m = re.match(r'^proc\s+(\w+)(.*)', t, re.IGNORECASE | re.DOTALL)
        if not m:
            return
        proc_name = m.group(1).upper()
        rest = m.group(2).strip()

        # Extract DATA= input dataset
        input_ds = None
        data_m = re.search(r'\bdata\s*=\s*([\w.&]+)', rest, re.IGNORECASE)
        if data_m:
            input_ds = data_m.group(1).strip()

        # Extract OUT= output dataset
        output_ds = None
        out_m = re.search(r'\bout\s*=\s*([\w.&]+)', rest, re.IGNORECASE)
        if out_m:
            output_ds = out_m.group(1).strip()

        flags: list[SignalFlag] = []
        if input_ds and has_macro_ref(input_ds):
            flags.append(SignalFlag.DYNAMIC_DATASET)
        flag_if_dynamic(rest, flags)

        is_complex = proc_name in COMPLEX_PROC_NAMES

        self._emit(self._make_signal(
            SignalType.PROC_BEGIN, stmt,
            {
                "proc_name": proc_name,
                "input_dataset": input_ds,
                "output_dataset": output_ds,
                "options_raw": rest,
                "is_complex": is_complex,
            },
            flags
        ))

    def _try_proc_end(self, stmt: Statement, t: str):
        is_run = re.match(r'^run\s*$', t, re.IGNORECASE)
        is_quit = re.match(r'^quit\s*$', t, re.IGNORECASE)
        if (is_run or is_quit) and self.stack.inside_proc():
            self._emit(self._make_signal(
                SignalType.PROC_END, stmt,
                {"terminator": "quit" if is_quit else "run"}
            ))

    def _try_proc_sql_stmts(self, stmt: Statement, t: str):
        if self.stack.current_type() != ContextType.PROC_SQL:
            return

        t_up = t.upper().strip()

        # CREATE TABLE
        m = re.match(r'^create\s+table\s+([\w.&]+)\s+as', t, re.IGNORECASE)
        if m:
            ds = m.group(1).strip()
            flags: list[SignalFlag] = []
            flag_if_dynamic(ds, flags)
            reads = extract_dataset_names_from_sql(t)
            self._emit(self._make_signal(
                SignalType.PROC_SQL_CREATE, stmt,
                {"output_dataset": ds, "input_datasets": reads},
                flags
            ))
            return

        # INSERT INTO
        m = re.match(r'^insert\s+into\s+([\w.&]+)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.PROC_SQL_INSERT, stmt,
                {"target": m.group(1).strip()}
            ))
            return

        # DROP TABLE
        m = re.match(r'^drop\s+table\s+(.+)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.PROC_SQL_DROP, stmt,
                {"tables": [t.strip() for t in m.group(1).split(',')]}
            ))
            return

        # ALTER TABLE
        if re.match(r'^alter\s+table\b', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.PROC_SQL_ALTER, stmt, {"raw": t}
            ))
            return

        # CONNECT TO (passthrough)
        m = re.match(r'^connect\s+to\s+(\w+)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.PROC_SQL_CONNECT, stmt,
                {"database": m.group(1)},
                [SignalFlag.PASSTHROUGH_SQL]
            ))
            return

        # EXECUTE BY (passthrough)
        m = re.match(r'^execute\s*\((.+)\)\s*by\s+(\w+)', t, re.IGNORECASE | re.DOTALL)
        if m:
            self._emit(self._make_signal(
                SignalType.PROC_SQL_EXECUTE, stmt,
                {"sql": m.group(1).strip(), "connection": m.group(2)},
                [SignalFlag.PASSTHROUGH_SQL]
            ))
            return

        # SELECT (reading)
        if re.match(r'^select\b', t, re.IGNORECASE) and 'from' in t_up:
            reads = extract_dataset_names_from_sql(t)
            flags: list[SignalFlag] = []
            for r in reads:
                if has_macro_ref(r):
                    flags.append(SignalFlag.DYNAMIC_DATASET)
                    break
            self._emit(self._make_signal(
                SignalType.PROC_SQL_SELECT, stmt,
                {"input_datasets": reads},
                flags
            ))

    def _try_proc_sort_by(self, stmt: Statement, t: str):
        # BY statement inside PROC SORT
        top = self.stack.current_context()
        if (top.context_type == ContextType.PROC_STEP and
                top.name == "SORT" and
                re.match(r'^by\s+', t, re.IGNORECASE)):
            m = re.match(r'^by\s+(.+)', t, re.IGNORECASE)
            by_vars = m.group(1).strip().split() if m else []
            self._emit(self._make_signal(
                SignalType.PROC_SORT_BY, stmt, {"variables": by_vars}
            ))

    def _try_proc_means_stmts(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "MEANS"):
            return
        if re.match(r'^var\s+', t, re.IGNORECASE):
            m = re.match(r'^var\s+(.+)', t, re.IGNORECASE)
            self._emit(self._make_signal(
                SignalType.PROC_MEANS_VAR, stmt,
                {"variables": m.group(1).strip().split() if m else []}
            ))
        elif re.match(r'^class\s+', t, re.IGNORECASE):
            m = re.match(r'^class\s+(.+)', t, re.IGNORECASE)
            self._emit(self._make_signal(
                SignalType.PROC_MEANS_CLASS, stmt,
                {"variables": m.group(1).strip().split() if m else []}
            ))
        elif re.match(r'^output\s+out\s*=', t, re.IGNORECASE):
            m = re.match(r'^output\s+out\s*=\s*([\w.&]+)', t, re.IGNORECASE)
            out_ds = m.group(1) if m else ""
            self._emit(self._make_signal(
                SignalType.PROC_MEANS_OUTPUT, stmt,
                {"output_dataset": out_ds, "raw": t}
            ))

    def _try_proc_freq_tables(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "FREQ"):
            return
        if re.match(r'^tables\s+', t, re.IGNORECASE):
            m = re.match(r'^tables\s+([\w*\s/]+)', t, re.IGNORECASE)
            self._emit(self._make_signal(
                SignalType.PROC_FREQ_TABLES, stmt,
                {"tables": m.group(1).strip() if m else ""}
            ))

    def _try_proc_transpose_stmts(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "TRANSPOSE"):
            return
        if re.match(r'^var\s+', t, re.IGNORECASE):
            m = re.match(r'^var\s+(.+)', t, re.IGNORECASE)
            self._emit(self._make_signal(
                SignalType.PROC_TRANSPOSE_VAR, stmt,
                {"variables": m.group(1).strip().split() if m else []}
            ))
        elif re.match(r'^by\s+', t, re.IGNORECASE):
            m = re.match(r'^by\s+(.+)', t, re.IGNORECASE)
            self._emit(self._make_signal(
                SignalType.PROC_TRANSPOSE_BY, stmt,
                {"variables": m.group(1).strip().split() if m else []}
            ))

    def _try_proc_tabulate(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "TABULATE"):
            return
        if re.match(r'^table\s+', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.PROC_TABULATE_TABLE, stmt, {"raw": t}
            ))

    def _try_proc_report(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "REPORT"):
            return
        if re.match(r'^define\s+', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.PROC_REPORT_DEFINE, stmt, {"raw": t}
            ))

    def _try_proc_format_value(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "FORMAT"):
            return
        if re.match(r'^value\s+\$?\w+', t, re.IGNORECASE):
            m = re.match(r'^value\s+(\$?\w+)', t, re.IGNORECASE)
            fmt_name = m.group(1) if m else ""
            self._emit(self._make_signal(
                SignalType.PROC_FORMAT_VALUE, stmt,
                {"format_name": fmt_name, "raw": t},
                [SignalFlag.FORMAT_CATALOG]
            ))

    def _try_proc_fcmp_function(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_FCMP):
            return
        m = re.match(r'^function\s+(\w+)\s*\(([^)]*)\)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.PROC_FCMP_FUNCTION, stmt,
                {
                    "name": m.group(1),
                    "params": [p.strip() for p in m.group(2).split(',') if p.strip()],
                },
                [SignalFlag.PROC_FCMP]
            ))

    def _try_proc_import_export(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if top.context_type != ContextType.PROC_STEP:
            return
        if top.name == "IMPORT":
            m = re.search(r'\bdatafile\s*=\s*(["\']?)([^"\';\s]+)\1', t, re.IGNORECASE)
            if m:
                self._emit(self._make_signal(
                    SignalType.PROC_IMPORT_FILE, stmt, {"path": m.group(2)}
                ))
        elif top.name == "EXPORT":
            m = re.search(r'\boutfile\s*=\s*(["\']?)([^"\';\s]+)\1', t, re.IGNORECASE)
            if m:
                self._emit(self._make_signal(
                    SignalType.PROC_EXPORT_FILE, stmt, {"path": m.group(2)}
                ))

    def _try_proc_datasets_stmts(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "DATASETS"):
            return
        if re.match(r'^delete\s+', t, re.IGNORECASE):
            m = re.match(r'^delete\s+(.+)', t, re.IGNORECASE)
            datasets = m.group(1).strip().split() if m else []
            self._emit(self._make_signal(
                SignalType.PROC_DATASETS_DELETE, stmt, {"datasets": datasets}
            ))
        elif re.match(r'^rename\s+', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.PROC_DATASETS_RENAME, stmt, {"raw": t}
            ))

    def _try_proc_append(self, stmt: Statement, t: str):
        if re.match(r'^proc\s+append\b', t, re.IGNORECASE):
            base_m = re.search(r'\bbase\s*=\s*([\w.&]+)', t, re.IGNORECASE)
            data_m = re.search(r'\bdata\s*=\s*([\w.&]+)', t, re.IGNORECASE)
            self._emit(self._make_signal(
                SignalType.PROC_APPEND_BASE, stmt,
                {
                    "base_dataset": base_m.group(1) if base_m else "",
                    "data_dataset": data_m.group(1) if data_m else "",
                }
            ))

    def _try_proc_http(self, stmt: Statement, t: str):
        top = self.stack.current_context()
        if not (top.context_type == ContextType.PROC_STEP and top.name == "HTTP"):
            return
        m = re.search(r'\burl\s*=\s*(["\']?)([^"\';\s]+)\1', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.PROC_HTTP_URL, stmt, {"url": m.group(2)}
            ))

    # ------------------------------------------------------------------
    # Library / fileref extractors
    # ------------------------------------------------------------------

    def _try_libname(self, stmt: Statement, t: str):
        m = re.match(
            r'^libname\s+(\w+)\s*(clear|list)?\s*(.*)',
            t, re.IGNORECASE | re.DOTALL
        )
        if not m:
            return
        ref = m.group(1).upper()
        modifier = (m.group(2) or "").upper()

        if modifier == "CLEAR":
            self._emit(self._make_signal(
                SignalType.LIBNAME_CLEAR, stmt, {"ref": ref}
            ))
            return

        rest = m.group(3).strip()
        # Detect engine type
        engine_m = re.match(r'^(\w+)\s+', rest)
        engine = ""
        path = rest
        if engine_m and engine_m.group(1).upper() not in (
            "BASE", "'", '"', "/"
        ) and not engine_m.group(1).startswith(("'", '"', '/')):
            engine = engine_m.group(1).upper()
            path = rest[engine_m.end():].strip()

        # Extract path
        path_m = re.match(r"(['\"])(.+?)\1", path)
        clean_path = path_m.group(2) if path_m else path.strip("'\"").split()[0] if path else ""

        flags: list[SignalFlag] = []
        flag_if_dynamic(clean_path, flags)
        external_engines = {"ORACLE", "DB2", "TERADATA", "SQLSERVER", "ODBC",
                             "OLEDB", "POSTGRES", "MYSQL", "SYBASE"}
        if engine in external_engines:
            flags.append(SignalFlag.EXTERNAL_DB)

        self._emit(self._make_signal(
            SignalType.LIBNAME, stmt,
            {
                "ref": ref,
                "engine": engine or "BASE",
                "path": clean_path,
                "options_raw": rest,
            },
            flags
        ))

    def _try_filename(self, stmt: Statement, t: str):
        m = re.match(r'^filename\s+(\w+)\s*(clear)?\s*(.*)', t, re.IGNORECASE | re.DOTALL)
        if not m:
            return
        ref = m.group(1).upper()
        if (m.group(2) or "").upper() == "CLEAR":
            self._emit(self._make_signal(SignalType.FILENAME_CLEAR, stmt, {"ref": ref}))
            return
        rest = m.group(3).strip()
        path_m = re.match(r"(['\"])(.+?)\1", rest)
        path = path_m.group(2) if path_m else rest.strip("'\"").split()[0] if rest else ""
        flags: list[SignalFlag] = []
        flag_if_dynamic(path, flags)
        self._emit(self._make_signal(
            SignalType.FILENAME, stmt, {"ref": ref, "path": path}, flags
        ))

    # ------------------------------------------------------------------
    # OPTIONS
    # ------------------------------------------------------------------

    def _try_options(self, stmt: Statement, t: str):
        if not re.match(r'^options\b', t, re.IGNORECASE):
            return

        self._emit(self._make_signal(
            SignalType.OPTIONS_STMT, stmt, {"raw": t}
        ))

        # SASAUTOS specifically
        sa_m = re.search(
            r'sasautos\s*=\s*\(?\s*([^;)]+)',
            t, re.IGNORECASE
        )
        if sa_m:
            self._emit(self._make_signal(
                SignalType.OPTIONS_SASAUTOS, stmt,
                {"paths": sa_m.group(1).strip()}
            ))

        # Debugging options
        for opt in ("mlogic", "mprint", "symbolgen", "source", "source2"):
            if re.search(r'\b' + opt + r'\b', t, re.IGNORECASE):
                self._emit(self._make_signal(
                    SignalType.OPTIONS_MLOGIC, stmt, {"option": opt}
                ))
                break

    # ------------------------------------------------------------------
    # CALL routines
    # ------------------------------------------------------------------

    def _try_call_routines(self, stmt: Statement, t: str):
        # CALL EXECUTE
        m = re.match(r'^call\s+execute\s*\((.+)\)', t, re.IGNORECASE | re.DOTALL)
        if m:
            self._emit(self._make_signal(
                SignalType.CALL_EXECUTE, stmt,
                {"argument": m.group(1).strip()},
                [SignalFlag.RUNTIME_GENERATED]
            ))
            return

        # CALL SYMPUT / SYMPUTX
        m = re.match(r'^call\s+(symputx?)\s*\(([^,]+),\s*(.+)\)', t, re.IGNORECASE | re.DOTALL)
        if m:
            routine = m.group(1).upper()
            var_name = m.group(2).strip().strip("'\"")
            value_expr = m.group(3).strip()
            stype = SignalType.CALL_SYMPUTX if routine == "SYMPUTX" else SignalType.CALL_SYMPUT
            self._emit(self._make_signal(
                stype, stmt,
                {"variable": var_name, "value_expr": value_expr},
                [SignalFlag.DYNAMIC_VARIABLE]
            ))
            return

        # CALL SET
        m = re.match(r'^call\s+set\s*\((.+)\)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.CALL_SET, stmt, {"arg": m.group(1).strip()}
            ))
            return

        # CALL MISSING
        m = re.match(r'^call\s+missing\s*\((.+)\)', t, re.IGNORECASE)
        if m:
            vars_list = [v.strip() for v in m.group(1).split(',')]
            self._emit(self._make_signal(
                SignalType.CALL_MISSING, stmt, {"variables": vars_list}
            ))
            return

        # CALL STREAMINIT
        m = re.match(r'^call\s+streaminit\s*\((.+)\)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.CALL_STREAMINIT, stmt, {"seed": m.group(1).strip()}
            ))
            return

        # CALL VNAME
        m = re.match(r'^call\s+vname\s*\((.+)\)', t, re.IGNORECASE)
        if m:
            self._emit(self._make_signal(
                SignalType.CALL_VNAME, stmt, {"arg": m.group(1).strip()}
            ))

    def _try_symget_resolve(self, stmt: Statement, t: str):
        if re.search(r'\bsymget\s*\(', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.SYMGET, stmt, {"raw": t},
                [SignalFlag.DYNAMIC_VARIABLE]
            ))
        if re.search(r'\bresolve\s*\(', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.RESOLVE_FUNC, stmt, {"raw": t}
            ))
        if re.search(r'\bdosubl\s*\(', t, re.IGNORECASE):
            self._emit(self._make_signal(
                SignalType.DOSUBL, stmt, {"raw": t},
                [SignalFlag.RUNTIME_GENERATED]
            ))

    def _try_double_macro_ref(self, stmt: Statement, t: str):
        if has_double_amp(t):
            refs = _DOUBLE_AMP_RE.findall(t)
            self._emit(self._make_signal(
                SignalType.DOUBLE_MACRO_REF, stmt,
                {"references": list(set(refs))},
                [SignalFlag.DOUBLE_MACRO_REF]
            ))


# ---------------------------------------------------------------------------
# Convenience function
# ---------------------------------------------------------------------------

def extract_signals(
    statements: list[Statement],
    file_path: str,
) -> tuple[list[Signal], list[str]]:
    """
    Extract all signals from a list of statements.

    Returns
    -------
    (signals, stack_warnings)
    """
    extractor = SignalExtractor(file_path)
    signals = extractor.extract(statements)
    return signals, extractor.stack.warnings
