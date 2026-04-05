"""
phase5/llm_converter.py — LLM fallback converter for complex SAS constructs.

Supports Anthropic Claude and Google Gemini via a unified LLMConfig object.
The LLM choice, model, and API key are all driven by the Streamlit sidebar
configuration rather than hardcoded environment variables.

If no config is provided, falls back to the original Gemini-only behaviour
using the GEMINI_API_KEY environment variable (backwards compatible).
"""

from __future__ import annotations

import ast
import os
import re
import time
import textwrap
from functools import wraps
from dataclasses import dataclass, field
from typing import Optional

from phase4.chunk_types import Chunk, ChunkKind, SharedContext


@dataclass
class LLMResult:
    success: bool
    python_source: str
    model_used: str
    provider_used: str = ""
    prompt_tokens: int = 0
    response_tokens: int = 0
    syntax_valid: bool = False
    fallback_to_stub: bool = False
    notes: list[str] = field(default_factory=list)
    raw_response: str = ""


# ── System prompt ──────────────────────────────────────────────────────────

def _build_system_prompt() -> str:
    return textwrap.dedent("""
    You are a precise SAS-to-Python converter for a regulated banking environment.
    You convert ONE SAS construct at a time to production-quality Python.

    STRICT RULES:
    1. Return ONLY valid Python code — no markdown fences, no explanations, no preamble.
    2. Every function must have a complete type-annotated signature.
    3. Every function must have a docstring citing the SAS source file and line range.
    4. Use pandas (pd), numpy (np), and standard library only.
    5. SAS missing values → np.nan or pd.NA (never Python None for numeric data).
    6. SAS date literals → pd.Timestamp.
    7. If a construct cannot be safely converted, return a stub function with:
       raise NotImplementedError("REQUIRES_MANUAL_IMPLEMENTATION: <reason>")
    8. Never invent dataset schema columns — use only columns visible in the SAS source.
    9. Never use global variables — pass all inputs as function parameters.
    10. For RETAIN logic: use df.groupby().cumsum() or explicit loop only when necessary.
    11. For ARRAY + DO loops: prefer vectorised numpy operations.
    12. Do NOT include import statements — the caller manages imports.
    13. Start your response immediately with 'def ' — no preamble whatsoever.
    14. Map SAS macro variables (`&var_name.`) directly to `config.VAR_NAME`. Never hardcode their values.
    15. If a macro represents a structural list of columns (e.g. for `keep`, `drop`, or stats formulas), unpack it dynamically using `config.VAR_NAME.split()`.
    """).strip()


def _build_user_prompt(chunk: Chunk, ctx: SharedContext) -> str:
    lines = [
        f"Convert the following SAS {chunk.kind.value} to Python.",
        "",
        f"=== SAS SOURCE (file: {chunk.file_name}, lines {chunk.start_line}-{chunk.end_line}) ===",
        chunk.expanded_source,
        "",
        "=== CONTEXT ===",
    ]
    if ctx.global_vars:
        lines.append("Available global constants (from src/config.py):")
        for k, v in list(ctx.global_vars.items())[:15]:
            lines.append(f"  {k.upper()} = {repr(v)}")
        lines.append("")
    if chunk.input_datasets:
        lines.append("Input dataset schemas:")
        for ds_name in chunk.input_datasets[:4]:
            schema = ctx.get_schema(ds_name)
            if schema and schema.columns:
                lines.append(f"  {ds_name}: [{', '.join(schema.columns[:20])}]")
            else:
                lines.append(f"  {ds_name}: (schema unknown)")
        lines.append("")
    if ctx.available_macros:
        lines.append("Available Python functions (converted macros):")
        for name, sig in list(ctx.available_macros.items())[:10]:
            lines.append(f"  {sig}")
        lines.append("")
    if ctx.libname_map:
        lines.append("Library path references:")
        for ref, path in list(ctx.libname_map.items())[:8]:
            lines.append(f"  {ref} → {repr(path)}")
        lines.append("")

    # --- INCREMENTAL CONTEXT PASSING ---
    history = ctx.file_history.get(chunk.file_name, [])
    if history:
        lines.append("=== GENERATED PYTHON HISTORY SO FAR ===")
        lines.append("Here is the Python code we have ALREADY generated for earlier parts of this file.")
        lines.append("Ensure your variable names and logic flow smoothly integrate with what's below:")
        
        # Take the last 3 chunks to avoid token explosion, but provide recent continuity
        recent_history = "\\n".join(history[-3:])
        # Trim if it's ridiculously huge
        if len(recent_history) > 4000:
            recent_history = "...[truncated]...\\n" + recent_history[-4000:]
            
        lines.append("```python\\n" + recent_history + "\\n```\\n")

    flags = []
    if chunk.has_retain:           flags.append("RETAIN — implement using cumulative operations")
    if chunk.has_array:            flags.append("ARRAY — implement using numpy vectorisation")
    if chunk.has_dynamic_vars:     flags.append("SYMPUT/SYMGET — stub those parts")
    if chunk.has_runtime_generated:flags.append("CALL EXECUTE — return NotImplementedError stub")
    if chunk.is_complex_proc:      flags.append(f"Complex PROC {chunk.proc_name} — careful numerical equivalence")
    if flags:
        lines.append("Special handling required:")
        for f in flags:
            lines.append(f"  • {f}")
        lines.append("")

    lines.append("Return ONLY a single Python function (no imports). Start with 'def '.")
    if chunk.output_datasets:
        lines.append(f"The function must return a pd.DataFrame representing: {', '.join(chunk.output_datasets)}")
    return "\n".join(lines)


