"""
phase4/antlr_parser.py — ANTLR4 integration for SAS parsing.

This module attempts to use the ANTLR4-generated SAS parser.
If the generated parser is absent (setup_antlr.py not yet run) or if
the antlr4-python3-runtime is not installed, every function returns None
and the caller falls back to the boundary scanner.

Public API
----------
    is_antlr_available() -> bool
    parse_sas_source(source, file_name) -> Optional[ASTNode]   (Program node)

The returned ASTNode tree has the same shape regardless of whether ANTLR4
or the boundary scanner produced it, because both use the same ASTNode
dataclasses from phase4/ast_nodes.py. ANTLR4 trees are simply more granular
— they contain sub-statement nodes inside each chunk.

Error handling
--------------
- Parse errors are collected into an ErrorListener and stored in
  ASTNode.attributes["parse_errors"] on the Program node.
- Partial trees are returned where possible rather than raising exceptions.
- If recovery fails entirely, the function returns None.
"""

from __future__ import annotations

import sys
import re
from pathlib import Path
from typing import Optional

from phase4.ast_nodes import (
    ASTNode, program_node, data_step_node, proc_step_node,
    macro_def_node, macro_call_node, leaf_node
)


# ── Generated parser location ────────────────────────────────────────────────
_GENERATED_DIR = Path(__file__).parent / "generated_parser"
_PARSER_READY  = None   # cached after first check


def is_antlr_available() -> bool:
    """
    Return True if:
      - antlr4-python3-runtime is installed
      - The generated parser files exist in phase4/generated_parser/
    """
    global _PARSER_READY
    if _PARSER_READY is not None:
        return _PARSER_READY

    # Check runtime
    try:
        import antlr4  # noqa
    except ImportError:
        _PARSER_READY = False
        return False

    # Check generated files
    lexer_file  = _GENERATED_DIR / "SASLexer.py"
    parser_file = _GENERATED_DIR / "SASParser.py"
    if not lexer_file.exists() or not parser_file.exists():
        _PARSER_READY = False
        return False

    _PARSER_READY = True
    return True


# ── Error listener ────────────────────────────────────────────────────────────
def _make_error_listener(errors: list):
    """Return an ANTLR4 error listener that appends to the errors list."""
    try:
        from antlr4 import DiagnosticErrorListener
        from antlr4.error.ErrorListener import ErrorListener

        class CollectingErrorListener(ErrorListener):
            def syntaxError(self, recogniser, offending_symbol,
                            line, column, msg, e):
                errors.append(f"L{line}:{column} {msg}")

        return CollectingErrorListener()
    except Exception:
        return None


