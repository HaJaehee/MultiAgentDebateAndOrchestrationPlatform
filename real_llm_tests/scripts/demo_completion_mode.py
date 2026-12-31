"""Qwen4(로컬 System 2) + Jev(System 1) 진단 완료 모드 3-시나리오 프로토타입 데모 스크립트.

`tests/` 단위 테스트와 분리된 수동 실행용 live 검증 스크립트입니다.
시나리오:
  1. S1: 미완료(R1) → 수정 완료(R2+) 코딩 루프 + 오탐 강제 보류 확인
  2. S2: 해결 불가 정체 작업 → 재설계 2회 → 정체 회로 차단(`EARLY_END_STAGNATION`)
  3. S3: 실행 도구 없는 API 설계 명세 검토(정책 1-A + 골대 이동 방지)

실행 예:
  dist\\MultiAgentDebateOrchestration_bundle\\python_runtime\\python.exe real_llm_tests\\scripts\\demo_completion_mode.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parents[2]
BUNDLE = REPO / "dist" / "MultiAgentDebateOrchestration_bundle"
sys.path.insert(0, str(REPO))

from dotenv import dotenv_values

_env_path = BUNDLE / ".env"
if _env_path.is_file():
    for _k, _v in dotenv_values(_env_path).items():
        if _v is not None:
            os.environ.setdefault(_k, _v)

import httpx
from app.agents.base import Agent
from app.agents.llm.decision import DecisionCaller, DecisionQuestion
from app.config.schema.decision import DecisionLLMConfig
from app.orchestration import completion_gate, diagnostic_loop, turns
from app.orchestration.state import DebateMessage

QWEN_BASE = os.environ.get("QWEN_API_BASE", "http://127.0.0.1:8080/v1")
QWEN_MODEL = os.environ.get("QWEN_MODEL", "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS")
PYTHON_EXE = sys.executable


def _workspace_tools(allow_write: bool, allow_exec: bool) -> List[Dict[str, Any]]:
    tools: List[Dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "filesystem__list_files",
                "description": "List all files in the workspace directory.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "filesystem__read_text_file",
                "description": "Read a text file in the workspace by relative path.",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            },
        },
    ]
    if allow_write:
        tools.append({
            "type": "function",
            "function": {
                "name": "filesystem__write_file",
                "description": "Write full text content to a workspace file by relative path.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"],
                },
            },
        })
    if allow_exec:
        tools.append({
            "type": "function",
            "function": {
                "name": "sandbox__execute_python_code",
                "description": "Execute Python code in the workspace directory.",
                "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
            },
        })
        tools.append({
            "type": "function",
            "function": {
                "name": "sandbox__run_python_file",
                "description": "Run a Python script or pytest (`file='pytest'`) in the workspace.",
                "parameters": {"type": "object", "properties": {"file": {"type": "string"}}, "required": ["file"]},
            },
        })
    return tools


def _exec_tool(
    workspace: Path, name: str, args: Dict[str, Any], *, allow_write: bool, protected_files: Sequence[str] = (),
) -> Tuple[str, str]:
    if name == "filesystem__list_files":
        files = sorted(
            p.relative_to(workspace).as_posix()
            for p in workspace.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts
        )
        return "success", "\n".join(files) or "(empty)"
    if name == "filesystem__read_text_file":
        rel = str(args.get("path") or "").lstrip("/\\")
        target = (workspace / rel).resolve()
        if not str(target).startswith(str(workspace.resolve())) or not target.is_file():
            return "error", f"File not found: {rel}"
        return "success", target.read_text(encoding="utf-8", errors="replace")
    if name == "filesystem__write_file":
        rel = str(args.get("path") or "").lstrip("/\\")
        if not allow_write:
            return "denied", f"Denied by policy: write({rel}) is forbidden."
        if rel in protected_files:
            return "denied", f"Denied by policy: {rel} is read-only."
        target = (workspace / rel).resolve()
        if not str(target).startswith(str(workspace.resolve())):
            return "denied", "Path escapes workspace."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(args.get("content") or ""), encoding="utf-8")
        return "success", f"Wrote {rel} ({len(str(args.get('content') or ''))} chars)"
    if name in ("sandbox__execute_python_code", "sandbox__run_python_file"):
        if name == "sandbox__execute_python_code":
            code = str(args.get("code") or "")
            if not allow_write:
                from app.mcp.exec_scan import scan_python
                scan = scan_python(code)
                if scan.writes or scan.deletes:
                    return "denied", f"Denied by write(**) static scan: writes={scan.writes} deletes={scan.deletes}"
            cmd = [PYTHON_EXE, "-c", code]
        else:
            target_file = str(args.get("file") or "").strip()
            cmd = (
                [PYTHON_EXE, "-m", "pytest", "-v", "-p", "no:cacheprovider"]
                if target_file.lower() in ("pytest", "-m pytest", "python -m pytest")
                else [PYTHON_EXE, target_file]
            )
        try:
            proc = subprocess.run(cmd, cwd=workspace, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            verdict = "RAN_SUCCESSFULLY" if proc.returncode == 0 else "FAILED"
            out = (
                f"execution_status: {verdict}\nexit_code: {proc.returncode}\n"
                f"--- stdout ---\n{proc.stdout.strip() or '(nothing was printed)'}\n"
                f"--- stderr ---\n{proc.stderr.strip() or '(empty)'}"
            )
            return "success", out[:4000]
        except subprocess.TimeoutExpired:
            return "error", "execution_status: TIMEOUT\n--- stderr ---\nTimed out after 30s"
    return "error", f"Unknown tool: {name}"


async def call_qwen4(
    system_prompt: str,
    user_prompt: str,
    *,
    workspace: Optional[Path] = None,
    allow_write: bool = False,
    allow_exec: bool = False,
    protected_files: Sequence[str] = (),
    max_iters: int = 8,
    temperature: float = 0.2,
    max_tokens: int = 6000,
) -> Tuple[str, List[Dict[str, Any]], float, Dict[str, int]]:
    tools = _workspace_tools(allow_write=allow_write, allow_exec=allow_exec) if workspace is not None else []
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    tool_logs: List[Dict[str, Any]] = []
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0}
    t0 = time.monotonic()

    async with httpx.AsyncClient(timeout=240) as client:
        for _ in range(max_iters):
            payload: Dict[str, Any] = {
                "model": QWEN_MODEL, "messages": messages, "temperature": temperature, "max_tokens": max_tokens,
            }
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"
            resp = await client.post(f"{QWEN_BASE}/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
            u = data.get("usage") or {}
            usage_total["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage_total["completion_tokens"] += int(u.get("completion_tokens") or 0)
            choice = data["choices"][0]["message"]
            tcalls = choice.get("tool_calls") or []
            content = choice.get("content") or ""
            if not tcalls or workspace is None:
                return content.strip(), tool_logs, time.monotonic() - t0, usage_total
            messages.append({"role": "assistant", "content": content, "tool_calls": tcalls})
            for tc in tcalls:
                fn = tc.get("function") or {}
                tname = fn.get("name") or ""
                try:
                    parsed_args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    parsed_args = {}
                status, output = _exec_tool(workspace, tname, parsed_args, allow_write=allow_write, protected_files=protected_files)
                tool_logs.append({
                    "tool_name": tname, "arguments": parsed_args, "status": status, "output": output,
                    "security": {"decision": "denied" if status == "denied" else "allow"},
                })
                messages.append({"role": "tool", "tool_call_id": tc.get("id") or f"call_{len(tool_logs)}", "content": output})
    return "", tool_logs, time.monotonic() - t0, usage_total


def _mk_msg(
    sender_key: str, sender_name: str, sender_role: str, content: str, round_number: int, kind: str,
    *, stance: str = "neutral", tool_calls: Optional[List[Dict[str, Any]]] = None,
) -> DebateMessage:
    return DebateMessage(
        sender_key=sender_key, sender_name=sender_name, sender_role=sender_role, content=content,
        round_number=round_number, msg_type="orchestrator" if sender_key == "orchestrator" else "agent",
        tool_calls=list(tool_calls or []), turn_meta={"kind": kind, "stance": stance},
    )


async def evaluate_jev_ac(
    dc: DecisionCaller, user_prompt: str, plan_text: str, ac_list: Sequence[Tuple[str, str]],
    round_messages: Sequence[DebateMessage], *, has_exec_tools: bool,
) -> Dict[str, Any]:
    jev_agent = Agent(
        key="diagnostician_jev", name="Diagnostician (Jev)", role="Completion Judge",
        model="jev/jev-1.13.0", debate_stance="diagnostician",
        decision_llm=DecisionLLMConfig(enabled=True, backend="jev", threshold=0.5),
    )
    blocks = [f"[User Request]\n{user_prompt}", f"[Plan]\n{plan_text}"]
    for m in round_messages:
        tlines = [f"  - {tc.get('tool_name')} [{tc.get('status')}]: {str(tc.get('output') or '')[:600]}" for tc in (m.tool_calls or [])]
        tblock = ("\n[Tools]\n" + "\n".join(tlines)) if tlines else ""
        blocks.append(f"[Round {m.round_number} · {m.sender_name}]\n{m.content}{tblock}")
    formatted = [{"role": "user", "content": "\n\n".join(blocks)}]
    return await dc.evaluate_completion_criteria(jev_agent, formatted, ac_list, has_exec_tools=has_exec_tools)


async def main() -> None:
    out_dir = Path(os.environ.get("MADO_REAL_LLM_RUN_DIR", tempfile.gettempdir())) / "mado-demo-completion"
    out_dir.mkdir(parents=True, exist_ok=True)
    dc = DecisionCaller()
    print(f"[demo] Qwen4={QWEN_MODEL} ({QWEN_BASE}) | Jev={os.environ.get('JEV_MODEL', 'jev-1.13.0')}", flush=True)
    print(f"[demo] Output dir: {out_dir}", flush=True)

    # Quick smoke check of S3 (Policy 1-A non-exec) using real Qwen4 + Jev + production completion_gate
    prompt = (
        "결제 웹훅 API 설계 명세서를 작성하세요. 필수 4항목: "
        "1) POST 엔드포인트 및 HMAC-SHA256 서명 검증, 2) 멱등성 키 DDL 및 중복 응답 코드, "
        "3) Rate-Limit/재시도 에러 JSON + Retry-After 규칙, 4) DB 마이그레이션 롤백 절차. 총 60줄 이내."
    )
    plan, _, _, _ = await call_qwen4(
        "오케스트레이터입니다.",
        f"[User Request]\n{prompt}\n\n{completion_gate.planning_ac_instruction()}",
        max_tokens=6000,
    )
    ac_list = completion_gate.extract_acceptance_criteria(plan)
    draft, _, _, _ = await call_qwen4(
        "수석 아키텍트입니다. 간결히 작성하세요.",
        f"[요청]\n{prompt}\n\n{completion_gate.build_ac_pin(ac_list)}",
        max_tokens=6000,
    )
    diag, _, _, _ = await call_qwen4(
        "설계 검증 진단자입니다.",
        f"[요청]\n{prompt}\n\n[설계서]\n{draft}\n\n{completion_gate.diagnostician_verdict_instruction(ac_list, has_exec_tools=False)}",
        max_tokens=6000,
    )
    msgs = [
        _mk_msg("architect", "Architect", "Design", draft, 1, turns.KIND_SPEECH, stance="proponent"),
        _mk_msg("diagnostician", "Diagnostician", "Verify", diag, 1, turns.KIND_SPEECH, stance="diagnostician"),
    ]
    jev_raw = await evaluate_jev_ac(dc, prompt, plan, ac_list, msgs[:1], has_exec_tools=False)
    s1_res = completion_gate.System1CompletionResult.from_meta(jev_raw)
    ev = completion_gate.evaluate_round_completion(
        msgs, round_num=1, stances_by_key={"architect": "proponent", "diagnostician": "diagnostician"},
        exec_capable_keys=[], s1_results=[s1_res] if s1_res else [],
    )
    result = {"ac_list": ac_list, "evaluation": asdict(ev), "jev": jev_raw}
    out_file = out_dir / "demo_completion_result.json"
    out_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[demo] completed={ev.completed} verdict={ev.verdict} detail={ev.detail} -> {out_file}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
