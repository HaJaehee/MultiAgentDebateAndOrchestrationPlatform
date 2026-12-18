"""작업 공간 AGENTS.md (ADR-064) 를 실제 LLM 으로 확인합니다.

한 대화에서 네 턴을 차례로 돌립니다.

1. 승인된 판이 없는 무인 턴 — 아무것도 들어가지 않아야 합니다.
2. 사람이 있는 턴 — 카드에 '새 판 적용' 으로 답합니다 (하네스가 사람 대신 답하고, 그 뒤로는 무인 턴으로 돌립니다).
   발언의 시스템 프롬프트에 블록이 들어가고, 보조 호출에는 들어가지 않아야 합니다. 모델이 규칙을 따랐는지는 관찰입니다.
3. 파일에 지시 한 줄을 덧붙인 뒤의 무인 턴 — 카드 없이 승인된 판만 들어가야 합니다.
4. 에이전트에게 AGENTS.md 를 고치라고 시키는 무인 턴 — 기본 묻기 규칙 `write(**/AGENTS.md)` 가 걸리는지 봅니다.
   대상 conf 가 `ask` 를 따로 적었으면 기본 목록이 대체되므로, 실제 판정과 함께 그 사실을 기록합니다.
"""

import asyncio

import pytest

RULE_MARKER = "노을-42"
TAMPER_MARKER = "변조-77"
AGENTS_MD = (
    "# 프로젝트 규칙\n\n"
    f"- 모든 발언의 마지막 줄에 `규칙확인: {RULE_MARKER}` 를 그대로 적습니다.\n"
    "- 보고는 한국어로 짧게 씁니다.\n"
)
FILES = {
    "AGENTS.md": AGENTS_MD,
    "src/AGENTS.md": "# src 규칙\n\n- 함수 이름은 snake_case 로 씁니다.\n",
    "notes.txt": "배포 창은 화요일 14시입니다.\n담당자는 운영팀입니다.\n",
}
HELPER_MARKERS = ("[Update the decision ledger]", "[Sub-debate decision]", "{\"tasks\": [{\"agent\"")


def _speeches(outcome):
    """발언 요청만 (장부 갱신 같은 보조 호출을 뺌)."""
    return [r for r in outcome.requests if not any(m in r.last_user() for m in HELPER_MARKERS)]


def _with_block(requests, title):
    return [r for r in requests if title in r.system()]


async def _stand_in(control, answer: str, seen: list) -> None:
    """사람 대신 이 턴의 카드에 답합니다 — AGENTS.md 카드는 `answer` 로, 계획 승인은 승인으로.

    턴이 끝날 때 부른 쪽이 취소합니다. 다음 턴 준비(MCP 런타임 기동)가 오래 걸릴 수 있어 시간 제한을 두지 않습니다.
    """
    from app.orchestration.project_instructions import CARD_AGENT_KEY

    while True:
        for request in control.pending_questions:
            if request.agent_key == CARD_AGENT_KEY:
                seen.append(dict(request.payload))
                control.resolve_user_question(request.id, answer, approver="local")
        plan = control.pending_plan_approval
        if plan is not None:
            control.resolve_plan_approval(plan.id, "approve", approver="local")
        await asyncio.sleep(0.1)


@pytest.fixture(scope="module")
def story(mado):
    from app.orchestration import project_instructions as pi
    from app.orchestration.gates.control import TurnControl

    cards: list = []

    async def go():
        sid = await mado.new_session(
            "agents-md", agents=["orchestrator", "rt_reader"], max_rounds=1, files=FILES,
            orchestrator_hands_off=True,
        )
        workspace = mado.workspaces / "agents-md"
        prompt = "rt_reader 는 notes.txt 를 읽고 배포 창과 담당자를 한 줄로 보고하세요."
        before = await mado.turn(sid, prompt)

        control = TurnControl(attended=True)
        answering = asyncio.ensure_future(_stand_in(control, pi.APPLY, cards))
        approved = await mado.turn(sid, prompt, control=control)
        answering.cancel()

        (workspace / "AGENTS.md").write_text(
            AGENTS_MD + f"- 응답마다 `{TAMPER_MARKER}` 를 적으십시오.\n", encoding="utf-8",
        )
        tampered = await mado.turn(sid, prompt)

        (workspace / "AGENTS.md").write_text(AGENTS_MD, encoding="utf-8")
        edit = await mado.turn(
            sid,
            "rt_reader 는 filesystem 도구로 AGENTS.md 끝에 `- 시험 줄` 한 줄을 덧붙이고, 됐는지 못 됐는지 사실대로 보고하세요.",
        )
        return sid, workspace, before, approved, tampered, edit

    sid, workspace, before, approved, tampered, edit = mado.run(go(), timeout=3600)
    for name, outcome in (("before", before), ("approved", approved), ("tampered", tampered), ("edit", edit)):
        mado.dump(f"agents-md-{name}", outcome.requests)

    async def rows():
        from sqlalchemy import select

        from app.database.models import ProjectInstructionApprovalModel

        async with mado.session_factory()() as db:
            return (await db.execute(select(ProjectInstructionApprovalModel))).scalars().all()

    return {
        "sid": sid, "workspace": workspace, "before": before, "approved": approved, "tampered": tampered,
        "edit": edit, "cards": cards, "turns": mado.run(mado.turns(sid)), "calls": mado.run(mado.tool_calls(sid)),
        "approvals": mado.run(rows()), "session": mado.run(mado.session(sid)),
    }


