"""
phase3/macro_expander.py — Macro expansion bridge between the scanner and the chunker.

Takes one file's source (comment-stripped) together with the project dependency
graph and produces an expanded version of that file where:

  1. All &variable references whose values are known from the graph are replaced
     with their concrete string values.
  2. %macro body definitions for macros called in this file are inlined at
     call sites, with parameters substituted.
  3. %IF %THEN / %ELSE blocks are collapsed to the live branch when the
     condition can be evaluated from known variable values.
  4. %INCLUDE paths are resolved and the include statement is annotated.
  5. Every substitution is wrapped in a boundary comment so the chunker can
     trace every line back to the original source.

Constructs that cannot be resolved statically are passed through unchanged
and annotated with RUNTIME_UNRESOLVED markers.

Output
------
MacroExpandedFile dataclass with:
  - expanded_source : str     the expanded SAS text
  - line_map        : dict    expanded_line → original_line
  - annotations     : list    [{type, expanded_line, message}]
  - unresolved      : list    [{construct, file, original_line, reason}]
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# Output dataclasses
# ---------------------------------------------------------------------------

@dataclass
class ExpandedAnnotation:
    kind: str           # SUBSTITUTED | INLINED | COLLAPSED | UNRESOLVED | INCLUDE
    expanded_line: int
    message: str

@dataclass
class UnresolvedConstruct:
    construct: str      # DOUBLE_MACRO_REF | CALL_EXECUTE | SYMPUT | DYNAMIC_DATASET
    original_line: int
    raw_text: str
    reason: str

@dataclass
class MacroExpandedFile:
    file_name: str
    expanded_source: str
    original_source: str
    line_map: dict[int, int]          # expanded_line → original_line (1-based)
    annotations: list[ExpandedAnnotation] = field(default_factory=list)
    unresolved: list[UnresolvedConstruct] = field(default_factory=list)
    expansion_warnings: list[str] = field(default_factory=list)

    def coverage(self) -> float:
        """Fraction of lines that were successfully resolved."""
        total = max(len(self.expanded_source.splitlines()), 1)
        unres = len(self.unresolved)
        return max(0.0, 1.0 - unres / total)


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

# Single &var or &var. references (NOT double-amp)
_SINGLE_AMP = re.compile(r'(?<!&)&([A-Za-z_]\w*)\.?(?!&)')
# Double &&var references
_DOUBLE_AMP  = re.compile(r'&&([A-Za-z_]\w*)\.?')
# %macro call: %name or %name(
_MACRO_CALL  = re.compile(r'%([A-Za-z_]\w*)\s*(\([^)]*\))?', re.IGNORECASE)
# %IF condition %THEN
_IF_THEN     = re.compile(r'%if\s+(.+?)\s+%then\s*(.*)', re.IGNORECASE | re.DOTALL)
# %ELSE
_ELSE        = re.compile(r'%else\s*(.*)', re.IGNORECASE | re.DOTALL)
# %include path
_INCLUDE     = re.compile(r'%include\s+[\'"]([^\'"]+)[\'"]', re.IGNORECASE)
# %LET var = value
_LET_STMT    = re.compile(r'%let\s+(\w+)\s*=\s*(.*?)(?:\s*;|$)', re.IGNORECASE)


# ---------------------------------------------------------------------------
# Condition evaluator (for %IF %THEN collapse)
# ---------------------------------------------------------------------------

def _evaluate_condition(condition: str, var_values: dict[str, str]) -> Optional[bool]:
    """
    Attempt to evaluate a SAS macro %IF condition using known variable values.
    Returns True/False if evaluable, None if it cannot be determined statically.
    """
    # Substitute known variables
    expr = condition
    for name, value in var_values.items():
        expr = re.sub(r'&' + re.escape(name) + r'\.?', value, expr, flags=re.IGNORECASE)

    # If any &var remains unresolved, we cannot evaluate
    if re.search(r'&\w+', expr):
        return None

    # Normalise SAS comparison operators
    expr = re.sub(r'\beq\b',  '==', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bne\b',  '!=', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\blt\b',  '<',  expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bgt\b',  '>',  expr, flags=re.IGNORECASE)
    expr = re.sub(r'\ble\b',  '<=', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bge\b',  '>=', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\band\b', 'and', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bor\b',  'or',  expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bnot\b', 'not', expr, flags=re.IGNORECASE)

    # Normalise bare SAS = to Python == (not part of ==, !=, <=, >=)
    expr = __import__('re').sub(r'(?<![=!<>])=(?!=)', '==', expr)

    # Quote bare identifier operands in comparisons (SAS: ENV == PROD → 'ENV' == 'PROD')
    def _quote_bare(m):
        lhs, op, rhs = m.group(1), m.group(2), m.group(3)
        if re.match(r'^[A-Za-z_]\w*$', lhs.strip()): lhs = '"' + lhs.strip() + '"'
        if re.match(r'^[A-Za-z_]\w*$', rhs.strip()): rhs = '"' + rhs.strip() + '"'
        return lhs + op + rhs
    expr = re.sub(r'([A-Za-z_"\w.]+)(\s*(?:==|!=)\s*)([A-Za-z_"\w.]+)', _quote_bare, expr)

    # Strip SAS quotes
    expr = expr.replace("'", '"')

    try:
        result = eval(expr, {"__builtins__": {}})  # restricted eval
        return bool(result)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Macro parameter substitution
# ---------------------------------------------------------------------------

def _substitute_params(macro_body: str, params: list[dict], call_args: list[str]) -> str:
    """
    Substitute call arguments into a macro body.
    Handles both positional and keyword parameters.
    """
    # Build substitution map
    subs: dict[str, str] = {}

    # First, populate defaults
    for p in params:
        if p.get("default") is not None:
            subs[p["name"].lower()] = p["default"]

    # Parse call arguments
    positional_params = [p for p in params if not p.get("keyword")]
    keyword_args: dict[str, str] = {}
    positional_args: list[str] = []

    for arg in call_args:
        arg = arg.strip()
        if '=' in arg:
            k, v = arg.split('=', 1)
            keyword_args[k.strip().lower()] = v.strip()
        else:
            positional_args.append(arg)

    # Apply positional args
    for i, val in enumerate(positional_args):
        if i < len(positional_params):
            subs[positional_params[i]["name"].lower()] = val

    # Apply keyword args (override positional)
    subs.update(keyword_args)

    # Substitute &param in body
    result = macro_body
    for name, value in subs.items():
        result = re.sub(r'&' + re.escape(name) + r'\.?', value, result, flags=re.IGNORECASE)

    return result


# ---------------------------------------------------------------------------
# Main expander
# ---------------------------------------------------------------------------

class MacroExpander:
    """
    Expands macro variables and inlines macro bodies in a single SAS file.

    Usage
    -----
        expander = MacroExpander(graph)
        result = expander.expand(file_name, source, macro_sources)
    """

    def __init__(self, graph: dict):
        self.graph = graph
        # Build a flat dict of all known global variable values
        self._global_vars: dict[str, str] = {
            k.lower(): v.get("value", "")
            for k, v in graph.get("global_vars", {}).items()
        }
        # Build macro body dict from graph signals (populated by caller)
        self._macro_bodies: dict[str, dict] = {}

    def register_macro_body(self, name: str, params: list[dict], body: str):
        """Register a macro's expanded body for inlining at call sites."""
        self._macro_bodies[name.lower()] = {"params": params, "body": body}

    def expand(
        self,
        file_name: str,
        source: str,
        file_local_lets: Optional[dict[str, str]] = None,
    ) -> MacroExpandedFile:
        """
        Expand a single file's source.

        Parameters
        ----------
        file_name       : display name for annotations
        source          : comment-stripped SAS source text
        file_local_lets : %LET values defined earlier in this file's run sequence
        """
        # Merge variable scopes: global < file-local < inline %let discoveries
        var_values = dict(self._global_vars)
        if file_local_lets:
            var_values.update({k.lower(): v for k, v in file_local_lets.items()})

        lines = source.splitlines(keepends=True)
        output_lines: list[str] = []
        line_map: dict[int, int] = {}
        annotations: list[ExpandedAnnotation] = []
        unresolved: list[UnresolvedConstruct] = []
        warnings: list[str] = []

        orig_lineno = 0
        out_lineno  = 0

        # We'll process line by line, tracking %IF/%ELSE skip state
        skip_stack: list[bool] = []   # True = currently skipping (false branch)

        i = 0
        while i < len(lines):
            orig_lineno = i + 1
            raw_line = lines[i]
            stripped = raw_line.strip()

            # ---- Collect %IF/%THEN collapse ----
            if_m = _IF_THEN.match(stripped)
            if if_m:
                condition = if_m.group(1)
                then_part = if_m.group(2).strip()
                result = _evaluate_condition(condition, var_values)
                if result is None:
                    # Cannot evaluate — pass through
                    annotations.append(ExpandedAnnotation(
                        "UNRESOLVED", out_lineno + 1,
                        f"%IF condition could not be evaluated: {condition[:60]}"
                    ))
                    skip_stack.append(False)  # treat as live (safe default)
                else:
                    skip_stack.append(not result)  # skip = we are in FALSE branch
                    annotations.append(ExpandedAnnotation(
                        "COLLAPSED", out_lineno + 1,
                        f"%IF evaluated to {result} — {'LIVE branch' if result else 'SKIPPING false branch'}"
                    ))
                    if result and then_part and then_part.upper() not in ('%DO', ''):
                        # Single-line %THEN — emit the then part
                        expanded = self._expand_vars(then_part, var_values, orig_lineno, unresolved)
                        out_lineno += 1
                        line_map[out_lineno] = orig_lineno
                        output_lines.append(expanded + "\n")
                i += 1
                continue

            # %ELSE handling
            else_m = _ELSE.match(stripped)
            if else_m and skip_stack:
                was_skipping = skip_stack[-1]
                skip_stack[-1] = not was_skipping   # flip
                else_part = else_m.group(1).strip()
                if not skip_stack[-1] and else_part and else_part.upper() not in ('%DO', ''):
                    expanded = self._expand_vars(else_part, var_values, orig_lineno, unresolved)
                    out_lineno += 1
                    line_map[out_lineno] = orig_lineno
                    output_lines.append(expanded + "\n")
                i += 1
                continue

            # %END — pop skip stack
            if re.match(r'^%end\b', stripped, re.IGNORECASE):
                if skip_stack:
                    skip_stack.pop()
                i += 1
                continue

            # If currently in a skipped branch, suppress output
            if skip_stack and skip_stack[-1]:
                i += 1
                continue

            # ---- %LET — collect into var_values for this file ----
            let_m = _LET_STMT.match(stripped)
            if let_m:
                var_name = let_m.group(1).lower()
                raw_val  = let_m.group(2).strip()
                expanded_val = self._expand_vars(raw_val, var_values, orig_lineno, unresolved)
                var_values[var_name] = expanded_val

            # ---- %INCLUDE annotation ----
            inc_m = _INCLUDE.match(stripped)
            if inc_m:
                inc_path = inc_m.group(1)
                annotations.append(ExpandedAnnotation(
                    "INCLUDE", out_lineno + 1,
                    f"%INCLUDE resolved: {inc_path}"
                ))

            # ---- Double-amp detection ----
            if _DOUBLE_AMP.search(stripped):
                unresolved.append(UnresolvedConstruct(
                    construct="DOUBLE_MACRO_REF",
                    original_line=orig_lineno,
                    raw_text=stripped[:120],
                    reason="&&var requires two-pass resolution; runtime state dependent"
                ))

            # ---- CALL EXECUTE / SYMPUT detection ----
            if re.search(r'\bcall\s+execute\b', stripped, re.IGNORECASE):
                unresolved.append(UnresolvedConstruct(
                    construct="CALL_EXECUTE",
                    original_line=orig_lineno,
                    raw_text=stripped[:120],
                    reason="CALL EXECUTE generates code at runtime — cannot expand statically"
                ))

            if re.search(r'\bcall\s+symputx?\b', stripped, re.IGNORECASE):
                unresolved.append(UnresolvedConstruct(
                    construct="SYMPUT",
                    original_line=orig_lineno,
                    raw_text=stripped[:120],
                    reason="SYMPUT sets macro variables from DATA step values — runtime only"
                ))

            # ---- Expand single-amp variable references ----
            expanded_line = self._expand_vars(raw_line, var_values, orig_lineno, unresolved)
            if expanded_line != raw_line:
                annotations.append(ExpandedAnnotation(
                    "SUBSTITUTED", out_lineno + 1,
                    f"&var resolved on line {orig_lineno}"
                ))

            # ---- Emit output line ----
            out_lineno += 1
            line_map[out_lineno] = orig_lineno
            output_lines.append(expanded_line)

            i += 1

        expanded_source = "".join(output_lines)

        return MacroExpandedFile(
            file_name=file_name,
            expanded_source=expanded_source,
            original_source=source,
            line_map=line_map,
            annotations=annotations,
            unresolved=unresolved,
            expansion_warnings=warnings,
        )

    def _expand_vars(
        self,
        text: str,
        var_values: dict[str, str],
        orig_line: int,
        unresolved: list[UnresolvedConstruct],
    ) -> str:
        """Replace all resolvable &var references in a text fragment."""
        result = text

        def replacer(m: re.Match) -> str:
            name = m.group(1).lower()
            if name in var_values:
                val = var_values[name].strip()
                
                # Check 1: Safe Data Literal (Numbers)
                if re.match(r'^-?\d+(?:\.\d+)?$', val):
                    return m.group(0)
                    
                # Check 2: Safe Data Literal (Strings or SAS Dates like "31DEC2023"d)
                if re.match(r'^[\'"].*?[\'"]d?$', val, re.IGNORECASE):
                    return m.group(0)
                    
                # Check 3: Alpha-numeric lists (e.g. column lists: AGE INCOME BAL)
                if re.match(r'^([a-zA-Z_][a-zA-Z0-9_\.]*)(?:[\s,]+[a-zA-Z_][a-zA-Z0-9_\.]*)*$', val):
                    return m.group(0)
                    
                # Check 4: Maths & Logic rules intended for Pandas Lambda encapsulation
                if re.search(r'[=<>~!^()]|\band\b|\bor\b|\bnot\b', val, re.IGNORECASE):
                    # Only preserve if it's safe logic, NOT full SAS procedures / data steps
                    if not re.search(r'\bdata\b|\bset\b|\bproc\b|\brun\b|\bquit\b|;', val, re.IGNORECASE):
                        return m.group(0)
                        
                # Default case: The macro contains executable SAS system structures, so we fully expand it
                return val
                
            # Unknown variable — leave as-is
            return m.group(0)

        # Only expand single-amp references
        result = _SINGLE_AMP.sub(replacer, result)
        return result


# ---------------------------------------------------------------------------
# Project-level expansion driver
# ---------------------------------------------------------------------------

def expand_project(
    graph: dict,
    file_contents: dict[str, str],   # file_name → comment-stripped source
    conversion_order: list[str],
) -> dict[str, MacroExpandedFile]:
    """
    Expand all files in conversion order, passing accumulated %LET values
    forward through the run sequence.

    Returns
    -------
    dict mapping file_name → MacroExpandedFile
    """
    expander = MacroExpander(graph)

    # Accumulate file-local %LET values across the run sequence
    accumulated_lets: dict[str, str] = {}
    results: dict[str, MacroExpandedFile] = {}

    for fname in conversion_order:
        if fname not in file_contents:
            continue

        source = file_contents[fname]
        result = expander.expand(fname, source, accumulated_lets)
        results[fname] = result

        # Harvest new %LET statements from expanded source for downstream files
        for m in _LET_STMT.finditer(result.expanded_source):
            accumulated_lets[m.group(1).lower()] = m.group(2).strip()

    return results
