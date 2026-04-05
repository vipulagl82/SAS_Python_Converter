"""
phase4/ast_generator.py — Build typed Chunk objects from expanded SAS source.

Two-path architecture
---------------------
Path A (ANTLR4 — preferred)
    If setup_antlr.py has been run and the generated parser is present:
    1. parse_sas_source() → ASTNode tree (full structural parse)
    2. _chunks_from_ast() → list[Chunk]  (one chunk per top-level node)
    The AST is stored in the Chunk and also in session state for the UI tree view.

Path B (Boundary scanner — fallback)
    If ANTLR4 is not available:
    1. BoundaryScanner.scan() → list[boundary dicts]
    2. _chunks_from_boundaries() → list[Chunk]
    The boundary scanner produces the same Chunk objects but without
    the internal sub-statement tree.

Both paths produce identical Chunk dataclasses. The ANTLR4 path additionally
populates chunk.ast_node with the typed ASTNode subtree for that chunk.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Optional

from phase4.chunk_types import Chunk, ChunkKind, SharedContext, DatasetSchema
from phase4.ast_nodes import ASTNode, program_node, leaf_node
from phase4.antlr_parser import is_antlr_available, parse_sas_source


# ── Chunk dataclass extension — store the AST node ─────────────────────────
# We monkey-patch an ast_node field onto Chunk (it's Optional so it's
# backwards-compatible with all existing code that doesn't use it).
if not hasattr(Chunk, "ast_node"):
    Chunk.ast_node = None          # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Boundary detection patterns (Path B)
# ---------------------------------------------------------------------------

_DATA_START    = re.compile(r'^data\s+\S', re.IGNORECASE)
_PROC_START    = re.compile(r'^proc\s+(\w+)', re.IGNORECASE)
_MACRO_START   = re.compile(r'^%macro\s+(\w+)', re.IGNORECASE)
_MACRO_CALL    = re.compile(r'^%(\w+)\s*(\(.*)?$', re.IGNORECASE)
_LIBNAME_STMT  = re.compile(r'^libname\s+\w+', re.IGNORECASE)
_OPTIONS_STMT  = re.compile(r'^options\s+', re.IGNORECASE)
_LET_STMT      = re.compile(r'^%let\s+', re.IGNORECASE)
_INCLUDE_STMT  = re.compile(r'^%include\s+', re.IGNORECASE)
_RUN_QUIT      = re.compile(r'^(run|quit)\s*$', re.IGNORECASE)
_MEND          = re.compile(r'^%mend\b', re.IGNORECASE)

_DATA_OUTPUT   = re.compile(r'^data\s+(.+?)(?:\s*;|$)', re.IGNORECASE)
_SET_STMT      = re.compile(r'^set\s+(.+?)(?:\s*;|$)', re.IGNORECASE)
_MERGE_STMT    = re.compile(r'^merge\s+(.+?)(?:\s*;|$)', re.IGNORECASE)
_SQL_CREATE    = re.compile(r'create\s+table\s+([\w.]+)\s+as', re.IGNORECASE)
_SQL_FROM      = re.compile(r'\bfrom\s+([\w.]+)', re.IGNORECASE)
_PROC_DATA     = re.compile(r'\bdata\s*=\s*([\w.]+)', re.IGNORECASE)
_PROC_OUT      = re.compile(r'\bout\s*=\s*([\w.]+)', re.IGNORECASE)

_BUILTIN_MACRO_NAMES = frozenset({
    "if", "then", "else", "do", "end", "let", "put", "global", "local",
    "macro", "mend", "include", "return", "abort", "sysfunc", "eval",
    "sysevalf", "str", "nrstr", "quote", "upcase", "lowcase", "substr",
    "scan", "trim", "compress", "symexist", "symglobl",
})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _chunk_id(file_name: str, index: int) -> str:
    base = file_name.replace(".sas", "").replace(".", "_").replace(" ", "_")
    return f"{base}::chunk_{index:03d}"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_dataset_list(text: str) -> list[str]:
    names = []
    for part in re.split(r'\s+', text.strip()):
        part = re.sub(r'\(.*\)', '', part).strip()
        if part and re.match(r'^[\w.]+$', part):
            names.append(part.upper() if '.' in part else f"WORK.{part.upper()}")
    return names


# ---------------------------------------------------------------------------
# Path A: Build Chunks from ANTLR4 AST
# ---------------------------------------------------------------------------

def _chunks_from_ast(
    ast_root: ASTNode,
    file_name: str,
    original_lines: list[str],
    expanded_lines: list[str],
) -> list[Chunk]:
    """Convert a top-level Program ASTNode into a list of Chunk objects.

    ANTLR4 wraps every top-level construct in a generic 'Statement' node.
    We must unwrap one level to reach the typed node (DataStep, ProcStep, etc.)
    before mapping to ChunkKind.
    """
    chunks: list[Chunk] = []
    idx = 0

    for node in ast_root.children:
        idx += 1
        cid = _chunk_id(file_name, idx)
        sl  = node.start_line
        el  = node.end_line or sl

        # ── Unwrap the 'Statement' wrapper that ANTLR4 always emits ──────
        # Program → Statement → DataStep/ProcStep/MacroCall/...
        # We want the inner typed node for kind detection and attribute access.
        if node.node_type == "Statement" and node.children:
            typed_node = node.children[0]
        else:
            typed_node = node

        # Source slices
        orig_slice = "".join(original_lines[sl - 1:el]).strip()
        exp_slice  = "".join(expanded_lines[sl - 1:el]).strip()

        kind      = _node_type_to_chunk_kind(typed_node.node_type, typed_node.attributes)
        proc_name = typed_node.attributes.get("proc") or typed_node.attributes.get("proc_name")

        chunk = Chunk(
            chunk_id       = cid,
            file_name      = file_name,
            kind           = kind,
            proc_name      = proc_name,
            original_source= orig_slice,
            expanded_source= exp_slice,
            start_line     = sl,
            end_line       = el,
            input_datasets = _inputs_from_node(typed_node),
            output_datasets= _outputs_from_node(typed_node),
            macro_name     = typed_node.attributes.get("name") if kind == ChunkKind.MACRO_DEF else None,
            macro_params   = [],
            has_retain     = bool(typed_node.find_descendant("RetainStatement")),
            has_array      = bool(typed_node.find_descendant("ArrayStatement")),
            has_dynamic_vars     = bool(typed_node.find_descendant("CallStatement") and
                                        "symput" in (exp_slice or "").lower()),
            has_runtime_generated= bool(_has_call_execute(typed_node)),
            has_passthrough_sql  = bool(typed_node.find_descendant("SQL_CONNECT") or
                                        typed_node.find_descendant("SQL_EXECUTE")),
            has_double_macro_ref = bool(re.search(r'&&\w+', exp_slice or "")),
            is_complex_proc      = _is_complex_proc(proc_name),
            sas_sha256     = _sha256(orig_slice),
        )
        chunk.ast_node = typed_node   # attach typed node (not Statement wrapper)
        chunks.append(chunk)

    return chunks


def _node_type_to_chunk_kind(node_type: str, attrs: dict) -> ChunkKind:
    mapping = {
        "DataStep":    ChunkKind.DATA_STEP,
        "ProcStep":    ChunkKind.PROC_STEP,
        "ProcSort":    ChunkKind.PROC_STEP,
        "ProcSql":     ChunkKind.PROC_STEP,
        "ProcMeans":   ChunkKind.PROC_STEP,
        "ProcFreq":    ChunkKind.PROC_STEP,
        "ProcTranspose": ChunkKind.PROC_STEP,
        "ProcAppend":  ChunkKind.PROC_STEP,
        "ProcDatasets":ChunkKind.PROC_STEP,
        "ProcFormat":  ChunkKind.PROC_STEP,
        "ProcImport":  ChunkKind.PROC_STEP,
        "ProcExport":  ChunkKind.PROC_STEP,
        "ProcGeneric": ChunkKind.PROC_STEP,
        "MacroDef":    ChunkKind.MACRO_DEF,
        "MacroCall":   ChunkKind.MACRO_CALL,
        "LibnameStmt": ChunkKind.LIBNAME,
        "OptionsStmt": ChunkKind.OPTIONS,
        "GlobalLetStmt": ChunkKind.GLOBAL_LET,
        "IncludeStmt": ChunkKind.INCLUDE,
    }
    return mapping.get(node_type, ChunkKind.UNKNOWN)


def _inputs_from_node(node: ASTNode) -> list[str]:
    inputs = []
    for child in node.find_all_descendants("SetStatement"):
        ds = child.attributes.get("datasets", "")
        inputs.extend([d.strip() for d in ds.split(",") if d.strip()])
    for child in node.find_all_descendants("MergeStatement"):
        ds = child.attributes.get("datasets", "")
        inputs.extend([d.strip() for d in ds.split(",") if d.strip()])
    da = node.attributes.get("data", "")
    if da:
        inputs.append(da.upper() if "." in da else f"WORK.{da.upper()}")
    return list(dict.fromkeys(filter(None, inputs)))


def _outputs_from_node(node: ASTNode) -> list[str]:
    outputs = []
    out_raw = node.attributes.get("outputs", "")
    if out_raw:
        outputs.extend([d.strip() for d in out_raw.split(",") if d.strip()])
    out_opt = node.attributes.get("output", "")
    if out_opt:
        outputs.append(out_opt.upper() if "." in out_opt else f"WORK.{out_opt.upper()}")
    # SQL CREATE TABLE
    for child in node.find_all_descendants("SQL_CREATE"):
        ds = child.text
        m = re.search(r'create\s+table\s+([\w.]+)', ds, re.IGNORECASE)
        if m:
            outputs.append(m.group(1).upper())
    return list(dict.fromkeys(filter(None, outputs)))


def _has_call_execute(node: ASTNode) -> bool:
    for child in node.find_all_descendants("CallStatement"):
        if "execute" in child.text.lower():
            return True
    return False


def _is_complex_proc(proc_name: Optional[str]) -> bool:
    if not proc_name:
        return False
    return proc_name.upper() in {
        "FCMP", "IML", "OPTMODEL", "LP", "PHREG", "LIFEREG",
        "REPORT", "GPLOT", "SGPLOT", "HTTP", "GROOVY", "PYTHON",
        # Statistical model fitting — always LLM path, always ESCALATED
        "LOGISTIC", "HPLOGISTIC", "REG", "HPREG", "GLM", "GENMOD",
        "MIXED", "NLMIXED", "SURVEYLOGISTIC", "SURVEYREG",
        "QUANTREG", "SCORE", "SURVEYSELECT", "NPAR1WAY", "HPBIN"
    }


# ---------------------------------------------------------------------------
# Path B: Boundary Scanner
# ---------------------------------------------------------------------------

class BoundaryScanner:
    """Regex-based boundary detection (fallback when ANTLR4 is unavailable)."""

    def scan(self, statements: list[tuple[str, int, int]]) -> list[dict]:
        boundaries = []
        i = 0
        n = len(statements)

        while i < n:
            text, sl, el = statements[i]

            # %macro definition
            m = _MACRO_START.match(text)
            if m:
                macro_name = m.group(1)
                start_i = i
                macro_depth = 1
                body_stmts = [text]
                i += 1
                while i < n and macro_depth > 0:
                    t2, sl2, el2 = statements[i]
                    body_stmts.append(t2)
                    if _MACRO_START.match(t2):
                        macro_depth += 1
                    elif _MEND.match(t2):
                        macro_depth -= 1
                    i += 1
                params = self._extract_macro_params(text)
                el_final = statements[i - 1][2] if i > 0 else el
                boundaries.append({
                    "start_idx": start_i, "end_idx": i - 1,
                    "start_line": sl, "end_line": el_final,
                    "kind": ChunkKind.MACRO_DEF,
                    "meta": {"name": macro_name, "params": params,
                             "body": "\n".join(body_stmts)},
                })
                continue

            # DATA step
            if _DATA_START.match(text):
                start_i = i
                body_stmts = [text]
                i += 1
                while i < n:
                    t2, sl2, el2 = statements[i]
                    body_stmts.append(t2)
                    i += 1
                    if _RUN_QUIT.match(t2):
                        break
                el_final = statements[i - 1][2] if i > 0 else el
                ds_meta = self._extract_data_step_meta("\n".join(body_stmts))
                boundaries.append({
                    "start_idx": start_i, "end_idx": i - 1,
                    "start_line": sl, "end_line": el_final,
                    "kind": ChunkKind.DATA_STEP, "meta": ds_meta,
                })
                continue

            # PROC step
            m = _PROC_START.match(text)
            if m:
                proc_name = m.group(1).upper()
                start_i = i
                body_stmts = [text]
                i += 1
                while i < n:
                    t2, sl2, el2 = statements[i]
                    body_stmts.append(t2)
                    i += 1
                    if _RUN_QUIT.match(t2):
                        break
                el_final = statements[i - 1][2] if i > 0 else el
                proc_meta = self._extract_proc_meta(proc_name, "\n".join(body_stmts))
                proc_meta["proc_name"] = proc_name
                boundaries.append({
                    "start_idx": start_i, "end_idx": i - 1,
                    "start_line": sl, "end_line": el_final,
                    "kind": ChunkKind.PROC_STEP, "meta": proc_meta,
                })
                continue

            for pattern, kind in [
                (_LIBNAME_STMT, ChunkKind.LIBNAME),
                (_OPTIONS_STMT, ChunkKind.OPTIONS),
                (_LET_STMT,     ChunkKind.GLOBAL_LET),
                (_INCLUDE_STMT, ChunkKind.INCLUDE),
            ]:
                if pattern.match(text):
                    boundaries.append({
                        "start_idx": i, "end_idx": i,
                        "start_line": sl, "end_line": el,
                        "kind": kind, "meta": {"raw": text},
                    })
                    i += 1
                    break
            else:
                mc = _MACRO_CALL.match(text)
                if mc and mc.group(1).lower() not in _BUILTIN_MACRO_NAMES:
                    boundaries.append({
                        "start_idx": i, "end_idx": i,
                        "start_line": sl, "end_line": el,
                        "kind": ChunkKind.MACRO_CALL,
                        "meta": {"name": mc.group(1), "args_raw": mc.group(2) or ""},
                    })
                i += 1

        return boundaries

    def _extract_macro_params(self, text: str) -> list[dict]:
        m = re.match(r'%macro\s+\w+\s*\(([^)]*)\)', text, re.IGNORECASE)
        if not m:
            return []
        params = []
        for p in m.group(1).split(','):
            p = p.strip()
            if not p:
                continue
            if '=' in p:
                k, v = p.split('=', 1)
                params.append({"name": k.strip(), "default": v.strip(), "keyword": True})
            else:
                params.append({"name": p, "default": None, "keyword": False})
        return params

    def _extract_data_step_meta(self, body: str) -> dict:
        meta = {"outputs": [], "inputs": [], "has_retain": False, "has_array": False,
                "has_runtime": False, "has_dynamic": False}
        for line in body.splitlines():
            t = line.strip()
            m = _DATA_OUTPUT.match(t)
            if m and not re.match(r'^data\s+(set|merge|update)', t, re.IGNORECASE):
                meta["outputs"].extend(_parse_dataset_list(m.group(1)))
            for pat in (_SET_STMT, _MERGE_STMT):
                m = pat.match(t)
                if m:
                    meta["inputs"].extend(_parse_dataset_list(m.group(1)))
            if re.match(r'^retain\b', t, re.IGNORECASE):
                meta["has_retain"] = True
            if re.match(r'^array\b', t, re.IGNORECASE):
                meta["has_array"] = True
            if re.search(r'\bcall\s+execute\b', t, re.IGNORECASE):
                meta["has_runtime"] = True
            if re.search(r'&&\w+', t):
                meta["has_dynamic"] = True
        return meta

    def _extract_proc_meta(self, proc_name: str, body: str) -> dict:
        meta = {"inputs": [], "outputs": [], "is_complex": False}
        complex_procs = {
            "FCMP", "IML", "OPTMODEL", "LP", "PHREG", "LIFEREG",
        "REPORT", "GPLOT", "SGPLOT", "HTTP", "GROOVY", "PYTHON",
        # Statistical model fitting — always LLM path, always ESCALATED
        "LOGISTIC", "HPLOGISTIC", "REG", "HPREG", "GLM", "GENMOD",
        "MIXED", "NLMIXED", "SURVEYLOGISTIC", "SURVEYREG",
        "QUANTREG", "SCORE", "SURVEYSELECT", "NPAR1WAY", "HPBIN"
        }
        if proc_name in complex_procs:
            meta["is_complex"] = True
        for line in body.splitlines():
            t = line.strip()
            m = _PROC_DATA.search(t)
            if m:
                r = _parse_dataset_list(m.group(1))
                if r:
                    meta["inputs"].append(r[0])
            m = _PROC_OUT.search(t)
            if m:
                r = _parse_dataset_list(m.group(1))
                if r:
                    meta["outputs"].append(r[0])
            if proc_name == "SQL":
                cm = _SQL_CREATE.search(t)
                if cm:
                    name = cm.group(1).upper()
                    meta["outputs"].append(name if '.' in name else f"WORK.{name}")
                fm = _SQL_FROM.search(t)
                if fm:
                    name = fm.group(1).upper()
                    meta["inputs"].append(name if '.' in name else f"WORK.{name}")
        meta["inputs"]  = list(dict.fromkeys(filter(None, meta["inputs"])))
        meta["outputs"] = list(dict.fromkeys(filter(None, meta["outputs"])))
        return meta


def _chunks_from_boundaries(
    file_name: str,
    boundaries: list[dict],
    original_lines: list[str],
    expanded_lines: list[str],
    p2_flags: set,
) -> list[Chunk]:
    chunks = []
    for idx, boundary in enumerate(boundaries, start=1):
        cid  = _chunk_id(file_name, idx)
        kind = boundary["kind"]
        meta = boundary["meta"]
        sl   = boundary["start_line"]
        el   = boundary["end_line"]

        exp_slice  = "".join(expanded_lines[sl - 1:el]).strip()
        orig_slice = "".join(original_lines[sl - 1:min(el, len(original_lines))]).strip()

        # Build a minimal ASTNode for the boundary scanner path
        node = leaf_node(
            kind.value, exp_slice[:200], sl, el,
            attrs={k: str(v)[:80] for k, v in meta.items() if k not in ("body",)},
            parser_source="boundary_scanner",
        )

        chunk = Chunk(
            chunk_id        = cid,
            file_name       = file_name,
            kind            = kind,
            proc_name       = meta.get("proc_name"),
            original_source = orig_slice,
            expanded_source = exp_slice,
            start_line      = sl,
            end_line        = el,
            input_datasets  = meta.get("inputs", []),
            output_datasets = meta.get("outputs", []),
            macro_name      = meta.get("name") if kind == ChunkKind.MACRO_DEF else None,
            macro_params    = meta.get("params", []),
            has_retain      = meta.get("has_retain", False) or "DATA_RETAIN" in p2_flags,
            has_array       = meta.get("has_array", False) or "DATA_ARRAY" in p2_flags,
            has_dynamic_vars       = "DYNAMIC_VARIABLE" in p2_flags or meta.get("has_dynamic", False),
            has_runtime_generated  = "RUNTIME_GENERATED" in p2_flags or meta.get("has_runtime", False),
            has_passthrough_sql    = "PASSTHROUGH_SQL" in p2_flags,
            has_double_macro_ref   = "DOUBLE_MACRO_REF" in p2_flags or meta.get("has_dynamic", False),
            is_complex_proc        = meta.get("is_complex", False),
            sas_sha256      = _sha256(orig_slice),
        )
        chunk.ast_node = node
        chunks.append(chunk)
    return chunks


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def _is_proc_body_chunk(chunk) -> bool:
    """
    Return True if this chunk looks like a misclassified proc body statement
    (a statement that belongs to the preceding PROC but was split off as a
    separate chunk by the boundary scanner).
    """
    src = (chunk.expanded_source or "").strip().lower()
    if not src:
        return False

    _NEW_STEP_STARTS = re.compile(
        r"^(data\s+\w|proc\s+\w|%macro\b|libname\b|filename\b|options\b|%include\b)",
        re.IGNORECASE
    )
    if _NEW_STEP_STARTS.match(src):
        return False

    _PROC_STMT_STARTS = re.compile(
        r"^(by\b|tables\b|class\b|var\b|weight\b|types\b|ways\b|id\b|"
        r"output\s+out\b|model\b|strata\b|ranks\b|format\b|where\b|"
        r"nodupkey\b|dupout\b|nodup\b)",
        re.IGNORECASE
    )
    return bool(_PROC_STMT_STARTS.match(src))


def _fix_proc_splits(chunks: list, expanded_lines: list) -> list:
    """
    Fix two distinct PROC split patterns:

    PATTERN A — ANTLR4 grammar split (same-line duplicates):
      chunk[i]   = PROC_STEP  L105-105  src="proc sort ..."
      chunk[i+1] = DATA_STEP  L105-105  src="proc sort ..."  (duplicate, ANTLR artefact)
      The correct chunk is whichever has MORE content (higher end_line or longer source).
      The shorter/duplicate chunk is dropped.

    PATTERN B — Boundary scanner split (body statements as separate chunks):
      chunk[i]   = PROC_STEP  (proc header only, single line)
      chunk[i+1] = DATA_STEP  (BY/TABLES/CLASS/VAR/etc — really a proc sub-statement)
      Absorb consecutive body chunks into the proc chunk.
    """
    if not chunks:
        return chunks

    # ── Pass 1: Remove same-line ANTLR duplicates ─────────────────────────
    deduped = []
    i = 0
    while i < len(chunks):
        c = chunks[i]
        if (i + 1 < len(chunks) and
                chunks[i+1].kind == ChunkKind.DATA_STEP and
                chunks[i+1].start_line == c.start_line and
                c.kind == ChunkKind.PROC_STEP):
            nxt = chunks[i + 1]
            # Keep the one with more content; prefer PROC_STEP kind
            if nxt.end_line > c.end_line:
                nxt.kind      = c.kind
                nxt.proc_name = c.proc_name or nxt.proc_name
                if not nxt.input_datasets:
                    nxt.input_datasets = c.input_datasets
                if not nxt.output_datasets:
                    nxt.output_datasets = c.output_datasets
                winner = nxt
            elif len(nxt.expanded_source or "") > len(c.expanded_source or ""):
                nxt.kind      = c.kind
                nxt.proc_name = c.proc_name or nxt.proc_name
                winner = nxt
            else:
                winner = c

            # Also absorb the very next chunk if it is a proc body statement
            # (e.g. the BY clause that immediately follows the proc header)
            skip = 2
            if (i + 2 < len(chunks) and
                    chunks[i+2].kind in (ChunkKind.DATA_STEP, ChunkKind.UNKNOWN) and
                    _is_proc_body_chunk(chunks[i+2])):
                body_chunk = chunks[i+2]
                winner.end_line = max(winner.end_line, body_chunk.end_line)
                # Append body text to winner source
                extra = (body_chunk.expanded_source or "").strip()
                if extra and extra not in (winner.expanded_source or ""):
                    winner.expanded_source = (winner.expanded_source or "") + "\n" + extra
                    winner.original_source = (winner.original_source or "") + "\n" + (body_chunk.original_source or "").strip()
                skip = 3

            deduped.append(winner)
            i += skip
        else:
            deduped.append(c)
            i += 1

    # ── Pass 2: Absorb boundary-scanner body chunks ────────────────────────
    result = []
    i = 0
    while i < len(deduped):
        c = deduped[i]

        if c.kind != ChunkKind.PROC_STEP:
            result.append(c)
            i += 1
            continue

        # Absorb following proc-body chunks (BY, TABLES, CLASS, VAR, etc.)
        absorbed = [c]
        j = i + 1
        while j < len(deduped):
            nxt = deduped[j]
            if nxt.kind in (ChunkKind.DATA_STEP, ChunkKind.UNKNOWN) and _is_proc_body_chunk(nxt):
                absorbed.append(nxt)
                j += 1
            else:
                break

        if len(absorbed) == 1:
            result.append(c)
            i += 1
            continue

        # Merge
        start = min(x.start_line for x in absorbed)
        end   = max(x.end_line   for x in absorbed)

        combined_src = "\n".join(
            ln.rstrip("\n")
            for ln in expanded_lines[max(0, start - 1): end]
            if ln.strip()
        )
        if not combined_src.strip():
            # Fallback: join from chunk sources
            combined_src = "\n".join(
                x.expanded_source for x in absorbed if x.expanded_source
            )

        c.start_line      = start
        c.end_line        = end
        c.expanded_source = combined_src
        c.original_source = combined_src

        data_m = re.search(r'\bdata\s*=\s*([\w.]+)', combined_src, re.IGNORECASE)
        out_m  = re.search(r'\bout\s*=\s*([\w.]+)',   combined_src, re.IGNORECASE)

        if data_m and not c.input_datasets:
            c.input_datasets = [data_m.group(1).upper()]
        if out_m:
            out_ds = out_m.group(1)
            if out_ds.upper() not in ("_NULL_", "WORK._NULL_"):
                c.output_datasets = [out_ds.upper()]

        result.append(c)
        i = j

    return result


def generate_chunks(
    file_name: str,
    expanded_source: str,
    original_source: str,
    graph_file_node: Optional[dict],
    phase2_signals: Optional[list],
) -> list[Chunk]:
    """
    Build Chunk objects for one file.

    Tries ANTLR4 first; falls back to BoundaryScanner automatically.
    Returns identical Chunk dataclasses either way.
    The chunk.ast_node field contains the ASTNode subtree for the UI tree view.
    """
    from phase2.comment_stripper import strip_comments
    from phase2.statement_tokeniser import tokenise_file

    original_lines = original_source.splitlines(keepends=True)
    expanded_lines = expanded_source.splitlines(keepends=True)

    # Phase 2 complexity flags
    p2_flags: set = set()
    if phase2_signals:
        try:
            from phase2.signal_extractor import SignalFlag
            for sig in phase2_signals:
                p2_flags.update(f.value for f in sig.flags)
                p2_flags.add(sig.signal_type.value)
        except Exception:
            pass

    # ── Path A: ANTLR4 ──────────────────────────────────────────────────────
    if is_antlr_available():
        try:
            ast_root = parse_sas_source(expanded_source, file_name)
            if ast_root is not None and ast_root.children:
                chunks = _chunks_from_ast(ast_root, file_name,
                                          original_lines, expanded_lines)
                if chunks:
                    # Tag all chunks with parser source
                    for c in chunks:
                        if hasattr(c, "ast_node") and c.ast_node:
                            c.ast_node.parser_source = "antlr4"
                    # Post-process: fix PROC splits caused by procOptions
                    # not handling libref.dataset names (WORD.DOT.WORD)
                    chunks = _fix_proc_splits(chunks, expanded_lines)
                    return chunks
        except Exception:
            pass   # fall through to boundary scanner

    # ── Path B: Boundary scanner ─────────────────────────────────────────────
    cleaned = strip_comments(expanded_source)
    stmts   = tokenise_file(cleaned)
    stmts_t = [(s.text, s.start_line, s.end_line) for s in stmts]

    scanner    = BoundaryScanner()
    boundaries = scanner.scan(stmts_t)

    chunks = _chunks_from_boundaries(
        file_name, boundaries, original_lines, expanded_lines, p2_flags
    )
    # Apply the same proc-split repair as the ANTLR4 path
    chunks = _fix_proc_splits(chunks, expanded_lines)
    return chunks