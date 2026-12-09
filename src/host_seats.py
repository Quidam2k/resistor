"""Child process that borrows the host app's subscription seats (#7704).

Run with the host's python, never imported by this project:

    python host_seats.py <host_root> weekly            -> {"pct": 96}
    python host_seats.py <host_root> gemini <model> <timeout_s> < prompt
                                                       -> {"ok": true, "text": "..."}

The Gemini seat is an agent with tools, and the prompt carries fetched web
text, so every tool is denied twice: a workspace PreToolUse hook (blocks all
tools) and a per-session permission deny list. A reply from a run in which any
tool step completed is thrown away.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

DENY_ACTIONS = ("read_file", "write_file", "read_url", "execute_url",
                "download_url", "command", "mcp")


def deny_settings() -> str:
    return json.dumps({"permissions": {"deny": [f"{a}(*)" for a in DENY_ACTIONS]}})


def write_deny_hook(cwd: Path) -> None:
    """Block every tool in this workspace. Raises if the hook cannot be set up."""
    agents = cwd / ".agents"
    agents.mkdir()
    answer = agents / "deny.json"
    if " " in str(answer):
        raise OSError("temp path has a space; the deny hook command would break")
    answer.write_text(json.dumps({"decision": "deny", "reason": "text-only review"}),
                      encoding="utf-8")
    hook = {"type": "command", "command": f"cmd /c type {answer}", "timeout": 10}
    (agents / "hooks.json").write_text(
        json.dumps({"deny-all": {"PreToolUse": [{"matcher": ".*", "hooks": [hook]}]}}),
        encoding="utf-8")


def check_host_gate(command: list, cwd: Path) -> None:
    """Raise unless the host's agy call carries BOTH denials: the --settings deny list
    (with every action in DENY_ACTIONS) and a workspace deny-all hook in cwd."""
    try:
        deny = set(json.loads(command[command.index("--settings") + 1])["permissions"]["deny"])
        hook = json.loads((cwd / ".agents" / "hooks.json").read_text(encoding="utf-8"))
        matchers = [h.get("matcher") for v in hook.values() for h in v.get("PreToolUse", [])]
    except (ValueError, IndexError, KeyError, TypeError, AttributeError, OSError) as exc:
        raise OSError(f"host agy call is not tool-gated: {type(exc).__name__}") from exc
    if not {f"{a}(*)" for a in DENY_ACTIONS} <= deny or ".*" not in matchers:
        raise OSError("host agy call is not fully tool-gated; refusing to run")


def tools_that_ran(stdout: str) -> list[str]:
    """Names of tool or subagent steps that completed, from agy's event stream."""
    ran = []
    for line in stdout.splitlines():
        try:
            step = json.loads(line).get("step_update") or {}
        except (ValueError, AttributeError):
            continue
        if step.get("step_type") not in (None, "user_input", "agent_response") and step.get("state") == "DONE":
            ran.append(str(step.get("tool_name") or step.get("step_type")))
    return ran


def gemini(model: str, prompt: str, timeout_s: float) -> dict:
    import karen_quota
    from karen_bucket_probe import agy_generate
    from win_spawn import run_windowless

    quota = karen_quota.read_quota() or {}
    spent = [m for m in (quota.get("models_exhausted") or {}) if m.startswith("gemini")]
    if spent or (quota.get("pools_exhausted") or {}).get("gemini"):
        return {"ok": False, "error": "skipped: Google plan Gemini quota is used up (Karen's seat comes first)"}
    seen = {}

    def runner(command, **kw):
        check_host_gate(command, Path(kw["cwd"]))  # Pantheon #16787 owns the gate now; refuse a host that didn't set it
        done = run_windowless(command, **kw)
        seen["stdout"] = done.stdout or ""
        return done

    out = agy_generate(prompt, model, runner=runner, timeout_s=timeout_s)
    if "tools_ran" not in out:
        return {"ok": False, "error": "host agy_generate has no tool gate (#16787); refusing the reply"}
    ran = list(out["tools_ran"]) or tools_that_ran(seen.get("stdout", ""))
    if ran:
        return {"ok": False, "error": f"reply thrown away: a tool ran ({', '.join(ran)})"}
    if not out["ok"]:
        return {"ok": False, "error": out["reason"]}
    return {"ok": True, "text": out["text"]}


def weekly() -> dict:
    import resource_status

    claude = ((resource_status.gather_raw_sources() or {}).get("rate_limit") or {}).get("claude") or {}
    return {"pct": (claude.get("seven_day") or {}).get("used_pct")}


def main(argv: list[str]) -> int:
    sys.path.pop(0)  # this project's src/ would shadow the host's modules (db, config)
    host = Path(argv[0])
    sys.path[:0] = [str(host / "scripts"), str(host / "src")]
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    try:
        if argv[1] == "weekly":
            result = weekly()
        else:
            result = gemini(argv[2], sys.stdin.read(), float(argv[3]))
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
