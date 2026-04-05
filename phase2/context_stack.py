"""
phase2/context_stack.py — Context stack for the SAS statement scanner.

The context stack tracks the execution context as the scanner reads each
statement in order. It is the mechanism that distinguishes "DATA step inside
a macro" from "top-level DATA step", and "PROC SQL inside %IF %THEN" from
"standalone PROC SQL".

Every signal extracted by signal_extractor records the context at the time
it was found. This is critical for:
  - Scoping %LET → global vs local variable
  - Recording dataset writes as macro-owned vs top-level
  - Flagging %IF %THEN-conditional constructs
  - Detecting nested macros calling other macros

Stack operations
----------------
  %macro name(...)    → PUSH  ContextFrame(MACRO_BODY, name)
  data lib.dataset;   → PUSH  ContextFrame(DATA_STEP, dataset_name)
  proc <name>;        → PUSH  ContextFrame(PROC_STEP, proc_name)
  %if ... %then %do;  → PUSH  ContextFrame(MACRO_IF, "")
  %do;                → PUSH  ContextFrame(MACRO_DO, "")
  %do i=... %to ...;  → PUSH  ContextFrame(MACRO_DO_ITER, var)
  run;                → POP   top DATA_STEP or PROC_STEP (if any)
  quit;               → POP   top PROC_STEP
  %mend;              → POP   all until MACRO_BODY, then POP MACRO_BODY
  %end;               → POP   top MACRO_IF or MACRO_DO or MACRO_DO_ITER

The stack never goes below empty — underflow is logged as a warning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class ContextType(str, Enum):
    TOP_LEVEL    = "TOP_LEVEL"
    MACRO_BODY   = "MACRO_BODY"
    DATA_STEP    = "DATA_STEP"
    PROC_STEP    = "PROC_STEP"
    MACRO_IF     = "MACRO_IF"
    MACRO_DO     = "MACRO_DO"
    MACRO_DO_ITER = "MACRO_DO_ITER"
    PROC_SQL     = "PROC_SQL"        # Specialisation of PROC_STEP
    PROC_FCMP    = "PROC_FCMP"
    PROC_IML     = "PROC_IML"
    SELECT_BLOCK = "SELECT_BLOCK"    # DATA step SELECT/WHEN
    DO_BLOCK     = "DO_BLOCK"        # DATA step DO...END
    UNKNOWN      = "UNKNOWN"


@dataclass
class ContextFrame:
    """One entry on the context stack."""
    context_type: ContextType
    name: str = ""              # e.g. macro name, dataset name, proc name
    start_line: int = 0
    # Extra attributes for richer context
    extra: dict = field(default_factory=dict)

    def label(self) -> str:
        return f"{self.context_type.value}:{self.name}" if self.name else self.context_type.value

    def to_dict(self) -> dict:
        return {
            "type": self.context_type.value,
            "name": self.name,
            "start_line": self.start_line,
        }


class ContextStack:
    """
    Mutable context stack maintained by the scanner.

    Usage
    -----
        stack = ContextStack()
        for stmt in statements:
            stack.update(stmt)
            ctx = stack.current_context()
            # ... extract signals using ctx ...
    """

    def __init__(self):
        self._stack: list[ContextFrame] = []
        self.warnings: list[str] = []

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------

    def current_context(self) -> ContextFrame:
        """Return the top frame, or a synthetic TOP_LEVEL frame if empty."""
        if self._stack:
            return self._stack[-1]
        return ContextFrame(ContextType.TOP_LEVEL, "", 0)

    def current_type(self) -> ContextType:
        return self.current_context().context_type

    def inside_macro(self) -> bool:
        """True if any MACRO_BODY frame is anywhere in the stack."""
        return any(f.context_type == ContextType.MACRO_BODY for f in self._stack)

    def inside_data_step(self) -> bool:
        return any(f.context_type == ContextType.DATA_STEP for f in self._stack)

    def inside_proc(self) -> bool:
        return any(f.context_type in (ContextType.PROC_STEP, ContextType.PROC_SQL,
                                       ContextType.PROC_FCMP, ContextType.PROC_IML)
                   for f in self._stack)

    def inside_conditional(self) -> bool:
        """True if a MACRO_IF is anywhere in the stack (current code is conditional)."""
        return any(f.context_type == ContextType.MACRO_IF for f in self._stack)

    def macro_depth(self) -> int:
        """How many MACRO_BODY frames are on the stack."""
        return sum(1 for f in self._stack if f.context_type == ContextType.MACRO_BODY)

    def current_macro_name(self) -> Optional[str]:
        """Name of the innermost macro we are inside, or None."""
        for frame in reversed(self._stack):
            if frame.context_type == ContextType.MACRO_BODY:
                return frame.name
        return None

    def snapshot(self) -> list[dict]:
        """Return a serialisable snapshot of the full stack (outermost first)."""
        return [f.to_dict() for f in self._stack]

    def stack_labels(self) -> str:
        """Human-readable stack like 'MACRO_BODY:calc > DATA_STEP:work.out'"""
        if not self._stack:
            return "TOP_LEVEL"
        return " > ".join(f.label() for f in self._stack)

    # ------------------------------------------------------------------
    # Push / Pop helpers
    # ------------------------------------------------------------------

    def push(self, frame: ContextFrame):
        self._stack.append(frame)

    def _pop_top(self, expected_types: tuple[ContextType, ...], trigger: str) -> Optional[ContextFrame]:
        """Pop the top frame if it matches expected_types. Log warning otherwise."""
        if not self._stack:
            self.warnings.append(
                f"Stack underflow on '{trigger}' — stack is already empty"
            )
            return None
        top = self._stack[-1]
        if top.context_type in expected_types:
            return self._stack.pop()
        else:
            self.warnings.append(
                f"'{trigger}' expected to close {expected_types} but top is "
                f"'{top.label()}' — popping anyway to recover"
            )
            return self._stack.pop()

    def _pop_until_and_including(self, target_type: ContextType, trigger: str):
        """Pop frames until we find and pop a frame of target_type."""
        if not any(f.context_type == target_type for f in self._stack):
            self.warnings.append(
                f"'{trigger}' cannot find {target_type.value} in stack to close. "
                f"Current stack: {self.stack_labels()}"
            )
            return
        while self._stack:
            f = self._stack.pop()
            if f.context_type == target_type:
                break

    # ------------------------------------------------------------------
    # Main update — called once per statement by the scanner
    # ------------------------------------------------------------------

    def update(self, stmt_text: str, stmt_line: int = 0):
        """
        Update the context stack based on the statement text.

        This method is called for EVERY statement before signal extraction
        so that the context is correct when signals are recorded.
        """
        t = stmt_text.strip()
        t_upper = t.upper()
        t_lower = t.lower()

        # ---- MACRO_BODY open ----
        if re.match(r'^%macro\s+', t, re.IGNORECASE):
            m = re.match(r'^%macro\s+(\w+)', t, re.IGNORECASE)
            name = m.group(1) if m else ""
            self.push(ContextFrame(ContextType.MACRO_BODY, name, stmt_line))
            return

        # ---- MACRO_BODY close ----
        if re.match(r'^%mend\b', t, re.IGNORECASE):
            self._pop_until_and_including(ContextType.MACRO_BODY, "%mend")
            return

        # ---- DATA step open ----
        if re.match(r'^data\s+', t, re.IGNORECASE) and not re.match(r'^data\s*;', t, re.IGNORECASE):
            m = re.match(r'^data\s+([^;]+)', t, re.IGNORECASE)
            name = m.group(1).strip() if m else ""
            # data _null_; is still a data step
            self.push(ContextFrame(ContextType.DATA_STEP, name, stmt_line))
            return

        # ---- PROC step open ----
        if re.match(r'^proc\s+\w+', t, re.IGNORECASE):
            m = re.match(r'^proc\s+(\w+)', t, re.IGNORECASE)
            proc_name = m.group(1).upper() if m else "UNKNOWN"
            ctype = {
                "SQL": ContextType.PROC_SQL,
                "FCMP": ContextType.PROC_FCMP,
                "IML": ContextType.PROC_IML,
            }.get(proc_name, ContextType.PROC_STEP)
            self.push(ContextFrame(ctype, proc_name, stmt_line))
            return

        # ---- RUN / QUIT — close DATA_STEP or PROC_STEP ----
        if re.match(r'^run\s*$', t, re.IGNORECASE) or re.match(r'^run\b', t, re.IGNORECASE):
            if self._stack:
                top = self._stack[-1]
                if top.context_type in (ContextType.DATA_STEP, ContextType.PROC_STEP,
                                         ContextType.PROC_SQL, ContextType.PROC_FCMP,
                                         ContextType.PROC_IML, ContextType.UNKNOWN):
                    self._stack.pop()
            return

        if re.match(r'^quit\s*$', t, re.IGNORECASE) or re.match(r'^quit\b', t, re.IGNORECASE):
            if self._stack:
                top = self._stack[-1]
                if top.context_type in (ContextType.PROC_STEP, ContextType.PROC_SQL,
                                         ContextType.PROC_FCMP, ContextType.PROC_IML,
                                         ContextType.UNKNOWN):
                    self._stack.pop()
            return

        # ---- %IF %THEN %DO ----
        if re.match(r'^%if\b.*%then\s*%do\b', t, re.IGNORECASE):
            self.push(ContextFrame(ContextType.MACRO_IF, "", stmt_line))
            return

        # ---- %DO (non-iterative standalone) ----
        if re.match(r'^%do\s*$', t, re.IGNORECASE):
            self.push(ContextFrame(ContextType.MACRO_DO, "", stmt_line))
            return

        # ---- %DO <var> = ... %TO ... (iterative) ----
        if re.match(r'^%do\s+\w+\s*=', t, re.IGNORECASE):
            m = re.match(r'^%do\s+(\w+)\s*=', t, re.IGNORECASE)
            var = m.group(1) if m else ""
            self.push(ContextFrame(ContextType.MACRO_DO_ITER, var, stmt_line))
            return

        # ---- %END ----
        if re.match(r'^%end\b', t, re.IGNORECASE):
            if self._stack:
                top = self._stack[-1]
                if top.context_type in (ContextType.MACRO_IF, ContextType.MACRO_DO,
                                         ContextType.MACRO_DO_ITER):
                    self._stack.pop()
                else:
                    self.warnings.append(
                        f"%end found but top of stack is {top.label()} — stack may be malformed"
                    )
            return

        # ---- DATA step SELECT block ----
        if re.match(r'^select\s*\(', t, re.IGNORECASE) and self.inside_data_step():
            self.push(ContextFrame(ContextType.SELECT_BLOCK, "", stmt_line))
            return

        # ---- DATA step DO block ----
        if re.match(r'^do\s*;', t, re.IGNORECASE) and self.inside_data_step():
            self.push(ContextFrame(ContextType.DO_BLOCK, "", stmt_line))
            return

        if re.match(r'^do\s+(while|until)\s*\(', t, re.IGNORECASE) and self.inside_data_step():
            self.push(ContextFrame(ContextType.DO_BLOCK, "", stmt_line))
            return

        if re.match(r'^do\s+\w+\s*=', t, re.IGNORECASE) and self.inside_data_step():
            self.push(ContextFrame(ContextType.DO_BLOCK, "", stmt_line))
            return

        # ---- DATA step END (closes DO or SELECT) ----
        if re.match(r'^end\s*$', t, re.IGNORECASE) and self.inside_data_step():
            if self._stack:
                top = self._stack[-1]
                if top.context_type in (ContextType.DO_BLOCK, ContextType.SELECT_BLOCK):
                    self._stack.pop()
            return


import re  # noqa: E402 — keep import here for module portability
