"""
app.py — SAS→Python Pipeline: Phase 1 & Phase 2 Streamlit UI

Phase 1: Project Ingestion
  - Upload SAS files, shell scripts, config files
  - Set run sequence (manual or auto-derived from shell scripts)
  - View file registry

Phase 2: Statement Scanning & Dependency Graph
  - Scan all files for signals
  - View dependency graph (Graphviz)
  - Browse signal inventory
  - See conversion order (topological sort)
  - Review flags and warnings

Run with:
    streamlit run app.py
"""

import json
import os
import sys
from pathlib import Path
from collections import Counter, defaultdict

import streamlit as st

# Add project root to path — must happen before any local imports
_PROJECT_ROOT = Path(__file__).parent.resolve()
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from phase1.ingestion import ingest_project, FileRole
from utils.output_manager import OutputManager
from phase2.comment_stripper import strip_comments
from phase2.statement_tokeniser import tokenise_file
from phase2.signal_extractor import extract_signals, SignalType, SignalFlag
from phase2.graph_assembler import assemble_graph
from phase2.topological_sort import topological_sort, conversion_plan_to_table


# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="SAS→Python Pipeline",
    page_icon="⚙️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Session state keys
# ---------------------------------------------------------------------------

def _init_state():
    defaults = {
        "registry": None,
        "all_signals": None,
        "graph": None,
        "plan": None,
        "run_order_input": "",
        "scan_complete": False,
        "llm_config": None,
        "agent_reports": None,
        "llm_models_cache": {},
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v

_init_state()


# ---------------------------------------------------------------------------
# Styling
# ---------------------------------------------------------------------------

st.markdown("""
<style>
.metric-card {
    background: #1e2736;
    border: 1px solid #2d3748;
    border-radius: 8px;
    padding: 16px 20px;
    margin: 4px 0;
}
.flag-critical { color: #fc8181; font-weight: 600; }
.flag-warning  { color: #f6ad55; }
.flag-info     { color: #68d391; }
.section-header {
    font-size: 1.1rem;
    font-weight: 600;
    color: #90cdf4;
    border-bottom: 1px solid #2d3748;
    padding-bottom: 6px;
    margin: 16px 0 12px 0;
}
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------

with st.sidebar:
    st.title("⚙️ SAS→Python Pipeline")
    st.caption("Banking Technology Modernisation")
    st.divider()

    # ── NAVIGATION ────────────────────────────────────────────────────────
    st.markdown("**Navigation**")
    page = st.radio(
        "Go to",
        [
            "Phase 1 — Ingest Project",
            "Phase 2 — Scan & Analyse",
            "Phase 3 — Macro Expansion",
            "Phase 4 — AST / Chunking",
            "Phase 5 — Conversion",
            "Phase 6 — Validation",
            "Phase 7 — Package & Manifest",
        ],
        label_visibility="collapsed",
    )

    # ── PROJECT METRICS ───────────────────────────────────────────────────
    if st.session_state.registry:
        st.divider()
        reg = st.session_state.registry
        s = reg.summary()
        st.markdown("**Current project**")
        st.metric("SAS files", s["sas_sources"] + s["macro_libs"] + s["global_configs"])
        st.metric("In run sequence", s["files_in_run_order"])
        if st.session_state.scan_complete:
            g = st.session_state.graph
            st.metric("Signals found", sum(
                len(sigs) for _, sigs in (st.session_state.all_signals or [])
            ))
            st.metric("Datasets mapped", len(g.get("datasets", {})))
            st.metric("Macros found", len(g.get("macros", {})))

    # ── LLM CONFIGURATION ─────────────────────────────────────────────────
    st.divider()
    with st.expander("🤖 LLM Configuration", expanded=st.session_state.get("llm_config") is None):
        from phase5.llm_config import LLMConfig, PROVIDER_GEMINI
        
        st.info("LLM connection is hardcoded to use **gemini-2.5-flash** as requested.")
        env_key = os.environ.get("GEMINI_API_KEY", "")
        api_key = st.text_input(
            "Google Gemini API Key",
            value=env_key,
            type="password",
            help="Get free key at aistudio.google.com",
            key="fixed_gemini_key",
        )
        
        cfg = LLMConfig(
            provider=PROVIDER_GEMINI,
            model_id="gemini-2.5-flash",
            api_key=api_key,
            connected=bool(api_key.strip()),
            error_msg="",
        )
        
        if api_key.strip():
            st.success("✓ Configured for gemini-2.5-flash")
        else:
            st.caption("Enter API key to enable LLM conversion")
            
        st.session_state["llm_config"] = cfg

        # Apply to environment so SDK auto-detection also works
        if api_key.strip():
            cfg.apply_to_env()

    # ── LLM status pill in sidebar ────────────────────────────────────────
    cfg_final = st.session_state.get("llm_config")
    if cfg_final and cfg_final.connected:
        st.success(f"🤖 {cfg_final.model_id}", icon=None)
    elif cfg_final and cfg_final.is_ready():
        st.info(f"🤖 {cfg_final.model_id} (untested)")
    else:
        st.warning("🤖 LLM not configured")




# ===========================================================================
# PHASE 1 — PROJECT INGESTION
# ===========================================================================

if page == "Phase 1 — Ingest Project":
    st.header("Phase 1 — Project Ingestion")
    st.markdown(
        "Upload your SAS project files, set the execution order, and register the project "
        "before scanning begins."
    )

    # ── Output folder ─────────────────────────────────────────────────────
    st.markdown('<div class="section-header">0. Output folder</div>', unsafe_allow_html=True)
    st.caption(
        "All pipeline outputs (inventory, AST files, converted Python, reports) "
        "are saved to this folder. Specify it once here — all phases use it."
    )

    output_folder_input = st.text_input(
        "Output folder path",
        value=st.session_state.get("output_folder", ""),
        placeholder="C:\\Users\\you\\sas_output  or  /home/you/sas_output",
        help="The folder will be created if it does not exist. Subfolders (ast/, python/, etc.) are created automatically.",
    )

    if output_folder_input.strip():
        valid, err = OutputManager.validate_path(output_folder_input.strip())
        if not valid:
            st.error(f"Invalid path: {err}")
        else:
            # Path changed or first time
            if output_folder_input.strip() != st.session_state.get("output_folder", ""):
                om = OutputManager(output_folder_input.strip())
                om.create_structure()
                st.session_state["output_folder"] = output_folder_input.strip()
                st.session_state["output_manager"] = om

                # Check for previous run
                if om.has_previous_run():
                    prev = om.previous_run_summary()
                    st.warning(
                        f"⚠ This folder has a previous run from **{prev.get('generated_at', 'unknown')}** — "
                        f"{prev.get('python_files', 0)} Python files, "
                        f"{prev.get('ast_files', 0)} AST files. "
                        f"The project inventory from that run has been loaded."
                    )
                    # Load previous inventory into session state
                    from phase2.inventory_classifier import ProjectInventory
                    inv_data = om.load_json(om.project_inventory_path())
                    if inv_data:
                        st.session_state["project_inventory"] = ProjectInventory.from_dict(inv_data)
                else:
                    st.success(f"✓ Output folder ready: `{output_folder_input.strip()}`")
            elif st.session_state.get("output_manager") is None:
                om = OutputManager(output_folder_input.strip())
                om.create_structure()
                st.session_state["output_manager"] = om
    else:
        st.info("ℹ Specify an output folder before proceeding. All pipeline outputs will be saved there.")

    st.divider()

    # ---- File upload ----
    st.markdown('<div class="section-header">1. Upload files</div>', unsafe_allow_html=True)

    col1, col2 = st.columns([2, 1])
    with col1:
        uploaded = st.file_uploader(
            "Upload SAS files (.sas), shell scripts (.sh), and any config files",
            type=["sas", "sh", "txt"],
            accept_multiple_files=True,
            help="Upload all files that make up the SAS project. Include autoexec.sas if present.",
        )

    with col2:
        st.markdown("**File role hints**")
        st.caption("""
        `autoexec.sas` → AUTOEXEC  
        Files with `macro` / `sasautos` in path → MACRO_LIB  
        Files with mostly `%let` → GLOBAL_CONFIG  
        `.sh` files → SHELL_SCRIPT  
        Everything else → SAS_SOURCE
        """)

    if uploaded:
        role_display = {
            "sas_source": ("📄", "SAS Source"),
            "autoexec": ("⚡", "Autoexec"),
            "macro_lib": ("🔧", "Macro Library"),
            "global_config": ("⚙️", "Global Config"),
            "shell_script": ("🐚", "Shell Script"),
            "unknown": ("❓", "Unknown"),
        }

        preview_pairs = [(f.name, f.read()) for f in uploaded]
        for f in uploaded:
            f.seek(0)  # reset after read above

        # Quick role preview
        st.markdown("**Detected file roles** (can be corrected in run sequence):")
        preview_cols = st.columns(min(4, len(preview_pairs)))
        for idx, (fname, raw_bytes) in enumerate(preview_pairs):
            from phase1.ingestion import classify_role, detect_encoding
            enc = detect_encoding(raw_bytes)
            try:
                content = raw_bytes.decode(enc)
            except Exception:
                content = raw_bytes.decode("latin-1")
            role = classify_role(Path(fname), content)
            icon, label = role_display.get(role.value, ("❓", "Unknown"))
            with preview_cols[idx % 4]:
                st.markdown(f"{icon} **{fname}**  \n_{label}_")

    # ---- Run sequence ----
    st.markdown('<div class="section-header">2. Set execution order</div>', unsafe_allow_html=True)

    order_mode = st.radio(
        "How is the run order determined?",
        ["Auto-detect from shell script", "Enter manually"],
        horizontal=True,
    )

    manual_order: list[str] = []
    if order_mode == "Enter manually":
        st.markdown(
            "Enter filenames in execution order, one per line. "
            "Files not listed will receive alphabetical order after listed files."
        )
        order_text = st.text_area(
            "Run sequence (one filename per line)",
            height=150,
            placeholder="global_params.sas\nautoexec.sas\nmacros/util_date.sas\nsrc/01_extract.sas\nsrc/02_prep.sas\nsrc/03_scoring.sas",
            key="run_order_input",
        )
        if order_text.strip():
            manual_order = [
                line.strip() for line in order_text.splitlines()
                if line.strip()
            ]

    # ---- SASAUTOS ----
    st.markdown('<div class="section-header">3. SASAUTOS path (optional)</div>', unsafe_allow_html=True)
    sasautos = st.text_input(
        "SASAUTOS directory path",
        placeholder="/data/sas/macros",
        help="Leave blank to auto-detect from OPTIONS SASAUTOS= statements in your files.",
    )

    # ---- Environment ----
    env = st.selectbox(
        "Environment",
        ["UNKNOWN", "DEV", "TEST", "PROD"],
        help="Affects how %IF PROD %THEN branches are evaluated",
    )

    # ---- Ingest button ----
    st.markdown("---")
    if st.button("▶ Ingest Project", type="primary", disabled=not uploaded):
        if not uploaded:
            st.error("Please upload at least one SAS file.")
        else:
            with st.spinner("Ingesting project…"):
                file_pairs = [(f.name, f.read()) for f in uploaded]
                registry = ingest_project(
                    uploaded_files=file_pairs,
                    manual_run_order=manual_order or None,
                    sasautos_override=sasautos.strip() or None,
                    environment=env,
                )
                st.session_state.registry = registry
                st.session_state.scan_complete = False
                st.session_state.all_signals = None
                st.session_state.graph = None
                st.session_state.plan = None
                st.session_state.project_inventory = None  # reset on new ingest

            st.success(f"✓ Ingested {len(registry.files)} files")

            if registry.ingestion_warnings:
                for w in registry.ingestion_warnings:
                    st.warning(w)

    # ---- Registry display ----
    if st.session_state.registry:
        reg = st.session_state.registry
        st.markdown('<div class="section-header">File registry</div>', unsafe_allow_html=True)

        rows = []
        for e in sorted(reg.files, key=lambda x: (x.run_order or 9999, x.path.name)):
            icon = role_display.get(e.role.value, ("❓", "Unknown"))[0]
            rows.append({
                "Order": e.run_order or "—",
                "File": f"{icon} {e.path.name}",
                "Role": e.role.value,
                "Lines": e.line_count,
                "Encoding": e.encoding,
                "SHA256": e.sha256[:12] + "…",
            })
        if rows:
            st.dataframe(rows, use_container_width=True, hide_index=True)

        if reg.sasautos_path:
            st.info(f"SASAUTOS: `{reg.sasautos_path}`")
        if reg.shell_params:
            st.info(f"Shell parameters: {reg.shell_params}")

        if st.session_state.get("output_folder"):
            st.markdown(
                "✅ Ready for Phase 2. Click **Phase 2 — Scan & Analyse** in the sidebar."
            )
        else:
            st.warning("⚠ Set the output folder (step 0 above) before proceeding.")


# ===========================================================================
# PHASE 2 — SCAN & ANALYSE
# ===========================================================================

elif page == "Phase 2 — Scan & Analyse":
    st.header("Phase 2 — Statement Scanning & Dependency Graph")

    if not st.session_state.registry:
        st.warning("⚠ Complete Phase 1 (Project Ingestion) first.")
        st.stop()

    reg = st.session_state.registry

    # ---- Scan trigger ----
    if st.button("▶ Scan Project", type="primary"):
        progress_bar = st.progress(0, text="Initialising scanner…")
        all_file_signals: list[tuple[dict, list]] = []
        sas_files = reg.all_sas_files()

        for idx, file_entry in enumerate(sas_files):
            progress_bar.progress(
                (idx + 1) / max(len(sas_files), 1),
                text=f"Scanning {file_entry.path.name}…"
            )
            # Strip comments → tokenise → extract signals
            cleaned = strip_comments(file_entry.content)
            stmts = tokenise_file(cleaned)
            signals, warnings = extract_signals(stmts, file_entry.path.name)

            file_info = {
                "name": file_entry.path.name,
                "path": str(file_entry.path),
                "run_order": file_entry.run_order,
                "role": file_entry.role.value,
            }
            all_file_signals.append((file_info, signals))

        progress_bar.progress(1.0, text="Building dependency graph…")
        graph = assemble_graph(all_file_signals)
        plan = topological_sort(graph)

        st.session_state.all_signals = all_file_signals
        st.session_state.graph = graph
        st.session_state.plan = plan
        st.session_state.scan_complete = True
        progress_bar.empty()
        st.success(f"✓ Scan complete — {sum(len(s) for _, s in all_file_signals):,} signals extracted")

    if not st.session_state.scan_complete:
        st.info("Press **Scan Project** to begin Phase 2 analysis.")
        st.stop()

    graph = st.session_state.graph
    plan = st.session_state.plan
    all_file_signals = st.session_state.all_signals
    all_signals_flat = [sig for _, sigs in all_file_signals for sig in sigs]

    # ---- Summary metrics ----
    st.markdown('<div class="section-header">Project metrics</div>', unsafe_allow_html=True)
    m1, m2, m3, m4, m5, m6, m7 = st.columns(7)
    m1.metric("Total signals", f"{len(all_signals_flat):,}")
    m2.metric("Files scanned", len(graph["files"]))
    m3.metric("Macros defined", len(graph["macros"]))
    m4.metric("Datasets mapped", len(graph["datasets"]))
    m5.metric("Global vars", len(graph["global_vars"]))
    runtime_flags = len(graph["flags"]["runtime_generated"])
    m6.metric("Runtime-gen", runtime_flags, delta=None if runtime_flags == 0 else f"⚠")
    m7.metric("Unresolved macros", len(graph["flags"]["unresolved_macros"]))

    # ---- Tabs ----
    tabs = st.tabs([
        "📊 Signal Summary",
        "🕸️ Dependency Graph",
        "🗂️ Files & Signals",
        "📋 Conversion Order",
        "🚩 Flags & Warnings",
        "🔍 Global Vars",
        "📤 Export Graph",
    ])

    # =====================================================================
    # TAB 1 — SIGNAL SUMMARY
    # =====================================================================
    with tabs[0]:
        st.subheader("Signal type distribution")

        type_counts = Counter(sig.signal_type.value for sig in all_signals_flat)
        sorted_types = sorted(type_counts.items(), key=lambda x: -x[1])

        # Group by category
        categories = {
            "Macro Language": [t for t in type_counts if t.startswith("MACRO_")],
            "DATA Step": [t for t in type_counts if t.startswith("DATA_")],
            "PROC Steps": [t for t in type_counts if t.startswith("PROC_")],
            "Library/File": [t for t in type_counts if t.startswith(("LIBNAME", "FILENAME"))],
            "CALL Routines": [t for t in type_counts if t.startswith("CALL_")],
            "Dynamic/Complex": [t for t in type_counts if t in (
                "DOUBLE_MACRO_REF", "SYMGET", "RESOLVE_FUNC", "DOSUBL",
                "DYNAMIC_DATASET", "RUNTIME_GENERATED", "DYNAMIC_VARIABLE",
            )],
            "Other": [t for t in type_counts if not any(
                t.startswith(p) for p in ("MACRO_", "DATA_", "PROC_", "LIBNAME", "FILENAME", "CALL_")
            ) and t not in (
                "DOUBLE_MACRO_REF", "SYMGET", "RESOLVE_FUNC", "DOSUBL",
                "OPTIONS_STMT", "OPTIONS_SASAUTOS", "OPTIONS_MLOGIC",
            )],
        }
        categories["Options"] = [t for t in type_counts if t.startswith("OPTIONS_")]

        for cat_name, cat_types in categories.items():
            cat_total = sum(type_counts.get(t, 0) for t in cat_types)
            if cat_total == 0:
                continue
            with st.expander(f"**{cat_name}** — {cat_total:,} signals", expanded=cat_name in ("Macro Language", "DATA Step", "PROC Steps")):
                cat_rows = [
                    {"Signal type": t, "Count": type_counts[t]}
                    for t in sorted(cat_types, key=lambda x: -type_counts.get(x, 0))
                    if type_counts.get(t, 0) > 0
                ]
                st.dataframe(cat_rows, hide_index=True, use_container_width=True)

        # Complexity summary
        st.divider()
        st.subheader("Construct complexity overview")
        cx1, cx2, cx3 = st.columns(3)
        with cx1:
            st.markdown("**🔴 Complex constructs (LLM fallback)**")
            complex_flags = graph["flags"]["complex_constructs"]
            if complex_flags:
                st.dataframe(
                    [{"Type": f["type"], "File": f["file"], "Line": f["line"]}
                     for f in complex_flags],
                    hide_index=True, use_container_width=True
                )
            else:
                st.success("None found")
        with cx2:
            st.markdown("**⚠️ Runtime-generated code**")
            rt_flags = graph["flags"]["runtime_generated"]
            if rt_flags:
                st.dataframe(
                    [{"Type": f["type"], "File": f["file"], "Line": f["line"]}
                     for f in rt_flags],
                    hide_index=True, use_container_width=True
                )
            else:
                st.success("None found")
        with cx3:
            st.markdown("**🔁 Double macro refs (&&)**")
            dm_flags = graph["flags"]["double_macro_refs"]
            if dm_flags:
                st.dataframe(
                    [{"Refs": ', '.join(f["refs"]), "File": f["file"], "Line": f["line"]}
                     for f in dm_flags],
                    hide_index=True, use_container_width=True
                )
            else:
                st.success("None found")

    # =====================================================================
    # TAB 2 — DEPENDENCY GRAPH (Graphviz)
    # =====================================================================
    with tabs[1]:
        st.subheader("Dependency graph")
        view_mode = st.radio(
            "Show",
            ["Files → Datasets", "Files → Macros", "Full project"],
            horizontal=True,
        )

        # Build Graphviz DOT
        dot_lines = [
            "digraph project {",
            '  rankdir=LR;',
            '  node [fontname="sans-serif" fontsize=11];',
            '  edge [fontsize=9];',
        ]

        files_nodes = set()
        ds_nodes = set()
        macro_nodes = set()

        for fname, fnode in graph["files"].items():
            role = fnode.get("role", "sas_source")
            colour = {
                "sas_source": "#4299e1",
                "macro_lib": "#9f7aea",
                "global_config": "#68d391",
                "autoexec": "#f6ad55",
                "shell_script": "#fc8181",
            }.get(role, "#a0aec0")
            safe = fname.replace(".", "_").replace("-", "_").replace("/", "_")
            dot_lines.append(
                f'  "{safe}" [label="{fname}" shape=box style=filled '
                f'fillcolor="{colour}" fontcolor="white"];'
            )
            files_nodes.add(fname)

        if view_mode in ("Files → Datasets", "Full project"):
            for ds_name, ds_node in graph["datasets"].items():
                producer = ds_node.get("produced_by", "EXTERNAL")
                if producer == "EXTERNAL":
                    shape = "ellipse"
                    color = "#718096"
                else:
                    shape = "ellipse"
                    color = "#48bb78"
                safe_ds = ds_name.replace(".", "_").replace("-", "_")
                dot_lines.append(
                    f'  "{safe_ds}" [label="{ds_name}" shape={shape} '
                    f'style=filled fillcolor="{color}" fontcolor="white" fontsize=9];'
                )
                ds_nodes.add(ds_name)

            # File → dataset (produces)
            for fname in graph["files"]:
                fnode = graph["files"][fname]
                safe_f = fname.replace(".", "_").replace("-", "_").replace("/", "_")
                for ds in fnode.get("produces", []):
                    safe_ds = ds.replace(".", "_").replace("-", "_")
                    if ds in ds_nodes:
                        dot_lines.append(
                            f'  "{safe_f}" -> "{safe_ds}" '
                            f'[color="#48bb78" label="produces" fontcolor="#48bb78"];'
                        )
                for ds in fnode.get("consumes", []):
                    safe_ds = ds.replace(".", "_").replace("-", "_")
                    if ds in ds_nodes:
                        dot_lines.append(
                            f'  "{safe_ds}" -> "{safe_f}" '
                            f'[color="#4299e1" label="feeds" fontcolor="#4299e1"];'
                        )

        if view_mode in ("Files → Macros", "Full project"):
            for macro_name, mnode in graph["macros"].items():
                safe_m = macro_name.replace(".", "_").replace("-", "_")
                dot_lines.append(
                    f'  "{safe_m}" [label="%{macro_name}" shape=diamond '
                    f'style=filled fillcolor="#9f7aea" fontcolor="white" fontsize=9];'
                )
                macro_nodes.add(macro_name)

            for fname in graph["files"]:
                fnode = graph["files"][fname]
                safe_f = fname.replace(".", "_").replace("-", "_").replace("/", "_")
                for macro_name in fnode.get("calls_macros", []):
                    safe_m = macro_name.replace(".", "_").replace("-", "_")
                    if macro_name in macro_nodes:
                        dot_lines.append(
                            f'  "{safe_f}" -> "{safe_m}" '
                            f'[color="#9f7aea" style=dashed label="calls"];'
                        )
                for macro_name in fnode.get("defines_macros", []):
                    safe_m = macro_name.replace(".", "_").replace("-", "_")
                    if macro_name in macro_nodes:
                        dot_lines.append(
                            f'  "{safe_f}" -> "{safe_m}" '
                            f'[color="#d6bcfa" style=dotted label="defines"];'
                        )

        dot_lines.append("}")
        dot_src = "\n".join(dot_lines)

        try:
            st.graphviz_chart(dot_src, use_container_width=True)
        except Exception as e:
            st.warning(f"Graph rendering unavailable: {e}")
            st.code(dot_src, language="dot")

        # Legend
        with st.expander("Legend"):
            st.markdown("""
            | Colour | Meaning |
            |--------|---------|
            | 🔵 Blue box | SAS source file |
            | 🟣 Purple box | Macro library file |
            | 🟢 Green box | Global config / autoexec |
            | 🟢 Green ellipse | Dataset (produced within project) |
            | ⚫ Grey ellipse | External dataset |
            | 🟣 Diamond | Macro definition |
            """)

    # =====================================================================
    # TAB 3 — FILES & SIGNALS (drill-down)
    # =====================================================================
    with tabs[2]:
        st.subheader("Per-file signal browser")

        file_names = [fi["name"] for fi, _ in all_file_signals]
        selected_file = st.selectbox("Select file", file_names)

        selected_signals = next(
            (sigs for fi, sigs in all_file_signals if fi["name"] == selected_file),
            []
        )

        if selected_signals:
            fnode = graph["files"].get(selected_file, {})
            fc1, fc2, fc3, fc4 = st.columns(4)
            fc1.metric("Signals", len(selected_signals))
            fc2.metric("Produces", len(fnode.get("produces", [])))
            fc3.metric("Consumes", len(fnode.get("consumes", [])))
            fc4.metric("Macros called", len(fnode.get("calls_macros", [])))

            # Signal filter
            sig_types = sorted(set(s.signal_type.value for s in selected_signals))
            type_filter = st.multiselect(
                "Filter by signal type", sig_types, default=[]
            )
            flag_filter = st.checkbox("Show only flagged signals")

            display_sigs = selected_signals
            if type_filter:
                display_sigs = [s for s in display_sigs if s.signal_type.value in type_filter]
            if flag_filter:
                display_sigs = [s for s in display_sigs if s.flags]

            rows = []
            for sig in display_sigs:
                rows.append({
                    "Lines": f"{sig.start_line}-{sig.end_line}",
                    "Type": sig.signal_type.value,
                    "Context": sig.context_snapshot[-1]["type"] if sig.context_snapshot else "TOP_LEVEL",
                    "In macro": "✓" if sig.inside_macro else "",
                    "Values": str(sig.values)[:80] + ("…" if len(str(sig.values)) > 80 else ""),
                    "Flags": ", ".join(f.value for f in sig.flags) or "—",
                })
            if rows:
                st.dataframe(rows, hide_index=True, use_container_width=True)
            else:
                st.info("No signals match the current filter.")

            # Dataset dependencies for this file
            st.divider()
            dc1, dc2 = st.columns(2)
            with dc1:
                st.markdown("**Produces:**")
                for ds in fnode.get("produces", []) or ["— none —"]:
                    st.code(ds, language=None)
            with dc2:
                st.markdown("**Consumes:**")
                for ds in fnode.get("consumes", []) or ["— none —"]:
                    st.code(ds, language=None)
        else:
            st.info("No signals found for this file.")

    # =====================================================================
    # TAB 4 — CONVERSION ORDER
    # =====================================================================
    with tabs[3]:
        st.subheader("Topological conversion order")
        st.markdown(
            "This is the order in which files must be converted in Phase 5. "
            "Macro libraries are first, upstream data files next, downstream analytics last."
        )

        if plan.cycles:
            st.error(
                f"⚠️ **{len(plan.cycles)} circular dependency cycle(s) detected.** "
                "These must be resolved before automated conversion can proceed."
            )
            for i, cycle in enumerate(plan.cycles, 1):
                st.warning(f"Cycle {i}: {' → '.join(cycle)}")

        table_rows = conversion_plan_to_table(plan, graph["files"])
        if table_rows:
            st.dataframe(table_rows, hide_index=True, use_container_width=True)

        # Depth level visualisation
        if plan.level_map:
            st.divider()
            st.markdown("**Dependency depth levels**")
            max_level = max(plan.level_map.values())
            for lvl in range(max_level + 1):
                files_at_level = [f for f, l in plan.level_map.items() if l == lvl]
                if files_at_level:
                    st.markdown(f"**Level {lvl}** (can convert in parallel):")
                    cols = st.columns(min(4, len(files_at_level)))
                    for i, fname in enumerate(sorted(files_at_level)):
                        role = graph["files"].get(fname, {}).get("role", "?")
                        icon = {"sas_source": "📄", "macro_lib": "🔧",
                                "global_config": "⚙️", "autoexec": "⚡"}.get(role, "📁")
                        cols[i % 4].markdown(f"{icon} `{fname}`")

    # =====================================================================
    # TAB 5 — FLAGS & WARNINGS
    # =====================================================================
    with tabs[4]:
        st.subheader("Flags and warnings")

        flags = graph["flags"]

        sections = [
            ("🔴 Unresolved macro calls", "unresolved_macros",
             "These macros are called but their definition was not found. "
             "Upload the file containing the macro definition, or the conversion will stub these calls."),
            ("⚠️ Dynamic dataset names", "dynamic_datasets",
             "Dataset names contain macro variables (&var) — the exact dataset cannot be determined statically."),
            ("🔴 Runtime-generated code", "runtime_generated",
             "CALL EXECUTE and DOSUBL produce code at runtime — static analysis cannot determine what they produce. "
             "These will become manual stubs."),
            ("⚠️ Complex constructs", "complex_constructs",
             "These constructs require LLM fallback in Phase 5 (not rule-engine convertible)."),
            ("ℹ️ External databases", "external_databases",
             "LIBNAME statements pointing to external databases (Oracle, DB2, etc.) — "
             "will need SQLAlchemy connection strings in the Python output."),
            ("ℹ️ Passthrough SQL", "passthrough_sql",
             "PROC SQL CONNECT / EXECUTE blocks — SQL runs directly in the remote database. "
             "Requires manual implementation."),
            ("⚠️ Double macro references (&&)", "double_macro_refs",
             "&&variable references require two-pass resolution and may depend on runtime state."),
            ("ℹ️ Format catalogs", "format_catalogs",
             "PROC FORMAT VALUE statements — format catalogs will need Python dict equivalents."),
        ]

        any_flag = False
        for title, key, description in sections:
            items = flags.get(key, [])
            if items:
                any_flag = True
                with st.expander(f"{title} — {len(items)} found", expanded="🔴" in title):
                    st.caption(description)
                    st.dataframe(items, hide_index=True, use_container_width=True)

        if not any_flag:
            st.success("✅ No flags raised — this project looks clean!")

        # Stack warnings
        stack_warns = []
        for fi, sigs in all_file_signals:
            # We don't store stack warnings in signals, but we can scan for stubs
            pass

        if plan.warnings:
            st.divider()
            st.markdown("**Conversion plan warnings:**")
            for w in plan.warnings:
                st.warning(w)

    # =====================================================================
    # TAB 6 — GLOBAL VARS
    # =====================================================================
    with tabs[5]:
        st.subheader("Global variables (%LET)")
        st.markdown(
            "These become module-level constants (`SCREAMING_SNAKE_CASE`) in `src/config.py`."
        )

        gvars = graph.get("global_vars", {})
        if gvars:
            rows = [
                {
                    "Variable": name,
                    "Value": info.get("value", ""),
                    "Defined in": info.get("defined_in", "?"),
                    "Python constant": name.upper(),
                }
                for name, info in sorted(gvars.items())
            ]
            st.dataframe(rows, hide_index=True, use_container_width=True)

            st.divider()
            st.markdown("**Preview: `src/config.py`**")
            config_lines = [
                "# src/config.py — Generated from global %LET statements",
                "# DO NOT EDIT — regenerate from Phase 2 scan",
                "",
            ]
            for name, info in sorted(gvars.items()):
                val = info.get("value", "")
                # Try to infer Python type
                try:
                    float(val)
                    py_val = val
                except ValueError:
                    py_val = f'"{val}"'
                config_lines.append(f"{name.upper()} = {py_val}  # from {info.get('defined_in', '?')}")
            st.code("\n".join(config_lines), language="python")
        else:
            st.info("No global %LET variables found.")

    # =====================================================================
    # TAB 7 — EXPORT
    # =====================================================================
    with tabs[6]:
        st.subheader("Export graph & reports")

        col_dl1, col_dl2 = st.columns(2)

        with col_dl1:
            # Export dependency graph JSON
            graph_json = json.dumps(
                {k: v for k, v in graph.items() if k != "files" or True},
                default=str,
                indent=2
            )
            st.download_button(
                "⬇ Download dependency_graph.json",
                data=graph_json,
                file_name="dependency_graph.json",
                mime="application/json",
            )

        with col_dl2:
            # Export conversion order CSV
            import csv, io
            rows = conversion_plan_to_table(plan, graph["files"])
            if rows:
                output = io.StringIO()
                writer = csv.DictWriter(output, fieldnames=rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)
                st.download_button(
                    "⬇ Download conversion_order.csv",
                    data=output.getvalue(),
                    file_name="conversion_order.csv",
                    mime="text/csv",
                )

        # Signal inventory CSV
        sig_rows = []
        for sig in all_signals_flat:
            sig_rows.append({
                "file": sig.file_path,
                "type": sig.signal_type.value,
                "start_line": sig.start_line,
                "end_line": sig.end_line,
                "inside_macro": sig.inside_macro,
                "flags": "|".join(f.value for f in sig.flags),
                "values_summary": str(sig.values)[:120],
            })
        if sig_rows:
            import csv, io
            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=sig_rows[0].keys())
            writer.writeheader()
            writer.writerows(sig_rows)
            st.download_button(
                "⬇ Download signal_inventory.csv",
                data=output.getvalue(),
                file_name="signal_inventory.csv",
                mime="text/csv",
            )


    # ── PROJECT INVENTORY ─────────────────────────────────────────────────
    if st.session_state.get("scan_complete"):
        st.divider()
        st.subheader("📋 Project Inventory")
        st.caption(
            "All datasets, macros, global variables, and LIBNAMEs found in the project. "
            "Items the tool cannot classify automatically require your confirmation before Phase 3."
        )

        from phase2.inventory_classifier import (
            classify_project, ProjectInventory,
            DS_CHOICES, MAC_CHOICES, GV_CHOICES, LIB_CHOICES,
            DS_AMBIGUOUS, DS_UNKNOWN_DYNAMIC, MAC_AMBIGUOUS, GV_AMBIGUOUS, LIB_AMBIGUOUS,
        )

        graph = st.session_state.graph
        om    = st.session_state.get("output_manager")

        # Build or load inventory
        if st.session_state.get("project_inventory") is None:
            inv = classify_project(graph)
            st.session_state["project_inventory"] = inv
        else:
            inv = st.session_state["project_inventory"]

        risk = inv.risk_summary()
        mandatory = inv.mandatory_items

        # ── Risk summary banner ───────────────────────────────────────────
        r1, r2, r3, r4, r5 = st.columns(5)
        r1.metric("Datasets",     risk["datasets_total"])
        r2.metric("Macros",       risk["macros_total"])
        r3.metric("Global vars",  risk["global_vars_total"])
        r4.metric("LIBNAMEs",     risk["libnames_total"])
        r5.metric("Needs confirmation", risk["mandatory_remaining"],
                  delta="blocks Phase 3" if risk["mandatory_remaining"] > 0 else None,
                  delta_color="inverse" if risk["mandatory_remaining"] > 0 else "normal")

        if risk["mandatory_remaining"] > 0:
            st.error(
                f"⛔ **{risk['mandatory_remaining']} item(s) require your confirmation** "
                f"before Phase 3 can run. Review Table 1 below."
            )
        else:
            st.success("✓ All mandatory items confirmed — Phase 3 is ready.")

        # ── TABLE 1: Mandatory items ──────────────────────────────────────
        if mandatory:
            st.markdown("### Table 1 — Confirmation Required")
            st.caption("These items cannot be auto-classified. Phase 3 will not run until all are resolved.")

            for entity_type, entry in mandatory:
                with st.expander(
                    f"{'📁' if entity_type=='dataset' else '🔧' if entity_type=='macro' else '📌' if entity_type=='global_var' else '🗄'} "
                    f"**{entry.name}** — {entity_type.replace('_',' ').title()}  |  ⚠ {entry.classification}",
                    expanded=True
                ):
                    st.caption(f"**Evidence:** {entry.evidence}")

                    col_a, col_b = st.columns([1, 2])
                    with col_a:
                        if entity_type == "dataset":
                            choices = [c for c in DS_CHOICES if c not in (DS_AMBIGUOUS,)]
                            new_cls = st.selectbox(
                                "Classification", choices,
                                key=f"mand_cls_{entry.name}",
                                index=0
                            )
                            entry.user_override = new_cls

                            if "DATABASE" in new_cls:
                                py_val = st.text_input(
                                    "Python connection code",
                                    value=entry.python_equivalent,
                                    key=f"mand_py_{entry.name}",
                                    placeholder="pd.read_sql('SELECT * FROM TABLE', conn)"
                                )
                                entry.python_equivalent = py_val

                        elif entity_type == "macro":
                            new_cls = st.selectbox(
                                "Classification", [c for c in MAC_CHOICES if c != MAC_AMBIGUOUS],
                                key=f"mand_cls_{entry.name}", index=0
                            )
                            entry.user_override = new_cls

                        elif entity_type == "global_var":
                            new_val = st.text_input(
                                "Value (SAS literal or Python expression)",
                                value=entry.user_value or entry.sas_value or "",
                                key=f"mand_val_{entry.name}",
                                placeholder="'31DEC2023'd  or  pd.Timestamp('2023-12-31')"
                            )
                            entry.user_value = new_val

                        elif entity_type == "libname":
                            new_cls = st.selectbox(
                                "Classification", [c for c in LIB_CHOICES if c != LIB_AMBIGUOUS],
                                key=f"mand_cls_{entry.name}", index=0
                            )
                            entry.user_override = new_cls
                            py_val = st.text_input(
                                "Python equivalent",
                                value=entry.user_python or entry.python_equivalent,
                                key=f"mand_py_{entry.name}",
                                placeholder="Path('/data/setl/raw')  or  create_engine('oracle+...')"
                            )
                            entry.user_python = py_val

                    with col_b:
                        st.caption(f"Consumed by: {', '.join(entry.consumed_by[:5]) if hasattr(entry,'consumed_by') else '—'}")

                    if st.button(f"✓ Confirm", key=f"mand_confirm_{entity_type}_{entry.name}"):
                        entry.user_confirmed = True
                        st.session_state["project_inventory"] = inv
                        if om:
                            om.write_json(om.project_inventory_path(), inv.to_dict())
                        st.rerun()

        # ── TABLE 2: Full inventory ───────────────────────────────────────
        st.markdown("### Table 2 — Full Inventory (auto-classified)")
        st.caption(
            "Review the complete picture. All items shown were auto-classified. "
            "Override any classification by selecting a different value — your changes are saved automatically."
        )

        inv_tab1, inv_tab2, inv_tab3, inv_tab4 = st.tabs([
            f"📁 Datasets ({len(inv.datasets)})",
            f"🔧 Macros ({len(inv.macros)})",
            f"📌 Global Vars ({len(inv.global_vars)})",
            f"🗄 LIBNAMEs ({len(inv.libnames)})",
        ])

        def confidence_icon(conf):
            return {"CERTAIN": "✅", "HIGH": "🟢", "MEDIUM": "🟡"}.get(conf, "⚪")

        with inv_tab1:
            ds_rows = []
            for name, e in sorted(inv.datasets.items()):
                ds_rows.append({
                    "Dataset": name,
                    "Classification": e.effective_classification,
                    "Confidence": f"{confidence_icon(e.confidence)} {e.confidence}",
                    "Produced by": e.produced_by or "external",
                    "Consumed by N files": len(e.consumed_by),
                    "Confirmed": "✓" if e.user_confirmed else ("⚠ needed" if e.requires_confirmation else "auto"),
                })
            st.dataframe(ds_rows, hide_index=True, use_container_width=True)

            # Allow override for any dataset
            with st.expander("Override a dataset classification"):
                ds_to_override = st.selectbox("Dataset", list(inv.datasets.keys()), key="ds_override_sel")
                if ds_to_override:
                    entry = inv.datasets[ds_to_override]
                    new_cls = st.selectbox("New classification", DS_CHOICES, key="ds_override_cls",
                                           index=DS_CHOICES.index(entry.effective_classification)
                                           if entry.effective_classification in DS_CHOICES else 0)
                    new_py  = st.text_input("Python equivalent", value=entry.python_equivalent, key="ds_override_py")
                    if st.button("Apply override", key="ds_override_btn"):
                        entry.user_override   = new_cls
                        entry.python_equivalent = new_py
                        entry.user_confirmed  = True
                        st.session_state["project_inventory"] = inv
                        st.rerun()

        with inv_tab2:
            mac_rows = []
            for name, e in sorted(inv.macros.items()):
                mac_rows.append({
                    "Macro": f"%{name}",
                    "Classification": e.effective_classification,
                    "Confidence": f"{confidence_icon(e.confidence)} {e.confidence}",
                    "Defined in": e.defined_in or "NOT FOUND",
                    "Called by N files": len(e.called_by),
                    "Python equivalent": e.python_equivalent[:60] if e.python_equivalent else "—",
                    "Confirmed": "✓" if e.user_confirmed else ("⚠ needed" if e.requires_confirmation else "auto"),
                })
            st.dataframe(mac_rows, hide_index=True, use_container_width=True)

            with st.expander("Override a macro classification"):
                mac_sel = st.selectbox("Macro", list(inv.macros.keys()), key="mac_override_sel")
                if mac_sel:
                    entry = inv.macros[mac_sel]
                    new_cls = st.selectbox("New classification", MAC_CHOICES, key="mac_override_cls",
                                           index=MAC_CHOICES.index(entry.effective_classification)
                                           if entry.effective_classification in MAC_CHOICES else 0)
                    if st.button("Apply override", key="mac_override_btn"):
                        entry.user_override  = new_cls
                        entry.user_confirmed = True
                        st.session_state["project_inventory"] = inv
                        st.rerun()

        with inv_tab3:
            gv_rows = []
            for name, e in sorted(inv.global_vars.items()):
                gv_rows.append({
                    "Variable": f"&{name}",
                    "Classification": e.classification,
                    "SAS value": e.sas_value or "—",
                    "Python value": e.effective_python_value or "—",
                    "Set in": e.set_in or "NOT FOUND",
                    "Confirmed": "✓" if e.user_confirmed else ("⚠ needed" if e.requires_confirmation else "auto"),
                })
            st.dataframe(gv_rows, hide_index=True, use_container_width=True)

            with st.expander("Set a global variable value"):
                gv_sel = st.selectbox("Variable", list(inv.global_vars.keys()), key="gv_override_sel")
                if gv_sel:
                    entry = inv.global_vars[gv_sel]
                    new_val = st.text_input("Python value",
                                            value=entry.user_value or entry.python_value or "",
                                            key="gv_override_val")
                    if st.button("Apply", key="gv_override_btn"):
                        entry.user_value     = new_val
                        entry.user_confirmed = True
                        st.session_state["project_inventory"] = inv
                        st.rerun()

        with inv_tab4:
            lib_rows = []
            for name, e in sorted(inv.libnames.items()):
                lib_rows.append({
                    "LIBNAME": name,
                    "Classification": e.effective_classification,
                    "Confidence": f"{confidence_icon(e.confidence)} {e.confidence}",
                    "SAS path": e.sas_path or "—",
                    "Engine": e.engine or "—",
                    "Python equivalent": e.effective_python[:60] if e.effective_python else "—",
                    "Confirmed": "✓" if e.user_confirmed else ("⚠ needed" if e.requires_confirmation else "auto"),
                })
            st.dataframe(lib_rows, hide_index=True, use_container_width=True)

            with st.expander("Override a LIBNAME classification"):
                lib_sel = st.selectbox("LIBNAME", list(inv.libnames.keys()), key="lib_override_sel")
                if lib_sel:
                    entry = inv.libnames[lib_sel]
                    new_cls = st.selectbox("New classification", LIB_CHOICES, key="lib_override_cls",
                                           index=LIB_CHOICES.index(entry.effective_classification)
                                           if entry.effective_classification in LIB_CHOICES else 0)
                    new_py  = st.text_input("Python equivalent", value=entry.effective_python, key="lib_override_py")
                    if st.button("Apply override", key="lib_override_btn"):
                        entry.user_override  = new_cls
                        entry.user_python    = new_py
                        entry.user_confirmed = True
                        st.session_state["project_inventory"] = inv
                        st.rerun()

        # ── Save inventory button ─────────────────────────────────────────
        st.divider()
        col_save, col_info = st.columns([1, 3])
        with col_save:
            if st.button("💾 Save Inventory", type="primary",
                         disabled=not st.session_state.get("output_manager")):
                om = st.session_state["output_manager"]
                om.write_json(om.project_inventory_path(), inv.to_dict())
                st.session_state["project_inventory"] = inv
                st.success(f"✓ Saved to {om.project_inventory_path()}")
        with col_info:
            if not st.session_state.get("output_manager"):
                st.warning("Set an output folder in Phase 1 to enable saving.")
            elif inv.all_mandatory_confirmed:
                st.success("✓ All mandatory items confirmed — Phase 3 is unblocked.")
            else:
                st.warning(f"⚠ {len(inv.mandatory_items)} item(s) still need confirmation.")

# ===========================================================================
# PHASE 3–7 PAGES
# ===========================================================================

elif page == "Phase 3 — Macro Expansion":
    st.header("Phase 3 — Macro Expansion")
    if not st.session_state.get("scan_complete"):
        st.warning("⚠ Complete Phase 2 (Scan & Analyse) first.")
        st.stop()

    # ── Inventory gate ────────────────────────────────────────────────────
    inv_p3 = st.session_state.get("project_inventory")
    if inv_p3 is None:
        st.warning(
            "⚠ Project Inventory has not been generated yet. "
            "Go to Phase 2 and scroll down to the **Project Inventory** section."
        )
        st.stop()
    if not inv_p3.all_mandatory_confirmed:
        pending = inv_p3.mandatory_items
        st.error(
            f"⛔ **{len(pending)} item(s) in the Project Inventory require your confirmation "
            f"before macro expansion can run.** Go to Phase 2 → Project Inventory → Table 1."
        )
        with st.expander("Show pending items"):
            for entity_type, entry in pending:
                icon = {"dataset":"📁","macro":"🔧","global_var":"📌","libname":"🗄"}.get(entity_type,"•")
                st.markdown(f"- {icon} **{entity_type}** `{entry.name}` — {entry.evidence[:100]}")
        st.stop()

    reg   = st.session_state.registry
    graph = st.session_state.graph
    plan  = st.session_state.plan

    if st.button("▶ Run Macro Expansion", type="primary"):
        from phase2.comment_stripper import strip_comments
        from phase3.macro_expander import expand_project

        file_contents = {
            e.path.name: strip_comments(e.content)
            for e in reg.all_sas_files()
        }
        with st.spinner("Expanding macros…"):
            expanded = expand_project(graph, file_contents, plan.order)
        st.session_state["expanded"] = expanded
        st.success(f"✓ Expanded {len(expanded)} files")

    if st.session_state.get("expanded"):
        expanded = st.session_state["expanded"]
        fname = st.selectbox("Select file to inspect", list(expanded.keys()))
        result = expanded[fname]
        c1, c2, c3 = st.columns(3)
        c1.metric("Lines expanded", len(result.expanded_source.splitlines()))
        c2.metric("Substitutions", sum(1 for a in result.annotations if a.kind == "SUBSTITUTED"))
        c3.metric("Unresolved", len(result.unresolved))

        tab1, tab2, tab3 = st.tabs(["Expanded source", "Annotations", "Unresolved"])
        with tab1:
            st.code(result.expanded_source[:5000], language="sas")
        with tab2:
            if result.annotations:
                st.dataframe([{"line": a.expanded_line, "kind": a.kind, "message": a.message}
                               for a in result.annotations[:200]], hide_index=True, use_container_width=True)
        with tab3:
            if result.unresolved:
                st.dataframe([{"line": u.original_line, "construct": u.construct,
                                "reason": u.reason, "text": u.raw_text[:80]}
                               for u in result.unresolved], hide_index=True, use_container_width=True)
            else:
                st.success("No unresolved constructs.")


elif page == "Phase 4 — AST / Chunking":
    st.header("Phase 4 — AST Generation & Chunking")
    if not st.session_state.get("expanded"):
        st.warning("⚠ Complete Phase 3 (Macro Expansion) first.")
        st.stop()

    expanded    = st.session_state["expanded"]
    all_signals = st.session_state.get("all_signals", [])
    graph       = st.session_state.graph

    # ── ANTLR4 status banner ─────────────────────────────────────────────
    from phase4.antlr_parser import is_antlr_available
    antlr_ok = is_antlr_available()

    if antlr_ok:
        st.success(
            "✓ **ANTLR4 parser is active** — chunks will include the full "
            "structural parse tree (sub-statements, expressions, typed nodes)."
        )
    else:
        st.info(
            "ℹ **ANTLR4 parser not available** — using boundary scanner (regex-based). "
            "Chunks are correctly identified but internal sub-statement structure is not parsed. "
            "To enable full parsing, run `python setup_antlr.py` from your project folder "
            "(requires Java 11+). The app works fully without it."
        )

    st.divider()

    # ── Generate chunks button ────────────────────────────────────────────
    if st.button("▶ Generate Chunks", type="primary"):
        from phase4.ast_generator import generate_chunks
        all_chunks = {}
        prog = st.progress(0, "Generating chunks…")
        fnames = list(expanded.keys())
        for idx, fname in enumerate(fnames):
            prog.progress((idx + 1) / max(len(fnames), 1), f"Parsing {fname}…")
            exp_result = expanded[fname]
            file_node  = graph.get("files", {}).get(fname, {})
            p2_signals = next((sigs for fi, sigs in all_signals
                                if fi["name"] == fname), [])
            chunks = generate_chunks(
                fname,
                exp_result.expanded_source,
                exp_result.original_source,
                file_node,
                p2_signals,
            )
            all_chunks[fname] = chunks
        prog.empty()
        st.session_state["all_chunks"] = all_chunks
        total = sum(len(v) for v in all_chunks.values())
        parser_label = "ANTLR4" if antlr_ok else "boundary scanner"
        st.success(f"✓ {total} chunks across {len(all_chunks)} files  [{parser_label}]")

    if not st.session_state.get("all_chunks"):
        st.stop()

    all_chunks = st.session_state["all_chunks"]
    from phase4.chunk_types import ChunkKind
    from collections import Counter

    # ── Summary metrics ───────────────────────────────────────────────────
    kind_counts = Counter(
        c.kind.value for chunks in all_chunks.values() for c in chunks
    )
    total_chunks = sum(kind_counts.values())
    st.markdown(f"**{total_chunks} total chunks** across {len(all_chunks)} files")

    metric_cols = st.columns(min(len(kind_counts), 7))
    for i, (kind, count) in enumerate(sorted(kind_counts.items())):
        metric_cols[i % len(metric_cols)].metric(kind.replace("_", " "), count)

    st.divider()

    # ── Tabs: Tree view | Chunk explorer | JSON export ────────────────────
    tab_tree, tab_chunks, tab_export = st.tabs([
        "🌳 AST Tree View",
        "🗂️ Chunk Explorer",
        "📤 Export AST",
    ])

    # ── TAB 1: AST TREE VIEW ─────────────────────────────────────────────
    with tab_tree:
        st.subheader("Parse tree")
        st.caption(
            "Parser: **ANTLR4**" if antlr_ok
            else "Parser: **boundary scanner** — run `python setup_antlr.py` for sub-statement detail"
        )

        tree_file = st.selectbox(
            "File to inspect", list(all_chunks.keys()), key="tree_file"
        )
        file_chunks = all_chunks.get(tree_file, [])

        if not file_chunks:
            st.info("No chunks found for this file.")
        else:
            # Build the interactive HTML tree
            def _build_tree_html(chunks) -> str:
                """Render the chunk list as an interactive collapsible HTML tree."""

                # Colour map for node types
                colour_map = {
                    "DATA_STEP":   "#2196F3",
                    "PROC_STEP":   "#9C27B0",
                    "MACRO_DEF":   "#FF9800",
                    "MACRO_CALL":  "#FF5722",
                    "LIBNAME":     "#4CAF50",
                    "OPTIONS":     "#607D8B",
                    "GLOBAL_LET":  "#00BCD4",
                    "INCLUDE":     "#795548",
                    "UNKNOWN":     "#9E9E9E",
                    # AST sub-node types
                    "SetStatement":    "#1565C0",
                    "MergeStatement":  "#1565C0",
                    "WhereClause":     "#0288D1",
                    "ByStatement":     "#0288D1",
                    "RetainStatement": "#E65100",
                    "ArrayStatement":  "#BF360C",
                    "IfStatement":     "#4A148C",
                    "DoLoop":          "#6A1B9A",
                    "AssignmentStatement": "#37474F",
                    "CallStatement":   "#B71C1C",
                    "OutputStatement": "#1B5E20",
                    "KeepStatement":   "#2E7D32",
                    "DropStatement":   "#558B2F",
                    "ProcSort":        "#7B1FA2",
                    "ProcSql":         "#7B1FA2",
                    "ProcMeans":       "#7B1FA2",
                    "SQL_CREATE":      "#880E4F",
                    "SQL_SELECT":      "#880E4F",
                }

                def node_colour(node_type: str) -> str:
                    return colour_map.get(node_type, "#546E7A")

                def flag_badges(chunk) -> str:
                    badges = []
                    if chunk.has_retain:         badges.append(("RETAIN", "#E65100"))
                    if chunk.has_array:          badges.append(("ARRAY",  "#BF360C"))
                    if chunk.has_runtime_generated: badges.append(("CALL EXECUTE", "#B71C1C"))
                    if chunk.has_dynamic_vars:   badges.append(("SYMPUT", "#AD1457"))
                    if chunk.is_complex_proc:    badges.append(("COMPLEX PROC", "#6A1B9A"))
                    if chunk.has_passthrough_sql:badges.append(("PASSTHROUGH SQL", "#4A148C"))
                    html = ""
                    for label, colour in badges:
                        html += (
                            f'<span style="background:{colour};color:#fff;'
                            f'padding:1px 6px;border-radius:10px;font-size:10px;'
                            f'margin-left:4px">{label}</span>'
                        )
                    return html

                def render_ast_node(node, depth: int = 0) -> str:
                    if node is None:
                        return ""
                    indent   = depth * 20
                    colour   = node_colour(node.node_type)
                    attrs    = " ".join(
                        f'<span style="color:#78909C">{k}</span>'
                        f'<span style="color:#ECEFF1">={v[:40]}</span>'
                        for k, v in node.attributes.items()
                        if k not in ("parse_errors", "traceback", "error_count", "file")
                        and v and v != "0"
                    )
                    lines_lbl = f"L{node.start_line}" + (
                        f"–{node.end_line}" if node.end_line != node.start_line else ""
                    )
                    source_badge = ""
                    if node.parser_source == "antlr4":
                        source_badge = (
                            '<span style="background:#1B5E20;color:#E8F5E9;'
                            'padding:0 4px;border-radius:3px;font-size:9px;'
                            'margin-left:4px">ANTLR4</span>'
                        )

                    has_children  = bool(node.children)
                    toggle_id     = f"node_{id(node)}"
                    toggle_symbol = "▾" if has_children else "·"

                    html = f"""
<div style="margin-left:{indent}px;padding:3px 0">
  <span onclick="toggleNode('{toggle_id}')"
        style="cursor:{'pointer' if has_children else 'default'};
               font-family:monospace;font-size:13px">
    <span style="color:#90A4AE">{toggle_symbol}</span>
    <span style="background:{colour}22;color:{colour};
                 border:1px solid {colour}55;border-radius:4px;
                 padding:1px 7px;font-weight:600">{node.node_type}</span>
    {source_badge}
    <span style="color:#78909C;font-size:11px;margin-left:6px">{lines_lbl}</span>
    {'&nbsp;' + attrs if attrs else ''}
  </span>
"""
                    if has_children:
                        html += f'<div id="{toggle_id}" style="display:block">'
                        for child in node.children:
                            html += render_ast_node(child, depth + 1)
                        html += "</div>"
                    html += "</div>"
                    return html

                # Build the full tree HTML
                tree_html = """
<style>
  .sas-tree { background:#1A1A2E; border-radius:8px; padding:16px;
              font-family: 'Courier New', monospace; overflow-x:auto; }
  .sas-tree-header { color:#90A4AE; font-size:11px; margin-bottom:12px;
                     border-bottom:1px solid #2a2a4a; padding-bottom:6px; }
</style>
<script>
function toggleNode(id) {
  var el = document.getElementById(id);
  if (el) el.style.display = el.style.display === 'none' ? 'block' : 'none';
}
function expandAll()  { document.querySelectorAll('[id^="node_"]').forEach(e => e.style.display='block'); }
function collapseAll(){ document.querySelectorAll('[id^="node_"]').forEach(e => e.style.display='none'); }
</script>
<div style="margin-bottom:8px">
  <button onclick="expandAll()"   style="margin-right:8px;padding:3px 10px;cursor:pointer">Expand all</button>
  <button onclick="collapseAll()" style="padding:3px 10px;cursor:pointer">Collapse all</button>
</div>
<div class="sas-tree">
<div class="sas-tree-header">Program</div>
"""
                for chunk in chunks:
                    ast_node = getattr(chunk, "ast_node", None)
                    kind_colour = colour_map.get(chunk.kind.value, "#546E7A")

                    # Top-level chunk node
                    chunk_title = chunk.kind.value.replace("_", " ")
                    if chunk.proc_name:
                        chunk_title += f" · {chunk.proc_name}"
                    elif chunk.macro_name:
                        chunk_title += f" · %{chunk.macro_name}"

                    line_lbl = f"L{chunk.start_line}–{chunk.end_line}"
                    badges   = flag_badges(chunk)
                    toggle   = f"chunk_{chunk.chunk_id.replace(':', '_')}"

                    tree_html += f"""
<div style="margin-bottom:8px;border-left:3px solid {kind_colour};padding-left:10px">
  <div onclick="toggleNode('{toggle}')"
       style="cursor:pointer;padding:5px 0;display:flex;align-items:center;gap:8px">
    <span style="background:{kind_colour};color:#fff;border-radius:4px;
                 padding:2px 10px;font-size:12px;font-weight:700">{chunk_title}</span>
    <span style="color:#78909C;font-size:11px">{line_lbl}</span>
    <span style="color:#546E7A;font-size:10px">{chunk.chunk_id}</span>
    {badges}
  </div>
  <div id="{toggle}" style="display:block">
"""
                    if ast_node and ast_node.children:
                        for child in ast_node.children:
                            tree_html += render_ast_node(child, depth=1)
                    elif ast_node and ast_node.attributes:
                        # Leaf node — show attributes
                        for k, v in ast_node.attributes.items():
                            if v and k not in ("body",):
                                tree_html += (
                                    f'<div style="margin-left:20px;font-size:11px;color:#78909C">'
                                    f'<span style="color:#4DD0E1">{k}</span>'
                                    f' = <span style="color:#ECEFF1">{str(v)[:80]}</span>'
                                    f'</div>'
                                )
                    else:
                        tree_html += '<div style="margin-left:20px;color:#546E7A;font-size:11px">· (no sub-statement detail)</div>'

                    tree_html += "  </div>\n</div>"

                tree_html += "</div>"
                return tree_html

            tree_html = _build_tree_html(file_chunks)
            st.components.v1.html(tree_html, height=min(600, 120 + len(file_chunks) * 80), scrolling=True)

            # Parse error summary
            all_parse_errors = []
            for chunk in file_chunks:
                node = getattr(chunk, "ast_node", None)
                if node:
                    errs = node.attributes.get("parse_errors", [])
                    if isinstance(errs, list):
                        all_parse_errors.extend(errs)
                    elif isinstance(errs, str) and errs:
                        all_parse_errors.append(errs)

            if all_parse_errors:
                with st.expander(f"⚠ {len(all_parse_errors)} parse warnings"):
                    for err in all_parse_errors[:30]:
                        st.caption(err)
            elif antlr_ok:
                st.success("✓ No parse errors in this file")

    # ── TAB 2: CHUNK EXPLORER ─────────────────────────────────────────────
    with tab_chunks:
        st.subheader("Chunk detail explorer")

        col_f, col_k = st.columns([2, 1])
        with col_f:
            exp_file = st.selectbox("File", list(all_chunks.keys()), key="exp_file")
        with col_k:
            kind_filter = st.multiselect(
                "Filter by kind",
                list(dict.fromkeys(c.kind.value for c in all_chunks.get(exp_file, []))),
                default=[],
            )

        display_chunks = all_chunks.get(exp_file, [])
        if kind_filter:
            display_chunks = [c for c in display_chunks if c.kind.value in kind_filter]

        for c in display_chunks:
            parser_src = "ANTLR4" if (getattr(c, "ast_node", None) and
                                       getattr(c.ast_node, "parser_source", "") == "antlr4"
                                       ) else "scanner"
            header = f"[{c.kind.value}]  {c.chunk_id}  L{c.start_line}–{c.end_line}  [{parser_src}]"

            with st.expander(header):
                # Flags row
                flag_parts = []
                if c.has_retain:          flag_parts.append("⚠ RETAIN")
                if c.has_array:           flag_parts.append("⚠ ARRAY")
                if c.has_runtime_generated: flag_parts.append("🔴 CALL EXECUTE")
                if c.has_dynamic_vars:    flag_parts.append("⚠ SYMPUT")
                if c.is_complex_proc:     flag_parts.append("⚠ COMPLEX PROC")
                if c.has_passthrough_sql: flag_parts.append("⚠ PASSTHROUGH SQL")
                if flag_parts:
                    st.warning("  ·  ".join(flag_parts))

                inner_tab1, inner_tab2, inner_tab3 = st.tabs([
                    "SAS source", "Datasets", "AST nodes"
                ])

                with inner_tab1:
                    st.code(c.expanded_source[:2000], language="sas")

                with inner_tab2:
                    ic1, ic2 = st.columns(2)
                    with ic1:
                        st.markdown("**Reads:**")
                        for ds in c.input_datasets or ["— none —"]:
                            st.code(ds, language=None)
                    with ic2:
                        st.markdown("**Writes:**")
                        for ds in c.output_datasets or ["— none —"]:
                            st.code(ds, language=None)

                with inner_tab3:
                    ast_node = getattr(c, "ast_node", None)
                    if ast_node and ast_node.children:
                        st.markdown(f"**{len(ast_node.children)} child nodes:**")
                        for child in ast_node.children:
                            badge = child.node_type
                            attrs = {k: v for k, v in child.attributes.items()
                                     if v and k not in ("body",)}
                            row = f"`{badge}`"
                            if attrs:
                                row += "  " + "  ·  ".join(
                                    f"{k}: `{str(v)[:50]}`" for k, v in attrs.items()
                                )
                            st.markdown(row)
                    elif ast_node:
                        st.markdown("**Chunk attributes (boundary scanner):**")
                        for k, v in ast_node.attributes.items():
                            if v and k not in ("body",):
                                st.markdown(f"`{k}`: {str(v)[:80]}")
                    else:
                        st.caption("No AST node available for this chunk.")

    # ── TAB 3: JSON EXPORT ────────────────────────────────────────────────
    with tab_export:
        st.subheader("Export AST as JSON")
        export_file = st.selectbox(
            "Export file", list(all_chunks.keys()), key="export_file"
        )

        export_chunks = all_chunks.get(export_file, [])
        ast_export = {
            "file": export_file,
            "parser": "antlr4" if antlr_ok else "boundary_scanner",
            "chunk_count": len(export_chunks),
            "chunks": [],
        }
        for c in export_chunks:
            entry = c.to_dict()
            ast_node = getattr(c, "ast_node", None)
            if ast_node:
                entry["ast_node"] = ast_node.to_dict()
            ast_export["chunks"].append(entry)

        import json as _json
        ast_json = _json.dumps(ast_export, indent=2, default=str)

        dl_col, save_col = st.columns([1, 1])
        with dl_col:
            st.download_button(
                f"⬇ Download {export_file}_ast.json",
                data=ast_json,
                file_name=f"{export_file.replace('.sas','')}_ast.json",
                mime="application/json",
            )
        with save_col:
            om = st.session_state.get("output_manager")
            if om and st.button("💾 Save AST to output folder", key="save_ast_btn"):
                import json as _json2
                saved = om.write_json(om.ast_path(export_file), ast_export)
                st.success(f"✓ Saved to {saved}")
            elif not om:
                st.caption("Set output folder in Phase 1 to enable saving.")

        # Auto-save all ASTs when chunks are generated
        om = st.session_state.get("output_manager")
        if om and st.session_state.get("all_chunks"):
            if st.button("💾 Save ALL AST files to output folder", key="save_all_ast"):
                import json as _json3
                saved_count = 0
                for fname, fchunks in st.session_state["all_chunks"].items():
                    export_data = {
                        "file": fname,
                        "parser": "antlr4" if antlr_ok else "boundary_scanner",
                        "chunk_count": len(fchunks),
                        "chunks": [],
                    }
                    for fc in fchunks:
                        entry = fc.to_dict()
                        ast_nd = getattr(fc, "ast_node", None)
                        if ast_nd:
                            entry["ast_node"] = ast_nd.to_dict()
                        export_data["chunks"].append(entry)
                    om.write_json(om.ast_path(fname), export_data)
                    saved_count += 1
                st.success(f"✓ Saved {saved_count} AST file(s) to {om.ast_dir}")

        st.code(ast_json[:2000] + ("\n…" if len(ast_json) > 2000 else ""),
                language="json")


elif page == "Phase 5 — Conversion":
    st.header("Phase 5 — Chunk-Based Conversion")
    if not st.session_state.get("all_chunks"):
        st.warning("⚠ Complete Phase 4 (Chunking) first.")
        st.stop()

    all_chunks = st.session_state["all_chunks"]
    graph      = st.session_state.graph
    plan       = st.session_state.plan

    # ── LLM status banner ─────────────────────────────────────────────────
    llm_cfg = st.session_state.get("llm_config")
    from phase5.llm_config import PROVIDER_CLAUDE, PROVIDER_GEMINI

    if llm_cfg and llm_cfg.connected:
        provider_icon = "🟣" if llm_cfg.provider == PROVIDER_CLAUDE else "🔵"
        st.success(
            f"{provider_icon} **LLM ready** — {llm_cfg.provider} · `{llm_cfg.model_id}`  "
            f"· LLM fallback is active for complex constructs."
        )
        use_llm = True
    elif llm_cfg and llm_cfg.is_ready():
        st.warning(
            f"⚠ **LLM configured but not tested** — `{llm_cfg.model_id}`  "
            f"Connection was not verified. LLM calls may fail at runtime.  "
            f"Use 'Test connection' in the sidebar to verify."
        )
        use_llm = True
    else:
        st.info(
            "ℹ **LLM not configured** — complex constructs will become stubs.  "
            "Configure a provider and API key in the sidebar (**LLM Configuration**)."
        )
        use_llm = False

    st.caption(
        "Rule engine handles ~88% of constructs deterministically. "
        "LLM handles the remaining ~12% (RETAIN/ARRAY complexity, PROC FCMP/IML, nested dynamic macros). "
        "LLM output is **never auto-approved** — all LLM chunks go to the review queue."
    )
    st.divider()

    # ── Convert button ────────────────────────────────────────────────────
    if st.button("▶ Convert All Chunks", type="primary"):
        from phase4.chunk_types import SharedContext
        from phase5.chunk_converter import convert_chunk

        ctx = SharedContext(
            global_vars={k: v.get("value", "")
                         for k, v in graph.get("global_vars", {}).items()}
        )
        results = {}
        total = sum(len(v) for v in all_chunks.values())
        prog  = st.progress(0, "Converting…")
        done  = 0

        for fname in plan.order:
            if fname not in all_chunks:
                continue
            for chunk in all_chunks[fname]:
                result = convert_chunk(
                    chunk, ctx,
                    use_llm=use_llm,
                    llm_config=llm_cfg,
                )
                done += 1
                prog.progress(done / max(total, 1), f"{fname}…")
            results[fname] = all_chunks[fname]

        prog.empty()
        st.session_state["conversion_results"] = results

        # Summary counts
        all_flat = [c for chunks in results.values() for c in chunks]
        n_rule = sum(1 for c in all_flat if c.conversion_method == "rule_engine")
        n_llm  = sum(1 for c in all_flat if c.conversion_method == "llm")
        n_stub = sum(1 for c in all_flat if c.conversion_method == "stub")
        model_label = llm_cfg.model_id if (llm_cfg and use_llm) else "none"
        st.success(
            f"✓ {total} chunks converted — "
            f"rule engine: {n_rule} · LLM ({model_label}): {n_llm} · stubs: {n_stub}"
        )

    if not st.session_state.get("conversion_results"):
        st.stop()

    # ── Results display ───────────────────────────────────────────────────
    from phase4.chunk_types import ConversionStatus, ConfidenceTier
    from collections import Counter

    all_chunks_flat = [c for chunks in st.session_state["conversion_results"].values()
                       for c in chunks]
    method_counts = Counter(c.conversion_method for c in all_chunks_flat)
    avg_score = sum(c.confidence_score for c in all_chunks_flat) / max(len(all_chunks_flat), 1)

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Rule engine",    method_counts.get("rule_engine", 0))
    provider_label = (llm_cfg.provider.split()[1][:6] if llm_cfg and " " in llm_cfg.provider
                      else "LLM")
    m2.metric(f"LLM ({provider_label})", method_counts.get("llm", 0))
    m3.metric("Stubs",          method_counts.get("stub", 0))
    m4.metric("Avg confidence", f"{avg_score:.0%}")
    tier_counts = Counter(
        c.confidence_tier.value if c.confidence_tier else "?"
        for c in all_chunks_flat
    )
    m5.metric("Auto-approved", tier_counts.get("AUTO_APPROVED", 0))

    # ── Tabs ──────────────────────────────────────────────────────────────
    t1, t2, t3 = st.tabs(["📊 Chunk results", "🐍 Python output", "🤖 LLM usage"])

    with t1:
        rows = []
        for c in all_chunks_flat:
            llm_model_col = (c.llm_model or "—") if c.conversion_method == "llm" else "—"
            rows.append({
                "chunk":      c.chunk_id,
                "kind":       c.kind.value,
                "method":     c.conversion_method or "—",
                "model":      llm_model_col,
                "confidence": f"{c.confidence_score:.0%}",
                "tier":       c.confidence_tier.value if c.confidence_tier else "?",
                "status":     c.status.value if c.status else "?",
            })
        st.dataframe(rows, hide_index=True, use_container_width=True)

    with t2:
        res_files = list(st.session_state["conversion_results"].keys())
        py_file = st.selectbox("File", res_files, key="py_file_sel")
        for c in st.session_state["conversion_results"][py_file]:
            method_icon = {"rule_engine": "✅", "llm": "🤖", "stub": "⚠"}.get(
                c.conversion_method or "", "❓"
            )
            label = (f"{method_icon} {c.chunk_id}  "
                     f"[{c.conversion_method}]  {c.confidence_score:.0%}")
            if c.llm_model:
                label += f"  · {c.llm_model}"
            with st.expander(label):
                if c.conversion_method == "llm":
                    st.warning("🤖 LLM-generated — requires human review before deployment")
                st.code(c.python_source or "# not yet converted", language="python")

    with t3:
        st.subheader("LLM usage summary")
        llm_chunks = [c for c in all_chunks_flat if c.conversion_method == "llm"]
        stub_chunks = [c for c in all_chunks_flat if c.conversion_method == "stub"]

        if not llm_chunks and not stub_chunks:
            st.success("All chunks converted by the deterministic rule engine — no LLM calls were made.")
        else:
            if llm_chunks:
                models_used = Counter(c.llm_model for c in llm_chunks)
                lc1, lc2 = st.columns(2)
                lc1.metric("LLM chunks", len(llm_chunks))
                lc2.metric("Models used", len(models_used))
                st.markdown("**Models invoked:**")
                for model, count in models_used.items():
                    st.markdown(f"- `{model}` — {count} chunks")
                st.divider()
                st.markdown("**LLM-converted chunks (all require review):**")
                llm_rows = []
                for c in llm_chunks:
                    llm_rows.append({
                        "chunk":  c.chunk_id,
                        "kind":   c.kind.value,
                        "model":  c.llm_model or "?",
                        "confidence": f"{c.confidence_score:.0%}",
                        "notes":  " | ".join(c.conversion_notes[:2]) if c.conversion_notes else "—",
                    })
                st.dataframe(llm_rows, hide_index=True, use_container_width=True)

            if stub_chunks:
                st.divider()
                st.markdown(f"**{len(stub_chunks)} stubs generated** (unresolvable — manual implementation required):")
                for c in stub_chunks[:20]:
                    st.caption(f"  · `{c.chunk_id}` — {c.kind.value}")

    # ── Save Python files to output folder ───────────────────────────────
    st.divider()
    st.subheader("💾 Save Converted Python Files")
    om_p5 = st.session_state.get("output_manager")
    if not om_p5:
        st.info("Set an output folder in Phase 1 to enable saving Python files.")
    else:
        save_col1, save_col2 = st.columns([1, 2])
        with save_col1:
            if st.button("💾 Save all Python files", type="primary", key="save_py_btn"):
                results = st.session_state.get("conversion_results", {})
                inv     = st.session_state.get("project_inventory")
                gv_map  = {}
                if inv:
                    gv_map = {k: v.to_dict() for k, v in inv.global_vars.items()
                              if v.effective_python_value}

                saved = []
                for fname, fchunks in results.items():
                    out_path = om_p5.write_python_file(fname, fchunks)
                    saved.append(str(out_path.name))

                # Write config.py from confirmed global vars
                if gv_map:
                    om_p5.write_config_py(gv_map)
                om_p5.write_python_init()

                # Save conversion detail JSON (used by Phase 7)
                detail = []
                for fname, fchunks in results.items():
                    for c in fchunks:
                        detail.append({
                            "chunk_id":    c.chunk_id,
                            "file":        fname,
                            "kind":        c.kind.value,
                            "method":      c.conversion_method or "",
                            "confidence":  c.confidence_score,
                            "tier":        c.confidence_tier.value if c.confidence_tier else "",
                            "status":      c.status.value if c.status else "",
                            "proc_name":   c.proc_name or "",
                            "notes":       getattr(c, "conversion_notes", []),
                        })
                om_p5.write_json(om_p5.conversion_detail_path(), detail)

                # Generate Excel conversion report mapping
                excel_records = []
                for fname, fchunks in results.items():
                    py_lineno = 12  # approximate start after module headers and imports
                    for c in fchunks:
                        chunk_id = c.chunk_id.split("::")[-1]
                        requires_rev = "Yes" if c.conversion_method in ("llm", "stub") or (c.confidence_tier and c.confidence_tier.value != "AUTO_APPROVED") else "No"
                        
                        py_src_lines = (c.python_source or "").strip().splitlines()
                        py_lines_count = len(py_src_lines)
                        py_end_line = py_lineno + max(0, py_lines_count - 1)
                        py_range = f"L{py_lineno}-L{py_end_line}" if py_lines_count else "—"
                        
                        excel_records.append({
                            "Code name": fname,
                            "Chunk number": chunk_id,
                            "SAS code": c.original_source,
                            "SAS line number": f"L{c.start_line}-L{c.end_line}",
                            "Python converted code": c.python_source or "",
                            "Python line numbers": py_range,
                            "How it was converted": c.conversion_method,
                            "Requires review or not": requires_rev
                        })
                        py_lineno = py_end_line + 2  # spacing between functions
                
                excel_path = om_p5.write_excel_report(excel_records)

                st.success(
                    f"✓ Saved {len(saved)} Python file(s) to `{om_p5.python_dir}`\n\n"
                    f"✓ config.py and conversion_detail.json written.\n\n"
                    f"✓ Excel report generated successfully."
                )
        with save_col2:
            excel_file = om_p5.root / "conversion_report.xlsx"
            if excel_file.exists():
                with open(excel_file, "rb") as f:
                    st.download_button(
                        label="⬇ Download Excel Conversion Report",
                        data=f,
                        file_name="conversion_report.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    )

            st.caption(
                f"Output folder: `{om_p5.root}`\n"
                f"Python files → `python/`  ·  Config → `python/src/config.py`"
            )

elif page == "Phase 6 — Validation":
    st.header("Phase 6 — Output Validation")
    if not st.session_state.get("conversion_results"):
        st.warning("⚠ Complete Phase 5 (Conversion) first.")
        st.stop()

    all_chunks = st.session_state["conversion_results"]
    st.markdown(
        "Upload SAS reference output files (CSV) to validate converted Python "
        "functions against known-good SAS outputs."
    )

    st.info("Validation requires fixture data — small representative CSV samples of the SAS output. "
            "Upload them below to run numerical comparison.")

    uploaded_fixtures = st.file_uploader(
        "Upload SAS output CSV fixtures", type=["csv"], accept_multiple_files=True
    )

    if uploaded_fixtures and st.button("▶ Run Validation", type="primary"):
        from phase6.validator import ChunkValidator, ValidationConfig
        try:
            import pandas as pd
            validator = ChunkValidator()
            fixture_map = {}
            for f in uploaded_fixtures:
                df = pd.read_csv(f)
                fixture_map[f.name.replace(".csv", "").upper()] = df

            st.write(f"Loaded {len(fixture_map)} fixtures: {list(fixture_map.keys())}")
            st.info("Fixture-based validation framework is ready. "
                    "Connect your Python functions to the fixture DataFrames in the generated test files.")
        except Exception as e:
            st.error(f"Validation error: {e}")

    # Always show pytest stub generator
    st.divider()
    st.subheader("Auto-generated pytest stubs")
    from phase6.validator import generate_pytest_fixture
    fname = st.selectbox("Generate test stub for", list(all_chunks.keys()), key="val_file")
    for c in all_chunks[fname][:5]:
        with st.expander(f"test_{c.chunk_id.replace('::', '_').lower()}.py"):
            stub = generate_pytest_fixture(c.chunk_id, c.input_datasets, c.output_datasets)
            st.code(stub, language="python")


elif page == "Phase 7 — Package & Manifest":
    st.header("Phase 7 — Packaging & Manifest")
    if not st.session_state.get("conversion_results"):
        st.warning("⚠ Complete Phase 5 (Conversion) first.")
        st.stop()

    import tempfile, zipfile, io as _io

    all_chunks = st.session_state["conversion_results"]
    graph      = st.session_state.graph
    plan       = st.session_state.plan
    reg        = st.session_state.registry

    project_name = st.text_input("Project name", value="SAS Conversion Project")
    env_label    = st.selectbox("Environment", ["DEV", "TEST", "PROD", "UNKNOWN"])

    if st.button("▶ Build Package", type="primary"):
        from phase7.packager import package_project
        from phase2.comment_stripper import strip_comments

        file_contents = {
            e.path.name: e.content
            for e in reg.all_sas_files()
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with st.spinner("Assembling output package…"):
                manifest = package_project(
                    output_dir=tmpdir,
                    graph=graph,
                    all_chunks=all_chunks,
                    file_contents=file_contents,
                    conversion_order=plan.order,
                    project_name=project_name,
                    environment=env_label,
                )
            st.session_state["manifest"] = manifest

            # Zip everything for download
            zip_buf = _io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for root, dirs, files in os.walk(tmpdir):
                    for fn in files:
                        full_path = os.path.join(root, fn)
                        arcname   = os.path.relpath(full_path, tmpdir)
                        zf.write(full_path, arcname)
            st.session_state["package_zip"] = zip_buf.getvalue()

        st.success("✓ Package assembled")

    if st.session_state.get("manifest"):
        manifest = st.session_state["manifest"]
        s = manifest["summary"]

        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Files",       s["total_files"])
        m2.metric("Chunks",      s["total_chunks"])
        m3.metric("LLM chunks",  s["llm_converted"])
        m4.metric("Avg confidence", f"{s['avg_confidence']:.0%}")
        gate_color = "🔴" if s["deployment_blocked"] else "🟢"
        m5.metric("Deploy gate", f"{gate_color} {'BLOCKED' if s['deployment_blocked'] else 'CLEAR'}")

        t1, t2, t3 = st.tabs(["Manifest summary", "File breakdown", "Download"])
        with t1:
            st.json({k: v for k, v in manifest.items() if k != "files"})
        with t2:
            rows = []
            for fname, fentry in manifest["files"].items():
                fs = fentry["summary"]
                rows.append({
                    "file": fname,
                    "chunks": fs["total_chunks"],
                    "rule": fs["rule_converted"],
                    "llm": fs["llm_converted"],
                    "stubs": fs["stubs"],
                    "confidence": f"{fs['avg_confidence']:.0%}",
                    "validated": fs["validated_passed"],
                })
            st.dataframe(rows, hide_index=True, use_container_width=True)
        with t3:
            om_p7 = st.session_state.get("output_manager")

            # ── Save to output folder ─────────────────────────────────────
            if om_p7:
                if st.button("💾 Save manifest + report to output folder",
                             type="primary", key="save_manifest_btn"):
                    # Save manifest.json
                    om_p7.write_json(om_p7.manifest_path(), manifest)

                    # Save dependency graph
                    graph_p7 = st.session_state.get("graph", {})
                    om_p7.write_json(om_p7.dependency_graph_path(), graph_p7)

                    # Save project inventory if available
                    inv_p7 = st.session_state.get("project_inventory")
                    if inv_p7:
                        om_p7.write_json(om_p7.project_inventory_path(), inv_p7.to_dict())

                    # Save HTML report if package was built
                    if st.session_state.get("package_zip"):
                        # Re-generate HTML from manifest for standalone save
                        try:
                            from phase7.packager import _generate_html_report
                            html = _generate_html_report(manifest)
                            om_p7.write_text(om_p7.report_html_path(), html)
                            st.success(
                                f"✓ manifest.json → `{om_p7.manifest_path().name}`\n"
                                f"✓ conversion_report.html → `{om_p7.report_html_path().name}`\n"
                                f"✓ dependency_graph.json saved\n"
                                f"Output folder: `{om_p7.root}`"
                            )
                        except Exception:
                            om_p7.write_json(om_p7.manifest_path(), manifest)
                            st.success(
                                f"✓ manifest.json → `{om_p7.manifest_path().name}`\n"
                                f"Output folder: `{om_p7.root}`"
                            )

                st.caption(f"Output folder: `{om_p7.root}`")
            else:
                st.info("Set an output folder in Phase 1 to save outputs to disk.")

            st.divider()

            # ── Downloads (always available) ──────────────────────────────
            if st.session_state.get("package_zip"):
                st.download_button(
                    "⬇ Download complete package (.zip)",
                    data=st.session_state["package_zip"],
                    file_name="sas_python_package.zip",
                    mime="application/zip",
                )
            st.download_button(
                "⬇ Download manifest.json",
                data=json.dumps(manifest, indent=2, default=str),
                file_name="manifest.json",
                mime="application/json",
            )