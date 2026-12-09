import json

from src import host_seats, plan_legs, rep_media


def test_claude_leg_refuses_over_the_weekly_line(monkeypatch):
    monkeypatch.setattr(plan_legs, "weekly_pct", lambda: 98)
    monkeypatch.setattr(plan_legs, "_judge_module", lambda: (_ for _ in ()).throw(AssertionError("called")))
    ok, reason = plan_legs.claude("claude-opus-5-5", "p")
    assert not ok and "98% line" in reason


def test_gemini_never_leaves_when_the_privacy_gate_refuses(monkeypatch):
    monkeypatch.setattr(plan_legs, "audience_refusal", lambda path: "refused by the privacy gate")
    monkeypatch.setattr(plan_legs, "_seat", lambda *a, **k: (_ for _ in ()).throw(AssertionError("sent")))
    assert plan_legs.gemini("p", "x") == (False, "refused by the privacy gate")


def test_privacy_gate_fails_closed(monkeypatch):
    monkeypatch.setattr(plan_legs, "_run", lambda *a, **k: (_ for _ in ()).throw(OSError("gone")))
    assert plan_legs.audience_refusal("x").startswith("privacy gate could not run")


def test_deny_hook_blocks_every_tool(tmp_path):
    if " " in str(tmp_path):
        return
    host_seats.write_deny_hook(tmp_path)
    hooks = json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert hooks["deny-all"]["PreToolUse"][0]["matcher"] == ".*"
    answer = json.loads((tmp_path / ".agents" / "deny.json").read_text(encoding="utf-8"))
    assert answer["decision"] == "deny"
    deny = json.loads(host_seats.deny_settings())["permissions"]["deny"]
    assert "mcp(*)" in deny and "command(*)" in deny


def test_completed_tool_step_is_noticed_and_a_denied_one_is_not():
    def step(kind, name, state):
        return json.dumps({"step_update": {"step_type": kind, "tool_name": name, "state": state}})

    stream = "\n".join([step("user_input", None, "DONE"), step("tool", "search_web", "ERROR"),
                        step("agent_response", None, "DONE"), step("subagent", "invoke_subagent", "DONE"),
                        "not json"])
    assert host_seats.tools_that_ran(stream) == ["invoke_subagent"]


def test_attribution_judge_uses_the_plan(monkeypatch):
    monkeypatch.setattr(rep_media.plan_legs, "claude", lambda *a, **k: (True, "YES."))
    monkeypatch.setattr(rep_media, "_credit_call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("paid")))
    assert rep_media.judge_attribution("q", "c", "Wyden") is True
    monkeypatch.setattr(rep_media.plan_legs, "claude", lambda *a, **k: (False, "over the line"))
    assert rep_media.judge_attribution("q", "c", "Wyden") is None


def test_host_gate_check_accepts_a_full_gate_and_refuses_a_partial_one(tmp_path):  # Pantheon #16787
    import pytest
    if " " in str(tmp_path):
        return
    host_seats.write_deny_hook(tmp_path)
    good = ["agy", "-p=", "--settings", host_seats.deny_settings()]
    host_seats.check_host_gate(good, tmp_path)
    with pytest.raises(OSError):  # an unrelated --settings value
        host_seats.check_host_gate(["agy", "--settings", json.dumps({"theme": "dark"})], tmp_path)
    with pytest.raises(OSError):  # the deny list but no hook in the workspace
        host_seats.check_host_gate(good, tmp_path / "empty")
