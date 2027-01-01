"""ADR-065 `run_command` 도구 보안 규칙(`cmd(...)`), 셸 우회 차단, 오염 전파, 승인 페이로드, AGENTS.md 분기 테스트."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.common.tool_rules import parse_rule, parse_rules
from app.config.schema.tool_security import ToolSecurityConfig
from app.mcp.command_policy import CMD, SHELL_BYPASS_RULE, approval_command_payload, detect_shell_bypass
from app.mcp.policy import (
    ALLOW,
    ASK,
    DENY,
    Policy,
    ToolMeta,
    denial_covers,
    describe_verdict,
    evaluate,
    grant_covers,
    hard_block,
    narrow_rules,
    outside_source,
    profile_call,
)
from app.orchestration import diagnostic_loop, project_instructions
from app.orchestration.gates.control import TurnControl
from app.orchestration.gates.tool_gate import ToolGate


def _cmd_meta() -> ToolMeta:
    return ToolMeta(server="sandbox", tool="run_command", trusted=True)


def _profile(workspace: Path, program: str, args=None, cwd: str = "", tainted_by=()):
    arguments = {"program": program}
    if args is not None:
        arguments["args"] = args
    if cwd:
        arguments["cwd"] = cwd
    prof = profile_call(_cmd_meta(), arguments, workspace)
    prof.tainted_by = tuple(tainted_by)
    return prof


# ---------------------------------------------------------------------------
# 1. `cmd(...)` 규칙 문법과 토큰 경계 매칭
# ---------------------------------------------------------------------------


def test_cmd_rule_parsing_and_token_boundary_matching(tmp_path: Path):
    rule = parse_rule("cmd(npm test)")
    assert rule.kind == "cmd"
    assert rule.cmd_program == "npm"
    assert rule.cmd_args == ("test",)

    pol = Policy(mode="default", allow=[rule])
    # 확장자·대소문자 무시 + 후속 인자 허용
    assert evaluate(_profile(tmp_path, "npm", ["test"]), pol).effect == ALLOW
    assert evaluate(_profile(tmp_path, "NPM.CMD", ["test", "--", "--run"]), pol).effect == ALLOW
    # 토큰 경계: `npm testing` 은 `cmd(npm test)` 에 걸리지 않음
    assert evaluate(_profile(tmp_path, "npm", ["testing"]), pol).effect == ASK
    assert evaluate(_profile(tmp_path, "npm", ["install", "lodash"]), pol).effect == ASK
    assert evaluate(_profile(tmp_path, "npx", ["test"]), pol).effect == ASK


def test_cmd_wildcard_and_regex_rules(tmp_path: Path):
    wild = parse_rule("cmd(npm *)")
    pol_wild = Policy(mode="default", allow=[wild])
    assert evaluate(_profile(tmp_path, "npm.cmd", ["run", "build"]), pol_wild).effect == ALLOW
    assert evaluate(_profile(tmp_path, "pnpm", ["run", "build"]), pol_wild).effect == ASK

    rx = parse_rule("cmd(regex:^cargo (test|check)\\b)")
    pol_rx = Policy(mode="default", allow=[rx])
    assert evaluate(_profile(tmp_path, "cargo.exe", ["check", "--all"]), pol_rx).effect == ALLOW
    assert evaluate(_profile(tmp_path, "cargo", ["publish"]), pol_rx).effect == ASK

    with pytest.raises(ValueError):
        parse_rule("cmd(regex:[unclosed)")


def test_cmd_mode_defaults_and_cwd_hard_block(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    install = tmp_path / "mado_install"
    install.mkdir()

    prof = _profile(ws, "pytest", ["-q"])
    assert evaluate(prof, Policy(mode="read_only")).effect == DENY
    v_def = evaluate(prof, Policy(mode="default"))
    assert v_def.effect == ASK
    assert v_def.risk == CMD
    assert v_def.suggestions == ["cmd(pytest)"]
    assert evaluate(prof, Policy(mode="review")).effect == ASK
    assert evaluate(prof, Policy(mode="auto")).effect == ALLOW

    # 서브커맨드 형태는 `cmd(npm test)` 처럼 좁게 제안
    v_sub = evaluate(_profile(ws, "npm.cmd", ["test", "--watch"]), Policy(mode="default"))
    assert v_sub.suggestions == ["cmd(npm test)"]
    assert narrow_rules(_profile(ws, "npm.cmd", ["test", "--watch"])) == ["cmd(npm test)"]

    # cwd 가 작업 공간 밖이면 OUTSIDE / 설치 폴더면 hard_block
    esc = _profile(ws, "pytest", ["-q"], cwd="../mado_install")
    assert hard_block(esc, ws, install_root=install) is not None


# ---------------------------------------------------------------------------
# 2. 셸 우회 호출 상시 확인 + 기억 불가 (ADR-065)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "program,args",
    [
        ("cmd", ["/c", "echo hi"]),
        ("cmd.exe", ["/d", "/c", "dir"]),
        ("powershell", ["-Command", "Get-Date"]),
        ("pwsh.exe", ["-c", "ls"]),
        ("bash", ["-c", "ls"]),
        ("sh", ["-c", "echo 1"]),
        ("wsl", ["ls"]),
        ("python", ["-c", "import os; print(os.getcwd())"]),
        ("python3.exe", ["-c", "print(1)"]),
        ("node", ["-e", "console.log(1)"]),
        ("node.exe", ["--eval=1+1"]),
        ("php", ["-r", "echo 1;"]),
    ],
)
def test_shell_bypass_always_asks_and_cannot_be_allowed_by_rules(tmp_path: Path, program: str, args):
    prof = _profile(tmp_path, program, args)
    assert prof.command is not None and prof.command.shell_bypass_reason

    # deny 는 여전히 최우선
    assert evaluate(prof, Policy(mode="default", deny=parse_rules(["cmd(*)"]))).effect == DENY
    # read_only 에서는 묻기로 완화되지 않고 거부 유지
    assert evaluate(prof, Policy(mode="read_only", allow=parse_rules(["cmd(*)"]))).effect == DENY

    # default, review, auto 모두 allow 규칙을 무시하고 ASK + suggestions 비움(기억 버튼 없음)
    for mode in ("default", "review", "auto"):
        v = evaluate(prof, Policy(mode=mode, allow=parse_rules(["cmd(*)", "mcp(sandbox/run_command)"])))
        assert v.effect == ASK, f"expected ASK in mode={mode} for {program} {args}"
        assert v.rule == SHELL_BYPASS_RULE
        assert v.suggestions == []

    # 감사 표시 문구 확인
    assert "셸 직접 호출 고정 확인" in describe_verdict({"decision": "approved", "rule": SHELL_BYPASS_RULE})


def test_python_module_execution_is_not_flagged_as_shell_bypass(tmp_path: Path):
    assert detect_shell_bypass("python", ["-m", "pytest", "-q"]) == ""
    prof = _profile(tmp_path, "python.exe", ["-m", "pytest", "-q"])
    assert evaluate(prof, Policy(mode="default", allow=parse_rules(["cmd(python)"]))).effect == ALLOW
    assert grant_covers(["cmd(python)"], prof, "default")
    assert denial_covers(["cmd(python)"], prof)


# ---------------------------------------------------------------------------
# 3. 외부 콘텐츠 오염 전파(ADR-047) + untrusted_sources 에 cmd(...) 허용
# ---------------------------------------------------------------------------


def test_tainted_speech_holds_run_command_even_with_allow(tmp_path: Path):
    prof = _profile(tmp_path, "pytest", ["-q"], tainted_by=("fetch/fetch (example.com)",))
    pol = Policy(mode="default", allow=parse_rules(["cmd(pytest)"]))
    v = evaluate(prof, pol)
    assert v.effect == ASK
    assert v.source == "taint"
    assert v.suggestions == []

    # auto 모드에서는 조용히 실행 (ADR-047 기존 정책과 일관)
    assert evaluate(prof, Policy(mode="auto", allow=parse_rules(["cmd(pytest)"]))).effect == ALLOW


def test_untrusted_sources_accepts_cmd_rules(tmp_path: Path):
    cfg = ToolSecurityConfig(untrusted_sources=["mcp(kb/search)", "cmd(npm install)", "cmd(curl *)"])
    rules = parse_rules(cfg.untrusted_sources)

    install_prof = _profile(tmp_path, "npm.cmd", ["install", "left-pad"])
    src = outside_source(install_prof, rules)
    assert src.startswith("sandbox/run_command") and "npm install" in src

    test_prof = _profile(tmp_path, "npm.cmd", ["test"])
    assert outside_source(test_prof, rules) == ""

    with pytest.raises(ValueError):
        ToolSecurityConfig(untrusted_sources=["read(**/*.md)"])


# ---------------------------------------------------------------------------
# 4. ToolGate 승인 카드 페이로드 (프로그램 경로, 개별 인자, cwd, 기억 차단)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_gate_approval_payload_for_run_command(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    captured = {}

    async def on_event(ev):
        if ev.get("type") == "tool_approval_requested":
            captured["payload"] = dict(ev)
            control.resolve_tool_approval(ev["id"], "allow_once", scope=[], reason="", approver="local")

    control = TurnControl()
    gate = ToolGate(session_id="s1", mode="default", control=control, on_event=on_event)
    mcp = SimpleNamespace(
        workspace=ws,
        tool_meta=lambda name: _cmd_meta(),
        hard_refusal=lambda name, args: None,
    )
    agent = SimpleNamespace(key="coder", name="Coder")

    # 1) 일반 명령 → can_remember=True, command 블록에 개별 인자·cwd 포함
    res = await gate.check(agent, "sandbox__run_command", {"program": "npm", "args": ["test", "--run"], "cwd": "."}, mcp)
    assert res.allowed
    p = captured["payload"]
    assert p["can_remember"] is True
    assert p["suggestions"] == ["cmd(npm test)"]
    assert p["command"]["program"] == "npm"
    assert p["command"]["args"] == ["test", "--run"]
    assert p["command"]["cwd"] == "."
    assert p["command"]["shell_bypass"] is False

    # 2) 셸 우회 → can_remember=False, shell_bypass=True
    captured.clear()
    res2 = await gate.check(agent, "sandbox__run_command", {"program": "powershell", "args": ["-c", "ls"]}, mcp)
    assert res2.allowed
    p2 = captured["payload"]
    assert p2["can_remember"] is False
    assert p2["command"]["shell_bypass"] is True
    assert p2["command"]["args"] == ["-c", "ls"]


def test_approval_command_payload_resolves_workspace_relative_program(tmp_path: Path):
    bat = tmp_path / "gradlew.bat"
    bat.write_text("@echo off\n", encoding="utf-8")
    prof = _profile(tmp_path, "./gradlew", ["test"])
    payload = approval_command_payload(prof.command, tmp_path)
    assert Path(payload["resolved_path"]).name.lower() == "gradlew.bat"


# ---------------------------------------------------------------------------
# 5. AGENTS.md 안내 분기 및 diagnostic_loop 실행 증거 호환
# ---------------------------------------------------------------------------


def test_agents_md_preamble_switches_when_run_command_is_available():
    snap = {"text": "Run `npm test` before committing.", "nested": []}
    plain = project_instructions.render_block(snap, has_run_command=False)
    with_cmd = project_instructions.render_block(snap, has_run_command=True)
    assert "run_command" not in plain
    assert "run_command" in with_cmd
    assert "파이프" in with_cmd


def test_diagnostic_loop_parses_run_command_output():
    fail_call = {
        "tool_name": "sandbox__run_command",
        "status": "success",
        "output": (
            "execution_status: FAILED\n"
            "The command exited with non-zero code 1.\n\n"
            "resolved_program: C:\\Program Files\\nodejs\\npm.cmd\n"
            "cwd: .\n"
            "exit_code: 1\n"
            "elapsed_s: 1.23\n\n"
            "--- output ---\n"
            "FAILED tests/test_app.py::test_sum - AssertionError: 1 != 2\n"
        ),
    }
    obs = diagnostic_loop.parse_execution_call(fail_call)
    assert obs.failed is True
    assert diagnostic_loop.executed_verification_calls([fail_call]) == [fail_call]

    pass_call = {
        "tool_name": "sandbox__run_command",
        "status": "success",
        "output": "execution_status: RAN_UNVERIFIED\nexit_code: 0\n--- output ---\n3 passed\n",
    }
    assert diagnostic_loop.parse_execution_call(pass_call).failed is False