# ── Syntax validation ──────────────────────────────────────────────────────

def _validate_python_syntax(code: str) -> tuple[bool, str]:
    try:
        ast.parse(code)
        return True, ""
    except SyntaxError as e:
        return False, str(e)


def _extract_function(raw: str) -> str:
    code = re.sub(r'```python\s*', '', raw)
    code = re.sub(r'```\s*', '', code).strip()
    m = re.search(r'^def\s+\w+', code, re.MULTILINE)
    if m:
        code = code[m.start():]
    return code.strip()


# ── Stub builder ───────────────────────────────────────────────────────────

def _build_stub(chunk: Chunk, reason: str) -> str:
    func_name = re.sub(r'[^a-z0-9_]', '_', chunk.chunk_id.lower().replace("::", "_"))
    if not func_name or func_name[0].isdigit():
        func_name = "fn_" + func_name
    params = "\n".join(
        f"    {re.sub('[^a-z0-9_]', '', ds.split('.')[-1].lower())}: pd.DataFrame,"
        for ds in chunk.input_datasets[:4]
    ) or "    *args"
    return textwrap.dedent(f"""
        def {func_name}(
        {params}
        ) -> pd.DataFrame:
            \"\"\"
            STUB — REQUIRES MANUAL IMPLEMENTATION
            Chunk: {chunk.chunk_id}
            Kind:  {chunk.kind.value}
            Source: {chunk.file_name} lines {chunk.start_line}-{chunk.end_line}
            Reason: {reason}
            \"\"\"
            raise NotImplementedError(
                "REQUIRES_MANUAL_IMPLEMENTATION: {reason[:100]}"
            )
    """).strip() + "\n"


# ── Provider call functions ────────────────────────────────────────────────

def retry_with_backoff(retries=3, backoff_in_seconds=10):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            x = 0
            while True:
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    err_msg = str(e).lower()
                    if "429" in err_msg or "resource_exhausted" in err_msg or "rate limit" in err_msg or "too many requests" in err_msg:
                        if x == retries:
                            raise
                        sleep_time = backoff_in_seconds * (2 ** x)
                        time.sleep(sleep_time)
                        x += 1
                    else:
                        raise
        return wrapper
    return decorator

@retry_with_backoff(retries=3, backoff_in_seconds=10)
def _call_claude(api_key: str, model_id: str,
                 system_prompt: str, user_prompt: str) -> tuple[str, int, int]:
    """Returns (raw_response_text, prompt_tokens, response_tokens)."""
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model=model_id,
            max_tokens=2048,
            temperature=0.1,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
        text = resp.content[0].text if resp.content else ""
        pt   = resp.usage.input_tokens if resp.usage else 0
        rt   = resp.usage.output_tokens if resp.usage else 0
        return text, pt, rt

    except ImportError:
        # No Anthropic SDK — use REST
        return _call_claude_rest(api_key, model_id, system_prompt, user_prompt)


