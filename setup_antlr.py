#!/usr/bin/env python3
"""
setup_antlr.py — One-time setup: download ANTLR4 and generate the SAS parser.

Run this once before using Phase 4 with full ANTLR4 support:
    python setup_antlr.py

What this script does
---------------------
1. Checks Java is installed (required by ANTLR4 tool)
2. Downloads the ANTLR4 complete JAR (antlr-4.13.1-complete.jar)
3. Installs the antlr4-python3-runtime pip package
4. Generates the Python parser from phase4/SAS.g4
5. Runs a quick smoke test to confirm the parser works

Requirements
------------
- Java 11 or higher  (java -version to check)
- Python 3.10+
- Internet connection for download (or place the JAR manually)

After running
-------------
The generated parser files land in phase4/generated_parser/.
Phase 4 will detect them automatically and use ANTLR4 in preference
to the boundary scanner. If the generated files are absent, Phase 4
falls back to the boundary scanner with no errors.
"""

import os
import subprocess
import sys
import urllib.request
import shutil
from pathlib import Path

# -- Configuration ----------------------------------------------------------
ANTLR_VERSION  = "4.13.1"
ANTLR_JAR_URL  = (
    f"https://www.antlr.org/download/antlr-{ANTLR_VERSION}-complete.jar"
)
ANTLR_JAR_NAME = f"antlr-{ANTLR_VERSION}-complete.jar"
GRAMMAR_FILE   = Path(__file__).parent / "phase4" / "SAS.g4"
GENERATED_DIR  = Path(__file__).parent / "phase4" / "generated_parser"
TOOLS_DIR      = Path(__file__).parent / ".antlr_tools"


def print_step(n: int, total: int, message: str):
    print(f"\n[{n}/{total}] {message}")
    print("-" * 60)


def run(cmd: list[str], cwd=None) -> tuple[int, str, str]:
    result = subprocess.run(
        cmd, capture_output=True, text=True, cwd=cwd
    )
    return result.returncode, result.stdout, result.stderr


# -- Step 1: Check Java ------------------------------------------------------
def check_java() -> bool:
    print_step(1, 5, "Checking Java installation")
    rc, out, err = run(["java", "-version"])
    combined = out + err
    if rc != 0:
        print("FAIL: Java not found.")
        print("  Install Java 11+ from: https://adoptium.net")
        print("  Or on Windows:         winget install EclipseAdoptium.Temurin.21.JDK")
        print("  Or on Mac:             brew install openjdk@21")
        return False
    # java -version writes to stderr
    version_line = (err or out).splitlines()[0]
    print(f"PASS: Java found: {version_line}")
    return True


# -- Step 2: Download ANTLR4 JAR --------------------------------------------
def download_antlr_jar() -> Path:
    print_step(2, 5, f"Downloading ANTLR4 {ANTLR_VERSION}")
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    jar_path = TOOLS_DIR / ANTLR_JAR_NAME

    if jar_path.exists():
        print(f"PASS: JAR already present: {jar_path}")
        return jar_path

    print(f"  Downloading from {ANTLR_JAR_URL} ...")
    try:
        urllib.request.urlretrieve(ANTLR_JAR_URL, jar_path)
        size_mb = jar_path.stat().st_size / 1_048_576
        print(f"PASS: Downloaded {ANTLR_JAR_NAME} ({size_mb:.1f} MB)")
    except Exception as e:
        print(f"FAIL: Download failed: {e}")
        print("  Manual fix: download the JAR from https://www.antlr.org/download/")
        print(f"  and place it at:  {jar_path}")
        raise SystemExit(1)

    return jar_path


# -- Step 3: Install Python runtime -----------------------------------------
def install_python_runtime() -> bool:
    print_step(3, 5, "Installing antlr4-python3-runtime")
    try:
        import antlr4  # noqa
        print(f"PASS: antlr4-python3-runtime already installed")
        return True
    except ImportError:
        pass

    print("  Running: pip install antlr4-python3-runtime==4.13.1")
    rc, out, err = run([sys.executable, "-m", "pip", "install",
                        f"antlr4-python3-runtime=={ANTLR_VERSION}"])
    if rc != 0:
        print(f"FAIL: pip install failed:\n{err}")
        return False
    print("PASS: antlr4-python3-runtime installed")
    return True


