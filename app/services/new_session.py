"""새 대화 한 건을 만드는 유일한 곳 — 입구(화면·API)마다 다른 값은 이름 붙은 프리셋으로 둡니다.

전문가 화면, 헤드리스 API, 체험 화면, 쉬운 화면이 저마다 `SessionModel(...)` 을 채우던 때는 입구마다
기본값이 조용히 달랐습니다. 어떤 칸은 적고 어떤 칸은 컬럼 기본값에 맡겨, 대화 설정 칸이 하나 늘면 네 곳을
모두 찾아 고쳐야 했고, 한 곳이 빠져도 아무 시험도 실패하지 않았습니다. 이제 정책으로 정하는 값
(`SessionPreset`)과 요청마다 다른 값(제목·전략·참여자 …)을 나눠, 행의 모든 설정 칸을 여기서 명시적으로 씁니다.

대화를 **복사**하는 경로는 여기를 쓰지 않습니다 — 이어가기(`session_ops.continue_session`)와 분기
(`session_fork`)는 원본의 값을 물려받는 것이라 정할 기본값이 없습니다.
"""

from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, Mapping, Optional
import uuid

from app.config import DEFAULT_SUB_DEBATE_ROUNDS
from app.database.models import SessionAgentModel, SessionModel

TITLE_MAX = 255


@dataclass(frozen=True)
class SessionPreset:
    """입구마다 다른 새 대화의 정책 값."""

    # 전문가가 발언 도중 사람에게 묻는 도구(`ask__ask_user`). 질문 카드를 그리는 화면에서만 켭니다.
    ask_user: bool
    # 작업 공간의 AGENTS.md (ADR-064). 승인 카드를 그리지 않는 화면은 꺼 둡니다 — 아무도 볼 수 없는 카드 때문에
    # 턴이 기다리지 않게.
    project_instructions: bool
    # 만들면서 참여자 구성을 고정하는지. 템플릿·고른 에이전트로 시작하는 화면은 처음부터 잠급니다.
    personas_locked: bool
    # 도구 보안 모드. 비어 있으면 conf.json 의 `tool_security.mode` 를 따릅니다.
    tool_mode: str = ""


# 전문가 화면: 질문 카드와 AGENTS.md 승인 카드를 모두 그립니다. 도구 보안 모드는 로스터에서 고른 값을 넘깁니다.
# 질문은 지금 보던 대화에서 물려받지 않고 늘 켠 채로 시작합니다 — 간이 화면을 위해 꺼 둔 옛 대화에서 물려받으면
# 새 대화도 영영 꺼진 채가 됩니다. AGENTS.md 도 늘 켠 채로 시작합니다('이번 대화에서 끄기' 는 그 대화만의 일).
EXPERT = SessionPreset(ask_user=True, project_instructions=True, personas_locked=False)
# 헤드리스 API(REST·MCP 서버·벤치): 질문은 끈 채로 둡니다. AGENTS.md 승인은 대기 요청으로 답할 수 있습니다.
API = SessionPreset(ask_user=False, project_instructions=True, personas_locked=False)
# 체험 화면: 참여자에게 도구가 없으니 쓸 일도 없지만, 혹시 붙더라도 읽기만 하게 둡니다. 작업 공간도 쓰지 않습니다.
TRIAL = SessionPreset(ask_user=False, project_instructions=False, personas_locked=True, tool_mode="read_only")
# 쉬운 화면의 소유자: 평소의 도구 보안 정책(승인 카드)을 그대로 씁니다.
EASY_OWNER = SessionPreset(ask_user=False, project_instructions=False, personas_locked=True)
# 쉬운 화면의 방문자: 읽기만 합니다.
EASY_GUEST = replace(EASY_OWNER, tool_mode="read_only")


def add_new_session(
    db: Any,
    preset: SessionPreset,
    *,
    title: str,
    strategy: str,
    max_rounds: int,
    active_agents: Iterable[str],
    known_agents: Optional[Iterable[str]] = None,
    parallel_limit: int = 3,
    converge_early: bool = True,
    token_budget: int = 0,
    round_mode: str = "fixed",
    safety_max_rounds: int = 10,
    sub_debates: bool = False,
    sub_debate_rounds: int = DEFAULT_SUB_DEBATE_ROUNDS,
    custom_instructions: str = "",
    workspace_dir: str = "",
    graph_id: str = "",
    tool_mode: Optional[str] = None,
    snapshots: Optional[Mapping[str, Dict[str, Any]]] = None,
) -> str:
    """새 대화 행(과 고정할 참여자 구성)을 `db` 에 더하고 대화 id 를 돌려줍니다. 커밋은 부르는 쪽이 합니다.

    `known_agents` 를 생략하면 `active_agents` 와 같습니다. `tool_mode` 를 주면 프리셋의 값을 덮습니다(전문가
    화면의 로스터 선택). `snapshots` 는 에이전트 키 → `AgentConfig` 스냅샷이며, 주면 그 구성으로 참여자 행을
    함께 만듭니다(처음부터 잠그는 프리셋).
    """
    active = list(active_agents)
    sid = str(uuid.uuid4())
    db.add(SessionModel(
        id=sid,
        title=title[:TITLE_MAX],
        strategy=strategy,
        max_rounds=max_rounds,
        round_mode=round_mode,
        safety_max_rounds=safety_max_rounds,
        parallel_limit=parallel_limit,
        converge_early=converge_early,
        token_budget=token_budget,
        ask_user=preset.ask_user,
        sub_debates=sub_debates,
        sub_debate_rounds=sub_debate_rounds,
        project_instructions=preset.project_instructions,
        active_agents=active,
        known_agents=list(known_agents) if known_agents is not None else list(active),
        custom_instructions=custom_instructions,
        personas_locked=preset.personas_locked,
        workspace_dir=workspace_dir,
        graph_id=graph_id,
        tool_mode=preset.tool_mode if tool_mode is None else tool_mode,
    ))
    for key, snapshot in (snapshots or {}).items():
        db.add(SessionAgentModel(
            session_id=sid,
            agent_key=key,
            name=snapshot["name"],
            role=snapshot["role"],
            system_prompt=snapshot.get("system_prompt") or "",
            card_color=snapshot.get("card_color") or "",
            icon_path=snapshot.get("icon") or "",
            config_snapshot=snapshot,
        ))
    return sid
