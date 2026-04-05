"""
utils/output_manager.py — Central output folder management.

All phases write their artifacts through this module.
The user specifies one root folder in Phase 1; every downstream
phase resolves its paths from there.

Folder structure created on demand:
  <root>/
  ├── project_inventory.json    Phase 2 — user decisions on datasets/macros
  ├── dependency_graph.json     Phase 2 — full signal graph
  ├── conversion_detail.json    Phase 5 — per-chunk conversion results
  ├── manifest.json             Phase 7 — complete conversion manifest
  ├── conversion_report.html    Phase 7 — stakeholder HTML report
  ├── python/                   Phase 5 — converted Python files
  │   └── src/
  │       ├── config.py         global constants from %LET variables
  │       └── __init__.py
  ├── ast/                      Phase 4 — AST JSON files, one per SAS file
  ├── validation/               Phase 6 — numerical validation reports
  └── logs/                     diagnostic logs and agent reports
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


log = logging.getLogger(__name__)


class OutputManager:
    """
    Manages all file I/O for the SAS→Python pipeline.

    Usage
    -----
    Instantiate once in Phase 1 and store in session state:
        om = OutputManager("/path/to/output")
        st.session_state["output_manager"] = om

    Any phase then calls:
        om.write_json(om.project_inventory_path(), data)
        om.ast_path("01_extract_acct.sas")
        om.python_path("01_extract_acct.py")
    """

    # Fixed top-level filenames
    INVENTORY_FILE    = "project_inventory.json"
    GRAPH_FILE        = "dependency_graph.json"
    DETAIL_FILE       = "conversion_detail.json"
    MANIFEST_FILE     = "manifest.json"
    REPORT_HTML_FILE  = "conversion_report.html"

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()

    # ── Folder accessors ──────────────────────────────────────────────────

    @property
    def python_dir(self) -> Path:
        return self.root / "python"

    @property
    def python_src_dir(self) -> Path:
        return self.root / "python" / "src"

    @property
    def ast_dir(self) -> Path:
        return self.root / "ast"

    @property
    def validation_dir(self) -> Path:
        return self.root / "validation"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    # ── Top-level file paths ──────────────────────────────────────────────

    def project_inventory_path(self) -> Path:
        return self.root / self.INVENTORY_FILE

    def dependency_graph_path(self) -> Path:
        return self.root / self.GRAPH_FILE

    def conversion_detail_path(self) -> Path:
        return self.root / self.DETAIL_FILE

    def manifest_path(self) -> Path:
        return self.root / self.MANIFEST_FILE

    def report_html_path(self) -> Path:
        return self.root / self.REPORT_HTML_FILE

    # ── Subfolder file paths ──────────────────────────────────────────────

    def ast_path(self, sas_filename: str) -> Path:
        """Path for the AST JSON of a given SAS file."""
        stem = Path(sas_filename).stem
        return self.ast_dir / f"{stem}_ast.json"

    def python_path(self, sas_filename: str) -> Path:
        """Path for the converted Python file."""
        stem = Path(sas_filename).stem
        return self.python_dir / f"{stem}.py"

    def src_config_path(self) -> Path:
        return self.python_src_dir / "config.py"

    def src_init_path(self) -> Path:
        return self.python_src_dir / "__init__.py"

    def validation_report_path(self) -> Path:
        return self.validation_dir / "report.json"

    def validation_summary_path(self) -> Path:
        return self.validation_dir / "summary.csv"

    def log_path(self, name: str = "conversion.log") -> Path:
        return self.logs_dir / name

    def agent_report_path(self) -> Path:
        return self.logs_dir / "agent_reports.json"

    # ── Folder creation ───────────────────────────────────────────────────

    def create_structure(self):
        """Create all directories. Safe to call multiple times."""
        for d in [
            self.root,
            self.python_dir,
            self.python_src_dir,
            self.ast_dir,
            self.validation_dir,
            self.logs_dir,
        ]:
            d.mkdir(parents=True, exist_ok=True)

    def ensure_dir(self, path: Path) -> Path:
        """Ensure parent directory of path exists."""
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    # ── File I/O helpers ──────────────────────────────────────────────────

    def write_json(self, path: Path, data: Any,
                   indent: int = 2) -> Path:
        """Write data as JSON. Creates parent directory if needed."""
        self.ensure_dir(path)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, ensure_ascii=False,
                      default=str)
        log.debug("Wrote %s (%d bytes)", path.name, path.stat().st_size)
        return path

    def write_text(self, path: Path, content: str,
                   encoding: str = "utf-8") -> Path:
        """Write text content. Creates parent directory if needed."""
        self.ensure_dir(path)
        path.write_text(content, encoding=encoding)
        log.debug("Wrote %s (%d bytes)", path.name, path.stat().st_size)
        return path

    def load_json(self, path: Path,
                  default: Any = None) -> Any:
        """Load JSON file. Returns default if file does not exist."""
        if not path.exists():
            return default if default is not None else {}
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def load_text(self, path: Path, default: str = "") -> str:
        if not path.exists():
            return default
        return path.read_text(encoding="utf-8")

    def copy_file(self, src: Path, dest: Path) -> Path:
        """Copy a file into the output structure."""
        self.ensure_dir(dest)
        shutil.copy2(src, dest)
        return dest

    # ── State detection ───────────────────────────────────────────────────

    def has_previous_run(self) -> bool:
        """True if a project_inventory.json exists from a previous session."""
        return self.project_inventory_path().exists()

    def has_conversion_results(self) -> bool:
        """True if Phase 5 has already produced Python files."""
        py_files = list(self.python_dir.glob("*.py")) if self.python_dir.exists() else []
        return len(py_files) > 0

    def previous_run_summary(self) -> dict:
        """
        Summary of a previous run — for the Phase 1 'resume' prompt.
        Returns {} if no previous run.
        """
        if not self.has_previous_run():
            return {}
        inv = self.load_json(self.project_inventory_path())
        meta = inv.get("metadata", {})
        py_count = len(list(self.python_dir.glob("*.py"))) if self.python_dir.exists() else 0
        ast_count = len(list(self.ast_dir.glob("*.json"))) if self.ast_dir.exists() else 0
        return {
            "generated_at": meta.get("generated_at", "unknown"),
            "all_confirmed": meta.get("all_mandatory_confirmed", False),
            "python_files":  py_count,
            "ast_files":     ast_count,
        }

    # ── Python package helpers ────────────────────────────────────────────

    def write_config_py(self, global_vars: dict) -> Path:
        """
        Write python/src/config.py from confirmed global variables.
        Each %LET variable becomes a typed Python constant.
        """
        import re
        lines = [
            '"""',
            "src/config.py — Global constants converted from SAS %LET statements.",
            "Auto-generated by the SAS→Python pipeline. Do not edit manually.",
            '"""',
            "",
            "from pathlib import Path",
            "import pandas as pd",
            "",
        ]
        for var_name, var_info in sorted(global_vars.items()):
            py_name  = var_name.upper()
            py_value = var_info.get("python_value") or repr(var_info.get("value", ""))
            comment  = var_info.get("evidence", "")
            if comment:
                lines.append(f"# {comment}")
            lines.append(f"{py_name} = {py_value}")
            lines.append("")

        content = "\n".join(lines)
        return self.write_text(self.src_config_path(), content)

    def write_python_init(self) -> Path:
        """Write python/src/__init__.py."""
        content = '"""Converted SAS pipeline — auto-generated."""\n'
        return self.write_text(self.src_init_path(), content)

    def write_python_file(self, sas_filename: str, chunks: list) -> Path:
        """
        Write a complete converted Python module from a list of Chunk objects.
        Includes a module docstring and all converted function bodies.
        """
        stem = Path(sas_filename).stem
        lines = [
            '"""',
            f"Converted from {sas_filename}.",
            "Auto-generated by the SAS→Python pipeline.",
            "Review all ESCALATED and REQUIRES_REVIEW functions before deployment.",
            '"""',
            "",
            "import pandas as pd",
            "import numpy as np",
            "from pathlib import Path",
            "from src.config import *  # global constants",
            "",
        ]
        for chunk in chunks:
            src = (chunk.python_source or "").strip()
            if not src:
                continue
            lines.append(src)
            lines.append("")

        content = "\n".join(lines)
        
        # Completely strip all `#` comments to generate clean code 
        import ast
        try:
            parsed = ast.parse(content)
            content = ast.unparse(parsed)
        except Exception:
            pass # fallback to original if AST parse fails (e.g. invalid syntax)
            
        return self.write_text(self.python_path(sas_filename), content)

    def write_excel_report(self, records: list[dict]) -> Path:
        """Write chunk conversion metadata into an Excel spreadsheet."""
        import pandas as pd
        df = pd.DataFrame(records)
        
        # Ensure correct column order formatting
        cols = [
            "Code name", "Chunk number", "SAS code", "SAS line number", 
            "Python converted code", "Python line numbers", 
            "How it was converted", "Requires review or not"
        ]
        # Only keep columns that were actually passed (in case of missing data)
        df = df[[c for c in cols if c in df.columns]]
        
        out_path = self.root / "conversion_report.xlsx"
        df.to_excel(out_path, index=False)
        return out_path

    # ── Validation ────────────────────────────────────────────────────────

    @classmethod
    def validate_path(cls, path_str: str) -> tuple[bool, str]:
        """
        Validate a user-supplied output folder path.
        Returns (is_valid, error_message).
        """
        if not path_str or not path_str.strip():
            return False, "Path cannot be empty."
        try:
            p = Path(path_str).expanduser().resolve()
        except Exception as e:
            return False, f"Invalid path: {e}"

        # If it exists, must be a directory
        if p.exists() and not p.is_dir():
            return False, f"'{p}' exists but is not a directory."

        # Check writability by trying to create it
        try:
            p.mkdir(parents=True, exist_ok=True)
            test = p / ".write_test"
            test.touch()
            test.unlink()
        except PermissionError:
            return False, f"No write permission to '{p}'."
        except Exception as e:
            return False, f"Cannot create directory: {e}"

        return True, ""

    def __repr__(self) -> str:
        return f"OutputManager(root='{self.root}')"
