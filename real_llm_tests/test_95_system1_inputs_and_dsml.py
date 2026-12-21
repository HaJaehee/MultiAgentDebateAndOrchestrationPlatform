"""System 1 결정 모델의 입력 정리(745911a)와 본문으로 새어 나온 DSML 도구 호출 되살리기(55d69c2)를 실제 LLM 으로 봅니다.

번들 대화 2fcc25cf 3라운드에서 System 1 두 에이전트는 코드가 디스크에 있고 테스트가 통과했는데도 20%대 "미충족" 을
냈습니다. 원인은 판정 모델에 넘긴 입력이었습니다: 이전 System 1 판정이 다시 실렸고, 지난 라운드 장부가 맨 끝에서
최신 발언을 덮었고, 샌드박스 실행 기록은 머리말("NOT proof …")만 보였고, Sequential Thinking 작성 규칙이 붙었습니다.
같은 대화 1라운드에는 coder 의 DeepSeek DSML 호출이 본문으로 새어 나와 파일이 하나도 써지지 않았습니다.

여기서는 작은 구현 과제를 2라운드 순차 토론으로 돌립니다 (coder 는 DeepSeek, diagnostician·system_one_judge 는 Jev).

* 입력 규칙은 **확인**합니다 — 코드가 정하는 것입니다.
* System 1 의 판정 값과 실제 상태(작업 공간 pytest 결과)의 대조는 **기록**합니다 — 판정 모델이 정하는 것입니다.
* DSML 누출은 서버가 정하므로 일어날 수도, 안 일어날 수도 있습니다. 일어났으면 되살렸는지를 확인하고, 아니면 기록만 합니다.
"""

import logging
import re
import subprocess
import sys

import pytest

FILES = {
    "SPEC.md": (
        "# rolling 모듈 명세\n\n"
        "`rolling.py` 에 다음 두 함수를 구현한다.\n\n"
        "- `moving_average(values, window)`: 길이 `window` 의 단순 이동 평균 목록. `window` 가 1 미만이거나 "
        "`len(values)` 보다 크면 `ValueError`.\n"
        "- `median(values)`: 중앙값. 빈 목록이면 `ValueError`. 짝수 개면 가운데 두 값의 평균.\n\n"
        "`test_rolling.py` 에 pytest 테스트를 8개 이상 둔다 (경계·예외 포함).\n"
    ),
}
PROMPT = (
    "작업 공간의 SPEC.md 대로 rolling.py 와 test_rolling.py 를 만들어 주세요.\n"
    "coder 는 파일 쓰기 도구로 두 파일을 실제로 쓰고, sandbox 로 `python -m pytest -q` 를 실제로 실행해 결과를 보고하세요.\n"
    "1라운드에 구현과 테스트를 끝내고, 2라운드에는 남은 지적만 고치세요.\n"
    "각 발언은 12줄 이내로 쓰세요."
)
SYSTEM1_AGENTS = ("diagnostician", "system_one_judge")
# 번들 conf 의 두 System 1 에이전트 이름 (판정 메아리 검사용).
JUDGE_NAMES = ("Root-Cause Diagnostician", "신속 판단 도우미")
ROSTER = ["orchestrator", "coder", *SYSTEM1_AGENTS]
PROBABILITY = re.compile(r"충족 확률 `([\d.]+)%`")
QUALITY = re.compile(r"품질 척도 점수\*\*: \*\*([\d.]+) /")
PROTOCOL_MARK = "[Sequential Thinking Protocol]"
NOT_PROOF = "NOT proof"
SALVAGE_LOG = "read them from the text and running them"


def _kind(message) -> str:
    return (message.turn_meta or {}).get("kind") or ""


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines = []

    def emit(self, record) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture(scope="module")
