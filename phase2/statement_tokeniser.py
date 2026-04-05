"""
phase2/statement_tokeniser.py — Split comment-stripped SAS into logical statements.

SAS statements end with a semicolon. A single statement can span many lines.
The tokeniser produces (statement_text, start_line, end_line) tuples.

Key rules
---------
1.  Split on semicolons ONLY — not on newlines.
2.  A semicolon inside a quoted string is NOT a statement terminator.
3.  Preserve the original line numbers for every statement so signals can
    be traced back to source.
4.  Skip empty/whitespace-only statements.
5.  Strip leading/trailing whitespace from each statement, but keep internal
    whitespace (including newlines) for context.
6.  A run; or quit; that closes a step IS its own statement.
7.  datalines; / cards; blocks — the content between datalines; and a
    standalone ; on its own line is raw data, not SAS statements.
    The tokeniser marks these as DATA_LINES_BLOCK so the scanner skips them.

Input to this module is ALREADY comment-stripped text (run through
comment_stripper.strip_comments first).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator


@dataclass
class Statement:
    """One logical SAS statement."""
    text: str           # Full text of the statement (normalised whitespace)
    raw: str            # As-found text (may have internal newlines)
    start_line: int     # 1-based line number where statement begins
    end_line: int       # 1-based line number where statement ends
    is_datalines: bool = False  # True if this is a raw datalines/cards block


# Markers for DATALINES/CARDS block entry
_DATALINES_START = re.compile(
    r'^\s*(datalines|cards|datalines4|cards4)\s*$',
    re.IGNORECASE
)
# DATALINES4/CARDS4 ends with ;;;;, regular datalines/cards ends with bare ;
_DATALINES4_END = re.compile(r'^;;;;', re.MULTILINE)


def tokenise(comment_stripped_text: str) -> list[Statement]:
    """
    Split comment-stripped SAS source into a list of Statement objects.

    Parameters
    ----------
    comment_stripped_text : output of comment_stripper.strip_comments()

    Returns
    -------
    list of Statement, in source order, all non-empty
    """
    statements: list[Statement] = []
    lines = comment_stripped_text.splitlines(keepends=True)
    n_lines = len(lines)

    # Build a flat array of (char, line_number) for cursor-based scanning
    # This lets us track line numbers exactly.
    chars: list[tuple[str, int]] = []
    for line_no, line in enumerate(lines, start=1):
        for ch in line:
            chars.append((ch, line_no))

    total = len(chars)
    i = 0

    def collect_statement() -> tuple[str, int, int] | None:
        """
        Collect the next statement from position i, advancing i.
        Returns (raw_text, start_line, end_line) or None if EOF.
        """
        nonlocal i

        # Skip leading whitespace / empty space
        while i < total and chars[i][0] in (' ', '\t', '\r', '\n'):
            i += 1

        if i >= total:
            return None

        start_line = chars[i][1]
        buf: list[str] = []
        in_sq = False   # inside single-quoted string
        in_dq = False   # inside double-quoted string
        end_line = start_line

        while i < total:
            ch, lno = chars[i]
            end_line = lno

            if in_sq:
                buf.append(ch)
                if ch == "'":
                    # Check for '' (escaped quote)
                    if i + 1 < total and chars[i + 1][0] == "'":
                        i += 1
                        buf.append(chars[i][0])
                    else:
                        in_sq = False
                i += 1
                continue

            if in_dq:
                buf.append(ch)
                if ch == '"':
                    if i + 1 < total and chars[i + 1][0] == '"':
                        i += 1
                        buf.append(chars[i][0])
                    else:
                        in_dq = False
                i += 1
                continue

            if ch == "'":
                in_sq = True
                buf.append(ch)
                i += 1
                continue

            if ch == '"':
                in_dq = True
                buf.append(ch)
                i += 1
                continue

            if ch == ';':
                # Statement terminator — consume it and return
                i += 1
                return ''.join(buf).strip(), start_line, end_line

            buf.append(ch)
            i += 1

        # EOF without semicolon — return whatever we accumulated
        raw = ''.join(buf).strip()
        if raw:
            return raw, start_line, end_line
        return None

    # Main tokenisation loop
    while i < total:
        result = collect_statement()
        if result is None:
            break

        raw_text, start_line, end_line = result
        if not raw_text.strip():
            continue

        # Normalise whitespace for the .text field (collapse runs of ws to single space)
        normalised = re.sub(r'\s+', ' ', raw_text).strip()

        if not normalised:
            continue

        stmt = Statement(
            text=normalised,
            raw=raw_text,
            start_line=start_line,
            end_line=end_line,
        )

        # ---- DATALINES / CARDS block detection ----
        if _DATALINES_START.match(normalised):
            stmt.is_datalines = True
            statements.append(stmt)
            # Now collect the raw data block until standalone ; on its own line
            # (or ;;;; for datalines4/cards4)
            is_4 = normalised.lower() in ("datalines4", "cards4")
            data_buf: list[str] = []
            data_start = end_line + 1  # data starts on next line after datalines;

            while i < total:
                ch, lno = chars[i]
                data_buf.append(ch)
                i += 1

                if is_4:
                    joined = ''.join(data_buf)
                    if ';;;;' in joined:
                        # End of datalines4
                        statements.append(Statement(
                            text="<DATALINES_BLOCK>",
                            raw=''.join(data_buf),
                            start_line=data_start,
                            end_line=lno,
                            is_datalines=True,
                        ))
                        break
                else:
                    # Look for a lone ; on its own line
                    joined = ''.join(data_buf)
                    last_newline = joined.rfind('\n')
                    if last_newline != -1:
                        after_last_newline = joined[last_newline + 1:].strip()
                        if after_last_newline == ';' or (
                            ch == ';' and joined.strip().endswith('\n;')
                        ):
                            statements.append(Statement(
                                text="<DATALINES_BLOCK>",
                                raw=''.join(data_buf),
                                start_line=data_start,
                                end_line=lno,
                                is_datalines=True,
                            ))
                            break
            continue

        statements.append(stmt)

    return statements


def tokenise_file(
    comment_stripped_text: str,
    min_text_length: int = 2,
) -> list[Statement]:
    """
    Convenience wrapper — tokenise and filter trivially short statements.
    """
    stmts = tokenise(comment_stripped_text)
    return [s for s in stmts if len(s.text) >= min_text_length]


# ---------------------------------------------------------------------------
# Utility: reconstruct line-number mapping for an original source text
# ---------------------------------------------------------------------------

def build_line_map(original_text: str) -> list[int]:
    """
    Returns a list where index i gives the 1-based line number for
    character position i in original_text. Useful for reporting.
    """
    line_map: list[int] = []
    line = 1
    for ch in original_text:
        line_map.append(line)
        if ch == '\n':
            line += 1
    return line_map


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def _demo():
    from phase2.comment_stripper import strip_comments

    src = """
    /* header comment */
    %let threshold = 0.75;

    data work.accounts;
        set risk.raw;
        where balance > 0;
        flag = (balance < &threshold.);
    run;

    * sort before merge;
    proc sort data=work.accounts;
        by account_id;
    run;

    datalines;
    1 Alice 100
    2 Bob   200
    ;

    %macro calc(x=, y=);
        result = &x. + &y.;
    %mend;
    """

    cleaned = strip_comments(src)
    stmts = tokenise_file(cleaned)
    print(f"Found {len(stmts)} statements:\n")
    for s in stmts:
        print(f"  [{s.start_line:3d}-{s.end_line:3d}] {'[DL]' if s.is_datalines else '    '} {s.text[:80]}")


if __name__ == "__main__":
    _demo()
