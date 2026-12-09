"""Reviewers paid for by subscription: Claude plan and Google plan (#7704).

Neither path can bill an API key or API credit.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from src.config import local_setting

HOST = Path(local_setting("host_root", "PANTHEON_ROOT", "host-app"))
SEATS = Path(__file__).with_name("host_seats.py")
CLAUDE_STOP_PCT = 98  # the host's own weekly spawn line
GEMINI_MODEL = "gemini-4-neon-high"
CLAUDE_SYSTEM = ("You check the factual claims in a letter against the supplied sources. "
                 "Answer exactly in the format the user message asks for.")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _host_python() -> str:
    exe = HOST / ".venv-omnivoice" / "Scripts" / "python.exe"
    return str(exe) if exe.is_file() else sys.executable


def _run(args: list[str], timeout: float, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run([_host_python(), *args], input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=NO_WINDOW)


def _seat(args: list[str], timeout: float, stdin: str = "") -> dict:
    """Run host_seats.py and return its JSON answer; never raises."""
    try:
        proc = _run([str(SEATS), str(HOST), *args], timeout, stdin)
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@functools.lru_cache(maxsize=None)
def weekly_pct() -> float | None:
    """Claude weekly use in percent, or None when it cannot be read."""
    pct = _seat(["weekly"], 90).get("pct")
    return pct if isinstance(pct, (int, float)) else None


def _judge_module():
    path = HOST / "src" / "claude_cli_judge.py"
    spec = importlib.util.spec_from_file_location("host_claude_cli_judge", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def claude(model: str, prompt: str, system: str = CLAUDE_SYSTEM, timeout: float = 420) -> tuple[bool, str]:
    """One tool-less `claude -p` call on the plan. Returns (ok, text or reason)."""
    pct = weekly_pct()
    if pct is not None and pct >= CLAUDE_STOP_PCT:
        return False, f"weekly Claude use is {pct:g}%, at or over the {CLAUDE_STOP_PCT}% line"
    try:
        result = _judge_module().judge(system, prompt, model=model, timeout=timeout)
    except Exception as exc:
        return False, f"claude: {type(exc).__name__}: {exc}"
    if not result.get("ok"):
        return False, str(result.get("error") or "claude failed")
    return True, str(result.get("text") or "")


def audience_refusal(prompt_path: str) -> str | None:
    """Why this text may not leave for an outside service, or None. Fails closed."""
    try:
        proc = _run([str(HOST / "scripts" / "audience_check.py"), "openrouter", prompt_path], 200)
    except Exception as exc:
        return f"privacy gate could not run ({type(exc).__name__})"
    return None if proc.returncode == 0 else "refused by the privacy gate"


def gemini(prompt: str, prompt_path: str, model: str = GEMINI_MODEL, timeout: float = 300) -> tuple[bool, str]:
    """One text-only Gemini call on the Google plan. Returns (ok, text or reason)."""
    refusal = audience_refusal(prompt_path)
    if refusal:
        return False, refusal
    result = _seat(["gemini", model, str(timeout)], timeout + 90, prompt)
    if not result.get("ok"):
        return False, str(result.get("error") or "gemini failed")
    return True, str(result.get("text") or "")