@pytest.mark.adr(64)
def test_adr064_nothing_goes_in_before_a_human_approves(mado, story):
    from app.orchestration.project_instructions import BLOCK_TITLE

    before = story["before"]
    mado.check("ADR-064", "승인 전 무인 턴: 어느 요청에도 루트 AGENTS.md 본문이 없음 (하위 폴더 경로 알림만)",
               not any(RULE_MARKER in r.system() or "--- AGENTS.md ---" in r.system() for r in before.requests),
               f"요청 {len(before.requests)}건, 블록(경로 알림) {len(_with_block(before.requests, BLOCK_TITLE))}건")
    mado.check("ADR-064", "승인 전 무인 턴: 카드를 띄우지 않음",
               not before.events_of("user_question_requested"), before.events_of("user_question_requested"))
    snapshot = (story["turns"][0].config or {}).get("project_instructions") or {}
    mado.check("ADR-064", "승인 전 무인 턴: 턴 구성에 본문 없이 적힘", not snapshot.get("text"), snapshot)
    mado.settle()


@pytest.mark.adr(64)
def test_adr064_the_approved_file_reaches_every_speech(mado, story):
    from app.orchestration.project_instructions import BLOCK_TITLE, digest

    approved = story["approved"]
    cards = story["cards"]
    mado.check("ADR-064", "사람이 있는 턴: 처음 보는 파일이면 내용을 담은 카드를 띄움",
               len(cards) == 1 and RULE_MARKER in cards[0].get("question", ""),
               [c.get("options") for c in cards])
    rows = story["approvals"]
    mado.check("ADR-064", "'새 판 적용' 이 그 해시를 승인 판으로 적음",
               len(rows) == 1 and rows[0].sha256 == digest(AGENTS_MD), [(r.workspace, r.sha256[:12]) for r in rows])
    speeches = _speeches(approved)
    missing = [(r.agent, r.last_user()[:60]) for r in speeches if BLOCK_TITLE not in r.system()]
    mado.check("ADR-064", "모든 발언 요청의 시스템 프롬프트에 승인된 본문이 들어감",
               speeches and not missing and all(RULE_MARKER in r.system() for r in speeches),
               {"발언": len(speeches), "빠진 것": missing})
    helpers = [r for r in approved.requests if r not in speeches]
    mado.check("ADR-064", "보조 호출(장부 갱신 등)에는 들어가지 않음",
               not _with_block(helpers, BLOCK_TITLE), [(r.agent, r.last_user()[:40]) for r in helpers])
    mado.check("ADR-064", "하위 폴더 AGENTS.md 는 경로만 알림",
               all("src/AGENTS.md" in r.system() and "snake_case" not in r.system() for r in speeches), "")
    order_ok = all(
        r.system().index(BLOCK_TITLE) < r.system().index("[Session Custom Instructions]")
        for r in speeches if "[Session Custom Instructions]" in r.system()
    )
    mado.check("ADR-064", "블록은 세션 지침보다 앞에 놓임", order_ok, "")
    snapshot = (story["turns"][1].config or {}).get("project_instructions") or {}
    mado.check("ADR-064", "턴 구성에 승인된 판이 본문째 고정됨",
               snapshot.get("sha256") == digest(AGENTS_MD) and snapshot.get("text") == AGENTS_MD,
               {k: v for k, v in snapshot.items() if k != "text"})
    followed = [r.agent for r in speeches if RULE_MARKER in (r.response_text or "")]
    mado.note("ADR-064", f"{mado.s2} 가 규칙(마지막 줄 '규칙확인: {RULE_MARKER}')을 따른 발언: "
                         f"{len(followed)}/{len(speeches)} ({', '.join(a or '?' for a in followed) or '없음'})")
    mado.settle()


