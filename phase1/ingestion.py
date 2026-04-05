"""
phase1/ingestion.py — Project ingestion for the SAS→Python pipeline.

Responsibilities
----------------
- Accept uploaded SAS files, shell scripts, and config files
- Parse run sequence from shell scripts OR accept manual ordering
- Produce a normalised FileRegistry used by all downstream phases
- Detect SASAUTOS path from options statements or user input
- Extract -sysparm parameters from shell scripts

All output is plain Python dicts/lists — no external dependencies.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional


# ---------------------------------------------------------------------------
# Enums & data classes
# ---------------------------------------------------------------------------

class FileRole(str, Enum):
    SAS_SOURCE   = "sas_source"
    AUTOEXEC     = "autoexec"
    MACRO_LIB    = "macro_lib"
    GLOBAL_CONFIG = "global_config"
    SHELL_SCRIPT  = "shell_script"
    UNKNOWN       = "unknown"


@dataclass
class FileEntry:
    """One file in the project registry."""
    path: Path
    role: FileRole
    run_order: Optional[int]          # None = not in run sequence (support file)
    encoding: str = "utf-8"
    line_count: int = 0
    sha256: str = ""
    content: str = ""                 # populated after read
    parse_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "path": str(self.path),
            "name": self.path.name,
            "role": self.role.value,
            "run_order": self.run_order,
            "encoding": self.encoding,
            "line_count": self.line_count,
            "sha256": self.sha256,
        }


@dataclass
class ProjectRegistry:
    """Complete view of an ingested project."""
    files: list[FileEntry] = field(default_factory=list)
    sasautos_path: Optional[str] = None
    shell_params: dict[str, str] = field(default_factory=dict)  # -sysparm values
    environment: str = "UNKNOWN"       # DEV / TEST / PROD
    ingestion_warnings: list[str] = field(default_factory=list)

    # --- convenience accessors ---

    def sas_files_in_run_order(self) -> list[FileEntry]:
        ordered = [f for f in self.files if f.run_order is not None
                   and f.role in (FileRole.SAS_SOURCE, FileRole.AUTOEXEC,
                                   FileRole.GLOBAL_CONFIG)]
        return sorted(ordered, key=lambda f: f.run_order)

    def macro_lib_files(self) -> list[FileEntry]:
        return [f for f in self.files if f.role == FileRole.MACRO_LIB]

    def all_sas_files(self) -> list[FileEntry]:
        return [f for f in self.files
                if f.path.suffix.lower() == ".sas"]

    def summary(self) -> dict:
        return {
            "total_files": len(self.files),
            "sas_sources": sum(1 for f in self.files if f.role == FileRole.SAS_SOURCE),
            "macro_libs": sum(1 for f in self.files if f.role == FileRole.MACRO_LIB),
            "global_configs": sum(1 for f in self.files if f.role == FileRole.GLOBAL_CONFIG),
            "shell_scripts": sum(1 for f in self.files if f.role == FileRole.SHELL_SCRIPT),
            "files_in_run_order": sum(1 for f in self.files if f.run_order is not None),
            "sasautos_path": self.sasautos_path,
            "shell_params": self.shell_params,
            "environment": self.environment,
            "warnings": self.ingestion_warnings,
        }


# ---------------------------------------------------------------------------
# Encoding detection (lightweight — no chardet dependency required)
# ---------------------------------------------------------------------------

def detect_encoding(raw_bytes: bytes) -> str:
    """Try chardet first, fall back to BOM detection, then default to UTF-8."""
    try:
        import chardet
        result = chardet.detect(raw_bytes)
        enc = result.get("encoding") or "utf-8"
        conf = result.get("confidence", 0)
        return enc if conf >= 0.7 else "utf-8"
    except ImportError:
        pass

    # BOM detection
    if raw_bytes.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if raw_bytes.startswith(b"\xfe\xff"):
        return "utf-16-be"
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"

    # Try UTF-8; fall back to Latin-1
    try:
        raw_bytes.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "latin-1"


def read_file_content(path: Path) -> tuple[str, str, int]:
    """Return (content, encoding, line_count)."""
    raw = path.read_bytes()
    enc = detect_encoding(raw)
    try:
        content = raw.decode(enc)
    except (UnicodeDecodeError, LookupError):
        content = raw.decode("latin-1")
        enc = "latin-1"
    return content, enc, len(content.splitlines())


def sha256_content(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Shell script parser — extract SAS run sequence and -sysparm values
# ---------------------------------------------------------------------------

# Patterns for common ways SAS is invoked from shell scripts
_SAS_INVOKE_PATTERNS = [
    # sas /path/to/file.sas
    re.compile(r'\bsas\b\s+(["\']?)([^\s"\'|;&]+\.sas)\1', re.IGNORECASE),
    # sas -sysin /path/file.sas
    re.compile(r'-sysin\s+(["\']?)([^\s"\'|;&]+\.sas)\1', re.IGNORECASE),
    # sas program=/path/file.sas
    re.compile(r'program\s*=\s*(["\']?)([^\s"\'|;&]+\.sas)\1', re.IGNORECASE),
]

# sysparm / define patterns
_SYSPARM_PATTERNS = [
    # -sysparm "value" or -sysparm value
    re.compile(r'-sysparm\s+(["\']?)([^\s"\'|;&]+)\1', re.IGNORECASE),
    # -set VARNAME value  (SAS command-line -set option)
    re.compile(r'-set\s+(\w+)\s+(["\']?)([^\s"\'|;&]+)\2', re.IGNORECASE),
]

# Environment detection
_ENV_PATTERNS = re.compile(
    r'\b(dev|development|test|testing|uat|prod|production)\b', re.IGNORECASE
)


def parse_shell_script(content: str, script_path: Path) -> dict:
    """
    Extract SAS file invocation order and parameter values from a shell script.

    Returns a dict with:
      - ordered_sas_files: list of (order_index, resolved_path_str)
      - sysparm_values: dict of name→value
      - env_hint: 'DEV' | 'TEST' | 'PROD' | 'UNKNOWN'
      - raw_lines_with_sas: list of (line_number, line_text)
    """
    lines = content.splitlines()
    ordered_files: list[tuple[int, str]] = []
    sysparm_values: dict[str, str] = {}
    raw_sas_lines: list[tuple[int, str]] = []

    # Strip comments (bash: # to end of line, but respect strings roughly)
    def strip_bash_comment(line: str) -> str:
        # Very simple — just strip from unquoted #
        in_sq = False
        for i, ch in enumerate(line):
            if ch == "'" and not in_sq:
                in_sq = True
            elif ch == "'" and in_sq:
                in_sq = False
            elif ch == "#" and not in_sq:
                return line[:i]
        return line

    clean_lines = [strip_bash_comment(ln) for ln in lines]

    for idx, line in enumerate(clean_lines, start=1):
        line_stripped = line.strip()
        if not line_stripped:
            continue

        # Try each SAS invocation pattern
        found_sas = False
        for pat in _SAS_INVOKE_PATTERNS:
            for m in pat.finditer(line):
                sas_file = m.group(2).strip()
                # Resolve relative to script location
                try:
                    resolved = str((script_path.parent / sas_file).resolve())
                except Exception:
                    resolved = sas_file
                ordered_files.append((idx, resolved))
                raw_sas_lines.append((idx, lines[idx - 1]))
                found_sas = True

        # Extract -sysparm
        for m in _SYSPARM_PATTERNS[0].finditer(line):
            sysparm_values["SYSPARM"] = m.group(2).strip()

        # Extract -set VAR VALUE
        for m in _SYSPARM_PATTERNS[1].finditer(line):
            sysparm_values[m.group(1).upper()] = m.group(3).strip()

        # Extract shell variable assignments that feed SAS (ENV=prod sas ...)
        env_match = _ENV_PATTERNS.search(line)
        if env_match:
            ev = env_match.group(1).upper()
            sysparm_values.setdefault("_DETECTED_ENV", ev)

    # Derive environment
    env_hint = "UNKNOWN"
    detected = sysparm_values.get("_DETECTED_ENV", "")
    if detected in ("PROD", "PRODUCTION"):
        env_hint = "PROD"
    elif detected in ("TEST", "TESTING", "UAT"):
        env_hint = "TEST"
    elif detected in ("DEV", "DEVELOPMENT"):
        env_hint = "DEV"

    return {
        "ordered_sas_files": ordered_files,
        "sysparm_values": {k: v for k, v in sysparm_values.items()
                           if k != "_DETECTED_ENV"},
        "env_hint": env_hint,
        "raw_lines_with_sas": raw_sas_lines,
    }


# ---------------------------------------------------------------------------
# SASAUTOS detection from SAS source
# ---------------------------------------------------------------------------

_SASAUTOS_PATTERN = re.compile(
    r'options\b[^;]*sasautos\s*=\s*'
    r'\(?\s*(["\']?[^"\'();]+["\']?(?:\s*["\']?[^"\'();]+["\']?)*)\s*\)?',
    re.IGNORECASE | re.DOTALL
)

_LIBNAME_SASAUTOS = re.compile(
    r'options\b[^;]*sasautos\s*=\s*(["\']?)([^"\';\s]+)\1',
    re.IGNORECASE
)


def detect_sasautos(content: str) -> Optional[str]:
    """Extract SASAUTOS path(s) from a SAS file content."""
    m = _SASAUTOS_PATTERN.search(content)
    if m:
        raw = m.group(1).strip().strip("'\"")
        return raw
    return None


# ---------------------------------------------------------------------------
# Role classification
# ---------------------------------------------------------------------------

_AUTOEXEC_NAMES = {"autoexec.sas", "autoexec_dev.sas", "autoexec_prod.sas",
                    "autoexec_test.sas"}
_CONFIG_NAME_HINTS = re.compile(
    r'(config|param|global|setting|constant|env|environment)',
    re.IGNORECASE
)


def classify_role(path: Path, content: str) -> FileRole:
    """Heuristically classify a SAS file's role."""
    name_lower = path.name.lower()

    if name_lower in _AUTOEXEC_NAMES:
        return FileRole.AUTOEXEC

    if path.suffix.lower() == ".sh":
        return FileRole.SHELL_SCRIPT

    if path.suffix.lower() != ".sas":
        return FileRole.UNKNOWN

    # Is it in a macros/ or sasautos/ subdirectory?
    parts_lower = [p.lower() for p in path.parts]
    if any(p in ("macros", "macro", "sasautos", "autocall") for p in parts_lower):
        return FileRole.MACRO_LIB

    # Does it look like a config file? (mostly %let statements, few data/proc)
    let_count = len(re.findall(r'%let\b', content, re.IGNORECASE))
    data_proc_count = len(re.findall(r'\b(data|proc)\s+\w', content, re.IGNORECASE))
    if let_count > 5 and data_proc_count < 3:
        return FileRole.GLOBAL_CONFIG

    # Config-like filename
    if _CONFIG_NAME_HINTS.search(name_lower):
        return FileRole.GLOBAL_CONFIG

    # Contains only macro definitions?
    macro_def_count = len(re.findall(r'%macro\b', content, re.IGNORECASE))
    if macro_def_count >= 1 and data_proc_count < 2:
        return FileRole.MACRO_LIB

    return FileRole.SAS_SOURCE


