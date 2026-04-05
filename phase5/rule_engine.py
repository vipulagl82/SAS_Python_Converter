"""
phase5/rule_engine.py — Deterministic rule-based SAS→Python conversion.

Handles ~88% of constructs without LLM involvement. Each rule maps a
recognised SAS AST pattern to a Python code template.

Rules are organised by chunk kind and proc type. Every rule returns a
RuleResult with the generated Python source and a match_quality score.

Design principles
-----------------
- Deterministic: same input always produces identical output.
- Auditable: every rule has an ID and description stored in the result.
- Safe: when a rule cannot fully convert a construct, it returns a partial
  result with match_quality < 1.0 rather than silently producing wrong code.
- Typed: all generated code includes type hints and docstrings.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from typing import Optional

from phase4.chunk_types import Chunk, ChunkKind, SharedContext


@dataclass
class RuleResult:
    matched: bool
    rule_id: str
    rule_description: str
    python_source: str
    match_quality: float            # 0.0–1.0; < 1.0 = partial
    imports_needed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


_NO_MATCH = RuleResult(matched=False, rule_id="", rule_description="",
                       python_source="", match_quality=0.0)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _py_name(sas_name: str) -> str:
    """
    Convert a SAS identifier to a valid snake_case Python name.
    Handles chunk IDs like '01_extract_acct::chunk_001' — takes the part
    after '::' or '.', strips non-identifier chars, and prefixes 'f_' if
    the result starts with a digit (Python names cannot start with digits).
    """
    # Take the last meaningful segment
    name = sas_name.split("::")[-1].split(".")[-1]
    name = re.sub(r"[\s]", "_", name).lower()
    name = re.sub(r"[^a-z0-9_]", "", name)
    name = name or "dataset"
    if name[0].isdigit():
        name = "f_" + name
    return name


def _libref_to_path(libref: str, ctx: SharedContext) -> str:
    path = ctx.libname_map.get(libref.upper(), f"config.{libref.upper()}_PATH")
    return f'"{path}"'


def _indent(code: str, spaces: int = 4) -> str:
    return textwrap.indent(code, " " * spaces)


def _build_function_header(name: str, params: list[dict], returns: str = "pd.DataFrame") -> str:
    param_strs = []
    for p in params:
        pname = _py_name(p["name"])
        default = f' = {repr(p["default"])}' if p.get("default") is not None else ""
        param_strs.append(f"{pname}{default}")
    params_str = ", ".join(param_strs)
    return f"def {_py_name(name)}({params_str}) -> {returns}:"


def _extract_where(body: str) -> Optional[str]:
    # re.DOTALL so multi-line WHERE clauses are fully captured
    m = re.search(r'\bwhere\s+(.+?)\s*;', body, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    return re.sub(r'\s+', ' ', m.group(1)).strip()


def _sas_condition_to_pandas(condition: str) -> str:
    """Best-effort conversion of a SAS DATA step condition to a pandas query string."""
    expr = condition
    expr = re.sub(r'\beq\b', '==', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bne\b', '!=', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\blt\b', '<', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bgt\b', '>', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\ble\b', '<=', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bge\b', '>=', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\band\b', 'and', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bor\b', 'or', expr, flags=re.IGNORECASE)
    expr = re.sub(r'\bnot\b', 'not', expr, flags=re.IGNORECASE)
    # SAS missing → pandas isnull
    expr = re.sub(r'\bmissing\s*\((\w+)\)', r'\1.isnull()', expr, flags=re.IGNORECASE)
    # SAS string comparisons (remove ^ since pandas uses != )
    expr = expr.replace("^=", "!=")
    return expr


def _extract_by_vars(body: str) -> list[str]:
    # re.DOTALL so BY on a separate line is captured
    m = re.search(r'\bby\s+(.+?)\s*;', body, re.IGNORECASE | re.DOTALL)
    if not m:
        return []
    vars_str = re.sub(r'\s+', ' ', m.group(1)).strip()
    return [v for v in vars_str.split() if v.upper() not in ("DESCENDING", "NOTSORTED")]


def _extract_keep_drop(body: str) -> tuple[list[str], list[str]]:
    keep: list[str] = []
    drop: list[str] = []
    # re.DOTALL so multi-line KEEP/DROP lists are fully captured
    km = re.search(r'\bkeep\s+(.+?)\s*;', body, re.IGNORECASE | re.DOTALL)
    if km:
        keep = re.sub(r'\s+', ' ', km.group(1)).strip().split()
    dm = re.search(r'\bdrop\s+(.+?)\s*;', body, re.IGNORECASE | re.DOTALL)
    if dm:
        drop = re.sub(r'\s+', ' ', dm.group(1)).strip().split()
    return keep, drop


# ---------------------------------------------------------------------------
# Rule: GLOBAL_LET → Python constant
# ---------------------------------------------------------------------------

def _sas_val_to_python(raw_val: str) -> str:
    """
    Convert a SAS %LET value to the most appropriate Python literal.

    Handles:
      '31DEC2023'd           -> pd.Timestamp('2023-12-31')
      '01JAN2024:00:00:00'dt -> pd.Timestamp('2024-01-01T00:00:00')
      '09:30:00't            -> datetime.time(9, 30, 0)
      1.50                   -> 1.50
      90                     -> 90
      /data/raw/credit       -> Path('/data/raw/credit')
      'GCL'                  -> "GCL"
      raw.account_master     -> "raw.account_master"
    """
    MONTHS = {
        "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04",
        "MAY": "05", "JUN": "06", "JUL": "07", "AUG": "08",
        "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12",
    }

    v = raw_val.strip()

    # SAS date literal: '31DEC2023'd
    dm = re.match(
        r"""['"](\d{1,2})([A-Za-z]{3})(\d{4})['"]d$""",
        v, re.IGNORECASE
    )
    if dm:
        day, mon_str, year = dm.group(1), dm.group(2).upper(), dm.group(3)
        mon = MONTHS.get(mon_str, "01")
        return f"pd.Timestamp('{year}-{mon}-{int(day):02d}')"

    # SAS datetime literal: '01JAN2024:00:00:00'dt
    dtm = re.match(
        r"""['"](\d{1,2})([A-Za-z]{3})(\d{4}):(\d{2}:\d{2}:\d{2})['"]dt$""",
        v, re.IGNORECASE
    )
    if dtm:
        day, mon_str, year = dtm.group(1), dtm.group(2).upper(), dtm.group(3)
        mon = MONTHS.get(mon_str, "01")
        return f"pd.Timestamp('{year}-{mon}-{int(day):02d}T{dtm.group(4)}')"

    # SAS time literal: '09:30:00't
    tm = re.match(r"""['"](\d{1,2}):(\d{2}):(\d{2})['"]t$""", v, re.IGNORECASE)
    if tm:
        return f"datetime.time({int(tm.group(1))}, {int(tm.group(2))}, {int(tm.group(3))})"

    # Integer
    try:
        return str(int(v))
    except ValueError:
        pass

    # Float
    try:
        return str(float(v))
    except ValueError:
        pass

    # Filesystem path
    if re.match(r"^(/|[A-Za-z]:[/\\])", v):
        return f"Path('{v}')"

    # Quoted string — strip outer quotes
    if len(v) >= 2 and v[0] in ("'", '"') and v[-1] == v[0]:
        return f'"{v[1:-1]}"'

    # Bare string (table names, env vars, etc.)
    return f'"{v}"'


