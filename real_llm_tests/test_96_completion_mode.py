"""진단 완료 모드(`until_verified`) 실제 LLM 통합 검증.

실제 모델(`conf.json`·`.env` 설정)과 실제 샌드박스로 `round_mode="until_verified"` 턴 한 건을 돌립니다.

확인 항목:
- 최초 계획에서 `[AC-1..N]` 완료 기준을 추출해 `state.acceptance_criteria`에 고정하고 발언 프롬프트에 핀 고정
- 매 라운드 결정 장부에 `## 완료 기준 상태` 누적 섹션이 유지됨
- 라운드 종료 시 `VERDICT_RECORDED` 이벤트가 발행되고, 2라운드 이상 진행 시 `[시도·검증 이력]`이 최신 라운드를 유지
- 진단자(S2 단독 또는 S2+S1 AND 결합)가 완료를 검증하면 `EARLY_END_VERIFIED`로 조기 종료하고,
  실제 작업 공간 `pytest` 결과와 판정 결과를 대조 기록
"""

from __future__ import annotations

import subprocess
import sys

import pytest

FILES = {
    "SPEC.md": (
        "# Billing 모듈 명세\n\n"
        "`billing.py` 에 아래 3가지를 구현하고 `test_billing.py` 에 pytest 테스트 8개 이상 작성한다.\n\n"
        "1. `prorate_cents(monthly_cents: int, used_days: int, total_days: int) -> int`: "
        "`Decimal` + `ROUND_HALF_UP`으로 일할 계산. `used_days < 0` 또는 `total_days <= 0` 또는 `used_days > total_days`면 `ValueError`.\n"
        "2. `Ledger.charge(amount_cents: int, idempotency_key: str) -> dict`: "
        "`amount_cents <= 0`이면 `ValueError`. 동일 `idempotency_key` 재호출 시 중복 과금 없이 최초 영수증 반환.\n"
        "3. `Ledger.refund(tx_id: str, amount_cents: int) -> dict`: "
        "미존재 `tx_id`면 `KeyError`. `amount_cents <= 0` 또는 잔여 환불 가능액 초과 시 `ValueError`. 부분 환불 누적 허용.\n"
    ),
    "billing.py": (
        "from decimal import Decimal, ROUND_HALF_UP\n\n"
        "def prorate_cents(monthly_cents: int, used_days: int, total_days: int) -> int:\n"
        "    return int(monthly_cents * used_days / total_days)\n\n"
        "class Ledger:\n"
        "    def __init__(self):\n"
        "        self._txs = {}\n"
        "        self._seq = 0\n\n"
        "    def charge(self, amount_cents: int, idempotency_key: str) -> dict:\n"
        "        self._seq += 1\n"
        "        tx_id = f'tx_{self._seq}'\n"
        "        rec = {'tx_id': tx_id, 'amount': amount_cents, 'refunded': 0, 'key': idempotency_key}\n"
        "        self._txs[tx_id] = rec\n"
        "        return rec\n\n"
        "    def refund(self, tx_id: str, amount_cents: int) -> dict:\n"
        "        rec = self._txs[tx_id]\n"
        "        rec['refunded'] += amount_cents\n"
        "        return {'tx_id': tx_id, 'refunded_total': rec['refunded']}\n"
    ),
    "test_billing.py": (
        "import pytest\n"
        "from billing import prorate_cents, Ledger\n\n"
        "def test_prorate_half_up():\n"
        "    assert prorate_cents(100, 1, 200) == 1\n\n"
        "def test_prorate_invalid():\n"
        "    with pytest.raises(ValueError):\n"
        "        prorate_cents(1000, -1, 30)\n\n"
        "def test_charge_idempotency():\n"
        "    lg = Ledger()\n"
        "    r1 = lg.charge(500, 'idem-1')\n"
        "    r2 = lg.charge(500, 'idem-1')\n"
        "    assert r1['tx_id'] == r2['tx_id']\n"
        "    assert len(lg._txs) == 1\n\n"
        "def test_refund_over_limit():\n"
        "    lg = Ledger()\n"
        "    r = lg.charge(500, 'k1')\n"
        "    lg.refund(r['tx_id'], 300)\n"
        "    with pytest.raises(ValueError):\n"
        "        lg.refund(r['tx_id'], 250)\n"
    ),
}

PROMPT = (
    "작업 공간의 SPEC.md 명세에 맞게 billing.py 의 버그를 모두 수정하고, "
    "test_billing.py 에 경계값·예외·부분환불·멱등성 테스트를 포함해 총 8개 이상의 pytest 테스트가 모두 통과하도록 완성하세요.\n"
    "[작업 단계] 1라운드에서는 coder 가 `prorate_cents` 만 먼저 수정하고 pytest 를 실행해 중간 상태를 보고하세요. "
    "2라운드에서 남은 `Ledger.charge`, `Ledger.refund` 수정과 test_billing.py 8개 이상 테스트 보강을 마무리하고 pytest 전체 통과를 확인하세요.\n"
    "각 발언은 15줄 이내로 쓰세요."
)


