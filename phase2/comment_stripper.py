"""
phase2/comment_stripper.py — Strip SAS comments before tokenisation.

SAS has two comment syntaxes:

  Block comments:   /* this is a comment */
                    Can span multiple lines.
                    Cannot be nested.

  Line comments:    * this is a comment;
                    The * must be the first non-whitespace token on its
                    "logical line" (i.e. at the start of a new statement).
                    The comment ends at the FIRST semicolon.
                    A * inside a string or after other tokens is NOT a comment.

  Important edge cases:
  - Comments inside quoted strings are NOT comments (they are string content).
  - A block comment inside a quoted string is NOT a comment.
  - %* macro comments: %* comment text; — stripped like line comments.
  - The string /* inside a quoted string must NOT trigger block comment stripping.

All comment content is replaced with a single space to preserve line numbering.
The public API is strip_comments(text) → cleaned_text.
"""

from __future__ import annotations
import re
from typing import NamedTuple


# ---------------------------------------------------------------------------
# State machine states
# ---------------------------------------------------------------------------

_NORMAL          = 0   # Normal SAS code
_IN_SINGLE_QUOTE = 1   # Inside 'single quoted string'
_IN_DOUBLE_QUOTE = 2   # Inside "double quoted string"
_IN_BLOCK_COMMENT = 3  # Inside /* block comment */
_IN_LINE_COMMENT  = 4  # Inside * line comment; or %* comment;


def strip_comments(text: str) -> str:
    """
    Remove both SAS comment types from raw SAS source text.

    Replaces each comment with whitespace of the same shape (preserving
    newlines so that line numbers in the original remain valid).

    Parameters
    ----------
    text : raw SAS source, may contain any comment type

    Returns
    -------
    cleaned : SAS source with all comments replaced by spaces/newlines
    """
    if not text:
        return text

    result = list(text)
    state = _NORMAL
    i = 0
    n = len(text)

    # Track whether we are at the "start of a new statement" for line comment detection.
    # A * is a line comment only when no other tokens have appeared since the last ;
    at_statement_start = True

    while i < n:
        ch = text[i]

        # ---- Inside single-quoted string ----
        if state == _IN_SINGLE_QUOTE:
            if ch == "'" and i + 1 < n and text[i + 1] == "'":
                # Escaped quote '' — skip both
                i += 2
            elif ch == "'":
                state = _NORMAL
                i += 1
            else:
                i += 1
            continue

        # ---- Inside double-quoted string ----
        if state == _IN_DOUBLE_QUOTE:
            if ch == '"' and i + 1 < n and text[i + 1] == '"':
                i += 2
            elif ch == '"':
                state = _NORMAL
                i += 1
            else:
                i += 1
            continue

        # ---- Inside /* block comment */ ----
        if state == _IN_BLOCK_COMMENT:
            if ch == '*' and i + 1 < n and text[i + 1] == '/':
                # End of block comment — blank out both chars
                if result[i] != '\n':
                    result[i] = ' '
                if result[i + 1] != '\n':
                    result[i + 1] = ' '
                state = _NORMAL
                i += 2
            else:
                # Blank out comment content (preserve newlines)
                if result[i] != '\n':
                    result[i] = ' '
                i += 1
            continue

        # ---- Inside * line comment; ----
        if state == _IN_LINE_COMMENT:
            if ch == ';':
                # End of line comment — blank out the semicolon too
                result[i] = ' '
                state = _NORMAL
                at_statement_start = True
                i += 1
            else:
                if result[i] != '\n':
                    result[i] = ' '
                i += 1
            continue

        # ---- Normal state ----

        # Enter block comment
        if ch == '/' and i + 1 < n and text[i + 1] == '*':
            result[i] = ' '
            result[i + 1] = ' '
            state = _IN_BLOCK_COMMENT
            i += 2
            continue

        # Enter single-quoted string
        if ch == "'":
            state = _IN_SINGLE_QUOTE
            at_statement_start = False
            i += 1
            continue

        # Enter double-quoted string
        if ch == '"':
            state = _IN_DOUBLE_QUOTE
            at_statement_start = False
            i += 1
            continue

        # Semicolon resets statement start
        if ch == ';':
            at_statement_start = True
            i += 1
            continue

        # Whitespace — preserve but don't break statement-start tracking
        if ch in (' ', '\t', '\r', '\n'):
            i += 1
            continue

        # %* macro comment — %* text;
        if ch == '%' and i + 1 < n and text[i + 1] == '*':
            result[i] = ' '
            result[i + 1] = ' '
            state = _IN_LINE_COMMENT
            i += 2
            continue

        # * line comment — only at statement start
        if ch == '*' and at_statement_start:
            result[i] = ' '
            state = _IN_LINE_COMMENT
            i += 1
            continue

        # Any other character — not at statement start anymore
        at_statement_start = False
        i += 1

    return ''.join(result)


# ---------------------------------------------------------------------------
# Test helper
# ---------------------------------------------------------------------------

def _demo():
    samples = [
        ("block comment", "data x; /* this is a comment */ set y; run;"),
        ("line comment", "* This entire statement is a comment;\ndata x; set y; run;"),
        ("macro comment", "%* macro comment;\n%let x = 1;"),
        ("nested in string", "data x; str = '/* not a comment */'; run;"),
        ("multiline block", "data x;\n/* line 1\n   line 2 */\nset y;\nrun;"),
        ("inline star not comment", "data x; x = a * b; run;"),
        ("double-quote string", 'data x; s = "don\'t /* strip */ this"; run;'),
    ]
    for name, src in samples:
        cleaned = strip_comments(src)
        print(f"\n[{name}]")
        print(f"  IN:  {repr(src)}")
        print(f"  OUT: {repr(cleaned)}")


if __name__ == "__main__":
    _demo()