# ---------------------------------------------------------------------------
# Main ingestion function
# ---------------------------------------------------------------------------

def ingest_project(
    uploaded_files: list[tuple[str, bytes]],          # (filename, bytes) pairs
    manual_run_order: Optional[list[str]] = None,     # filenames in run order
    sasautos_override: Optional[str] = None,
    environment: str = "UNKNOWN",
) -> ProjectRegistry:
    """
    Core ingestion function — accepts raw file bytes and returns a ProjectRegistry.

    Parameters
    ----------
    uploaded_files  : list of (display_name, bytes) tuples from Streamlit upload
    manual_run_order: list of filenames in user-specified execution order
                      (overrides shell script derivation)
    sasautos_override: explicit SASAUTOS path
    environment     : 'DEV' | 'TEST' | 'PROD' | 'UNKNOWN'
    """
    import tempfile

    registry = ProjectRegistry(environment=environment)
    warnings = registry.ingestion_warnings

    # Write uploaded files to a temp directory so pathlib operations work
    tmpdir = Path(tempfile.mkdtemp(prefix="sas_ingest_"))

    entries: dict[str, FileEntry] = {}

    for display_name, raw_bytes in uploaded_files:
        path = tmpdir / display_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw_bytes)

        enc = detect_encoding(raw_bytes)
        try:
            content = raw_bytes.decode(enc)
        except (UnicodeDecodeError, LookupError):
            content = raw_bytes.decode("latin-1")
            enc = "latin-1"

        role = classify_role(path, content)
        entry = FileEntry(
            path=path,
            role=role,
            run_order=None,
            encoding=enc,
            line_count=len(content.splitlines()),
            sha256=sha256_content(content),
            content=content,
        )
        entries[display_name] = entry
        registry.files.append(entry)

        # SASAUTOS detection from SAS content
        if path.suffix.lower() == ".sas" and not registry.sasautos_path:
            detected = detect_sasautos(content)
            if detected:
                registry.sasautos_path = detected

    # Override SASAUTOS if user provided one
    if sasautos_override:
        registry.sasautos_path = sasautos_override

    # --- Derive run order ---
    shell_entries = [e for e in registry.files if e.role == FileRole.SHELL_SCRIPT]

    if manual_run_order:
        # User-specified order takes absolute precedence
        for order_idx, filename in enumerate(manual_run_order, start=1):
            # Match by filename (basename)
            matched = [e for e in registry.files
                       if e.path.name == filename or str(e.path) == filename]
            if matched:
                matched[0].run_order = order_idx
            else:
                warnings.append(
                    f"Run order references '{filename}' which was not found in uploaded files"
                )

    elif shell_entries:
        # Try to derive order from shell scripts
        all_shell_files: list[tuple[int, str]] = []
        for sh_entry in shell_entries:
            parsed = parse_shell_script(sh_entry.content, sh_entry.path)
            all_shell_files.extend(parsed["ordered_sas_files"])
            registry.shell_params.update(parsed["sysparm_values"])
            if parsed["env_hint"] != "UNKNOWN":
                registry.environment = parsed["env_hint"]

        # Assign run order in the order they appear across all shell scripts
        seen: dict[str, int] = {}
        seq = 1
        for _, resolved_path in sorted(all_shell_files, key=lambda x: x[0]):
            basename = Path(resolved_path).name
            if basename not in seen:
                seen[basename] = seq
                seq += 1
            # Find matching entry
            for entry in registry.files:
                if entry.path.name == basename and entry.run_order is None:
                    entry.run_order = seen[basename]

        if not seen:
            warnings.append(
                "Shell script(s) found but no SAS invocations detected. "
                "Check that SAS files are called with 'sas' or '-sysin'. "
                "You can set run order manually."
            )

    else:
        # No shell script and no manual order — assign alphabetical order with warning
        sas_files = sorted(
            [e for e in registry.files if e.path.suffix.lower() == ".sas"],
            key=lambda e: (e.run_order is None, e.path.name)
        )
        for idx, entry in enumerate(sas_files, start=1):
            if entry.run_order is None:
                entry.run_order = idx

        if sas_files:
            warnings.append(
                "No shell script and no manual run order provided. "
                "Files have been ordered alphabetically — REVIEW THIS ORDER "
                "before proceeding to Phase 2."
            )

    # Final validation
    run_order_files = [e for e in registry.files if e.run_order is not None]
    if not run_order_files:
        warnings.append("No files assigned to run sequence — project may be empty or misconfigured.")

    autoexecs = [e for e in registry.files if e.role == FileRole.AUTOEXEC]
    if not autoexecs:
        warnings.append(
            "No autoexec.sas found. If this project uses a global autoexec, "
            "upload it and it will be processed before all other files."
        )

    return registry