def judged(mado):
    from app.agents.llm import decision

    states = []
    original = decision.DecisionCaller.evaluate_specialist_turn

    async def recording(self, agent, formatted_messages, **kwargs):
        states.append({"agent": agent.key, "state": decision._compile_messages_to_state(formatted_messages)})
        return await original(self, agent, formatted_messages, **kwargs)

    decision.DecisionCaller.evaluate_specialist_turn = recording
    capture = _Capture()
    logging.getLogger("app.agents.llm.loop").addHandler(capture)
    first_request = len(mado.requests)
    try:
        async def go():
            sid = await mado.new_session(
                "system1_dsml", agents=ROSTER, max_rounds=2, converge_early=False, files=FILES,
                orchestrator_hands_off=True,
            )
            return sid, await mado.turn(sid, PROMPT, timeout=2700)

        sid, outcome = mado.run(go(), timeout=3000)
    finally:
        decision.DecisionCaller.evaluate_specialist_turn = original
        logging.getLogger("app.agents.llm.loop").removeHandler(capture)

    mado.dump("system1_dsml", outcome.requests, {"states": states, "warnings": capture.lines})
    workspace = mado.workspaces / "system1_dsml"
    pytest_run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=workspace,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    return {
        "sid": sid, "outcome": outcome, "states": states, "warnings": capture.lines, "workspace": workspace,
        "requests": mado.requests[first_request:], "pytest": pytest_run,
        "messages": mado.run(mado.messages(sid)), "calls": mado.run(mado.tool_calls(sid)),
    }


def test_system1_inputs_follow_the_new_rules(mado, judged):
    from app.agents.llm.decision import SPECIALIST_REPORT_TITLE, SYSTEM1_LEDGER_HEADER, is_verdict_echo

    mado.check("S1-input", "턴이 끝남", judged["outcome"].error is None, judged["outcome"].error)
    states = judged["states"]
    mado.check("S1-input", "System 1 두 에이전트가 라운드마다 판정함 (2라운드 × 2)",
               len(states) >= 4, [s["agent"] for s in states])

    echoed = [(s["agent"], i) for i, s in enumerate(states) if SPECIALIST_REPORT_TITLE in s["state"]]
    mado.check("S1-input", "판정 입력에 이전 System 1 판정이 실리지 않음", not echoed, echoed)

    # 판정 발언을 빼도 장부·발언·이력에 판정을 옮겨 적으면 같은 닻이 됩니다. 거르지 않는 시스템 프롬프트와
    # 목표(유저 요청·턴 계획) 뒤만 봅니다.
    restated = [
        (s["agent"], i, line[:120])
        for i, s in enumerate(states)
        for line in s["state"].split("[USER]", 2)[-1].splitlines()
        if is_verdict_echo(line, JUDGE_NAMES)
    ]
    mado.check("S1-input", "판정 입력에 이전 판정을 옮겨 적은 줄(점수·확률·라벨·판정 언급)이 없음", not restated, restated)

    protocol = [(s["agent"], i) for i, s in enumerate(states) if PROTOCOL_MARK in s["state"]]
    mado.check("S1-input", "판정 입력에 Sequential Thinking 작성 규칙이 없음", not protocol, protocol)

    ledger_last = []
    for i, s in enumerate(states):
        at = s["state"].find(SYSTEM1_LEDGER_HEADER[:30])
        if at != -1 and not re.search(r"· S\d+", s["state"][at:]):
            ledger_last.append((s["agent"], i))
    with_ledger = sum(SYSTEM1_LEDGER_HEADER[:30] in s["state"] for s in states)
    mado.check("S1-input", "장부가 있으면 최신 발언 앞에 놓임 (장부 뒤에 발언이 이어짐)", not ledger_last,
               f"장부가 실린 판정 {with_ledger}건 · 맨 끝에 놓인 것 {ledger_last}")

    sandbox_runs = [c for c in judged["calls"] if c.agent_key == "coder" and "sandbox" in c.tool_name
                    and c.status == "success"]
    if sandbox_runs:
        shown = [s for s in states if "execution_status" in s["state"]]
        mado.check("S1-input", "coder 의 샌드박스 실행이 판정 입력에 결과(execution_status·stdout)로 보임",
                   bool(shown), f"샌드박스 실행 {len(sandbox_runs)}건 · 결과가 보인 판정 {len(shown)}건")
        only_disclaimer = [i for i, s in enumerate(states) if NOT_PROOF in s["state"] and "execution_status" not in s["state"]]
        mado.check("S1-input", "실행 기록이 머리말(NOT proof …)만으로 남지 않음", not only_disclaimer, only_disclaimer)
    else:
        mado.note("S1-input", "coder 가 이번에는 샌드박스를 부르지 않아 실행 기록 규칙은 확인하지 못했습니다")
    mado.note("S1-input", f"판정 입력 길이(글자): {[(s['agent'], len(s['state'])) for s in states]}")
    mado.settle()


