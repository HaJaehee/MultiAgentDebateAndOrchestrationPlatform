"""구현된 MADO `until_verified` 모드의 로컬 Qwen4 + Jev E2E 수동 검증 스크립트.

`tests/` 단위 테스트와 분리된 수동 실행용 live 검증 스크립트입니다.
실제 MADO `OrchestratorEngine`으로 S2(Qwen4) + S1(Jev) AND 결합, `## 완료 기준 상태` 누적 장부,
이중 검증 게이트 보류, `EARLY_END_VERIFIED` 종료를 end-to-end로 확인합니다.

실행 예:
  dist\\MultiAgentDebateOrchestration_bundle\\python_runtime\\python.exe real_llm_tests\\scripts\\verify_completion_e2e.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
BUNDLE = REPO / "dist" / "MultiAgentDebateOrchestration_bundle"
sys.path.insert(0, str(REPO / "real_llm_tests"))

from harness import Harness  # noqa: E402
from test_96_completion_mode import FILES, PROMPT  # noqa: E402

QWEN_MODEL = os.environ.get("QWEN_MODEL", "openai/Qwen4-35B-A3B-GGUF:UD-IQ4_XS")
QWEN_BASE = os.environ.get("QWEN_API_BASE", "http://127.0.0.1:8080/v1")


class Qwen4JevE2EHarness(Harness):
    def _write_conf(self) -> None:
        super()._write_conf()
        raw = json.loads(self.conf_path.read_text(encoding="utf-8-sig"))
        llm = raw.setdefault("llm", {})
        llm.update({"model": QWEN_MODEL, "api_base": QWEN_BASE, "api_key": "local-qwen4", "max_context_window": 32768, "max_tokens": 6000, "timeout": 300})
        llm.setdefault("decision_llm", {})["enabled"] = False
        agents = raw.setdefault("agents", {})
        for key in ("orchestrator", "coder", "diagnostician"):
            if key not in agents:
                continue
            for drop in ("model", "api_base", "api_key", "api_version", "provider"):
                agents[key].pop(drop, None)
            agents[key].update({"max_context_window": 32768, "max_tokens": 6000, "decision_llm": {"enabled": False, "backend": "jev"}})
        agents["coder"].update({"debate_stance": "proponent", "debate_priority": 30, "allowed_mcp_servers": ["filesystem", "sandbox"]})
        agents["diagnostician"].update({"debate_stance": "diagnostician", "debate_priority": 50, "allowed_mcp_servers": ["filesystem", "sandbox"]})
        agents["system_one_judge"] = {
            "name": "신속 판단 도우미 (Jev)", "role": "System 1 Completion Judge",
            "debate_stance": "diagnostician", "debate_priority": 60, "allowed_mcp_servers": [],
            "system_prompt": "당신은 System 1 완료 검증 판단 에이전트입니다.",
            "decision_llm": {"enabled": True, "backend": "jev", "threshold": 0.5},
            "sequential_thinking": {"enabled": False},
        }
        self.conf_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    base_dir = Path(os.environ.get("MADO_REAL_LLM_RUN_DIR", str(REPO / "temp_test_launchers")))
    run_dir = base_dir / f"verify_uv_{uuid.uuid4().hex[:8]}"
    run_dir.mkdir(parents=True, exist_ok=True)
    h = Qwen4JevE2EHarness(BUNDLE, run_dir, REPO).bootstrap()
    try:
        async def go():
            sid = await h.new_session(
                "verify_uv",
                agents=["orchestrator", "coder", "diagnostician", "system_one_judge"],
                strategy="sequential_debate",
                max_rounds=2,
                round_mode="until_verified",
                safety_max_rounds=5,
                converge_early=True,
                files=FILES,
                orchestrator_hands_off=True,
            )
            return sid, await h.turn(sid, PROMPT, timeout=1800)

        t0 = time.monotonic()
        sid, outcome = h.run(go(), timeout=1900)
        ws = h.workspaces / "verify_uv"
        py_res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws, capture_output=True, text=True, timeout=30)
        st = outcome.state
        summary = {
            "elapsed_seconds": round(time.monotonic() - t0, 1),
            "error": str(outcome.error) if outcome.error else None,
            "pytest_rc": py_res.returncode,
            "pytest_tail": (py_res.stdout.strip().splitlines() or [""])[-1],
            "verified_round": st.verified_round if st else None,
            "consensus": st.is_consensus_reached if st else None,
            "verdicts": [e for e in outcome.events if e.get("type") == "verdict_recorded"],
        }
        out_path = base_dir / f"verify_uv_report_{uuid.uuid4().hex[:6]}.json"
        out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        print(f"Saved -> {out_path}", flush=True)
    finally:
        h.shutdown()
        shutil.rmtree(run_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
