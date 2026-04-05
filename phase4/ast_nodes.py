"""
phase4/ast_nodes.py — Typed AST node dataclasses for the SAS parse tree.

Every node has:
  - node_type  : a string label matching the grammar rule name
  - text       : the raw source text that produced this node
  - start_line / end_line : source location
  - children   : ordered list of child ASTNode objects

These nodes are produced either by the ANTLR4 parser (when Java is available)
or by the structural boundary scanner (fallback). The tree shape is the same
either way — the ANTLR path is simply more granular inside each chunk.

Node type taxonomy
------------------
Program
  └─ DataStep
        ├─ OutputDatasets ─ DatasetRef*
        ├─ SetStatement   ─ DatasetRef*
        ├─ MergeStatement ─ DatasetRef*
        ├─ WhereClause    ─ Expression
        ├─ RetainStatement
        ├─ ArrayStatement
        ├─ ByStatement    ─ VariableRef*
        ├─ KeepStatement  ─ VariableRef*
        ├─ DropStatement  ─ VariableRef*
        ├─ IfStatement    ─ Condition / ThenClause / ElseClause
        ├─ DoLoop
        ├─ AssignmentStatement
        ├─ CallStatement
        └─ OutputStatement

  └─ ProcStep
        ├─ ProcName
        ├─ InputDataset
        ├─ OutputDataset
        └─ ProcBody ─ (proc-specific statements)

  └─ MacroDef
        ├─ MacroName
        ├─ MacroParams ─ MacroParam*
        └─ MacroBody

  └─ MacroCall
        ├─ MacroName
        └─ MacroArgs ─ MacroArg*

  └─ LibnameStmt
  └─ FilenameStmt
  └─ OptionsStmt
  └─ GlobalLetStmt
  └─ IncludeStmt
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ASTNode:
    """Base class for every node in the SAS AST."""
    node_type:  str
    text:       str                          # raw source text for this node
    start_line: int = 0
    end_line:   int = 0
    children:   list["ASTNode"] = field(default_factory=list)

    # Metadata added during tree build
    attributes: dict = field(default_factory=dict)

    # Parser that produced this node
    parser_source: str = "boundary_scanner"  # or "antlr4"

    def add_child(self, node: "ASTNode") -> "ASTNode":
        self.children.append(node)
        return node

    def find_children(self, node_type: str) -> list["ASTNode"]:
        """Return all direct children of a given type."""
        return [c for c in self.children if c.node_type == node_type]

    def find_descendant(self, node_type: str) -> Optional["ASTNode"]:
        """DFS search for the first descendant of a given type."""
        for c in self.children:
            if c.node_type == node_type:
                return c
            found = c.find_descendant(node_type)
            if found:
                return found
        return None

    def find_all_descendants(self, node_type: str) -> list["ASTNode"]:
        """DFS search for all descendants of a given type."""
        result = []
        for c in self.children:
            if c.node_type == node_type:
                result.append(c)
            result.extend(c.find_all_descendants(node_type))
        return result

    def depth(self) -> int:
        """Maximum depth of this subtree."""
        if not self.children:
            return 0
        return 1 + max(c.depth() for c in self.children)

    def to_dict(self) -> dict:
        """Serialisable representation for JSON export and Streamlit."""
        return {
            "type":    self.node_type,
            "text":    self.text[:120] + ("…" if len(self.text) > 120 else ""),
            "lines":   f"{self.start_line}–{self.end_line}" if self.end_line else str(self.start_line),
            "source":  self.parser_source,
            "attrs":   self.attributes,
            "children":[c.to_dict() for c in self.children],
        }

    def summary(self, indent: int = 0) -> str:
        """Human-readable indented tree summary for the log."""
        prefix = "  " * indent
        label  = self.node_type
        if self.attributes:
            attrs = " ".join(f"{k}={v}" for k, v in self.attributes.items())
            label = f"{label} [{attrs}]"
        lines  = [f"{prefix}{label}  L{self.start_line}"]
        for child in self.children:
            lines.append(child.summary(indent + 1))
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Specialised node constructors — convenience wrappers
# ---------------------------------------------------------------------------

def program_node(parser_source: str = "boundary_scanner") -> ASTNode:
    return ASTNode("Program", "", parser_source=parser_source)

def data_step_node(text: str, sl: int, el: int, outputs: list[str],
                   parser_source: str = "boundary_scanner") -> ASTNode:
    n = ASTNode("DataStep", text, sl, el, parser_source=parser_source)
    n.attributes["outputs"] = ", ".join(outputs)
    return n

def proc_step_node(text: str, sl: int, el: int, proc_name: str,
                   input_ds: str = "", output_ds: str = "",
                   parser_source: str = "boundary_scanner") -> ASTNode:
    n = ASTNode("ProcStep", text, sl, el, parser_source=parser_source)
    n.attributes["proc"]   = proc_name
    n.attributes["data"]   = input_ds
    n.attributes["output"] = output_ds
    return n

def macro_def_node(text: str, sl: int, el: int, name: str, params: list[str],
                   parser_source: str = "boundary_scanner") -> ASTNode:
    n = ASTNode("MacroDef", text, sl, el, parser_source=parser_source)
    n.attributes["name"]   = name
    n.attributes["params"] = ", ".join(params)
    return n

def macro_call_node(text: str, sl: int, el: int, name: str,
                    parser_source: str = "boundary_scanner") -> ASTNode:
    n = ASTNode("MacroCall", text, sl, el, parser_source=parser_source)
    n.attributes["name"] = name
    return n

def leaf_node(node_type: str, text: str, sl: int, el: int = 0,
              attrs: dict = None,
              parser_source: str = "boundary_scanner") -> ASTNode:
    n = ASTNode(node_type, text, sl, el or sl, parser_source=parser_source)
    if attrs:
        n.attributes.update(attrs)
    return n