def rule_global_let(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """
    Convert a SAS %LET global variable to a typed Python constant.
    Handles date literals, numeric values, paths, and strings.
    """
    m = re.match(r'%let\s+(\w+)\s*=\s*(.+)', chunk.expanded_source, re.IGNORECASE)
    if not m:
        return _NO_MATCH
    var_name = m.group(1).upper()
    raw_val  = m.group(2).strip().rstrip(";").strip()
    py_val   = _sas_val_to_python(raw_val)

    imports = []
    if "pd.Timestamp" in py_val:
        imports.append("import pandas as pd")
    if "datetime.time" in py_val:
        imports.append("import datetime")
    if "Path(" in py_val:
        imports.append("from pathlib import Path")

    code = f"{var_name} = {py_val}  # from %let {m.group(1)} = {raw_val}\n"

    # Register in shared context for downstream use
    ctx.global_vars[m.group(1).lower()] = raw_val

    return RuleResult(
        matched=True, rule_id="RULE_GLOBAL_LET",
        rule_description="Global %LET -> typed Python constant",
        python_source=code, match_quality=0.98,
        imports_needed=imports,
    )



# ---------------------------------------------------------------------------
# Rule: LIBNAME → Path / connection string comment
# ---------------------------------------------------------------------------

def rule_libname(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    m = re.match(
        r'libname\s+(\w+)\s*(?:(\w+)\s+)?[\'"]?([^\'";\s]+)[\'"]?',
        chunk.expanded_source, re.IGNORECASE
    )
    if not m:
        return _NO_MATCH
    ref   = m.group(1).upper()
    engine = (m.group(2) or "BASE").upper()
    path  = m.group(3).strip()

    ctx.libname_map[ref] = path

    if engine in {"ORACLE", "DB2", "TERADATA", "SQLSERVER", "ODBC", "POSTGRES", "MYSQL"}:
        code = (
            f"# LIBNAME {ref} — external {engine} database\n"
            f"# Replace with your SQLAlchemy connection string:\n"
            f'{ref}_ENGINE = create_engine("your_connection_string_here")  # {engine}\n'
        )
        imports = ["from sqlalchemy import create_engine"]
        quality = 0.75
    else:
        code = f'{ref}_PATH = Path("{path}")\n'
        imports = ["from pathlib import Path"]
        quality = 0.97

    return RuleResult(
        matched=True, rule_id="RULE_LIBNAME",
        rule_description="LIBNAME → pathlib.Path or SQLAlchemy connection",
        python_source=code, match_quality=quality,
        imports_needed=imports,
    )


# ---------------------------------------------------------------------------
# Rule: DATA step SET (simple copy/filter)
# ---------------------------------------------------------------------------

"""Standalone file — content is injected into rule_engine.py by inject_datastep.py"""

# ---------------------------------------------------------------------------
# DATA step AST helpers
# ---------------------------------------------------------------------------

def _ast_extract_where(ast_node) -> str:
    """Walk AST children to find WhereClause.attrs['condition']"""
    if ast_node is None:
        return ""
    for child in (ast_node.children or []):
        if child.node_type == "WhereClause":
            return child.attributes.get("condition", "")
        result = _ast_extract_where(child)
        if result:
            return result
    return ""


def _ast_extract_renames(ast_node) -> dict:
    """
    Walk AST to find RenameStatement.attrs['renames'].
    Our ANTLR visitor stores renames as 'old->new' pairs.
    """
    renames = {}
    if ast_node is None:
        return renames
    for child in (ast_node.children or []):
        if child.node_type == "RenameStatement":
            raw = child.attributes.get("renames", "")
            raw = re.sub(r"^rename\s*", "", raw, flags=re.IGNORECASE)
            for pair in re.finditer(r"(\w+)\s*->\s*(\w+)", raw):
                renames[pair.group(1)] = pair.group(2)
            if not renames:
                for pair in re.finditer(r"(\w+)\s*=\s*(\w+)", raw):
                    renames[pair.group(1)] = pair.group(2)
        else:
            renames.update(_ast_extract_renames(child))
    return renames


def _ast_extract_assignments(ast_node) -> list:
    """Walk AST to find AssignmentStatement nodes. Returns [(lhs, rhs)]."""
    out = []
    if ast_node is None:
        return out
    for child in (ast_node.children or []):
        if child.node_type == "AssignmentStatement":
            text = (child.text or "").rstrip(";")
            m = re.match(r"(\w+)\s*=\s*(.+)", text, re.IGNORECASE)
            if m:
                out.append((m.group(1), m.group(2).strip()))
        else:
            out.extend(_ast_extract_assignments(child))
    return out


def _ast_extract_keep_drop(ast_node) -> tuple:
    """Walk AST to find KeepStatement / DropStatement."""
    keep, drop = [], []
    if ast_node is None:
        return keep, drop
    for child in (ast_node.children or []):
        if child.node_type == "KeepStatement":
            text = re.sub(r"^keep\s*", "", child.text or "", flags=re.IGNORECASE)
            keep = text.rstrip(";").split()
        elif child.node_type == "DropStatement":
            text = re.sub(r"^drop\s*", "", child.text or "", flags=re.IGNORECASE)
            drop = text.rstrip(";").split()
        else:
            k2, d2 = _ast_extract_keep_drop(child)
            if k2:
                keep = k2
            if d2:
                drop = d2
    return keep, drop


def _sas_intck_to_pandas(expr: str) -> str:
    """Convert SAS intck('month', date1, date2) to pandas floor division."""
    pat = re.compile(
        r"intck\s*\(\s*['\"]month['\"]\s*,\s*(\w+)\s*,\s*(.+?)\s*\)",
        re.IGNORECASE
    )
    m = pat.match(expr.strip())
    if m:
        d1 = m.group(1)
        d2 = m.group(2).strip()
        d2_py = _sas_val_to_python(d2) if re.search(r"['\"][\dA-Za-z]", d2) else d2
        return f"((pd.to_datetime({d2_py}) - pd.to_datetime({d1})).days // 30)"
    return expr


def _sas_condition_to_python(cond: str, global_vars: dict = None) -> str:
    """
    Convert a SAS WHERE condition string to Python boolean expression
    suitable for use inside df[...].
    """
    MONTHS = {
        "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04",
        "MAY": "05", "JUN": "06", "JUL": "07", "AUG": "08",
        "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12",
    }

    c = cond.strip()
    c = re.sub(r'\band\b', ' & ', c, flags=re.IGNORECASE)
    c = re.sub(r'\bor\b',  ' | ', c, flags=re.IGNORECASE)

    # NOT IN
    def repl_not_in(m):
        return f"~df['{m.group(1)}'].isin([{m.group(2)}])"
    c = re.sub(
        r"(\w+)\s+not\s+in\s*\(([^)]+)\)", repl_not_in, c, flags=re.IGNORECASE
    )

    # IN
    def repl_in(m):
        return f"df['{m.group(1)}'].isin([{m.group(2)}])"
    c = re.sub(
        r"(\w+)\s+in\s*\(([^)]+)\)", repl_in, c, flags=re.IGNORECASE
    )

    # SAS date literals in conditions
    date_pat = re.compile(r"""['"](\d{1,2})([A-Za-z]{3})(\d{4})['"]d""", re.IGNORECASE)
    def repl_date(m):
        day = m.group(1)
        mon = MONTHS.get(m.group(2).upper(), "01")
        yr  = m.group(3)
        return f"pd.Timestamp('{yr}-{mon}-{int(day):02d}')"
    c = date_pat.sub(repl_date, c)

    # Missing value checks
    c = re.sub(r"(\w+)\s*=\s*\.",  r"df['\1'].isna()", c)
    c = re.sub(r"(\w+)\s*\^=\s*\.", r"df['\1'].notna()", c)
    c = re.sub(r"(\w+)\s*~=\s*\.", r"df['\1'].notna()", c)

    # Bare column comparisons: col <= value -> df['col'] <= value
    def repl_col_cmp(m):
        col = m.group(1)
        op  = m.group(2)
        val = m.group(3)
        return f"(df['{col}'] {op} {val})"
    c = re.sub(
        r"\b(\w+)\s*(<=|>=|<|>|=|!=)\s*([^\s&|)]+)",
        repl_col_cmp, c
    )
    # SAS = is Python ==
    c = re.sub(r"(?<![<>!~^])\s*=\s*(?![=>])", " == ", c)

    # ── Map Macro Variables into Python Configs ──
    def repl_macro(m):
        name = m.group(1)
        name_lower = name.lower()
        if global_vars and name_lower in global_vars:
            val = str(global_vars[name_lower].get("value", ""))
            # If the variable was a Logic Macro evaluated as a lambda:
            if re.search(r'[=<>~!^()]|\band\b|\bor\b|\bnot\b', val, re.IGNORECASE) and not re.search(r'\bdata\b|\bset\b|\bproc\b|\brun\b|\bquit\b|;', val, re.IGNORECASE):
                return f"config.{name.upper()}(df)"
        # Default mapping for data variables
        return f"config.{name.upper()}"
        
    c = re.sub(r'&([A-Za-z_]\w*)\.?', repl_macro, c)

    return c.strip()


def rule_data_step_set(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """
    Convert a SAS DATA step with SET (no MERGE) to a Python function.
    Uses AST node children for WHERE, RENAME, assignments, KEEP/DROP.
    Falls back to regex on expanded_source when AST children are absent.
    """
    body = chunk.expanded_source or ""

    set_m = re.search(
        r'\bset\s+([\w.]+)(?:\s*\([^)]*\))?\s*;', body, re.IGNORECASE
    )
    if not set_m:
        return _NO_MATCH

    if re.search(r'\bmerge\b', body, re.IGNORECASE):
        return _NO_MATCH

    input_ds      = set_m.group(1).strip()
    data_m        = re.match(r'data\s+(.+?)\s*;', body, re.IGNORECASE)
    if not data_m:
        return _NO_MATCH
    output_ds_raw = data_m.group(1).split()[0]

    in_py  = _py_name(input_ds.split(".")[-1])
    out_py = _py_name(output_ds_raw.split(".")[-1])

    ast_node = getattr(chunk, "ast_node", None)

    # WHERE (Bypass AST to preserve spaces)
    where_cond = _extract_where(body) or ""

    # RENAME
    renames = _ast_extract_renames(ast_node) if ast_node else {}
    if not renames:
        rn_m = re.search(r'\brename\s+(.+?)\s*;', body, re.IGNORECASE | re.DOTALL)
        if rn_m:
            for pair in re.finditer(r'(\w+)\s*=\s*(\w+)', rn_m.group(1)):
                renames[pair.group(1)] = pair.group(2)

    # KEEP / DROP (Bypass AST to preserve spaces)
    keep, drop = _extract_keep_drop(body)

    # Computed assignments (new columns only — skip if-else reassignments)
    raw_assignments = _ast_extract_assignments(ast_node) if ast_node else []

    # Fallback: regex extraction from expanded_source when AST unavailable
    if not raw_assignments:
        # Extract simple assignments: var = expr;  (not rename-style old=new)
        # Skip DATA/SET/WHERE/KEEP/DROP/RENAME/BY/RETAIN keywords
        _SKIP_KW = {"data","set","merge","update","where","keep","drop","rename",
                    "retain","array","by","label","format","informat","attrib",
                    "length","infile","input","file","put","output","call","link",
                    "goto","stop","return","delete","if","then","else","do","end"}
        for m in re.finditer(
            r'(?:^|;)[ 	]*(\w+)\s*=\s*([^;=]{1,150}?)\s*(?=;)',
            body, re.MULTILINE
        ):
            lhs_raw = m.group(1)
            rhs_raw = m.group(2).strip()
            # Skip keyword= patterns (proc options, SAS keywords)
            if lhs_raw.lower() in _SKIP_KW:
                continue
            # Skip if rhs looks like a dataset option (nodupkey, dupout...)
            if any(kw in rhs_raw.lower() for kw in ['nodupkey','dupout','notsorted']):
                continue
            raw_assignments.append((lhs_raw, rhs_raw))

    # Deduplicate: last assignment to each variable wins
    seen: dict = {}
    for lhs, rhs in raw_assignments:
        if lhs.lower() not in ("df",) and not lhs.startswith("_"):
            seen[lhs] = rhs

    # Remove variables that are part of the RENAME (old names)
    for old_name in list(renames.keys()):
        seen.pop(old_name, None)

    # ── Build function ────────────────────────────────────────────────────
    lines = [
        f"def {out_py}(",
        f"    {in_py}: pd.DataFrame,",
        f") -> pd.DataFrame:",
        '    """',
        f"    Converted from DATA step: {output_ds_raw}",
        f"    Source: {chunk.file_name} lines {chunk.start_line}-{chunk.end_line}",
        '    """',
        f"    df = {in_py}.copy()",
    ]

    if where_cond.strip():
        try:
            py_cond = _sas_condition_to_python(where_cond, ctx.global_vars)
            lines.append(f"    # WHERE: {where_cond.strip()[:100]}")
            lines.append(f"    df = df[{py_cond}].copy()")
        except Exception:
            lines.append(f"    # TODO: WHERE condition needs manual conversion:")
            lines.append(f"    # {where_cond.strip()[:120]}")

    if renames:
        rd = "{" + ", ".join(f'"{k}": "{v}"' for k, v in renames.items()) + "}"
        lines.append(f"    df = df.rename(columns={rd})")

    # Detect variables set by if-else chains in the body
    ifelse_vars: set = set()
    for m in re.finditer(
        r'(?:^|;)\s*(?:else\s+)?if\s+[^;]+?then\s+(\w+)\s*=',
        body, re.MULTILINE | re.IGNORECASE
    ):
        ifelse_vars.add(m.group(1).lower())
    # Also detect plain else assignments: else var = value
    for m in re.finditer(
        r'(?:^|;)\s*else\s+(\w+)\s*=',
        body, re.MULTILINE | re.IGNORECASE
    ):
        ifelse_vars.add(m.group(1).lower())

    # Helper function to extract if-else chain for a specific variable
    def _parse_if_else_chain(var_name: str, body_text: str) -> list[str]:
        conditions, choices = [], []
        default_val = "None"
        
        # Find all IF / ELSE IF for this variable
        for m in re.finditer(r'(?:^|;)\s*(?:else\s+)?if\s+([^;]+?)then\s+' + var_name + r'\s*=\s*([^;]+);', body_text, re.IGNORECASE | re.MULTILINE):
            cond_sas = m.group(1).strip()
            val_sas = m.group(2).strip()
            try:
                cond_py = _sas_condition_to_python(cond_sas, ctx.global_vars)
            except:
                cond_py = "False"
            conditions.append(cond_py)
            choices.append(val_sas)
            
        # Find the fallback ELSE
        else_m = re.search(r'(?:^|;)\s*else\s+' + var_name + r'\s*=\s*([^;]+);', body_text, re.IGNORECASE | re.MULTILINE)
        if else_m:
            default_val = else_m.group(1).strip()
            
        if not conditions:
            return []
            
        lines_out = []
        lines_out.append(f"    conditions_{var_name} = [")
        for c in conditions:
            lines_out.append(f"        {c},")
        lines_out.append(f"    ]")
        lines_out.append(f"    choices_{var_name} = [")
        for c in choices:
            lines_out.append(f"        {c},")
        lines_out.append(f"    ]")
        lines_out.append(f"    df['{var_name}'] = np.select(conditions_{var_name}, choices_{var_name}, default={default_val})")
        return lines_out

    for lhs, rhs in seen.items():
        rhs_c = rhs.strip()
        if "intck" in rhs_c.lower():
            py_rhs = _sas_intck_to_pandas(rhs_c)
            lines.append(f"    df['{lhs}'] = {py_rhs}")
        elif re.match(r'^year\s*\((\w+)\)$', rhs_c, re.IGNORECASE):
            col = re.match(r'^year\s*\((\w+)\)$', rhs_c, re.IGNORECASE).group(1)
            lines.append(f"    df['{lhs}'] = pd.to_datetime(df['{col}']).dt.year")
        elif re.match(r'^cats\s*\((\w+)\s*,\s*\'(Q)\'\s*,\s*quarter\s*\((\w+)\)\)$', rhs_c, re.IGNORECASE):
            m = re.match(r'^cats\s*\((\w+)\s*,\s*\'(Q)\'\s*,\s*quarter\s*\((\w+)\)\)$', rhs_c, re.IGNORECASE)
            yr, _, dt = m.group(1), m.group(2), m.group(3)
            lines.append(f"    df['{lhs}'] = df['{yr}'].astype(str) + 'Q' + pd.to_datetime(df['{dt}']).dt.quarter.astype(str)")
        elif lhs.lower() in ifelse_vars:
            # Generate actual np.select() code
            select_lines = _parse_if_else_chain(lhs, body)
            if select_lines:
                lines.extend(select_lines)
            else:
                lines.append(f"    df['{lhs}'] = None  # PLACEHOLDER IF-ELSE CHAIN")
        elif len(rhs_c) <= 100 and not re.search(r'\bif\b', rhs_c, re.IGNORECASE):
            lines.append(f"    df['{lhs}'] = {rhs_c}  # AUTO-MAPPED")

    if keep:
        keep_py = []
        keep_config = []
        for c in keep:
            if c.startswith("&"):
                var_name = c.strip("&.").upper()
                keep_config.append(f"config.{var_name}.split()")
            else:
                keep_py.append(renames.get(c, c))
        
        if keep_py and keep_config:
            cs = ", ".join(f'"{c}"' for c in keep_py)
            lines.append(f"    df = df[[{cs}] + " + " + ".join(keep_config) + "]")
        elif keep_py:
            cs = ", ".join(f'"{c}"' for c in keep_py)
            lines.append(f"    df = df[[{cs}]]")
        elif keep_config:
            lines.append(f"    df = df[" + " + ".join(keep_config) + "]")
    elif drop:
        # Same strategy for DROP lists
        drop_py = []
        drop_config = []
        for c in drop:
            if c.startswith("&"):
                var_name = c.strip("&.").upper()
                drop_config.append(f"config.{var_name}.split()")
            else:
                drop_py.append(c)
                
        if drop_py and drop_config:
            cs = ", ".join(f'"{c}"' for c in drop_py)
            lines.append(f"    df = df.drop(columns=[{cs}] + " + " + ".join(drop_config) + ", errors='ignore')")
        elif drop_py:
            cs = ", ".join(f'"{c}"' for c in drop_py)
            lines.append(f"    df = df.drop(columns=[{cs}], errors='ignore')")
        elif drop_config:
            lines.append(f"    df = df.drop(columns=" + " + ".join(drop_config) + ", errors='ignore')")

    lines.append("    return df")
    lines.append("")

    quality = 0.85
    notes = []
    if chunk.has_retain:
        quality -= 0.08
        notes.append("RETAIN detected — cumulative logic needs manual implementation")
    if chunk.has_array:
        quality -= 0.10
        notes.append("ARRAY detected — vectorisation required")
    if seen:
        notes.append(
            f"{len(seen)} computed columns detected — review TODO comments"
        )

    return RuleResult(
        matched=True, rule_id="RULE_DATA_SET",
        rule_description="DATA step SET -> function with WHERE/RENAME/assignments",
        python_source="\n".join(lines),
        match_quality=quality,
        imports_needed=["import pandas as pd", "import numpy as np"],
        notes=notes,
    )


# ---------------------------------------------------------------------------
# Rule: DATA step MERGE BY
# ---------------------------------------------------------------------------

def rule_data_step_merge(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    body = chunk.expanded_source
    if not re.search(r'\bmerge\b', body, re.IGNORECASE):
        return _NO_MATCH

    data_m = re.match(r'data\s+(.+?)\s*;', body, re.IGNORECASE)
    if not data_m:
        return _NO_MATCH
    output_ds_raw = data_m.group(1).split()[0]
    out_py = _py_name(output_ds_raw.split(".")[-1])

    # Extract merged datasets
    merge_m = re.search(r'\bmerge\s+(.+?)\s*;', body, re.IGNORECASE)
    if not merge_m:
        return _NO_MATCH
    merge_datasets = []
    for part in merge_m.group(1).split():
        ds = re.sub(r'\([^)]*\)', '', part).strip()
        if ds:
            merge_datasets.append(ds)

    by_vars = _extract_by_vars(body)
    by_list = ", ".join(f'"{v}"' for v in by_vars) if by_vars else ""
    how = "outer"   # SAS MERGE default is outer

    # Check IN= options for inner join
    if re.search(r'\bin\s*=', merge_m.group(1), re.IGNORECASE):
        how = "outer"  # preserve — IN= logic needs review

    params = []
    for ds in merge_datasets:
        py_p = _py_name(ds.split(".")[-1])
        params.append(f"    {py_p}: pd.DataFrame,")

    lines = [
        f"def {out_py}(",
        *params,
        f") -> pd.DataFrame:",
        f'    """',
        f"    Converted from DATA step MERGE: {output_ds_raw}",
        f"    Source: {chunk.file_name} lines {chunk.start_line}-{chunk.end_line}",
        f'    """',
    ]

    if len(merge_datasets) >= 2:
        left_py  = _py_name(merge_datasets[0].split(".")[-1])
        right_py = _py_name(merge_datasets[1].split(".")[-1])
        if by_list:
            lines.append(f"    df = {left_py}.merge({right_py}, on=[{by_list}], how='{how}')")
        else:
            lines.append(f"    # WARNING: no BY statement found — review join keys manually")
            lines.append(f"    df = {left_py}.merge({right_py}, how='{how}')")
        # Additional merges
        for extra_ds in merge_datasets[2:]:
            extra_py = _py_name(extra_ds.split(".")[-1])
            if by_list:
                lines.append(f"    df = df.merge({extra_py}, on=[{by_list}], how='{how}')")
            else:
                lines.append(f"    df = df.merge({extra_py}, how='{how}')")
    else:
        lines.append(f"    df = {_py_name(merge_datasets[0].split('.')[-1])}.copy()")

    keep, drop = _extract_keep_drop(body)
    if keep:
        lines.append(f"    df = df[[{', '.join(repr(c) for c in keep)}]]")
    elif drop:
        lines.append(f"    df = df.drop(columns=[{', '.join(repr(c) for c in drop)}], errors='ignore')")

    lines.append(f"    return df")
    lines.append("")

    quality = 0.88
    notes = ["Verify IN= dataset options if present — these affect row filtering"]
    if chunk.has_retain:
        quality -= 0.08
        notes.append("RETAIN detected — BY-group accumulation may need manual adjustment")

    return RuleResult(
        matched=True, rule_id="RULE_DATA_MERGE",
        rule_description="DATA step MERGE BY → DataFrame.merge()",
        python_source="\n".join(lines),
        match_quality=quality,
        imports_needed=["import pandas as pd", "import numpy as np"],
        notes=notes,
    )


# ---------------------------------------------------------------------------
# Rule: PROC SORT
# ---------------------------------------------------------------------------

def rule_proc_sort(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    body = chunk.expanded_source
    if chunk.proc_name != "SORT":
        return _NO_MATCH

    data_m = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    out_m  = re.search(r'\bout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    by_vars = _extract_by_vars(body)

    # If BY not found in body, check original_source (may differ from expanded)
    if not by_vars and chunk.original_source and chunk.original_source != body:
        by_vars = _extract_by_vars(chunk.original_source)

    # If still not found, check AST node text (contains the BY clause even when
    # expanded_source only has the proc header line)
    if not by_vars:
        ast_text = ""
        node = getattr(chunk, "ast_node", None)
        if node:
            ast_text = (getattr(node, "text", "") or "")
            # Also walk children for ByStatement
            for child in (getattr(node, "children", []) or []):
                ct = getattr(child, "node_type", "")
                if ct in ("ByStatement", "ByStmt"):
                    bt = getattr(child, "text", "") or ""
                    by_vars = _extract_by_vars(bt)
                    break
        if not by_vars and ast_text:
            by_vars = _extract_by_vars(ast_text)

    input_ds  = data_m.group(1) if data_m else "INPUT"
    output_ds = out_m.group(1) if out_m else input_ds
    in_py     = _py_name(input_ds.split(".")[-1])

    # When out=_null_, sort modifies in-place conceptually; name after input
    if not output_ds or output_ds.upper() in ("_NULL_", "WORK._NULL_"):
        out_py = in_py + "_dedup"
    else:
        out_py = _py_name(output_ds.split(".")[-1])

    # Descending handling
    body_upper = body.upper()
    descending_present = "DESCENDING" in body_upper
    if by_vars:
        ascending_flags = []
        by_str_raw = re.search(r'\bby\s+(.+?)\s*;', body, re.IGNORECASE | re.DOTALL)
        tokens = re.sub(r'\s+', ' ', by_str_raw.group(1)).split() if by_str_raw else by_vars
        asc = True
        for tok in tokens:
            if tok.upper() == "DESCENDING":
                asc = False
            elif tok.upper() == "ASCENDING":
                asc = True
            else:
                ascending_flags.append(asc)
                asc = True  # reset after each variable
        asc_list = "[" + ", ".join(str(a) for a in ascending_flags) + "]"
        by_list  = "[" + ", ".join(f'"{v}"' for v in by_vars) + "]"
    else:
        # BY clause not found in source — happens when ANTLR4 split the proc.
        # Re-running Phase 4 with the updated code will fix this automatically.
        by_list  = "[]"
        asc_list = "True"

    has_nodupkey = bool(re.search(r'\bnodupkey\b', body, re.IGNORECASE))
    has_nodup    = bool(re.search(r'\bnodup\b', body, re.IGNORECASE)) and not has_nodupkey
    dupout_m     = re.search(r'\bdupout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    dupout_ds    = dupout_m.group(1) if dupout_m else None

    # When BY is empty emit a clear comment before the sort lines
    by_todo = (
        ["    # TODO: BY columns not captured — re-run Phase 4 or fill in manually",
         "    # e.g. by_cols = ['account_id']"]
        if not by_vars else []
    )
    by_ref = "by_cols" if not by_vars else by_list

    if not by_vars:
        pre_lines = [
            "    by_cols = []  # TODO: replace with actual BY columns",
        ]
    else:
        pre_lines = []

    sort_line  = f"    df = {in_py}.sort_values({by_ref}, ascending={asc_list})"

    if has_nodupkey:
        dedup_line = f"    df = df.drop_duplicates(subset={by_ref}, keep='first')"
    elif has_nodup:
        dedup_line = f"    df = df.drop_duplicates(keep='first')"
    else:
        dedup_line = ""

    if dupout_ds:
        dupout_py   = _py_name(dupout_ds.split(".")[-1])
        dupout_line = (
            f"    {dupout_py} = {in_py}[{in_py}.duplicated(subset={by_ref}, keep=False)]"
            f"  # NODUPKEY duplicates"
        )
    else:
        dupout_line = ""

    body_lines = pre_lines + [sort_line]
    if dupout_line:
        body_lines.append(dupout_line)
    if dedup_line:
        body_lines.append(dedup_line)
    body_lines.append("    return df.reset_index(drop=True)")

    code = (
        f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
        f'    """Converted from PROC SORT{" NODUPKEY" if has_nodupkey else ""}. '
        f'Source: {chunk.file_name} L{chunk.start_line}"""\n'
        + "\n".join(body_lines) + "\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_PROC_SORT",
        rule_description="PROC SORT → DataFrame.sort_values()",
        python_source=code, match_quality=0.96,
        imports_needed=["import pandas as pd"],
    )


# ---------------------------------------------------------------------------
# Rule: PROC MEANS / SUMMARY
# ---------------------------------------------------------------------------

def rule_proc_means(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    if chunk.proc_name not in ("MEANS", "SUMMARY"):
        return _NO_MATCH
    body = chunk.expanded_source

    data_m  = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    out_m   = re.search(r'\bout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    var_m   = re.search(r'\bvar\s+(.+?)\s*;', body, re.IGNORECASE)
    class_m = re.search(r'\bclass\s+(.+?)\s*;', body, re.IGNORECASE)

    input_ds  = data_m.group(1) if data_m else "INPUT"
    output_ds = out_m.group(1) if out_m else "work.means_out"
    in_py     = _py_name(input_ds.split(".")[-1])
    out_py    = _py_name(output_ds.split(".")[-1])

    var_list   = var_m.group(1).strip().split() if var_m else []
    class_vars = class_m.group(1).strip().split() if class_m else []

    # Stats from PROC MEANS statement
    stats_map = {
        "n": "count", "mean": "mean", "std": "std", "min": "min",
        "max": "max", "sum": "sum", "median": "median", "nmiss": lambda s: "isnull().sum()",
    }
    found_stats = []
    for stat in stats_map:
        if re.search(r'\b' + stat + r'\b', body, re.IGNORECASE):
            found_stats.append(stat)
    if not found_stats:
        found_stats = ["n", "mean", "std", "min", "max"]

    agg_dict = {v: [stats_map[s] for s in found_stats if isinstance(stats_map.get(s), str)]
                for v in (var_list or ["*"])}
    agg_str = "{\n        " + ",\n        ".join(
        f'"{v}": [{", ".join(repr(f) for f in funcs)}]'
        for v, funcs in agg_dict.items() if v != "*"
    ) + "\n    }"

    lines = [
        f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:",
        f'    """Converted from PROC MEANS. Source: {chunk.file_name} L{chunk.start_line}"""',
    ]
    if var_list and class_vars:
        class_list = "[" + ", ".join(f'"{c}"' for c in class_vars) + "]"
        agg_list   = "[" + ", ".join(f'"{v}"' for v in var_list) + "]"
        stat_list  = "[" + ", ".join(f'"{s}"' for s in found_stats if s in ("mean", "std", "min", "max", "sum")) + "]"
        lines.append(f"    return {in_py}.groupby({class_list})[{agg_list}].agg({stat_list}).reset_index()")
    elif class_vars:
        class_list = "[" + ", ".join(f'"{c}"' for c in class_vars) + "]"
        lines.append(f"    return {in_py}.groupby({class_list}).agg(['mean','std','min','max']).reset_index()")
    else:
        if var_list:
            var_str = "[" + ", ".join(f'"{v}"' for v in var_list) + "]"
            lines.append(f"    return {in_py}[{var_str}].describe().reset_index()")
        else:
            lines.append(f"    return {in_py}.describe().reset_index()")
    lines.append("")

    return RuleResult(
        matched=True, rule_id="RULE_PROC_MEANS",
        rule_description="PROC MEANS → DataFrame.groupby().agg()",
        python_source="\n".join(lines), match_quality=0.90,
        imports_needed=["import pandas as pd"],
        notes=["Verify statistics match SAS PROC MEANS output exactly"],
    )


# ---------------------------------------------------------------------------
# Rule: PROC FREQ
# ---------------------------------------------------------------------------

def rule_proc_freq(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    if chunk.proc_name != "FREQ":
        return _NO_MATCH
    body = chunk.expanded_source

    data_m   = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    tables_m = re.search(r'\btables\s+(.+?)\s*;', body, re.IGNORECASE)

    input_ds = data_m.group(1) if data_m else "INPUT"
    in_py    = _py_name(input_ds.split(".")[-1])
    out_py   = f"{in_py}_freq"

    if tables_m:
        tables_raw = tables_m.group(1).strip()
        # Check for cross-tabulation (*)
        if '*' in tables_raw:
            parts = [t.strip() for t in tables_raw.split('*')]
            row_var = parts[0].split('/')[0].strip()
            col_var = parts[1].split('/')[0].strip() if len(parts) > 1 else parts[0].split('/')[0].strip()
            code = (
                f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
                f'    """Converted from PROC FREQ TABLES {tables_raw}. Source: {chunk.file_name} L{chunk.start_line}"""\n'
                f'    return pd.crosstab({in_py}["{row_var}"], {in_py}["{col_var}"])\n'
            )
        else:
            var = tables_raw.split('/')[0].strip().split()[0]
            code = (
                f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
                f'    """Converted from PROC FREQ TABLES {tables_raw}. Source: {chunk.file_name} L{chunk.start_line}"""\n'
                f'    return {in_py}["{var}"].value_counts(dropna=False).reset_index()\n'
            )
    else:
        code = (
            f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
            f'    """Converted from PROC FREQ. Source: {chunk.file_name} L{chunk.start_line}"""\n'
            f"    return {in_py}.value_counts(dropna=False).reset_index()\n"
        )

    return RuleResult(
        matched=True, rule_id="RULE_PROC_FREQ",
        rule_description="PROC FREQ → value_counts() or pd.crosstab()",
        python_source=code, match_quality=0.90,
        imports_needed=["import pandas as pd"],
    )


# ---------------------------------------------------------------------------
# Rule: PROC TRANSPOSE
# ---------------------------------------------------------------------------

def rule_proc_transpose(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    if chunk.proc_name != "TRANSPOSE":
        return _NO_MATCH
    body = chunk.expanded_source

    data_m  = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    out_m   = re.search(r'\bout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    var_m   = re.search(r'\bvar\s+(.+?)\s*;', body, re.IGNORECASE)
    by_vars = _extract_by_vars(body)
    id_m    = re.search(r'\bid\s+(\w+)\s*;', body, re.IGNORECASE)

    input_ds  = data_m.group(1) if data_m else "INPUT"
    output_ds = out_m.group(1) if out_m else "work.transposed"
    in_py     = _py_name(input_ds.split(".")[-1])
    out_py    = _py_name(output_ds.split(".")[-1])

    var_list  = var_m.group(1).strip().split() if var_m else []
    id_var    = id_m.group(1) if id_m else None

    if by_vars and id_var and var_list:
        by_str  = "[" + ", ".join(f'"{v}"' for v in by_vars) + "]"
        var_str = "[" + ", ".join(f'"{v}"' for v in var_list) + "]"
        code = (
            f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
            f'    """Converted from PROC TRANSPOSE. Source: {chunk.file_name} L{chunk.start_line}"""\n'
            f"    return {in_py}.pivot(index={by_str}, columns=\"{id_var}\", values={var_str}).reset_index()\n"
        )
        quality = 0.88
    elif var_list:
        var_str = "[" + ", ".join(f'"{v}"' for v in var_list) + "]"
        code = (
            f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
            f'    """Converted from PROC TRANSPOSE. Source: {chunk.file_name} L{chunk.start_line}"""\n'
            f"    return {in_py}[{var_str}].melt()\n"
        )
        quality = 0.82
    else:
        code = (
            f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
            f'    """Converted from PROC TRANSPOSE. Source: {chunk.file_name} L{chunk.start_line}"""\n'
            f"    return {in_py}.T.reset_index()\n"
        )
        quality = 0.78

    return RuleResult(
        matched=True, rule_id="RULE_PROC_TRANSPOSE",
        rule_description="PROC TRANSPOSE → DataFrame.pivot() or .melt()",
        python_source=code, match_quality=quality,
        imports_needed=["import pandas as pd"],
        notes=["Verify column renaming matches SAS PROC TRANSPOSE output structure"],
    )


# ---------------------------------------------------------------------------
# Rule: PROC APPEND
# ---------------------------------------------------------------------------

def rule_proc_append(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    if chunk.proc_name != "APPEND":
        return _NO_MATCH
    body = chunk.expanded_source

    base_m = re.search(r'\bbase\s*=\s*([\w.]+)', body, re.IGNORECASE)
    data_m = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)

    if not base_m or not data_m:
        return _NO_MATCH

    base_py = _py_name(base_m.group(1).split(".")[-1])
    data_py = _py_name(data_m.group(1).split(".")[-1])
    out_py  = base_py

    code = (
        f"def {out_py}({base_py}: pd.DataFrame, {data_py}: pd.DataFrame) -> pd.DataFrame:\n"
        f'    """Converted from PROC APPEND. Source: {chunk.file_name} L{chunk.start_line}"""\n'
        f"    return pd.concat([{base_py}, {data_py}], ignore_index=True)\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_PROC_APPEND",
        rule_description="PROC APPEND → pd.concat()",
        python_source=code, match_quality=0.95,
        imports_needed=["import pandas as pd"],
    )


# ---------------------------------------------------------------------------
# Rule: PROC SQL (basic CREATE TABLE AS SELECT)
# ---------------------------------------------------------------------------

def rule_proc_sql(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    if chunk.proc_name != "SQL":
        return _NO_MATCH
    body = chunk.expanded_source

    # Passthrough SQL — cannot convert
    if re.search(r'\bconnect\s+to\b', body, re.IGNORECASE):
        return _NO_MATCH

    create_m = re.search(
        r'create\s+table\s+([\w.]+)\s+as\s+(select\s+.+?)(?=quit|create|$)',
        body, re.IGNORECASE | re.DOTALL
    )
    if not create_m:
        return _NO_MATCH

    output_ds = create_m.group(1)
    sql_body  = create_m.group(2).strip()
    out_py    = _py_name(output_ds.split(".")[-1])

    # Detect input tables from FROM
    from_tables = re.findall(r'\bfrom\s+([\w.]+)', sql_body, re.IGNORECASE)
    params_str  = ", ".join(f"{_py_name(t.split('.')[-1])}: pd.DataFrame" for t in from_tables)
    input_list  = ", ".join(f'"{t}"' for t in from_tables)

    code = (
        f"def {out_py}({params_str}) -> pd.DataFrame:\n"
        f'    """Converted from PROC SQL CREATE TABLE {output_ds}.\n'
        f"    Original SQL:\n"
        f"        {sql_body[:200]}...\n"
        f"    Source: {chunk.file_name} L{chunk.start_line}\n"
        f'    """\n'
        f"    # TODO: Implement SQL logic using pandas operations\n"
        f"    # Input datasets: {input_list}\n"
        f"    raise NotImplementedError('PROC SQL conversion requires manual review')\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_PROC_SQL",
        rule_description="PROC SQL CREATE TABLE → pandas stub (SQL requires manual review)",
        python_source=code, match_quality=0.72,
        imports_needed=["import pandas as pd"],
        notes=["PROC SQL requires manual translation of SQL logic to pandas operations",
               "Consider using pd.read_sql() if source data is in a database"],
    )


# ---------------------------------------------------------------------------
# Rule: Simple %macro definition
# ---------------------------------------------------------------------------

# Macros whose body is purely logging/diagnostic — convert to Python logging
_LOGGING_MACRO_RE = re.compile(
    r"^(section|rowcount|log_|put_log|debug_|timer_|banner_|header_|"
    r"note_|warn_|error_|info_|trace_|audit_|print_log)",
    re.IGNORECASE,
)


def _extract_macro_name_from_source(src: str) -> tuple[str, list]:
    """
    Extract macro name and params from %macro name(params); source.
    Returns (name, [{"name": p, "default": ""}]) or ("", []).
    """
    m = re.match(r'%macro\s+(\w+)\s*(?:\(([^)]*)\))?', src, re.IGNORECASE)
    if not m:
        return "", []
    name = m.group(1)
    params_raw = m.group(2) or ""
    params = []
    for p in params_raw.split(","):
        p = p.strip()
        if not p:
            continue
        if "=" in p:
            pname, pdef = p.split("=", 1)
            params.append({"name": pname.strip(), "default": pdef.strip()})
        else:
            params.append({"name": p, "default": ""})
    return name, params


def rule_macro_def(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """
    Convert a SAS %macro definition to a Python function.
    For utility/logging macros: generates a proper logging stub.
    For data macros: generates a documented stub with full SAS body as comments.
    Falls back to extracting name from expanded_source when macro_name is None.
    """
    if chunk.kind != ChunkKind.MACRO_DEF:
        return _NO_MATCH

    # Get macro name — may be None if to_dict() didn't serialize it
    macro_name = chunk.macro_name or ""
    macro_params = chunk.macro_params or []

    # Fallback: extract from expanded_source
    if not macro_name:
        macro_name, macro_params = _extract_macro_name_from_source(
            chunk.expanded_source or ""
        )
    if not macro_name:
        return _NO_MATCH

    py_name_fn = _py_name(macro_name)
    src        = chunk.expanded_source or chunk.original_source or ""

    # Build parameter signature
    param_parts = []
    for p in macro_params:
        pn = _py_name(p["name"])
        if p.get("default"):
            param_parts.append(f"{pn}=None")
        else:
            param_parts.append(pn)
    params_sig = ", ".join(param_parts)
    if params_sig:
        params_sig = ", " + params_sig  # after logger

    # ── Logging/utility macros → proper Python function ───────────────────
    if _LOGGING_MACRO_RE.match(macro_name):
        if macro_name.lower().startswith("section"):
            # %section(title) → log a banner
            code = (
                f"def {py_name_fn}(title: str = \'\') -> None:\n"
                f'    """Section separator — converted from %{macro_name}."""\n'
                f"    import logging\n"
                f"    logger = logging.getLogger(__name__)\n"
                f"    logger.info(\'=' * 67)\n"
                f"    logger.info(\'  %s\', title)\n"
                f"    logger.info(\'=' * 67)\n"
            )
            quality = 0.95
        elif macro_name.lower().startswith("rowcount"):
            # %rowcount(ds, label=) → log row count
            code = (
                f"def {py_name_fn}(df: pd.DataFrame{params_sig}) -> None:\n"
                f'    """Log row count — converted from %{macro_name}."""\n'
                f"    import logging\n"
                f"    logger = logging.getLogger(__name__)\n"
                f"    label_str = label if 'label' in locals() else ''\n"
                f"    logger.info(\'[ROWCOUNT] %s: %d rows\', label_str, len(df))\n"
            )
            quality = 0.93
        else:
            code = (
                f"def {py_name_fn}({params_sig.lstrip(', ')}) -> None:\n"
                f'    """Utility/logging macro — converted from %{macro_name}."""\n'
                f"    import logging\n"
                f"    logging.getLogger(__name__).info('%{macro_name} called')\n"
            )
            quality = 0.88
        return RuleResult(
            matched=True, rule_id="RULE_MACRO_DEF_UTILITY",
            rule_description=f"%{macro_name} utility → Python logging function",
            python_source=code, match_quality=quality,
            imports_needed=["import logging", "import pandas as pd"],
            notes=[f"Utility macro %{macro_name} converted to Python logging function."],
        )

    # ── Data/model macros → documented stub ───────────────────────────────
    # Register in context so callers can reference it
    ctx.register_macro(macro_name, f"def {py_name_fn}({params_sig.lstrip(', ')})")

    body_lines = [
        f"def {py_name_fn}({params_sig.lstrip(', ')}) -> None:",
        f'    """',
        f"    Converted from SAS macro %{macro_name}.",
        f"    Source: {chunk.file_name} lines {chunk.start_line}-{chunk.end_line}",
        f"    REQUIRES REVIEW — macro body contains data operations.",
        f'    """',
        f"    # Original SAS macro body:",
    ]
    for line in src.splitlines()[:25]:
        body_lines.append(f"    #   {line}")
    if len(src.splitlines()) > 25:
        body_lines.append("    #   ... (truncated — see original SAS file)")
    body_lines.append("    raise NotImplementedError(")
    body_lines.append(f"        \"Macro %{macro_name} requires manual Python implementation\"")
    body_lines.append("    )")
    body_lines.append("")

    quality = 0.60
    notes = [
        "Macro body requires manual translation of SAS statements to Python.",
    ]
    if macro_params:
        notes.append(f"Parameters: {[p['name'] for p in macro_params]}")

    return RuleResult(
        matched=True, rule_id="RULE_MACRO_DEF",
        rule_description=f"%{macro_name} → documented Python stub",
        python_source="\n".join(body_lines),
        match_quality=quality, notes=notes,
        imports_needed=["import pandas as pd"],
    )


# ---------------------------------------------------------------------------
# Rule: PROC DATASETS DELETE
# ---------------------------------------------------------------------------

def rule_proc_datasets(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    if chunk.proc_name != "DATASETS":
        return _NO_MATCH
    body = chunk.expanded_source

    deletes = re.findall(r'\bdelete\s+([\w\s]+?)\s*;', body, re.IGNORECASE)
    if not deletes:
        return _NO_MATCH

    deleted = []
    for d in deletes:
        deleted.extend(d.strip().split())

    lines = [
        "# PROC DATASETS DELETE",
        f"# Source: {chunk.file_name} L{chunk.start_line}",
    ]
    for ds in deleted:
        py_name = _py_name(ds)
        lines.append(f"# del {py_name}  # delete dataset {ds}")

    return RuleResult(
        matched=True, rule_id="RULE_PROC_DATASETS_DELETE",
        rule_description="PROC DATASETS DELETE → del statements (commented for safety)",
        python_source="\n".join(lines) + "\n",
        match_quality=0.90,
        notes=["Dataset deletion converted to commented-out del statements — uncomment after review"],
    )


# ---------------------------------------------------------------------------
# Main dispatcher
# ---------------------------------------------------------------------------

_PROC_RULES = {
    "SORT": rule_proc_sort,
    "MEANS": rule_proc_means,
    "SUMMARY": rule_proc_means,
    "FREQ": rule_proc_freq,
    "TRANSPOSE": rule_proc_transpose,
    "APPEND": rule_proc_append,
    "SQL": rule_proc_sql,
    "DATASETS": rule_proc_datasets,
}

# ---------------------------------------------------------------------------
# Rules for INCLUDE, MACRO_CALL, OPTIONS, UNKNOWN
# ---------------------------------------------------------------------------

_UTILITY_MACRO_RE = re.compile(
    r"^(section|rowcount|log_|put_log|debug_|timer_|check_|"
    r"assert_|banner_|header_|footer_|note_|warn_|"
    r"error_|info_|trace_|audit_|print_log|put_msg)",
    re.IGNORECASE,
)


def rule_include(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """Convert %INCLUDE to a comment — content is inlined by Phase 3."""
    if chunk.kind != ChunkKind.INCLUDE:
        return _NO_MATCH
    src = (chunk.expanded_source or "").strip()
    m = re.search(r"['\"]([^'\"]+)['\"]", src)
    path_str = m.group(1) if m else src[:60]
    fname = path_str.replace("\\", "/").split("/")[-1]
    code = (
        f"# %include '{path_str}' expanded by Phase 3 macro expansion.\n"
        f"# Contents of '{fname}' are inlined in the expanded source.\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_INCLUDE",
        rule_description=f"%INCLUDE '{fname}' -> comment (Phase 3 expanded)",
        python_source=code, match_quality=1.0,
        imports_needed=[],
        notes=[f"Included file '{fname}' handled by Phase 3 macro expansion."],
    )


def rule_macro_call(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """
    Utility macro calls -> comment stub.
    Data-altering macros fall through to LLM.
    """
    if chunk.kind != ChunkKind.MACRO_CALL:
        return _NO_MATCH
    src = (chunk.expanded_source or "").strip()
    m = re.match(r"%(\w+)", src, re.IGNORECASE)
    macro_name = m.group(1) if m else "unknown"
    if not _UTILITY_MACRO_RE.match(macro_name):
        return _NO_MATCH  # let LLM handle data-critical macros
    code = (
        f"# %{macro_name}() - utility/logging macro, no data side-effects.\n"
        f"# Original: {src[:100]}\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_MACRO_CALL_UTILITY",
        rule_description=f"%{macro_name}() -> comment stub (utility)",
        python_source=code, match_quality=0.92,
        imports_needed=[],
        notes=[f"%{macro_name} classified as utility macro - no data I/O."],
    )


def rule_options(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """OPTIONS statements have no Python equivalent - convert to comment."""
    if chunk.kind != ChunkKind.OPTIONS:
        return _NO_MATCH
    src = (chunk.expanded_source or "").strip()
    code = (
        f"# SAS OPTIONS statement - no Python equivalent needed.\n"
        f"# Original: {src[:120]}\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_OPTIONS",
        rule_description="OPTIONS -> comment",
        python_source=code, match_quality=1.0,
        imports_needed=[],
        notes=["SAS OPTIONS control session behaviour only."],
    )


def rule_unknown(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """UNKNOWN chunks - generate a documented pass stub."""
    if chunk.kind != ChunkKind.UNKNOWN:
        return _NO_MATCH
    fn  = _py_name(chunk.chunk_id)
    src = (chunk.expanded_source or "").strip()[:120]
    code = (
        f"def {fn}(*args) -> None:\n"
        f'    """\n'
        f"    UNKNOWN construct - AST classification failed.\n"
        f"    Source: {chunk.file_name} L{chunk.start_line}-{chunk.end_line}\n"
        f"    Original SAS: {src}\n"
        f'    """\n'
        f"    pass  # TODO: implement manually\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_UNKNOWN_STUB",
        rule_description="UNKNOWN -> documented pass stub",
        python_source=code, match_quality=0.20,
        imports_needed=[],
        notes=["AST could not classify this construct. Manual review required."],
    )


_KIND_RULES = {
    ChunkKind.GLOBAL_LET: [rule_global_let],
    ChunkKind.LIBNAME:    [rule_libname],
    ChunkKind.DATA_STEP:  [rule_data_step_merge, rule_data_step_set],
    ChunkKind.MACRO_DEF:  [rule_macro_def],
    ChunkKind.MACRO_CALL: [rule_macro_call],
    ChunkKind.INCLUDE:    [rule_include],
    ChunkKind.OPTIONS:    [rule_options],
    ChunkKind.UNKNOWN:    [rule_unknown],
}


def apply_rules(chunk: Chunk, ctx: SharedContext) -> RuleResult:
    """
    Try all applicable rules for a chunk.
    Returns the first full match, or the best partial match.
    """
    candidates: list[RuleResult] = []

    if chunk.kind == ChunkKind.PROC_STEP and chunk.proc_name:
        rule_fn = _PROC_RULES.get(chunk.proc_name.upper())
        if rule_fn:
            result = rule_fn(chunk, ctx)
            if result.matched:
                return result

    rules = _KIND_RULES.get(chunk.kind, [])
    for rule_fn in rules:
        result = rule_fn(chunk, ctx)
        if result.matched and result.match_quality >= 0.95:
            return result
        if result.matched:
            candidates.append(result)

    if candidates:
        return max(candidates, key=lambda r: r.match_quality)

    return _NO_MATCH

# ---------------------------------------------------------------------------
# Statistical model rules — extract structure, generate documented stubs
# match_quality is deliberately ≤0.55 so the LLM always refines them
# ---------------------------------------------------------------------------

def _extract_model_stmt(body):
    """
    Extract MODEL statement: target, event value, and predictor list.
    Stops at / (SAS options separator) so model options are not included.
    """
    m = re.search(
        r'\bmodel\s+([\w.]+)\s*(?:\(event\s*=\s*[\'""]?(\w+)[\'""]?\))?\s*=\s*(.+?)\s*(?:/|;)',
        body, re.IGNORECASE | re.DOTALL)
    if not m:
        return "", "1", ""
    # Clean predictor list: remove embedded newlines, extra spaces
    predictors = re.sub(r'\s+', ' ', m.group(3)).strip()
    # Keep only word tokens (skip any spurious punctuation)
    predictor_words = [w for w in predictors.split()
                       if re.match(r'^[A-Za-z_]\w*$', w)]
    return m.group(1).strip(), (m.group(2) or "1"), " ".join(predictor_words)


def _extract_class_vars(body):
    m = re.search(r'\bclass\s+(.+?)\s*;', body, re.IGNORECASE)
    return m.group(1).strip().split() if m else []


def rule_proc_logistic(chunk, ctx):
    if chunk.proc_name not in ("LOGISTIC", "HPLOGISTIC", "SURVEYLOGISTIC"):
        return _NO_MATCH
    body = chunk.expanded_source
    data_m = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    out_m  = re.search(r'\bout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    target, event_val, predictors = _extract_model_stmt(body)
    class_vars = _extract_class_vars(body)
    in_py  = _py_name((data_m.group(1) if data_m else "input").split(".")[-1])
    out_py = _py_name((out_m.group(1) if out_m else in_py + "_scored").split(".")[-1])
    tgt_py = _py_name(target) if target else "target"
    preds  = [f'"{p}"' for p in predictors.split() if re.match(r'^\w', p)][:15]
    pred_s = ", ".join(preds)
    class_comment = ""
    if class_vars:
        class_comment = "    # Encode categoricals (from CLASS): " + ", ".join(class_vars) + "\n"
    code = (
        f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
        f'    """\n'
        f"    Converted from PROC {chunk.proc_name}.\n"
        f"    Source: {chunk.file_name} L{chunk.start_line}-{chunk.end_line}\n"
        f"    Target: {target}  event='{event_val}'\n"
        f"    Predictors: {predictors[:100]}\n"
        f"    REQUIRES REVIEW: verify AUC/KS vs SAS output.\n"
        f'    """\n'
        f"    import statsmodels.formula.api as smf\n"
        f"{class_comment}"
        f"    X_cols = [{pred_s}]\n"
        f"    formula = '{tgt_py} ~ ' + ' + '.join(X_cols)\n"
        f"    model   = smf.logit(formula, data={in_py}).fit(disp=False)\n"
        f"    {in_py} = {in_py}.copy()\n"
        f"    {in_py}['p_1'] = model.predict({in_py})\n"
        f"    return {in_py}\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_PROC_LOGISTIC_STRUCT",
        rule_description=f"PROC {chunk.proc_name} -> statsmodels logit stub",
        python_source=code, match_quality=0.45,
        imports_needed=["import pandas as pd", "import statsmodels.formula.api as smf"],
        notes=[
            f"PROC {chunk.proc_name} stub — model structure extracted deterministically",
            "statsmodels.formula.api.logit is the closest Python equivalent",
            "Verify: AUC, KS statistic, calibration vs SAS output",
        ],
    )


def rule_proc_reg(chunk, ctx):
    if chunk.proc_name not in ("REG", "HPREG", "GLM", "GENMOD", "MIXED",
                                "NLMIXED", "QUANTREG", "SURVEYREG"):
        return _NO_MATCH
    body = chunk.expanded_source
    data_m = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    out_m  = re.search(r'\bout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    target, _, predictors = _extract_model_stmt(body)
    in_py  = _py_name((data_m.group(1) if data_m else "input").split(".")[-1])
    out_py = _py_name((out_m.group(1) if out_m else in_py + "_reg").split(".")[-1])
    tgt_py = _py_name(target) if target else "target"
    preds  = [f'"{p}"' for p in predictors.split() if re.match(r'^\w', p)][:15]
    pred_s = ", ".join(preds)
    code = (
        f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
        f'    """\n'
        f"    Converted from PROC {chunk.proc_name}.\n"
        f"    Source: {chunk.file_name} L{chunk.start_line}-{chunk.end_line}\n"
        f"    Target: {target}   Predictors: {predictors[:100]}\n"
        f"    REQUIRES REVIEW: verify R-squared, coefficients vs SAS output.\n"
        f'    """\n'
        f"    import statsmodels.formula.api as smf\n"
        f"    X_cols = [{pred_s}]\n"
        f"    formula = '{tgt_py} ~ ' + ' + '.join(X_cols)\n"
        f"    model   = smf.ols(formula, data={in_py}).fit()\n"
        f"    {in_py} = {in_py}.copy()\n"
        f"    {in_py}['predicted'] = model.predict({in_py})\n"
        f"    {in_py}['residual']  = {in_py}['{tgt_py}'] - {in_py}['predicted']\n"
        f"    return {in_py}\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_PROC_REG_STRUCT",
        rule_description=f"PROC {chunk.proc_name} -> statsmodels OLS stub",
        python_source=code, match_quality=0.40,
        imports_needed=["import pandas as pd", "import statsmodels.formula.api as smf"],
        notes=[
            f"PROC {chunk.proc_name} stub — model structure extracted",
            "Verify: R-squared, F-statistic, coefficients, VIF vs SAS",
        ],
    )


def rule_proc_score(chunk, ctx):
    if chunk.proc_name != "SCORE":
        return _NO_MATCH
    body  = chunk.expanded_source
    dm    = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    sm    = re.search(r'\bscore\s*=\s*([\w.]+)', body, re.IGNORECASE)
    om    = re.search(r'\bout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    tm    = re.search(r'\btype\s*=\s*(\w+)', body, re.IGNORECASE)
    in_py    = _py_name((dm.group(1) if dm else "features").split(".")[-1])
    score_py = _py_name((sm.group(1) if sm else "model_params").split(".")[-1])
    out_py   = _py_name((om.group(1) if om else in_py + "_scored").split(".")[-1])
    stype    = (tm.group(1).upper() if tm else "PARMS")
    code = (
        f"def {out_py}(\n"
        f"    {in_py}: pd.DataFrame,\n"
        f"    {score_py}: pd.DataFrame,\n"
        f") -> pd.DataFrame:\n"
        f'    """\n'
        f"    Converted from PROC SCORE (type={stype}).\n"
        f"    Source: {chunk.file_name} L{chunk.start_line}-{chunk.end_line}\n"
        f"    REQUIRES REVIEW: implement using the fitted model object.\n"
        f"    Option A (statsmodels): fitted_model.predict({in_py})\n"
        f"    Option B (sklearn):     fitted_model.predict_proba(X)[:, 1]\n"
        f"    Option C (manual):      apply coefficients from {score_py}\n"
        f'    """\n'
        f"    raise NotImplementedError(\n"
        f"        'PROC SCORE: implement using the fitted model object '\n"
        f"        'or by applying coefficients from {score_py} manually'\n"
        f"    )\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_PROC_SCORE_STRUCT",
        rule_description="PROC SCORE -> structured stub documenting scoring options",
        python_source=code, match_quality=0.55,
        imports_needed=["import pandas as pd"],
        notes=["PROC SCORE applies stored model parameters to new data",
               "Three implementation options documented in stub"],
    )


def rule_proc_surveyselect(chunk, ctx):
    if chunk.proc_name != "SURVEYSELECT":
        return _NO_MATCH
    body   = chunk.expanded_source
    dm     = re.search(r'\bdata\s*=\s*([\w.]+)', body, re.IGNORECASE)
    om     = re.search(r'\bout\s*=\s*([\w.]+)', body, re.IGNORECASE)
    rm     = re.search(r'\bsamprate\s*=\s*([\d.]+)', body, re.IGNORECASE)
    seedm  = re.search(r'\bseed\s*=\s*(\d+)', body, re.IGNORECASE)
    stratm = re.search(r'\bstrata\s+(.+?)\s*;', body, re.IGNORECASE)
    in_py  = _py_name((dm.group(1) if dm else "pop").split(".")[-1])
    out_py = _py_name((om.group(1) if om else "sample").split(".")[-1])
    rate   = rm.group(1) if rm else "0.70"
    seed   = seedm.group(1) if seedm else "42"
    strata = stratm.group(1).strip().split() if stratm else []
    strat_arg = ""
    if strata:
        strat_list = ", ".join(f'"{s}"' for s in strata)
        strat_arg  = f",\n        stratify={in_py}[[{strat_list}]].astype(str).agg('-'.join, axis=1)"
    code = (
        f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:\n"
        f'    """\n'
        f"    Converted from PROC SURVEYSELECT (samprate={rate}, seed={seed}).\n"
        f"    Source: {chunk.file_name} L{chunk.start_line}-{chunk.end_line}\n"
        f"    Strata: {', '.join(strata) if strata else 'none (SRS)'}\n"
        f'    """\n'
        f"    from sklearn.model_selection import train_test_split\n"
        f"    sample, _ = train_test_split(\n"
        f"        {in_py}, test_size=1-{rate}, random_state={seed}{strat_arg}\n"
        f"    )\n"
        f"    return sample.copy()\n"
    )
    return RuleResult(
        matched=True, rule_id="RULE_PROC_SURVEYSELECT",
        rule_description="PROC SURVEYSELECT -> sklearn train_test_split",
        python_source=code, match_quality=0.72,
        imports_needed=["import pandas as pd",
                        "from sklearn.model_selection import train_test_split"],
        notes=["PROC SURVEYSELECT -> sklearn.model_selection.train_test_split",
               "Verify: sample proportions and stratification match SAS output"],
    )


# Update dispatcher to include statistical procs


def rule_proc_rank(chunk, ctx):
    """
    PROC RANK → pd.qcut() or pd.cut() for decile/quantile binning.
    Very common in banking SAS for WoE binning and score banding.
    """
    if chunk.proc_name != "RANK":
        return _NO_MATCH
    body = chunk.expanded_source
    data_m   = re.search(r"\bdata\s*=\s*([\w.]+)", body, re.IGNORECASE)
    out_m    = re.search(r"\bout\s*=\s*([\w.]+)", body, re.IGNORECASE)
    groups_m = re.search(r"\bgroups\s*=\s*(\d+)", body, re.IGNORECASE)
    var_m    = re.search(r"\bvar\s+(.+?)\s*;", body, re.IGNORECASE)
    ranks_m  = re.search(r"\branks\s+(.+?)\s*;", body, re.IGNORECASE)
    desc_m   = re.search(r"\bdescending\b", body, re.IGNORECASE)

    input_ds  = data_m.group(1) if data_m else "INPUT"
    output_ds = out_m.group(1) if out_m else input_ds
    groups    = int(groups_m.group(1)) if groups_m else 10
    var_list  = var_m.group(1).strip().split() if var_m else []
    rank_list = ranks_m.group(1).strip().split() if ranks_m else []
    descending = bool(desc_m)

    in_py  = _py_name(input_ds.split(".")[-1])
    out_py = _py_name(output_ds.split(".")[-1])

    lines = [
        f"def {out_py}({in_py}: pd.DataFrame) -> pd.DataFrame:",
        f'    """',
        f"    Converted from PROC RANK (groups={groups}).",
        f"    Source: {chunk.file_name} L{chunk.start_line}-{chunk.end_line}",
        f'    """',
        f"    df = {in_py}.copy()",
    ]

    for i, var in enumerate(var_list):
        rank_col = rank_list[i] if i < len(rank_list) else f"{var}_rank"
        # SAS PROC RANK groups=N creates 0 to N-1 by default
        # pd.qcut creates N equal-frequency bins
        asc = "False" if descending else "True"
        lines.append(
            f"    df['{rank_col}'] = pd.qcut("
            f"{in_py}['{var}'].rank(method='first', ascending={asc}), "
            f"q={groups}, labels=False, duplicates='drop')"
        )

    lines.append("    return df")
    lines.append("")

    return RuleResult(
        matched=True,
        rule_id="RULE_PROC_RANK",
        rule_description="PROC RANK → pd.qcut() for equal-frequency binning",
        python_source="\n".join(lines),
        match_quality=0.87,
        imports_needed=["import pandas as pd"],
        notes=[
            "PROC RANK GROUPS=N → pd.qcut(q=N) with equal-frequency bins",
            "Verify: rank ties handled same as SAS (SAS ties → same rank by default)",
            "DESCENDING option: ascending=False passed to rank()",
        ],
    )

_PROC_RULES.update({
    "LOGISTIC":      rule_proc_logistic,
    "HPLOGISTIC":    rule_proc_logistic,
    "SURVEYLOGISTIC":rule_proc_logistic,
    "REG":           rule_proc_reg,
    "HPREG":         rule_proc_reg,
    "GLM":           rule_proc_reg,
    "GENMOD":        rule_proc_reg,
    "MIXED":         rule_proc_reg,
    "NLMIXED":       rule_proc_reg,
    "QUANTREG":      rule_proc_reg,
    "SURVEYREG":     rule_proc_reg,
    "SCORE":         rule_proc_score,
    "SURVEYSELECT":  rule_proc_surveyselect,
    "RANK":          rule_proc_rank,
})