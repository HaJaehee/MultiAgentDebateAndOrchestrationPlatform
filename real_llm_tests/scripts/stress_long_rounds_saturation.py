"""장기 라운드(6라운드) · Qwen4 32k 컨텍스트 포화 및 압축 실측 스크립트.

`tests/` 단위 테스트와 분리된 수동 실행용 live 스트레스 테스트입니다.
실제 MADO `OrchestratorEngine` + `ConversationMemory` + `tool_compaction`(ADR-040) +
`filesystem`/`sandbox` MCP + 로컬 Qwen4(32k) + Jev(System 1)를 격리 폴더에서 실행합니다.

실행 예:
  dist\\MultiAgentDebateOrchestration_bundle\\python_runtime\\python.exe real_llm_tests\\scripts\\stress_long_rounds_saturation.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parents[2]
BUNDLE = REPO / "dist" / "MultiAgentDebateOrchestration_bundle"
sys.path.insert(0, str(REPO / "real_llm_tests"))

from harness import Harness  # noqa: E402

QWEN_MODEL = os.environ.get("QWEN_MODEL", "openai/Qwen4-35B-A3B-GGUF:UD-IQ4_XS")
QWEN_BASE = os.environ.get("QWEN_API_BASE", "http://127.0.0.1:8080/v1")


def _build_regression_log() -> str:
    sections = [
        "# Production Incident & Regression Reference Log (REGRESSION_LOG.md)\n",
        "각 모듈 수정 및 검증 시 관련 장애 티켓의 경계 조건이 재발하지 않는지 대조하세요.\n",
    ]
    incidents = [
        ("INC-2026-011", "catalog.py", "대소문자 혼용 SKU 중복 등록 및 빈 SKU 허용."),
        ("INC-2026-024", "pricing.py", "float 절사로 반올림 오차 발생, Decimal ROUND_HALF_UP 필수."),
        ("INC-2026-031", "pricing.py", "할인 전 subtotal 기준 세금 부과 결함."),
        ("INC-2026-044", "inventory.py", "다중 품목 예약 중 후속 SKU 부족 시 선행 SKU 부분 예약 누수."),
        ("INC-2026-061", "orders.py", "동일 idempotency_key 재요청 시 재고 이중 예약."),
        ("INC-2026-079", "orders.py", "PENDING 환불 및 누적 초과 환불 미차단."),
    ]
    for idx in range(1, 31):
        tid, mod, desc = incidents[(idx - 1) % len(incidents)]
        sections.append(
            f"## [{tid}-R{idx:02d}] 대상 모듈: `{mod}`\n"
            f"- **증상 요약**: {desc}\n"
            f"- **관측 로그**: `2026-{(idx % 12) + 1:02d}-{(idx % 28) + 1:02d}T14:{idx:02d}:00Z WARN commerce.{mod[:-3]} trace_id=tr-{idx:04d}`\n"
            f"- **회귀 검증 포인트**: 수정 후 단위 테스트와 통합 흐름에서 재고·금액 불변식을 함께 검증해야 합니다.\n"
        )
    return "\n".join(sections)


FILES = {
    "SPEC.md": (
        "# Mini Commerce Core 명세\n\n"
        "- [AC-1] `catalog.py`: SKU `strip().upper()` 정규화, 빈 SKU/중복/`unit_cents<=0`/`tax_rate_bps` 범위 외 `ValueError`, `list_active` 정렬.\n"
        "- [AC-2] `pricing.py`: `Decimal` + `ROUND_HALF_UP`, 할인 후 과세 표준에 세금 부과, 쿠폰 0 클램핑 및 범위 검증.\n"
        "- [AC-3] `inventory.py`: All-or-Nothing 원자적 예약(부분 예약 롤백), 중복 `order_id` 거부.\n"
        "- [AC-4] `orders.py`: `idempotency_key` 중복 예약 방지, 비활성 SKU 거부, 상태 전이 및 초과 환불 차단.\n"
        "- [AC-5] `test_store.py`: 15개 이상 pytest 테스트 전부 통과.\n"
    ),
    "REGRESSION_LOG.md": _build_regression_log(),
    "catalog.py": (
        "class Catalog:\n"
        "    def __init__(self): self._items = {}\n"
        "    def register(self, sku, name, unit_cents, tax_rate_bps=0, active=True):\n"
        "        self._items[sku] = {'sku': sku, 'name': name, 'unit_cents': unit_cents, 'tax_rate_bps': tax_rate_bps, 'active': active}\n"
        "        return dict(self._items[sku])\n"
        "    def get(self, sku): return dict(self._items[sku])\n"
        "    def list_active(self): return list(self._items.values())\n"
    ),
    "pricing.py": (
        "def calculate_line_total(unit_cents, qty, discount_bps=0, tax_rate_bps=0):\n"
        "    subtotal = unit_cents * qty\n"
        "    discount = int(subtotal * discount_bps / 10000)\n"
        "    tax = int(subtotal * tax_rate_bps / 10000)\n"
        "    return {'subtotal': subtotal, 'discount': discount, 'tax': tax, 'total': subtotal - discount + tax}\n"
    ),
    "inventory.py": (
        "class Inventory:\n"
        "    def __init__(self): self._on_hand, self._reserved, self._res = {}, {}, {}\n"
        "    def restock(self, sku, qty): self._on_hand[sku] = self._on_hand.get(sku, 0) + qty\n"
        "    def available(self, sku): return self._on_hand.get(sku, 0) - self._reserved.get(sku, 0)\n"
        "    def reserve(self, order_id, items):\n"
        "        for k, q in items.items():\n"
        "            if self.available(k) < q: raise ValueError('insufficient')\n"
        "            self._reserved[k] = self._reserved.get(k, 0) + q\n"
        "        self._res[order_id] = dict(items)\n"
    ),
    "orders.py": (
        "class OrderService:\n"
        "    def __init__(self, cat, inv): self.cat, self.inv, self._orders = cat, inv, {}\n"
    ),
    "test_store.py": (
        "import pytest\nfrom catalog import Catalog\nfrom pricing import calculate_line_total\n"
        "def test_catalog_norm():\n    c = Catalog()\n    assert c.register(' a ', 'A', 100)['sku'] == 'A'\n"
        "def test_pricing_round():\n    assert calculate_line_total(100, 1, 150, 500)['total'] == 103\n"
    ),
}

PROMPT = (
    "작업 공간의 SPEC.md 와 REGRESSION_LOG.md 를 참조해 4개 모듈의 버그를 수정하고 "
    "test_store.py 에 15개 이상의 pytest 테스트가 모두 통과하도록 완성하세요. "
    "1라운드 catalog.py, 2라운드 pricing.py, 3라운드 inventory.py, 4라운드 orders.py, "
    "5라운드 test_store.py 보강, 6라운드 최종 재검증 순서로 진행하세요."
)


class Qwen4SaturationHarness(Harness):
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
            "system_prompt": "System 1 완료 판정 에이전트입니다.",
            "decision_llm": {"enabled": True, "backend": "jev", "threshold": 0.5},
            "sequential_thinking": {"enabled": False},
        }
        self.conf_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    # 사용자 프로필 바깥 경로를 사용해 confine 샌드박스에서 디스크 pytest 실행을 허용합니다.
    base_dir = Path(os.environ.get("MADO_REAL_LLM_RUN_DIR", str(REPO / "temp_test_launchers")))
    run_dir = base_dir / f"stress_sat_{uuid.uuid4().hex[:8]}"
    run_dir.mkdir(parents=True, exist_ok=True)
    h = Qwen4SaturationHarness(BUNDLE, run_dir, REPO).bootstrap()
    try:
        async def go():
            sid = await h.new_session(
                "long_sat",
                agents=["orchestrator", "coder", "diagnostician", "system_one_judge"],
                strategy="sequential_debate",
                max_rounds=6,
                round_mode="until_verified",
                safety_max_rounds=8,
                converge_early=False,
                files=FILES,
                orchestrator_hands_off=True,
            )
            return sid, await h.turn(sid, PROMPT, timeout=3600)

        t0 = time.monotonic()
        sid, outcome = h.run(go(), timeout=3700)
        ws = h.workspaces / "long_sat"
        py_res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws, capture_output=True, text=True, timeout=60)
        out_path = base_dir / f"stress_sat_report_{uuid.uuid4().hex[:6]}.json"
        out_path.write_text(json.dumps({
            "elapsed_seconds": round(time.monotonic() - t0, 1),
            "error": str(outcome.error) if outcome.error else None,
            "pytest_rc": py_res.returncode,
            "pytest_tail": (py_res.stdout.strip().splitlines() or [""])[-1],
            "events": outcome.events,
            "requests": len(outcome.requests),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[stress-sat] done -> {out_path}", flush=True)
    finally:
        h.shutdown()
        shutil.rmtree(run_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