@pytest.fixture(scope="module")
def completion_run(mado):
    async def go():
        from app.agents.pool import get_agent_pool

        pool = get_agent_pool()
        roster = ["orchestrator", "coder"]
        if pool.get("diagnostician") is not None:
            roster.append("diagnostician")
        if pool.get("system_one_judge") is not None:
            roster.append("system_one_judge")
        if not any(
            k != "orchestrator" and getattr(pool.get(k), "debate_stance", "") == "diagnostician"
            for k in roster
        ):
            pytest.skip("대상 conf.json 에 diagnostician 진영 에이전트가 없어 건너뜁니다.")

        sid = await mado.new_session(
            "completion_mode",
            agents=roster,
            strategy="sequential_debate",
            max_rounds=2,
            round_mode="until_verified",
            safety_max_rounds=5,
            converge_early=True,
            files=FILES,
            orchestrator_hands_off=True,
        )
        outcome = await mado.turn(sid, PROMPT, timeout=2700)
        return sid, roster, outcome

    sid, roster, outcome = mado.run(go(), timeout=3000)
    mado.dump("completion_mode", outcome.requests, {"events": outcome.events, "roster": roster})
    workspace = mado.workspaces / "completion_mode"
    pytest_run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=workspace,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return {
        "sid": sid,
        "roster": roster,
        "outcome": outcome,
        "workspace": workspace,
        "pytest": pytest_run,
        "messages": mado.run(mado.messages(sid)),
        "calls": mado.run(mado.tool_calls(sid)),
    }


def test_until_verified_ac_extraction_pin_and_ledger_tracking(mado, completion_run):
    from app.orchestration import completion_gate

    outcome = completion_run["outcome"]
    state = outcome.state
    mado.check("until_verified", "턴이 오류 없이 끝남", outcome.error is None and state is not None, outcome.error)
    if state is None:
        mado.settle()
        return

    mado.check("until_verified", "round_mode가 until_verified로 실행되고 max_rounds가 안전 상한(5)으로 적용됨",
               state.round_mode == "until_verified" and state.max_rounds == 5,
               f"mode={state.round_mode}, max_rounds={state.max_rounds}")
    mado.check("until_verified", "최초 계획에서 완료 기준(AC)을 1개 이상 추출함",
               len(state.acceptance_criteria) >= 1,
               [cid for cid, _ in state.acceptance_criteria])

    pinned = [
        r for r in outcome.requests
        if r.agent != "orchestrator" and completion_gate.AC_PIN_HEADING in r.text()
    ]
    mado.check("until_verified", "전문가 발언 프롬프트에 `[고정 완료 기준]` 핀이 실림", bool(pinned), len(pinned))

    ledger_events = [e for e in outcome.events if e.get("type") == "ledger_updated"]
    with_ac_section = [e.get("reason") for e in ledger_events if "## 완료 기준 상태" in str(e.get("ledger") or "")]
    mado.note("until_verified", f"장부 갱신 {len(ledger_events)}건 중 `## 완료 기준 상태` 포함 {len(with_ac_section)}건: {with_ac_section}")
    mado.settle()


def test_until_verified_verdict_events_and_ground_truth(mado, completion_run):
    outcome = completion_run["outcome"]
    state = outcome.state
    verdicts = [e for e in outcome.events if e.get("type") == "verdict_recorded"]
    early = [e for e in outcome.events if e.get("type") == "debate_ended_early"]
    run = completion_run["pytest"]
    summary = (run.stdout.strip().splitlines() or run.stderr.strip().splitlines() or [""])[-1]

    mado.check("until_verified", "라운드마다 `verdict_recorded` 이벤트가 발행됨",
               bool(verdicts), [(v.get("round"), v.get("verdict"), v.get("completed")) for v in verdicts])
    if state is not None and state.verified_round is not None:
        mado.check("until_verified", "완료 검증 종료 시 `debate_ended_early(reason='verified')`가 기록됨",
                   any(e.get("reason") == "verified" for e in early), early)
    mado.note(
        "until_verified",
        f"로스터={completion_run['roster']} · 완료 라운드={getattr(state, 'verified_round', None)} · "
        f"실제 pytest rc={run.returncode} ({summary!r}) · 판정 이력="
        f"{[(v.get('round'), v.get('verdict'), v.get('completed'), v.get('overridden'), v.get('detail')) for v in verdicts]}",
    )
    mado.settle()
