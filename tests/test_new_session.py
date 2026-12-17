"""새 대화 생성의 한 곳(`app/services/new_session.py`) 고정.

- `SessionModel(...)` 을 직접 만드는 곳은 생성 함수와 복사 경로(이어가기·분기)뿐입니다.
- 생성 함수는 행의 **설정 칸을 모두** 명시적으로 씁니다. 컬럼을 하나 더하면 여기서 실패하므로, 새 칸이 입구마다
  어떤 값이어야 하는지(프리셋인지, 요청 값인지) 정하게 됩니다. 턴이 쌓아 가는 상태 칸은 따로 적어 둡니다.
- 입구별 프리셋의 값.
"""

import ast
from pathlib import Path

import pytest
from sqlalchemy import select

from app.database.models import SessionAgentModel, SessionModel
from app.database.session import get_session_factory, init_db
from app.services import new_session
from app.services.new_session import API, EASY_GUEST, EASY_OWNER, EXPERT, TRIAL, add_new_session

APP = Path(__file__).resolve().parents[1] / "app"

# 새 대화가 정하지 않는 칸: 식별·시각, 그리고 턴과 사람의 결정이 쌓아 가는 상태.
NOT_SETTINGS = {
    "id", "created_at", "updated_at", "forked_from", "decision_ledger", "ledger_through_id",
    "transcript_summary", "summary_through_id", "graph_snapshot", "tool_grants", "tool_denials",
}
# 원본을 복사해 대화를 만드는 경로. 정할 기본값이 없어 생성 함수를 쓰지 않습니다.
COPIES = {"services/session_ops.py", "services/session_fork.py"}


def _constructions():
    for path in APP.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "SessionModel":
                yield path.relative_to(APP).as_posix(), node


def test_only_the_factory_and_the_copy_paths_build_a_session_row():
    places = {rel for rel, _ in _constructions()}
    assert places == COPIES | {"services/new_session.py"}, (
        "새 대화는 app.services.new_session.add_new_session 으로 만듭니다: " + str(sorted(places))
    )


def test_the_factory_writes_every_setting_column():
    (call,) = [node for rel, node in _constructions() if rel == "services/new_session.py"]
    written = {kw.arg for kw in call.keywords}
    columns = {c.name for c in SessionModel.__table__.columns}
    missing = columns - NOT_SETTINGS - written
    assert not missing, f"새 설정 칸을 add_new_session 에 더하고 입구별 값을 정해 주세요: {sorted(missing)}"
    assert not (written & (NOT_SETTINGS - {"id"})), "상태 칸은 새 대화가 정하지 않습니다"


def test_presets_per_entrance():
    assert (EXPERT.ask_user, EXPERT.project_instructions, EXPERT.personas_locked) == (True, True, False)
    assert (API.ask_user, API.project_instructions, API.personas_locked) == (False, True, False)
    for locked in (TRIAL, EASY_OWNER, EASY_GUEST):
        assert (locked.ask_user, locked.project_instructions, locked.personas_locked) == (False, False, True)
    assert (TRIAL.tool_mode, EASY_GUEST.tool_mode, EASY_OWNER.tool_mode, EXPERT.tool_mode, API.tool_mode) == (
        "read_only", "read_only", "", "", ""
    )


@pytest.mark.asyncio
async def test_a_new_session_row_and_its_frozen_participants():
    url = "sqlite+aiosqlite:///:memory:"
    await init_db(url)
    factory = get_session_factory(url)
    snapshot = {"name": "코더", "role": "구현", "system_prompt": None, "card_color": "#123456", "icon": ""}
    async with factory() as db:
        sid = add_new_session(
            db, EASY_GUEST, title="제" * 300, strategy="sequential_debate", max_rounds=1,
            active_agents=["coder"], snapshots={"coder": snapshot},
        )
        other = add_new_session(
            db, EXPERT, title="t", strategy="sequential_debate", max_rounds=2,
            active_agents=["orchestrator"], known_agents=["orchestrator", "coder"], tool_mode="review",
        )
        await db.commit()
    async with factory() as db:
        row = await db.get(SessionModel, sid)
        assert len(row.title) == new_session.TITLE_MAX
        assert row.known_agents == ["coder"] and row.tool_mode == "read_only" and row.personas_locked
        agent = (await db.execute(select(SessionAgentModel).where(SessionAgentModel.session_id == sid))).scalar_one()
        assert (agent.name, agent.system_prompt, agent.card_color, agent.config_snapshot) == (
            "코더", "", "#123456", snapshot
        )
        expert = await db.get(SessionModel, other)
        assert expert.known_agents == ["orchestrator", "coder"] and expert.tool_mode == "review" and expert.ask_user


def test_continuing_a_conversation_copies_every_setting_column():
    """이어가기는 칸을 하나씩 적어 복사합니다. 새 설정 칸을 빠뜨리면 이어 간 대화가 조용히 기본값이 됩니다
    (예전에 graph_id 가 빠져, 그래프 토론을 이어 가면 그래프가 없었습니다)."""
    (call,) = [node for rel, node in _constructions() if rel == "services/session_ops.py"]
    written = {kw.arg for kw in call.keywords}
    columns = {c.name for c in SessionModel.__table__.columns}
    missing = columns - NOT_SETTINGS - written
    assert not missing, f"continue_session 이 이 설정 칸을 옮기지 않습니다: {sorted(missing)}"