# -- Step 4: Generate Python parser from grammar -----------------------------
def generate_parser(jar_path: Path) -> bool:
    print_step(4, 5, "Generating Python parser from SAS.g4")

    if not GRAMMAR_FILE.exists():
        print(f"FAIL: Grammar file not found: {GRAMMAR_FILE}")
        print("  Ensure phase4/SAS.g4 exists in your project.")
        return False

    GENERATED_DIR.mkdir(parents=True, exist_ok=True)

    cmd = [
        "java",
        "-jar", str(jar_path),
        "-Dlanguage=Python3",
        "-o", str(GENERATED_DIR),
        "-package", "sas_parser",
        "-visitor",       # generate visitor (used for AST traversal)
        "-listener",      # generate listener (optional but useful)
        str(GRAMMAR_FILE),
    ]

    print(f"  Command: {' '.join(cmd)}")
    rc, out, err = run(cmd)

    if rc != 0 and not list(GENERATED_DIR.glob("*.py")):
        print(f"FAIL: ANTLR4 generation failed:\n{out}\n{err}")
        return False

    generated_files = list(GENERATED_DIR.glob("*.py"))
    if not generated_files:
        print("FAIL: No Python files generated — check grammar for errors")
        return False

    print(f"PASS: Generated {len(generated_files)} files in {GENERATED_DIR}/:")
    for f in sorted(generated_files):
        print(f"    {f.name}")

    # Create __init__.py so it's importable
    init_file = GENERATED_DIR / "__init__.py"
    if not init_file.exists():
        init_file.write_text(
            "# Auto-generated ANTLR4 SAS parser\n"
            "# Do not edit — regenerate with setup_antlr.py\n"
        )
    return True


# -- Step 5: Smoke test ------------------------------------------------------
def smoke_test() -> bool:
    print_step(5, 5, "Running smoke test")

    test_sas = """
    libname risk '/data/risk';
    %let threshold = 0.75;

    data work.scored;
        set risk.accounts;
        where balance > 0;
        retain cumulative_bal 0;
        cumulative_bal + balance;
    run;

    proc sort data=work.scored;
        by account_id;
    run;
    """

    try:
        from phase4.antlr_parser import parse_sas_source
        result = parse_sas_source(test_sas, "smoke_test.sas")
        if result is None:
            print("FAIL: Parser returned None — ANTLR4 not active")
            return False
        print(f"PASS: Parse succeeded — {len(result.children)} top-level nodes:")
        for child in result.children:
            print(f"    {child.node_type}  {child.attributes}")
        return True
    except Exception as e:
        print(f"FAIL: Smoke test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


# -- Main --------------------------------------------------------------------
def main():
    print("=" * 60)
    print("  SAS -> Python Pipeline - ANTLR4 Setup")
    print(f"  ANTLR4 version: {ANTLR_VERSION}")
    print("=" * 60)

    if not check_java():
        print("\nFAIL: Setup cannot continue without Java.")
        sys.exit(1)

    jar_path = download_antlr_jar()

    if not install_python_runtime():
        print("\nFAIL: Setup failed at Python runtime install.")
        sys.exit(1)

    if not generate_parser(jar_path):
        print("\nFAIL: Setup failed at parser generation.")
        sys.exit(1)

    ok = smoke_test()

    print("\n" + "=" * 60)
    if ok:
        print("PASS:  ANTLR4 setup complete. Phase 4 will now use full parsing.")
        print("   The Streamlit app will show the full AST tree view.")
    else:
        print("WARN:  Setup ran but smoke test failed.")
        print("   Phase 4 will fall back to the boundary scanner.")
    print("=" * 60)


if __name__ == "__main__":
    main()