# ── Tree visitor: ANTLR4 parse tree → ASTNode tree ───────────────────────────
def _visit(ctx, file_name: str, parser_source: str = "antlr4") -> Optional[ASTNode]:
    """
    Recursively convert an ANTLR4 ParseTree context to our ASTNode tree.
    We pattern-match on the context class name to build typed nodes.
    """
    if ctx is None:
        return None

    try:
        from antlr4 import TerminalNode
    except ImportError:
        return None

    ctx_name = type(ctx).__name__

    # Skip terminal nodes in the top-level walk — they become attributes
    if isinstance(ctx, TerminalNode):
        return None

    sl = getattr(ctx.start, "line", 0) if hasattr(ctx, "start") and ctx.start else 0
    el = getattr(ctx.stop, "line", sl) if hasattr(ctx, "stop") and ctx.stop else sl
    text = ctx.getText() if hasattr(ctx, "getText") else ""

    # ── Program ──────────────────────────────────────────────
    if ctx_name == "ProgramContext":
        node = program_node(parser_source)
        node.start_line = sl
        node.end_line   = el
        for child in ctx.getChildren():
            child_node = _visit(child, file_name, parser_source)
            if child_node:
                node.children.append(child_node)
        return node

    # ── DATA step ─────────────────────────────────────────────
    if ctx_name == "DataStepContext":
        # Extract output dataset names from the datasetList
        outputs = _extract_dataset_names_from_ctx(ctx, "datasetList")
        node = data_step_node(text, sl, el, outputs, parser_source)
        node.children = _visit_children(ctx, file_name, parser_source,
                                         skip={"DatasetListContext"})
        return node

    # ── SET statement ─────────────────────────────────────────
    if ctx_name == "SetStmtContext":
        datasets = _extract_dataset_names_from_ctx(ctx, "datasetListWithOptions")
        n = leaf_node("SetStatement", text, sl, el,
                      attrs={"datasets": ", ".join(datasets)},
                      parser_source=parser_source)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    # ── MERGE statement ───────────────────────────────────────
    if ctx_name == "MergeStmtContext":
        datasets = _extract_dataset_names_from_ctx(ctx, "datasetListWithOptions")
        n = leaf_node("MergeStatement", text, sl, el,
                      attrs={"datasets": ", ".join(datasets)},
                      parser_source=parser_source)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    # ── RETAIN ────────────────────────────────────────────────
    if ctx_name == "RetainStmtContext":
        return leaf_node("RetainStatement", text, sl, el,
                         parser_source=parser_source)

    # ── ARRAY ─────────────────────────────────────────────────
    if ctx_name == "ArrayStmtContext":
        return leaf_node("ArrayStatement", text, sl, el,
                         parser_source=parser_source)

    # ── WHERE ─────────────────────────────────────────────────
    if ctx_name == "WhereStmtContext":
        # Extract the expression text
        expr_text = _child_text(ctx, skip={"WHERE"})
        return leaf_node("WhereClause", text, sl, el,
                         attrs={"condition": expr_text},
                         parser_source=parser_source)

    # ── BY ────────────────────────────────────────────────────
    if ctx_name == "ByStmtContext":
        vars_text = _child_text(ctx, skip={"BY"})
        return leaf_node("ByStatement", text, sl, el,
                         attrs={"variables": vars_text},
                         parser_source=parser_source)

    # ── KEEP / DROP ───────────────────────────────────────────
    if ctx_name == "KeepStmtContext":
        vars_text = _child_text(ctx, skip={"KEEP"})
        return leaf_node("KeepStatement", text, sl, el,
                         attrs={"variables": vars_text},
                         parser_source=parser_source)

    if ctx_name == "DropStmtContext":
        vars_text = _child_text(ctx, skip={"DROP"})
        return leaf_node("DropStatement", text, sl, el,
                         attrs={"variables": vars_text},
                         parser_source=parser_source)

    # ── RENAME ────────────────────────────────────────────────
    if ctx_name == "RenameStmtContext":
        # Use _child_text (space-joined tokens) NOT ctx.getText() which strips spaces.
        # ctx.getText() turns "acct_id = account_id prod_cd = product_code" into
        # "renameacct_id=account_idprod_cd=product_code" making pairs unparseble.
        spaced_text = _child_text(ctx)  # "acct_id = account_id prod_cd = product_code"
        pairs = re.findall(r'(\w+)\s*=\s*(\w+)', spaced_text)
        pairs_str = ", ".join(f"{o}->{n}" for o, n in pairs)
        return leaf_node("RenameStatement", text, sl, el,
                         attrs={"renames": pairs_str, "count": str(len(pairs))},
                         parser_source=parser_source)

    # ── LABEL ─────────────────────────────────────────────────
    if ctx_name == "LabelStmtContext":
        spaced_lbl = _child_text(ctx)
        labels = re.findall(r"(\w+)\s*=\s*[\'\"](.*?)[\'\"]", spaced_lbl)
        labels_str = ", ".join(f"{v}='{l[:25]}'" for v, l in labels[:5])
        return leaf_node("LabelStatement", text, sl, el,
                         attrs={"labels": labels_str, "count": str(len(labels))},
                         parser_source=parser_source)

    # ── LENGTH ────────────────────────────────────────────────
    if ctx_name == "LengthStmtContext":
        # Extract variable-length pairs: name $? width
        pairs = re.findall(r'(\w+)\s+(\$?\s*\d+)', text)
        return leaf_node("LengthStatement", text, sl, el,
                         attrs={"variables": str([p[0] for p in pairs]),
                                "lengths":   str(pairs)},
                         parser_source=parser_source)

    # ── FORMAT / INFORMAT ─────────────────────────────────────
    if ctx_name in ("FormatStmtContext", "InformatsStmtContext"):
        return leaf_node("FormatStatement", text, sl, el,
                         parser_source=parser_source)

    # ── INFILE ────────────────────────────────────────────────
    if ctx_name == "InfileStmtContext":
        m = re.search(r'infile\s+(\S+)', text, re.IGNORECASE)
        path = m.group(1) if m else ""
        return leaf_node("InfileStatement", text, sl, el,
                         attrs={"path": path},
                         parser_source=parser_source)

    # ── SELECT / WHEN ─────────────────────────────────────────
    if ctx_name == "SelectStmtContext":
        n = ASTNode("SelectStatement", text, sl, el, parser_source=parser_source)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    if ctx_name == "WhenStmtContext":
        return leaf_node("WhenClause", text, sl, el,
                         parser_source=parser_source)

    # ── DELETE (DATA step) ────────────────────────────────────
    if ctx_name == "DeleteStmtContext":
        return leaf_node("DeleteStatement", text, sl, el,
                         parser_source=parser_source)

    # ── SUM STATEMENT (var + expr;) ───────────────────────────
    if ctx_name == "SumStatementContext":
        # Extract: accumulator_var + expression
        m = re.match(r'(\w+)\s*\+\s*(.+?)\s*;', text, re.IGNORECASE)
        accum = m.group(1) if m else text.split('+')[0].strip()
        expr  = m.group(2) if m else ""
        return leaf_node("SumStatement", text, sl, el,
                         attrs={"accumulator": accum, "expression": expr},
                         parser_source=parser_source)

    # ── DATE / DATETIME / TIME LITERALS ───────────────────────
    if ctx_name in ("DateLiteralContext", "DatetimeLiteralContext",
                    "TimeLiteralContext"):
        # Clean the literal value for attribute storage
        kind = ("date" if ctx_name == "DateLiteralContext"
                else "datetime" if ctx_name == "DatetimeLiteralContext"
                else "time")
        return leaf_node("DateLiteral", text, sl, el,
                         attrs={"kind": kind, "value": text[:50]},
                         parser_source=parser_source)

    # ── ASSIGNMENT ────────────────────────────────────────────
    if ctx_name == "AssignStmtContext":
        return leaf_node("AssignmentStatement", text, sl, el,
                         parser_source=parser_source)

    # ── IF ────────────────────────────────────────────────────
    if ctx_name == "IfStmtContext":
        n = ASTNode("IfStatement", text, sl, el, parser_source=parser_source)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    # ── DO loop ───────────────────────────────────────────────
    if ctx_name == "DoStmtContext":
        n = ASTNode("DoLoop", text, sl, el, parser_source=parser_source)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    # ── CALL ─────────────────────────────────────────────────
    if ctx_name == "CallStmtContext":
        return leaf_node("CallStatement", text, sl, el,
                         parser_source=parser_source)

    # ── OUTPUT ────────────────────────────────────────────────
    if ctx_name == "OutputStmtContext":
        return leaf_node("OutputStatement", text, sl, el,
                         parser_source=parser_source)

    # ── PROC steps ────────────────────────────────────────────
    if ctx_name.startswith("Proc") and ctx_name.endswith("Context"):
        raw_children = _visit_children(ctx, file_name, parser_source)
        proc_name = _extract_proc_name(ctx_name)
        if proc_name == "GENERIC":
            proc_name = _resolve_proc_from_children(raw_children)
        try:
            from antlr4 import TerminalNode
            toks = []
            def _ctoks(n):
                if isinstance(n, TerminalNode): toks.append(n.getText())
                else:
                    for ch in n.getChildren(): _ctoks(ch)
            _ctoks(ctx)
            text_sp = " ".join(toks)
        except Exception:
            text_sp = text
        inputs  = _extract_option_value(text_sp, "data")
        outputs = _extract_option_value(text_sp, "out")
        filtered = [c for c in raw_children
                    if not (c.node_type == "ProcStep" and
                            c.attributes.get("proc","") in ("OPTIONS","GENERIC","STEP",""))]
        n = proc_step_node(text, sl, el, proc_name, inputs, outputs, parser_source)
        n.children = filtered
        return n

    # ── MACRO IF ─────────────────────────────────────────────
    if ctx_name == "MacroIfContext":
        # Extract the condition and body branches
        m = re.search(r'%if\s+(.+?)\s+%then', text, re.IGNORECASE | re.DOTALL)
        condition = m.group(1).strip() if m else ""
        n = ASTNode("MacroIfStatement", text, sl, el, parser_source=parser_source)
        n.attributes["condition"] = condition[:100]
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    # ── MACRO DO ─────────────────────────────────────────────
    if ctx_name == "MacroDoContext":
        # Detect do-to iteration vs do-while vs plain do
        if re.search(r'%do\s+\w+\s*=', text, re.IGNORECASE):
            kind = "iterative"
            m = re.search(r'%do\s+(\w+)\s*=\s*(.+?)\s+%to\s+(.+?)(?:\s+%by\s+(.+?))?\s*;',
                          text, re.IGNORECASE)
            attrs = {
                "kind": kind,
                "var":  m.group(1) if m else "",
                "from": m.group(2) if m else "",
                "to":   m.group(3) if m else "",
                "by":   m.group(4) if m else "1",
            }
        elif re.search(r'%do\s+%while', text, re.IGNORECASE):
            kind = "while"
            attrs = {"kind": kind}
        elif re.search(r'%do\s+%until', text, re.IGNORECASE):
            kind = "until"
            attrs = {"kind": kind}
        else:
            kind = "block"
            attrs = {"kind": kind}
        n = ASTNode("MacroDoLoop", text, sl, el, parser_source=parser_source)
        n.attributes.update(attrs)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    # ── FILENAME statement ────────────────────────────────────
    if ctx_name == "FilenameStmtContext":
        m = re.search(r'filename\s+(\w+)\s+(.+)', text, re.IGNORECASE)
        ref  = m.group(1) if m else ""
        path = m.group(2).strip().rstrip(";") if m else ""
        return leaf_node("FilenameStmt", text, sl, el,
                         attrs={"ref": ref, "path": path},
                         parser_source=parser_source)

    # ── UPDATE statement (DATA step master file update) ───────
    if ctx_name == "UpdateStmtContext":
        datasets = _extract_dataset_names_from_ctx(ctx, "datasetListWithOptions")
        return leaf_node("UpdateStatement", text, sl, el,
                         attrs={"datasets": ", ".join(datasets)},
                         parser_source=parser_source)

    # ── MODIFY statement (transaction DATA step) ──────────────
    if ctx_name == "ModifyStmtContext":
        datasets = _extract_dataset_names_from_ctx(ctx, "datasetListWithOptions")
        return leaf_node("ModifyStatement", text, sl, el,
                         attrs={"datasets": ", ".join(datasets)},
                         parser_source=parser_source)

    # ── INPUT statement (reads raw variables from INFILE) ─────
    if ctx_name == "InputStmtContext":
        # Extract variable names (simplified — ignores format specs)
        vars_text = re.sub(r'input\s+', '', text, count=1, flags=re.IGNORECASE)
        vars_text = vars_text.strip().rstrip(";")
        variables = re.findall(r'([A-Za-z_]\w*)', vars_text)
        return leaf_node("InputStatement", text, sl, el,
                         attrs={"variables": ", ".join(variables[:20])},
                         parser_source=parser_source)

    # ── Macro utility statements ───────────────────────────────
    # %global, %local, %put, %return, %abort
    if ctx_name == "MacroGlobalContext":
        vars_m = re.sub(r'%global\s*', '', text, flags=re.IGNORECASE).strip().rstrip(";")
        return leaf_node("MacroGlobal", text, sl, el,
                         attrs={"variables": vars_m},
                         parser_source=parser_source)

    if ctx_name == "MacroLocalContext":
        vars_m = re.sub(r'%local\s*', '', text, flags=re.IGNORECASE).strip().rstrip(";")
        return leaf_node("MacroLocal", text, sl, el,
                         attrs={"variables": vars_m},
                         parser_source=parser_source)

    if ctx_name == "MacroPutContext":
        return leaf_node("MacroPut", text, sl, el,
                         parser_source=parser_source)

    if ctx_name == "MacroReturnContext":
        return leaf_node("MacroReturn", text, sl, el,
                         parser_source=parser_source)

    if ctx_name == "MacroAbortContext":
        return leaf_node("MacroAbort", text, sl, el,
                         parser_source=parser_source)

    # ── DOUBLE-AMP macro reference (unresolved) ───────────────
    if ctx_name == "MacroRefContext" and text.startswith("&&"):
        return leaf_node("DoubleAmpMacroRef", text, sl, el,
                         attrs={"raw": text, "status": "RUNTIME_UNRESOLVED"},
                         parser_source=parser_source)

    # ── MACRO definition ──────────────────────────────────────
    if ctx_name == "MacroDefContext":
        name   = _extract_macro_name(ctx)
        params = _extract_macro_params(ctx)
        n = macro_def_node(text, sl, el, name, params, parser_source)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    # ── MACRO call ────────────────────────────────────────────
    if ctx_name == "MacroCallContext":
        name = _extract_macro_call_name(ctx)
        return macro_call_node(text, sl, el, name, parser_source)

    # ── LIBNAME ───────────────────────────────────────────────
    if ctx_name == "LibnameStmtContext":
        # Extract ref and path
        parts = text.upper().replace("LIBNAME", "").strip().split(None, 2)
        ref   = parts[0] if parts else ""
        path  = parts[2].strip("'\"") if len(parts) > 2 else ""
        return leaf_node("LibnameStmt", text, sl, el,
                         attrs={"ref": ref, "path": path},
                         parser_source=parser_source)

    # ── OPTIONS ───────────────────────────────────────────────
    if ctx_name == "OptionsStmtContext":
        return leaf_node("OptionsStmt", text, sl, el,
                         parser_source=parser_source)

    # ── %LET ─────────────────────────────────────────────────
    if ctx_name in ("GlobalLetStmtContext", "MacroLetContext"):
        m = re.search(r'%let\s+(\w+)\s*=\s*(.*)', text, re.IGNORECASE)
        var = m.group(1) if m else ""
        val = m.group(2).rstrip(";").strip() if m else ""
        return leaf_node("GlobalLetStmt", text, sl, el,
                         attrs={"variable": var, "value": val},
                         parser_source=parser_source)

    # ── %INCLUDE ─────────────────────────────────────────────
    if ctx_name == "IncludeStmtContext":
        m = re.search(r"['\"]([^'\"]+)['\"]", text)
        path = m.group(1) if m else text
        return leaf_node("IncludeStmt", text, sl, el,
                         attrs={"path": path},
                         parser_source=parser_source)

    # ── SQL sub-statements ────────────────────────────────────
    if ctx_name == "SqlStatementContext":
        kind = _classify_sql(text)
        return leaf_node(f"SQL_{kind}", text, sl, el,
                         parser_source=parser_source)

    # ── SQL JOIN ──────────────────────────────────────────────
    if ctx_name == "SqlJoinClauseContext":
        # Extract join type and ON condition
        join_type = "INNER"
        for jt in ("LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "INNER"):
            if re.search(r'' + jt + r'', text, re.IGNORECASE):
                join_type = jt
                break
        table_m = re.search(r'join\s+([\w.]+)', text, re.IGNORECASE)
        on_m    = re.search(r'on\s+(.+?)(?=;|$)', text, re.IGNORECASE | re.DOTALL)
        return leaf_node("SQLJoin", text, sl, el,
                         attrs={"join_type": join_type,
                                "table":     table_m.group(1) if table_m else "",
                                "condition": (on_m.group(1).strip()[:80]
                                             if on_m else "")},
                         parser_source=parser_source)

    # ── SQL GROUP BY ──────────────────────────────────────────
    if ctx_name == "SqlGroupByClauseContext":
        cols = re.sub(r'group\s+by', '', text, flags=re.IGNORECASE).strip().rstrip(";")
        return leaf_node("SQLGroupBy", text, sl, el,
                         attrs={"columns": cols[:120]},
                         parser_source=parser_source)

    # ── SQL HAVING ────────────────────────────────────────────
    if ctx_name == "SqlHavingClauseContext":
        cond = re.sub(r'having', '', text, flags=re.IGNORECASE).strip().rstrip(";")
        return leaf_node("SQLHaving", text, sl, el,
                         attrs={"condition": cond[:120]},
                         parser_source=parser_source)

    # ── SQL ORDER BY ──────────────────────────────────────────
    if ctx_name == "SqlOrderByClauseContext":
        cols = re.sub(r'order\s+by', '', text, flags=re.IGNORECASE).strip().rstrip(";")
        return leaf_node("SQLOrderBy", text, sl, el,
                         attrs={"columns": cols[:120]},
                         parser_source=parser_source)

    # ── SQL CASE / WHEN ───────────────────────────────────────
    if ctx_name == "SqlCaseExprContext":
        n = ASTNode("SQLCaseExpr", text, sl, el, parser_source=parser_source)
        n.children = _visit_children(ctx, file_name, parser_source)
        return n

    if ctx_name == "SqlWhenClauseContext":
        return leaf_node("SQLWhen", text, sl, el, parser_source=parser_source)

    # ── SPECIAL MISSING VALUE (.A through .Z, ._) ───────────────
    if ctx_name == "SpecialMissingContext":
        return leaf_node("SpecialMissingValue", text, sl, el,
                         attrs={"value": text.strip(),
                                "note": "SAS special missing — maps to np.nan with category label"},
                         parser_source=parser_source)

    # ── _TEMPORARY_ ARRAY ─────────────────────────────────────
    if ctx_name == "ArrayStmtContext" and "_TEMPORARY_" in text.upper():
        # _TEMPORARY_ arrays do not create output columns — they are
        # in-memory lookup tables. Map to numpy array or Python list.
        m_name = re.match(r'array\s+(\w+)', text, re.IGNORECASE)
        dims_m = re.search(r'\{([^}]+)\}|\[([^\]]+)\]', text)
        vals_m = re.search(r'_TEMPORARY_\s*\(([^)]+)\)', text, re.IGNORECASE)
        return leaf_node("TemporaryArray", text, sl, el,
                         attrs={
                             "name":       m_name.group(1) if m_name else "",
                             "dimensions": (dims_m.group(1) or dims_m.group(2)) if dims_m else "",
                             "values":     vals_m.group(1).strip() if vals_m else "",
                             "note":       "No output column — Python equivalent: np.array([...]) or list",
                         },
                         parser_source=parser_source)

    # ── ODS statement ────────────────────────────────────────
    if ctx_name == "OdsStmtContext" or (ctx_name == "GenericStmtContext"
                                         and text.upper().startswith("ODS")):
        # ODS OUTPUT captures PROC output as datasets — structurally important
        output_m = re.search(r'ods\s+output\s+(\w+)\s*=\s*([\w.]+)',
                             text, re.IGNORECASE)
        return leaf_node("ODSStatement", text, sl, el,
                         attrs={
                             "ods_type":    "OUTPUT" if output_m else "OTHER",
                             "table_name":  output_m.group(1) if output_m else "",
                             "output_ds":   output_m.group(2) if output_m else "",
                         },
                         parser_source=parser_source)

    # ── BETWEEN expression ────────────────────────────────────
    if ctx_name == "ExpressionContext" and "BETWEEN" in text.upper():
        m = re.search(r'(\w+)\s+between\s+(.+?)\s+and\s+(.+?)(?=;|\)|$)',
                      text, re.IGNORECASE)
        if m:
            return leaf_node("BetweenExpression", text, sl, el,
                             attrs={"variable": m.group(1),
                                    "low":      m.group(2).strip(),
                                    "high":     m.group(3).strip()},
                             parser_source=parser_source)

    # ── Generic: recurse into children ───────────────────────
    children = _visit_children(ctx, file_name, parser_source)
    if children:
        n = ASTNode(ctx_name.replace("Context", ""), text, sl, el,
                    parser_source=parser_source)
        n.children = children
        return n

    return None


# ── Helpers ────────────────────────────────────────────────────────────────

def _visit_children(ctx, file_name: str, parser_source: str,
                    skip: set = None) -> list[ASTNode]:
    result = []
    for child in ctx.getChildren():
        node = _visit(child, file_name, parser_source)
        if node:
            if skip and node.node_type in skip:
                continue
            result.append(node)
    return result


def _child_text(ctx, skip: set = None) -> str:
    parts = []
    for child in ctx.getChildren():
        txt = child.getText() if hasattr(child, "getText") else ""
        if skip and txt.upper() in skip:
            continue
        parts.append(txt)
    return " ".join(parts).strip().rstrip(";")


def _extract_dataset_names_from_ctx(ctx, list_rule: str) -> list[str]:
    """
    Extract dataset names from an ANTLR4 context.

    IMPORTANT: ctx.getText() strips ALL whitespace, turning
    'data dev.d01_acct_extract' → 'datadev.d01_acct_extract'
    which produces bogus names like DATADEV.D01_ACCT_EXTRACT.

    We reconstruct a space-separated token string first, then apply
    regex to find LIBREF.DATASET patterns, skipping SAS keywords.
    """
    try:
        from antlr4 import TerminalNode
        toks = []
        def _collect(n):
            if isinstance(n, TerminalNode):
                toks.append(n.getText())
            else:
                for ch in n.getChildren():
                    _collect(ch)
        _collect(ctx)
        text_spaced = " ".join(toks)
    except Exception:
        text_spaced = ctx.getText() if hasattr(ctx, "getText") else ""

    _SKIP = {
        "DATA", "SET", "MERGE", "UPDATE", "MODIFY", "WHERE", "BY", "RUN", "QUIT",
        "KEEP", "DROP", "RETAIN", "ARRAY", "IF", "THEN", "ELSE", "DO", "END",
        "DELETE", "OUTPUT", "STOP", "RETURN", "CALL", "IN", "OUT", "NODUPKEY",
        "DUPOUT", "NOTSORTED", "PROC", "FORMAT", "INFORMAT", "LABEL", "LENGTH",
    }
    names = []
    for m in re.finditer(r'(?<![.\w])([A-Za-z_]\w*)\.([A-Za-z_]\w*)(?![.\w])', text_spaced):
        libref, dataset = m.group(1).upper(), m.group(2).upper()
        if libref not in _SKIP:
            names.append(f"{libref}.{dataset}")
    return list(dict.fromkeys(names))[:5]


def _extract_option_value(text: str, option: str) -> str:
    m = re.search(rf'\b{option}\s*=\s*([\w.]+)', text, re.IGNORECASE)
    return m.group(1) if m else ""


def _extract_proc_name(ctx_name: str) -> str:
    """Map ANTLR4 context class name to SAS PROC name."""
    name = ctx_name.replace("ProcStepContext", "GENERIC")                    .replace("Context", "")                    .replace("Proc", "")
    name = name.upper() if name else "GENERIC"
    if name in ("STEP", "BODY", "GENERIC", "OPTIONS", ""):
        return "GENERIC"
    return name


def _resolve_proc_from_children(children) -> str:
    """Find the most specific PROC name from nested ProcStep children."""
    for child in children:
        p = child.attributes.get("proc", "")
        if p and p not in ("GENERIC", "OPTIONS", "STEP", ""):
            return p
        for gc in child.children:
            p2 = gc.attributes.get("proc", "")
            if p2 and p2 not in ("GENERIC", "OPTIONS", "STEP", ""):
                return p2
    return "GENERIC"


def _extract_macro_name(ctx) -> str:
    text = ctx.getText() if hasattr(ctx, "getText") else ""
    m = re.match(r'%macro\s+(\w+)', text, re.IGNORECASE)
    return m.group(1) if m else ""


def _extract_macro_params(ctx) -> list[str]:
    text = ctx.getText() if hasattr(ctx, "getText") else ""
    m = re.search(r'%macro\s+\w+\s*\(([^)]*)\)', text, re.IGNORECASE)
    if not m:
        return []
    return [p.strip().split("=")[0].strip() for p in m.group(1).split(",") if p.strip()]


def _extract_macro_call_name(ctx) -> str:
    text = ctx.getText() if hasattr(ctx, "getText") else ""
    m = re.match(r'%(\w+)', text)
    return m.group(1) if m else ""


def _classify_sql(text: str) -> str:
    t = text.strip().upper()
    if t.startswith("CREATE"):     return "CREATE"
    if t.startswith("INSERT"):     return "INSERT"
    if t.startswith("DROP"):       return "DROP"
    if t.startswith("ALTER"):      return "ALTER"
    if t.startswith("SELECT"):     return "SELECT"
    if t.startswith("CONNECT"):    return "CONNECT"
    if t.startswith("EXECUTE"):    return "EXECUTE"
    return "STATEMENT"


# ── Public parse function ────────────────────────────────────────────────────

def parse_sas_source(source: str, file_name: str = "unknown.sas") -> Optional[ASTNode]:
    """
    Parse expanded SAS source using the ANTLR4 generated parser.

    Parameters
    ----------
    source    : macro-expanded SAS source text (output of Phase 3)
    file_name : display name for error messages

    Returns
    -------
    ASTNode (Program) if ANTLR4 is available and parsing succeeds.
    None if ANTLR4 is unavailable or a total parse failure occurs.
    Partial trees (with parse_errors attribute) are returned for recoverable errors.
    """
    if not is_antlr_available():
        return None

    # Add the generated parser to the import path
    gen_dir_str = str(_GENERATED_DIR)
    if gen_dir_str not in sys.path:
        sys.path.insert(0, gen_dir_str)

    try:
        from antlr4 import CommonTokenStream, InputStream
        from antlr4.error.ErrorListener import ErrorListener

        # Import generated lexer and parser
        try:
            from sas_parser.SASLexer import SASLexer
            from sas_parser.SASParser import SASParser
        except ImportError:
            # Try without package prefix (depends on how ANTLR4 generated them)
            try:
                from SASLexer import SASLexer    # noqa
                from SASParser import SASParser  # noqa
            except ImportError:
                _PARSER_READY_override()
                return None

        parse_errors: list[str] = []

        # Build input stream
        input_stream = InputStream(source)

        # Lex
        lexer = SASLexer(input_stream)
        lexer.removeErrorListeners()
        err_listener = _make_error_listener(parse_errors)
        if err_listener:
            lexer.addErrorListener(err_listener)

        token_stream = CommonTokenStream(lexer)

        # Parse
        parser = SASParser(token_stream)
        parser.removeErrorListeners()
        if err_listener:
            parser.addErrorListener(err_listener)

        # Entry rule is 'program'
        tree = parser.program()

        # Convert ANTLR4 parse tree → our ASTNode tree
        ast_root = _visit(tree, file_name, parser_source="antlr4")

        if ast_root is None:
            ast_root = program_node("antlr4")

        # Attach parse errors to root node
        ast_root.attributes["parse_errors"] = parse_errors
        ast_root.attributes["file"]         = file_name
        ast_root.attributes["error_count"]  = len(parse_errors)

        return ast_root

    except Exception as exc:
        # Do not crash the pipeline — return None to trigger fallback
        import traceback
        # Store the traceback but don't raise
        root = program_node("antlr4_error")
        root.attributes["parse_errors"] = [str(exc)]
        root.attributes["traceback"]    = traceback.format_exc()[-500:]
        return None


def _PARSER_READY_override():
    """Mark parser as unavailable so future calls skip immediately."""
    global _PARSER_READY
    _PARSER_READY = False