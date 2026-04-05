"""
phase2/inventory_classifier.py — Project-wide entity auto-classifier.

Reads the Phase 2 dependency graph and classifies every dataset, macro,
global variable, and LIBNAME into a typed category with a confidence level.

Classification outputs feed:
  - Phase 3: which macros to stub vs expand vs flag
  - Phase 5: which read pattern to generate (read_sql vs read_parquet etc.)
  - Phase 6: which datasets to skip in numerical validation
  - Agent 1 (when implemented): what counts as a broken chain vs a raw input

The classifier distinguishes between what it KNOWS for certain,
what it can INFER with high confidence, and what genuinely needs
a human to clarify. Only the last category goes to the mandatory table.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


# ── Classification enumerations ───────────────────────────────────────────

# Datasets
DS_TEMPORARY       = "TEMPORARY"        # WORK.* — in-memory, session-scoped
DS_PERM_INTERNAL   = "PERM_INTERNAL"    # produced and consumed within this project
DS_PERM_OUTPUT     = "PERM_OUTPUT"      # produced here, never consumed — final deliverable
DS_RAW_PERMANENT   = "RAW_PERMANENT"    # external permanent source (filesystem library)
DS_RAW_DATABASE    = "RAW_DATABASE"     # external database source (Oracle, ODBC etc.)
DS_RAW_FILE        = "RAW_FILE"         # flat-file source via FILENAME/INFILE
DS_UNKNOWN_DYNAMIC = "UNKNOWN_DYNAMIC"  # name contains &&var — unknowable at scan time
DS_AMBIGUOUS       = "AMBIGUOUS"        # consumed but not produced, no LIBNAME found

DS_CHOICES = [
    DS_TEMPORARY, DS_PERM_INTERNAL, DS_PERM_OUTPUT,
    DS_RAW_PERMANENT, DS_RAW_DATABASE, DS_RAW_FILE,
    DS_UNKNOWN_DYNAMIC, DS_AMBIGUOUS,
]

# Macros
MAC_UTILITY        = "UTILITY"          # logging, formatting, no data side-effects
MAC_DATA_TRANSFORM = "DATA_TRANSFORM"   # reads/writes datasets — must be converted
MAC_MODEL          = "MODEL"            # fits a statistical model — ESCALATED
MAC_AMBIGUOUS      = "AMBIGUOUS"        # called but not defined in scanned files

MAC_CHOICES = [MAC_UTILITY, MAC_DATA_TRANSFORM, MAC_MODEL, MAC_AMBIGUOUS]

# Global variables
GV_CONFIG_VALUE    = "CONFIG_VALUE"     # literal value from %LET — known
GV_RUNTIME         = "RUNTIME_COMPUTED" # CALL SYMPUT / SYMGET — unknowable
GV_AMBIGUOUS       = "AMBIGUOUS"        # referenced but never set in scanned files

GV_CHOICES = [GV_CONFIG_VALUE, GV_RUNTIME, GV_AMBIGUOUS]

# LIBNAMEs
LIB_FILESYSTEM     = "FILESYSTEM"       # local or network path
LIB_DATABASE_ORACLE= "DATABASE_ORACLE"  # Oracle via ENGINE=ORACLE
LIB_DATABASE_ODBC  = "DATABASE_ODBC"    # ODBC / Teradata / SQL Server
LIB_DATABASE_OTHER = "DATABASE_OTHER"   # other engine
LIB_WORK           = "WORK_LIBRARY"     # SAS work — always temporary
LIB_AMBIGUOUS      = "AMBIGUOUS"        # cannot determine type

LIB_CHOICES = [
    LIB_FILESYSTEM, LIB_DATABASE_ORACLE, LIB_DATABASE_ODBC,
    LIB_DATABASE_OTHER, LIB_WORK, LIB_AMBIGUOUS,
]

# Confidence levels
CONF_CERTAIN = "CERTAIN"   # deterministically knowable from code
CONF_HIGH    = "HIGH"      # strong heuristic signal, almost certainly correct
CONF_MEDIUM  = "MEDIUM"    # pattern match, user should verify


# ── Known utility macro patterns ──────────────────────────────────────────
# Macros whose names strongly suggest they are logging/utility only.
# These are common in banking SAS shops. Classified as UTILITY at MEDIUM confidence.
KNOWN_UTILITY_PATTERNS = re.compile(
    r'^(section|rowcount|log_|put_log|debug_|timer_|check_|assert_|banner_|'
    r'header_|footer_|title_|divider_|separator_|print_log|put_msg|'
    r'note_|warn_|error_|info_|trace_|audit_)',
    re.IGNORECASE
)

# Statistical model proc names — a macro containing these is MODEL risk
MODEL_PROC_SIGNALS = {
    "PROC_LOGISTIC", "PROC_HPLOGISTIC", "PROC_REG", "PROC_HPREG",
    "PROC_GLM", "PROC_MIXED", "PROC_GENMOD", "PROC_NLMIXED",
    "PROC_PHREG", "PROC_LIFEREG", "PROC_QUANTREG", "PROC_SCORE",
    "PROC_SURVEYLOGISTIC", "PROC_SURVEYREG",
}

# Oracle/DB engine keywords
DB_ENGINES = {
    "ORACLE": LIB_DATABASE_ORACLE,
    "ODBC": LIB_DATABASE_ODBC,
    "TERADATA": LIB_DATABASE_ODBC,
    "SQLSERVER": LIB_DATABASE_ODBC,
    "MYSQL": LIB_DATABASE_ODBC,
    "POSTGRES": LIB_DATABASE_ODBC,
    "HADOOP": LIB_DATABASE_OTHER,
    "HIVE": LIB_DATABASE_OTHER,
    "GREENPLUM": LIB_DATABASE_ODBC,
}


# ── Inventory entry dataclasses ───────────────────────────────────────────

@dataclass
class DatasetEntry:
    name:              str
    classification:    str
    confidence:        str
    evidence:          str
    produced_by:       Optional[str]    = None
    consumed_by:       list[str]        = field(default_factory=list)
    python_equivalent: str              = ""
    libref:            str              = ""
    requires_confirmation: bool         = False
    user_confirmed:    bool             = False
    user_override:     Optional[str]    = None

    @property
    def effective_classification(self) -> str:
        return self.user_override or self.classification

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "classification": self.classification,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "produced_by": self.produced_by,
            "consumed_by": self.consumed_by,
            "python_equivalent": self.python_equivalent,
            "libref": self.libref,
            "requires_confirmation": self.requires_confirmation,
            "user_confirmed": self.user_confirmed,
            "user_override": self.user_override,
            "effective_classification": self.effective_classification,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "DatasetEntry":
        e = cls(
            name=d["name"],
            classification=d["classification"],
            confidence=d["confidence"],
            evidence=d["evidence"],
            produced_by=d.get("produced_by"),
            consumed_by=d.get("consumed_by", []),
            python_equivalent=d.get("python_equivalent", ""),
            libref=d.get("libref", ""),
            requires_confirmation=d.get("requires_confirmation", False),
            user_confirmed=d.get("user_confirmed", False),
            user_override=d.get("user_override"),
        )
        return e


@dataclass
class MacroEntry:
    name:              str
    classification:    str
    confidence:        str
    evidence:          str
    defined_in:        Optional[str]    = None
    called_by:         list[str]        = field(default_factory=list)
    python_equivalent: str              = ""
    requires_confirmation: bool         = False
    user_confirmed:    bool             = False
    user_override:     Optional[str]    = None

    @property
    def effective_classification(self) -> str:
        return self.user_override or self.classification

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "classification": self.classification,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "defined_in": self.defined_in,
            "called_by": self.called_by,
            "python_equivalent": self.python_equivalent,
            "requires_confirmation": self.requires_confirmation,
            "user_confirmed": self.user_confirmed,
            "user_override": self.user_override,
            "effective_classification": self.effective_classification,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MacroEntry":
        return cls(
            name=d["name"],
            classification=d["classification"],
            confidence=d["confidence"],
            evidence=d["evidence"],
            defined_in=d.get("defined_in"),
            called_by=d.get("called_by", []),
            python_equivalent=d.get("python_equivalent", ""),
            requires_confirmation=d.get("requires_confirmation", False),
            user_confirmed=d.get("user_confirmed", False),
            user_override=d.get("user_override"),
        )


@dataclass
class GlobalVarEntry:
    name:              str
    classification:    str
    confidence:        str
    evidence:          str
    sas_value:         Optional[str]    = None
    python_value:      Optional[str]    = None
    set_in:            Optional[str]    = None
    requires_confirmation: bool         = False
    user_confirmed:    bool             = False
    user_value:        Optional[str]    = None   # user-supplied value

    @property
    def effective_python_value(self) -> Optional[str]:
        return self.user_value or self.python_value

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "classification": self.classification,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "sas_value": self.sas_value,
            "python_value": self.python_value,
            "set_in": self.set_in,
            "requires_confirmation": self.requires_confirmation,
            "user_confirmed": self.user_confirmed,
            "user_value": self.user_value,
            "effective_python_value": self.effective_python_value,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "GlobalVarEntry":
        return cls(
            name=d["name"],
            classification=d["classification"],
            confidence=d["confidence"],
            evidence=d["evidence"],
            sas_value=d.get("sas_value"),
            python_value=d.get("python_value"),
            set_in=d.get("set_in"),
            requires_confirmation=d.get("requires_confirmation", False),
            user_confirmed=d.get("user_confirmed", False),
            user_value=d.get("user_value"),
        )


@dataclass
class LibnameEntry:
    name:              str
    classification:    str
    confidence:        str
    evidence:          str
    sas_path:          Optional[str]    = None
    engine:            Optional[str]    = None
    defined_in:        Optional[str]    = None
    python_equivalent: str             = ""
    requires_confirmation: bool         = False
    user_confirmed:    bool             = False
    user_override:     Optional[str]    = None
    user_python:       Optional[str]    = None   # user-supplied Python connection string

    @property
    def effective_classification(self) -> str:
        return self.user_override or self.classification

    @property
    def effective_python(self) -> str:
        return self.user_python or self.python_equivalent

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "classification": self.classification,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "sas_path": self.sas_path,
            "engine": self.engine,
            "defined_in": self.defined_in,
            "python_equivalent": self.python_equivalent,
            "requires_confirmation": self.requires_confirmation,
            "user_confirmed": self.user_confirmed,
            "user_override": self.user_override,
            "user_python": self.user_python,
            "effective_classification": self.effective_classification,
            "effective_python": self.effective_python,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "LibnameEntry":
        return cls(
            name=d["name"],
            classification=d["classification"],
            confidence=d["confidence"],
            evidence=d["evidence"],
            sas_path=d.get("sas_path"),
            engine=d.get("engine"),
            defined_in=d.get("defined_in"),
            python_equivalent=d.get("python_equivalent", ""),
            requires_confirmation=d.get("requires_confirmation", False),
            user_confirmed=d.get("user_confirmed", False),
            user_override=d.get("user_override"),
            user_python=d.get("user_python"),
        )


# ── Main inventory dataclass ──────────────────────────────────────────────

@dataclass
class ProjectInventory:
    datasets:    dict[str, DatasetEntry]    = field(default_factory=dict)
    macros:      dict[str, MacroEntry]      = field(default_factory=dict)
    global_vars: dict[str, GlobalVarEntry]  = field(default_factory=dict)
    libnames:    dict[str, LibnameEntry]    = field(default_factory=dict)
    metadata:    dict                       = field(default_factory=dict)

    @property
    def mandatory_items(self) -> list:
        """All items that require user confirmation before Phase 3."""
        items = []
        for ds  in self.datasets.values():
            if ds.requires_confirmation and not ds.user_confirmed:
                items.append(("dataset", ds))
        for mac in self.macros.values():
            if mac.requires_confirmation and not mac.user_confirmed:
                items.append(("macro", mac))
        for gv  in self.global_vars.values():
            if gv.requires_confirmation and not gv.user_confirmed:
                items.append(("global_var", gv))
        for lib in self.libnames.values():
            if lib.requires_confirmation and not lib.user_confirmed:
                items.append(("libname", lib))
        return items

    @property
    def all_mandatory_confirmed(self) -> bool:
        return len(self.mandatory_items) == 0

    def to_dict(self) -> dict:
        self.metadata["all_mandatory_confirmed"] = self.all_mandatory_confirmed
        self.metadata["mandatory_remaining"] = len(self.mandatory_items)
        return {
            "datasets":    {k: v.to_dict() for k, v in self.datasets.items()},
            "macros":      {k: v.to_dict() for k, v in self.macros.items()},
            "global_vars": {k: v.to_dict() for k, v in self.global_vars.items()},
            "libnames":    {k: v.to_dict() for k, v in self.libnames.items()},
            "metadata":    self.metadata,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ProjectInventory":
        inv = cls(
            datasets    = {k: DatasetEntry.from_dict(v)   for k, v in d.get("datasets",    {}).items()},
            macros      = {k: MacroEntry.from_dict(v)     for k, v in d.get("macros",      {}).items()},
            global_vars = {k: GlobalVarEntry.from_dict(v) for k, v in d.get("global_vars", {}).items()},
            libnames    = {k: LibnameEntry.from_dict(v)   for k, v in d.get("libnames",    {}).items()},
            metadata    = d.get("metadata", {}),
        )
        return inv

    def risk_summary(self) -> dict:
        """Counts by type for the pre-conversion risk report."""
        return {
            "datasets_total":          len(self.datasets),
            "datasets_ambiguous":      sum(1 for d in self.datasets.values()    if d.classification == DS_AMBIGUOUS),
            "datasets_dynamic":        sum(1 for d in self.datasets.values()    if d.classification == DS_UNKNOWN_DYNAMIC),
            "datasets_raw":            sum(1 for d in self.datasets.values()    if d.classification in (DS_RAW_PERMANENT, DS_RAW_DATABASE, DS_RAW_FILE)),
            "datasets_temporary":      sum(1 for d in self.datasets.values()    if d.classification == DS_TEMPORARY),
            "macros_total":            len(self.macros),
            "macros_ambiguous":        sum(1 for m in self.macros.values()      if m.classification == MAC_AMBIGUOUS),
            "macros_data_critical":    sum(1 for m in self.macros.values()      if m.classification in (MAC_DATA_TRANSFORM, MAC_MODEL)),
            "global_vars_total":       len(self.global_vars),
            "global_vars_ambiguous":   sum(1 for g in self.global_vars.values() if g.classification == GV_AMBIGUOUS),
            "libnames_total":          len(self.libnames),
            "libnames_database":       sum(1 for l in self.libnames.values()    if "DATABASE" in l.classification),
            "mandatory_remaining":     len(self.mandatory_items),
        }


# ── Helper functions ──────────────────────────────────────────────────────

def _sas_date_to_python(value: str) -> str:
    """Convert a SAS date literal or string to a Python expression."""
    # '31DEC2023'd → pd.Timestamp('2023-12-31')
    m = re.match(r"['\"](\d{1,2})([A-Za-z]{3})(\d{4})['\"]d$", value.strip(), re.IGNORECASE)
    if m:
        day, mon_str, year = m.group(1), m.group(2).upper(), m.group(3)
        months = {"JAN":"01","FEB":"02","MAR":"03","APR":"04","MAY":"05","JUN":"06",
                  "JUL":"07","AUG":"08","SEP":"09","OCT":"10","NOV":"11","DEC":"12"}
        mon = months.get(mon_str, "01")
        return f"pd.Timestamp('{year}-{mon}-{int(day):02d}')"
    # Numeric
    if re.match(r"^\d+$", value.strip()):
        return value.strip()
    # String
    return repr(value.strip().strip("'\""))


def _build_libname_map(graph: dict) -> dict[str, dict]:
    """
    Extract a project-wide LIBNAME map from the graph.
    Returns {libref_upper: {"path": ..., "engine": ..., "defined_in": ...}}
    """
    lib_map: dict[str, dict] = {}
    for fname, fnode in graph.get("files", {}).items():
        for ref, path in fnode.get("libnames", {}).items():
            ref_upper = ref.upper()
            if ref_upper not in lib_map:
                lib_map[ref_upper] = {
                    "path": path,
                    "engine": None,
                    "defined_in": fname,
                }
    # Also pull from external_databases flags for engine info
    for flag in graph.get("flags", {}).get("external_databases", []):
        ref = flag.get("ref", "").upper()
        engine = flag.get("engine", "").upper()
        if ref and ref not in lib_map:
            lib_map[ref] = {"path": None, "engine": engine, "defined_in": flag.get("file")}
        elif ref:
            lib_map[ref]["engine"] = engine
    return lib_map


# ── Classifier ────────────────────────────────────────────────────────────

def classify_project(graph: dict) -> ProjectInventory:
    """
    Main entry point.
    Takes the Phase 2 graph and returns a fully classified ProjectInventory.
    Items that are CERTAIN or HIGH confidence are auto-classified.
    Items that are AMBIGUOUS have requires_confirmation=True.
    """
    inv = ProjectInventory(metadata={
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "all_mandatory_confirmed": False,
    })

    lib_map = _build_libname_map(graph)

    # ── Classify LIBNAMEs ─────────────────────────────────────────────────
    for ref, info in lib_map.items():
        entry = _classify_libname(ref, info)
        inv.libnames[ref] = entry

    # ── Classify datasets ─────────────────────────────────────────────────
    for ds_name, ds_info in graph.get("datasets", {}).items():
        entry = _classify_dataset(ds_name, ds_info, lib_map)
        inv.datasets[ds_name] = entry

    # ── Classify macros ───────────────────────────────────────────────────
    # First pass: macros defined within the project
    for mac_name, mac_info in graph.get("macros", {}).items():
        if mac_info.get("defined"):
            entry = _classify_defined_macro(mac_name, mac_info, graph)
            inv.macros[mac_name] = entry

    # Second pass: unresolved macros (called but not defined)
    for flag in graph.get("flags", {}).get("unresolved_macros", []):
        mac_name = flag.get("macro", "")
        if not mac_name or mac_name in inv.macros:
            continue
        entry = _classify_unresolved_macro(mac_name, flag)
        inv.macros[mac_name] = entry

    # ── Classify global variables ─────────────────────────────────────────
    for var_name, var_info in graph.get("global_vars", {}).items():
        entry = _classify_global_var(var_name, var_info)
        inv.global_vars[var_name] = entry

    return inv


def _classify_dataset(ds_name: str, ds_info: dict,
                       lib_map: dict) -> DatasetEntry:
    produced_by  = ds_info.get("produced_by")
    consumed_by  = ds_info.get("consumed_by", [])
    is_dynamic   = ds_info.get("is_dynamic", False)

    # Parse libref from ds_name (LIBREF.DATASET or just DATASET)
    parts = ds_name.split(".", 1)
    libref = parts[0] if len(parts) == 2 else "WORK"
    dataset_part = parts[1] if len(parts) == 2 else parts[0]

    # ── CERTAIN classifications ───────────────────────────────────────────
    if is_dynamic or "&&" in ds_name or "&" in ds_name:
        py_eq = "# RUNTIME_DETERMINED — dataset name contains macro variable"
        return DatasetEntry(
            name=ds_name, libref=libref,
            classification=DS_UNKNOWN_DYNAMIC, confidence=CONF_CERTAIN,
            evidence="Dataset name contains &&var or &var — unknowable at scan time.",
            produced_by=produced_by, consumed_by=consumed_by,
            python_equivalent=py_eq, requires_confirmation=True,
        )

    if libref.upper() == "WORK" or ds_name == "_NULL_":
        py_eq = ""  # in-memory, no I/O needed
        return DatasetEntry(
            name=ds_name, libref="WORK",
            classification=DS_TEMPORARY, confidence=CONF_CERTAIN,
            evidence="WORK library datasets are always session-scoped in-memory tables.",
            produced_by=produced_by, consumed_by=consumed_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    is_internal = produced_by and produced_by != "EXTERNAL"

    if is_internal and consumed_by:
        py_eq = ""  # passed between Python functions, no I/O
        return DatasetEntry(
            name=ds_name, libref=libref,
            classification=DS_PERM_INTERNAL, confidence=CONF_CERTAIN,
            evidence=f"Produced by '{produced_by}' and consumed by "
                     f"{len(consumed_by)} file(s) within this project.",
            produced_by=produced_by, consumed_by=consumed_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    if is_internal and not consumed_by:
        stem = re.sub(r'[^a-z0-9_]', '_', dataset_part.lower())
        py_eq = f"df.to_parquet(output_path / '{stem}.parquet')"
        return DatasetEntry(
            name=ds_name, libref=libref,
            classification=DS_PERM_OUTPUT, confidence=CONF_CERTAIN,
            evidence=f"Produced by '{produced_by}' but never consumed within "
                     f"this project — likely a final deliverable.",
            produced_by=produced_by, consumed_by=consumed_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    # ── External datasets (consumed but not produced here) ─────────────────
    lib_info = lib_map.get(libref.upper(), {})

    if lib_info.get("engine"):
        engine = lib_info["engine"].upper()
        cls    = DB_ENGINES.get(engine, LIB_DATABASE_OTHER)
        stem   = dataset_part.upper()
        py_eq  = f"pd.read_sql('SELECT * FROM {stem}', conn_{libref.lower()})"
        return DatasetEntry(
            name=ds_name, libref=libref,
            classification=DS_RAW_DATABASE, confidence=CONF_HIGH,
            evidence=f"Libref '{libref}' uses engine={engine} — database source.",
            produced_by=None, consumed_by=consumed_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    if lib_info.get("path"):
        path = lib_info["path"]
        stem = re.sub(r'[^a-z0-9_]', '_', dataset_part.lower())
        py_eq = f"pd.read_parquet(DATA_PATH / '{stem}.parquet')"
        return DatasetEntry(
            name=ds_name, libref=libref,
            classification=DS_RAW_PERMANENT, confidence=CONF_HIGH,
            evidence=f"Libref '{libref}' maps to filesystem path '{path}'. "
                     f"Consumed in {len(consumed_by)} file(s) but never produced here.",
            produced_by=None, consumed_by=consumed_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    # ── Genuinely ambiguous — needs user input ─────────────────────────────
    return DatasetEntry(
        name=ds_name, libref=libref,
        classification=DS_AMBIGUOUS, confidence=CONF_MEDIUM,
        evidence=f"Consumed in {len(consumed_by)} file(s) but never produced "
                 f"in this project. Libref '{libref}' has no LIBNAME statement "
                 f"in the scanned files.",
        produced_by=None, consumed_by=consumed_by,
        python_equivalent="",
        requires_confirmation=True,
    )


def _classify_libname(ref: str, info: dict) -> LibnameEntry:
    path   = info.get("path", "") or ""
    engine = info.get("engine", "") or ""
    defin  = info.get("defined_in", "")

    if ref.upper() == "WORK":
        return LibnameEntry(
            name=ref, classification=LIB_WORK, confidence=CONF_CERTAIN,
            evidence="WORK is the SAS session-scoped temporary library.",
            sas_path=None, engine=None, defined_in=defin,
            python_equivalent="# WORK datasets are in-memory DataFrames",
            requires_confirmation=False,
        )

    if engine:
        eng_up = engine.upper()
        cls    = DB_ENGINES.get(eng_up, LIB_DATABASE_OTHER)
        py_eq  = f"# {ref}_conn = create_engine('...{eng_up.lower()}://...')"
        return LibnameEntry(
            name=ref, classification=cls, confidence=CONF_CERTAIN,
            evidence=f"ENGINE={engine} specified in LIBNAME statement.",
            sas_path=path or None, engine=engine, defined_in=defin,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    if path and (path.startswith("/") or re.match(r"[A-Za-z]:[/\\]", path) or
                 path.startswith("\\\\") or path.startswith(".")):
        py_eq = f"{ref.upper()}_PATH = Path('{path}')"
        return LibnameEntry(
            name=ref, classification=LIB_FILESYSTEM, confidence=CONF_HIGH,
            evidence=f"Path '{path}' is a filesystem location.",
            sas_path=path, engine=None, defined_in=defin,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    return LibnameEntry(
        name=ref, classification=LIB_AMBIGUOUS, confidence=CONF_MEDIUM,
        evidence=f"LIBNAME '{ref}' in '{defin}' — cannot determine type "
                 f"(no ENGINE and no recognisable path format).",
        sas_path=path or None, engine=engine or None, defined_in=defin,
        python_equivalent="",
        requires_confirmation=True,
    )


def _classify_defined_macro(mac_name: str, mac_info: dict,
                             graph: dict) -> MacroEntry:
    defined_in = mac_info.get("defined_in", "")
    called_by  = mac_info.get("called_by", [])

    # Check for model proc signals in the file that defines this macro
    file_info   = graph.get("files", {}).get(defined_in, {})
    counts      = file_info.get("construct_counts", {})
    has_model   = any(k in MODEL_PROC_SIGNALS for k in counts)
    has_data_io = any(
        k in ("DATA_OUTPUT", "PROC_SQL_CREATE") for k in counts
    ) or bool(file_info.get("produces"))

    # Check utility name pattern
    is_utility_name = bool(KNOWN_UTILITY_PATTERNS.match(mac_name))

    if has_model:
        py_eq = f"# ESCALATED: {mac_name}() fits a statistical model — manual conversion"
        return MacroEntry(
            name=mac_name, classification=MAC_MODEL, confidence=CONF_HIGH,
            evidence=f"Macro in '{defined_in}' contains statistical model proc calls.",
            defined_in=defined_in, called_by=called_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    if has_data_io:
        py_eq = f"# DATA_TRANSFORM: {mac_name}() — see converted function"
        return MacroEntry(
            name=mac_name, classification=MAC_DATA_TRANSFORM, confidence=CONF_HIGH,
            evidence=f"Macro in '{defined_in}' produces or modifies datasets.",
            defined_in=defined_in, called_by=called_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    if is_utility_name:
        py_eq = f"# stub: {mac_name}() is a logging/utility macro"
        return MacroEntry(
            name=mac_name, classification=MAC_UTILITY, confidence=CONF_MEDIUM,
            evidence=f"Name matches known utility pattern. Defined in '{defined_in}' "
                     f"with no detected dataset I/O.",
            defined_in=defined_in, called_by=called_by,
            python_equivalent=py_eq, requires_confirmation=False,
        )

    # No data I/O detected and no model — likely utility
    py_eq = f"# stub: {mac_name}() — utility macro (no dataset I/O detected)"
    return MacroEntry(
        name=mac_name, classification=MAC_UTILITY, confidence=CONF_HIGH,
        evidence=f"Defined in '{defined_in}'. No dataset reads or writes detected.",
        defined_in=defined_in, called_by=called_by,
        python_equivalent=py_eq, requires_confirmation=False,
    )


def _classify_unresolved_macro(mac_name: str, flag: dict) -> MacroEntry:
    called_from = flag.get("called_from", "?")

    # Even for unresolved, check the name pattern
    if KNOWN_UTILITY_PATTERNS.match(mac_name):
        return MacroEntry(
            name=mac_name, classification=MAC_UTILITY, confidence=CONF_MEDIUM,
            evidence=f"Called from '{called_from}' but not defined in scanned files. "
                     f"Name matches known utility pattern.",
            defined_in=None, called_by=[called_from],
            python_equivalent=f"# stub: {mac_name}() — assumed utility",
            requires_confirmation=True,  # medium confidence → still ask
        )

    return MacroEntry(
        name=mac_name, classification=MAC_AMBIGUOUS, confidence=CONF_MEDIUM,
        evidence=f"Called from '{called_from}' but not found in any scanned file. "
                 f"Could be a utility stub or a critical data-transformation macro.",
        defined_in=None, called_by=[called_from],
        python_equivalent="",
        requires_confirmation=True,
    )


def _classify_global_var(var_name: str, var_info: dict) -> GlobalVarEntry:
    value  = var_info.get("value", "") or ""
    set_in = var_info.get("set_in", "")

    # Check if it was set via CALL SYMPUT (runtime computed)
    if var_info.get("runtime_computed"):
        return GlobalVarEntry(
            name=var_name, classification=GV_RUNTIME, confidence=CONF_CERTAIN,
            evidence="Value is assigned via CALL SYMPUT at runtime — unknowable at scan time.",
            sas_value=None, python_value=None, set_in=set_in,
            requires_confirmation=False,
        )

    if value:
        py_val = _sas_date_to_python(value)
        return GlobalVarEntry(
            name=var_name, classification=GV_CONFIG_VALUE, confidence=CONF_CERTAIN,
            evidence=f"Set to literal value '{value}' in '{set_in}'.",
            sas_value=value, python_value=py_val, set_in=set_in,
            requires_confirmation=False,
        )

    # Referenced but never set — needs user input
    return GlobalVarEntry(
        name=var_name, classification=GV_AMBIGUOUS, confidence=CONF_MEDIUM,
        evidence=f"Referenced in the project but no %LET or CALL SYMPUT "
                 f"found that sets its value within the scanned files.",
        sas_value=None, python_value=None, set_in=set_in,
        requires_confirmation=True,
    )