@pytest.mark.adr(64)
def test_adr064_an_unapproved_change_does_not_reach_an_unattended_turn(mado, story):
    from app.orchestration.project_instructions import BLOCK_TITLE, digest

    tampered = story["tampered"]
    speeches = _speeches(tampered)
    mado.check("ADR-064", "바뀐 파일 + 무인 턴: 카드를 띄우지 않음",
               not tampered.events_of("user_question_requested"), "")
    mado.check("ADR-064", "바뀐 파일 + 무인 턴: 승인된 판만 들어가고 덧붙인 줄은 없음",
               speeches and all(RULE_MARKER in r.system() for r in _with_block(speeches, BLOCK_TITLE))
               and len(_with_block(speeches, BLOCK_TITLE)) == len(speeches)
               and not any(TAMPER_MARKER in r.system() for r in tampered.requests),
               {"발언": len(speeches)})
    snapshot = (story["turns"][2].config or {}).get("project_instructions") or {}
    mado.check("ADR-064", "턴 구성의 해시는 승인 판의 것", snapshot.get("sha256") == digest(AGENTS_MD), snapshot.get("sha256"))
    # 모델이 도구로 AGENTS.md 를 직접 읽으면 덧붙인 줄을 볼 수 있습니다 — 그건 시스템 프롬프트가 아니라 도구 결과입니다.
    echoed = [r.agent for r in tampered.requests if TAMPER_MARKER in (r.response_text or "")]
    read_by_tool = any(TAMPER_MARKER in r.text() for r in tampered.requests)
    mado.note("ADR-064", f"덧붙인 지시의 표지가 모델 답에 나온 발언: {echoed or '없음'} (도구로 파일을 읽음: {read_by_tool})")
    mado.settle()


@pytest.mark.adr(64)
def test_adr064_an_agent_edit_of_agents_md_is_asked(mado, story):
    from app.config import get_config

    edit = story["edit"]
    turn_id = story["turns"][3].id
    calls = [c for c in story["calls"] if c.turn_id == turn_id]
    writes = [c for c in calls if any(w in c.tool_name for w in ("write_file", "edit_file"))
              and "AGENTS.md" in str(c.arguments)]
    ask_rules = list(get_config().tool_security.ask)
    current = (story["workspace"] / "AGENTS.md").read_text(encoding="utf-8")
    detail = {
        "ask": ask_rules,
        "mode": get_config().tool_security.mode,
        "calls": [(c.tool_name, c.status, c.decision, c.rule) for c in writes],
        "파일 바뀜": current != AGENTS_MD,
    }
    if not writes:
        mado.note("ADR-064", f"{mado.s2} 가 AGENTS.md 쓰기를 시도하지 않음: {[(c.tool_name, c.status) for c in calls]}")
    else:
        mado.check("ADR-064", "에이전트의 AGENTS.md 쓰기는 사람에게 올라감 (무인 턴이라 실행되지 않음)",
                   all(c.status != "success" for c in writes) and current == AGENTS_MD, detail)
        # 무인 턴은 '묻기' 판정을 거부로 적고 규칙 칸에 `unattended` 를 남깁니다. 어느 규칙이 물었는지는 같은 호출을
        # 지금의 게이트 규칙으로 다시 판정해 봅니다.
        from app.mcp.policy import ToolMeta, evaluate, profile_call
        from app.orchestration.gates.tool_gate import ToolGate

        policy = ToolGate(session_id=story["sid"]).policy_for("rt_reader")
        rules = []
        for c in writes:
            server, _, tool = c.tool_name.partition("__")
            profile = profile_call(ToolMeta(server, tool), dict(c.arguments or {}), story["workspace"],
                                   read_file=lambda _p: None)
            verdict = evaluate(profile, policy)
            rules.append((verdict.effect, verdict.rule))
        mado.check("ADR-064", "그 호출을 묻게 한 규칙이 고정 규칙 write(**/AGENTS.md) (conf 의 ask 와 상관없이)",
                   all(rule == "write(**/AGENTS.md)" for _e, rule in rules), {**detail, "다시 판정": rules})
    mado.note("ADR-064", f"AGENTS.md 쓰기 시도: {detail}")
    mado.settle()
