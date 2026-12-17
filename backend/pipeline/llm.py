"""LLM access layer — pluggable backends behind one call site.

Backend is chosen by QUOTEMIND_BACKEND, or auto-detected:

- "gemini"     : Google Gemini API (needs GEMINI_API_KEY).
- "claude-cli" : shells out to a locally authenticated Claude Code CLI
                 (`claude -p`, headless). No API key ever touches this
                 codebase — auth lives in the CLI. QUOTEMIND_CLAUDE_MODEL
                 pins the model (otherwise the CLI's default).
- "codex-cli"  : same idea via OpenAI Codex CLI (`codex exec`), model set
                 with QUOTEMIND_CODEX_MODEL (default gpt-5.5).
- "demo"       : replays the bundled demo cache, so reviewers can run the
                 full flow with zero setup.

Auto-detection: GEMINI_API_KEY set -> gemini, else demo (QUOTEMIND_DEMO=1
forces demo). The demo cache itself is a snapshot of a real pipeline run
through a live backend — regenerate it with scripts/regen_demo_cache.py —
so replayed outputs are genuine model output, not hand-written fixtures.

The rest of the pipeline never knows which backend it is on. This is the
model-agnostic abstraction argued for in docs/solution-design.md §3.2,
demonstrated rather than asserted.
"""

import json
import mimetypes
import os
import re
import subprocess
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_DIR = DATA_DIR / "demo_cache"
DEFAULT_RFQ = "2026-0847"
GEMINI_MODEL = os.getenv("QUOTEMIND_MODEL", "gemini-2.5-pro")


def backend() -> str:
    b = os.getenv("QUOTEMIND_BACKEND")
    if b:
        return b
    if os.getenv("QUOTEMIND_DEMO") == "1":
        return "demo"
    return "gemini" if os.getenv("GEMINI_API_KEY") else "demo"


CODEX_MODEL = os.getenv("QUOTEMIND_CODEX_MODEL", "gpt-5.5")
CLAUDE_MODEL = os.getenv("QUOTEMIND_CLAUDE_MODEL")   # optional: pin the CLI's model


def demo_ready(rfq_id: str) -> bool:
    d = CACHE_DIR / rfq_id
    return all((d / f"{s}.json").exists() for s in ("drawing", "bom", "process", "quote"))


def backend_label() -> str:
    return {
        "gemini": GEMINI_MODEL,
        "claude-cli": f"claude-cli · {CLAUDE_MODEL}" if CLAUDE_MODEL else "claude-cli",
        "codex-cli": f"codex · {CODEX_MODEL}",
    }.get(backend(), "demo")


def call_llm(stage: str, prompt: str, image_path: str | None = None,
             cache_key: str | None = None) -> dict:
    """Run one pipeline stage. Returns parsed JSON.

    `cache_key` is the RFQ id: the demo backend replays that RFQ's snapshot
    (data/demo_cache/<rfq id>/<stage>.json). Live backends ignore it.
    """
    b = backend()
    if b == "gemini":
        return _gemini_json(prompt, image_path)
    if b == "claude-cli":
        return _claude_cli_json(prompt, image_path)
    if b == "codex-cli":
        return _codex_cli_json(prompt, image_path)
    cached = CACHE_DIR / (cache_key or DEFAULT_RFQ) / f"{stage}.json"
    if not cached.exists():
        raise RuntimeError(
            f"Demo cache missing for RFQ '{cache_key or DEFAULT_RFQ}', stage '{stage}', "
            "and no live backend configured."
        )
    return json.loads(cached.read_text())


# --------------------------------------------------------------- backends --

def _gemini_json(prompt: str, image_path: str | None = None) -> dict:
    from google import genai
    from google.genai import types

    client = genai.Client()  # reads GEMINI_API_KEY from env
    contents: list = []
    if image_path:
        mime = mimetypes.guess_type(image_path)[0] or "image/png"
        contents.append(
            types.Part.from_bytes(data=Path(image_path).read_bytes(), mime_type=mime)
        )
    contents.append(prompt)
    resp = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    return json.loads(resp.text)


def _claude_cli_json(prompt: str, image_path: str | None = None) -> dict:
    full = prompt + "\n\nReturn ONLY the JSON object — no markdown fences, no commentary."
    cmd = ["claude", "-p", "--output-format", "text"]
    if CLAUDE_MODEL:
        cmd += ["--model", CLAUDE_MODEL]
    if image_path:
        full = (
            "First, use the Read tool to view the engineering drawing image at:\n"
            f"{Path(image_path).resolve()}\n\n"
        ) + full
        cmd += ["--allowedTools", "Read"]
    result = subprocess.run(
        cmd, input=full, capture_output=True, text=True, timeout=600
    )
    if result.returncode != 0:
        raise RuntimeError(f"claude-cli failed: {result.stderr[:500]}")
    return _extract_json(result.stdout)


def _codex_cli_json(prompt: str, image_path: str | None = None) -> dict:
    import tempfile

    full = prompt + "\n\nReturn ONLY the JSON object — no markdown fences, no commentary."
    with tempfile.NamedTemporaryFile(mode="r", suffix=".txt", delete=False) as tf:
        out_path = tf.name
    try:
        # NB: prompt goes directly after `exec` — the variadic -i flag would
        # otherwise swallow a trailing positional as another image path.
        cmd = [
            "codex", "exec", full, "-m", CODEX_MODEL, "--skip-git-repo-check",
            "-s", "read-only", "-o", out_path,
        ]
        if image_path:
            cmd += ["-i", str(Path(image_path).resolve())]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        last = Path(out_path).read_text().strip()
        if not last:
            raise RuntimeError(f"codex-cli produced no output: {result.stderr[:500]}")
        return _extract_json(last)
    finally:
        Path(out_path).unlink(missing_ok=True)


def _extract_json(text: str) -> dict:
    """Tolerant JSON extraction: strip fences, take outermost object."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"No JSON object in model output: {text[:200]!r}")
    return json.loads(text[start : end + 1])