@retry_with_backoff(retries=3, backoff_in_seconds=10)
def _call_claude_rest(api_key: str, model_id: str,
                      system_prompt: str, user_prompt: str) -> tuple[str, int, int]:
    import urllib.request, json
    body = json.dumps({
        "model": model_id,
        "max_tokens": 2048,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body, method="POST",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    text = data.get("content", [{}])[0].get("text", "")
    usage = data.get("usage", {})
    return text, usage.get("input_tokens", 0), usage.get("output_tokens", 0)


@retry_with_backoff(retries=3, backoff_in_seconds=10)
def _call_gemini(api_key: str, model_id: str,
                 system_prompt: str, user_prompt: str) -> tuple[str, int, int]:
    """
    Call Gemini for code generation. Tries the new google-genai SDK first,
    falls back to the old google-generativeai SDK.
    """
    combined_prompt = f"{system_prompt}\n\n{user_prompt}"

    # ── New SDK (google-genai) ────────────────────────────────────────────
    try:
        from google import genai as new_genai
        from google.genai import types as genai_types
        client = new_genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_id,
            contents=combined_prompt,
        )
        raw_text = response.text or "" if hasattr(response, "text") else ""
        usage = getattr(response, "usage_metadata", None)
        pt = getattr(usage, "prompt_token_count",    0) if usage else 0
        rt = getattr(usage, "candidates_token_count", 0) if usage else 0
        return raw_text, pt, rt
    except ImportError:
        pass  # fall through to old SDK

    # ── Old SDK (google-generativeai) fallback ────────────────────────────
    import google.generativeai as genai_old
    import google.generativeai.types as genai_old_types
    genai_old.configure(api_key=api_key)
    model = genai_old.GenerativeModel(
        model_name=model_id,
        system_instruction=system_prompt,
        generation_config=genai_old_types.GenerationConfig(
            temperature=0.1,
            max_output_tokens=2048,
            top_p=0.9,
        ),
    )
    response = model.generate_content(user_prompt)
    raw_text = response.text or ""
    usage = getattr(response, "usage_metadata", None)
    pt = getattr(usage, "prompt_token_count",    0) if usage else 0
    rt = getattr(usage, "candidates_token_count", 0) if usage else 0
    return raw_text, pt, rt


# ── Main converter ─────────────────────────────────────────────────────────

def convert_with_llm(
    chunk: Chunk,
    ctx: SharedContext,
    llm_config=None,    # Optional[LLMConfig] — avoids circular import at type-check time
) -> LLMResult:
    """
    Convert a chunk using the configured LLM provider.

    Parameters
    ----------
    chunk      : the Chunk to convert
    ctx        : SharedContext with global vars, schemas, macros
    llm_config : LLMConfig from the sidebar (if None, falls back to
                 GEMINI_API_KEY env var for backwards compatibility)
    """
    system_prompt = _build_system_prompt()
    user_prompt   = _build_user_prompt(chunk, ctx)

    # ── Resolve provider and key from config or environment ──────────────
    from phase5.llm_config import PROVIDER_CLAUDE, PROVIDER_GEMINI, LLMConfig

    if llm_config is None:
        # Backwards-compatible: check both environment variables
        gemini_key  = os.environ.get("GEMINI_API_KEY", "")
        claude_key  = os.environ.get("ANTHROPIC_API_KEY", "")
        if claude_key:
            cfg = LLMConfig(provider=PROVIDER_CLAUDE,
                            model_id="claude-sonnet-4-6",
                            api_key=claude_key)
        elif gemini_key:
            cfg = LLMConfig(provider=PROVIDER_GEMINI,
                            model_id="gemini-2.0-flash",
                            api_key=gemini_key)
        else:
            stub = _build_stub(chunk, "No API key configured (set GEMINI_API_KEY or ANTHROPIC_API_KEY)")
            return LLMResult(
                success=False, python_source=stub,
                model_used="none", provider_used="none",
                fallback_to_stub=True, syntax_valid=True,
                notes=["No LLM API key found. Configure in the sidebar or set env var."],
            )
    else:
        cfg = llm_config

    if not cfg.is_ready():
        stub = _build_stub(chunk, "LLM not configured — set provider, model and API key in sidebar")
        return LLMResult(
            success=False, python_source=stub,
            model_used=cfg.model_id, provider_used=cfg.provider,
            fallback_to_stub=True, syntax_valid=True,
            notes=["LLM not ready — configure in the sidebar."],
        )

    # Apply key to environment for SDK auto-detection
    cfg.apply_to_env()

    # ── Call the chosen provider ──────────────────────────────────────────
    try:
        if cfg.provider == PROVIDER_CLAUDE:
            raw_text, pt, rt = _call_claude(cfg.api_key, cfg.model_id,
                                             system_prompt, user_prompt)
        else:
            raw_text, pt, rt = _call_gemini(cfg.api_key, cfg.model_id,
                                             system_prompt, user_prompt)

        code     = _extract_function(raw_text)
        is_valid, err = _validate_python_syntax(code)

        if not is_valid or not code.strip().startswith("def "):
            stub = _build_stub(chunk, f"LLM output failed syntax validation: {err[:80]}")
            return LLMResult(
                success=False, python_source=stub,
                model_used=cfg.model_id, provider_used=cfg.provider,
                prompt_tokens=pt, response_tokens=rt,
                fallback_to_stub=True, syntax_valid=True,
                raw_response=raw_text[:500],
                notes=[f"Syntax error: {err}", "Stub inserted instead"],
            )

        return LLMResult(
            success=True, python_source=code,
            model_used=cfg.model_id, provider_used=cfg.provider,
            prompt_tokens=pt, response_tokens=rt,
            syntax_valid=True, fallback_to_stub=False,
            notes=[f"LLM_GENERATED via {cfg.provider} {cfg.model_id} — requires human review"],
            raw_response=raw_text[:200],
        )

    except ImportError as e:
        pkg = "anthropic" if cfg.provider == PROVIDER_CLAUDE else "google-generativeai"
        stub = _build_stub(chunk, f"{pkg} package not installed")
        return LLMResult(
            success=False, python_source=stub,
            model_used=cfg.model_id, provider_used=cfg.provider,
            fallback_to_stub=True, syntax_valid=True,
            notes=[f"Run: pip install {pkg}"],
        )

    except Exception as exc:
        stub = _build_stub(chunk, f"LLM API error: {type(exc).__name__}: {str(exc)[:80]}")
        return LLMResult(
            success=False, python_source=stub,
            model_used=cfg.model_id, provider_used=cfg.provider,
            fallback_to_stub=True, syntax_valid=True,
            notes=[f"LLM error: {exc}", "Stub generated as fallback"],
        )