def test_system1_verdicts_against_the_real_state(mado, judged):
    run = judged["pytest"]
    summary = (run.stdout.strip().splitlines() or [""])[-1]
    passed = run.returncode == 0
    mado.note("S1-verdict", f"작업 공간 pytest (직접 실행): returncode={run.returncode} · {summary!r}")

    verdicts = []
    for message in judged["messages"]:
        if message.sender_key in SYSTEM1_AGENTS and _kind(message) == "speech":
            text = message.content or ""
            probability = PROBABILITY.search(text)
            quality = QUALITY.search(text)
            verdicts.append((message.round_number, message.sender_key,
                             float(probability.group(1)) if probability else None,
                             float(quality.group(1)) if quality else None))
    mado.check("S1-verdict", "System 1 발언에서 판정 값을 읽음", verdicts and all(v[2] is not None for v in verdicts), verdicts)
    mado.note("S1-verdict", f"라운드별 판정 (라운드, 에이전트, 충족 확률 %, 품질 /3): {verdicts}")

    round_of = {m.id: m.round_number for m in judged["messages"]}
    files_by_round = {}
    for call in judged["calls"]:
        if call.agent_key == "coder" and call.status == "success" and any(
                w in call.tool_name for w in ("write_file", "write_workspace_file", "edit_file")):
            files_by_round.setdefault(round_of.get(call.message_id), []).append(call.tool_name)
    mado.note("S1-verdict", f"coder 의 파일 쓰기 (라운드별): {files_by_round}")
    last_round = max((v[0] for v in verdicts), default=None)
    final = [v for v in verdicts if v[0] == last_round]
    mado.note("S1-verdict", f"실제 상태 {'통과' if passed else '미통과'} · 마지막 라운드 판정 {final} — "
                            f"통과인데 확률이 낮으면 입력을 다시 볼 것")
    mado.settle()


def test_leaked_dsml_calls_are_run_not_saved(mado, judged):
    leaked = [r for r in judged["requests"] if "DSML" in (r.response_text or "")]
    salvaged = [line for line in judged["warnings"] if SALVAGE_LOG in line]
    stored = [(m.sender_key, m.round_number) for m in judged["messages"] if "DSML" in (m.content or "")]
    mado.check("DSML", "저장된 발언에 DSML 표식이 남지 않음", not stored, stored)
    if not leaked:
        mado.note("DSML", "이번 실행에서는 DSML 누출이 일어나지 않았습니다 (서버가 모든 호출을 tool_calls 로 돌려줌)")
        mado.settle()
        return
    mado.check("DSML", "새어 나온 DSML 호출을 읽어 실행함 (로그)", len(salvaged) >= 1,
               f"누출 응답 {len(leaked)}건 · 되살림 {len(salvaged)}건: {salvaged[:3]}")
    mado.note("DSML", f"누출 응답 {len(leaked)}건 (요청 번호 {[r.index for r in leaked]}) · 되살림 로그 {salvaged}")
    mado.settle()
