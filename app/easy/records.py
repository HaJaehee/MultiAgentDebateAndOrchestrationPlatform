"""쉬운 화면이 기록을 읽고 쓰는 입구(컨트롤러) `EasyRecords`.

동작 하나마다 DB 세션을 열고 닫으며, 실제 질의는 `db` 를 받는 저장소 함수(`app.easy.sessions`)가 합니다.
화면(`app.easy.pages`)은 `db` 도 SQLAlchemy 도 모릅니다. 끊긴 턴처럼 세 화면이 같이 쓰는 턴 단위의 일은
`app.services.turn_records.TurnRecords` 가 맡습니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.agents.draft import AgentDraft
from app.agents.personas import session_roster_agents
from app.database.models import SessionModel
from app.database.session import get_session_factory
from app.easy import sessions as repo
from app.easy.models import EasyAgentModel


@dataclass(frozen=True)
class EasySessionView:
    """쉬운 화면의 실행 과정을 처음 그리는 데 드는 값."""

    session: SessionModel
    agents: List[Any]
    messages: List[Dict[str, Any]]


class EasyRecords:
    """`session_factory` 는 시험이 다른 DB 를 줄 때만 넘깁니다. 생략하면 앱의 DB 입니다."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = session_factory or get_session_factory()

    async def home(self, user_id: str, *, owner: bool) -> Tuple[List[repo.SessionRow], List[EasyAgentModel]]:
        """첫 화면의 (내 실행 기록, 내 에이전트). 주인은 conf.json 의 에이전트를 쓰므로 에이전트 목록은 비웁니다."""
        async with self._factory() as db:
            sessions = await repo.list_easy_sessions(db, user_id)
            agents = [] if owner else await repo.list_guest_agents(db, user_id)
        return sessions, agents

    async def save_guest_agent(self, user_id: str, draft: AgentDraft) -> EasyAgentModel:
        async with self._factory() as db:
            return await repo.save_guest_agent(db, user_id, draft)

    async def delete_guest_agent(self, user_id: str, agent_id: str) -> bool:
        async with self._factory() as db:
            return await repo.delete_guest_agent(db, user_id, agent_id)

    async def agent_choices(self, *, user_id: str, owner: bool, pool: Any) -> List[repo.Choice]:
        async with self._factory() as db:
            return await repo.agent_choices(db, user_id=user_id, owner=owner, pool=pool)

    async def create_session(
        self, *, user_id: str, guest: bool, title: str, choices: Sequence[repo.Choice], pool: Any,
    ) -> Tuple[str, str]:
        """잠긴 대화를 만듭니다: (대화 id, 작업 폴더)."""
        async with self._factory() as db:
            return await repo.create_easy_session(
                db, user_id=user_id, guest=guest, title=title, choices=choices, pool=pool,
            )

    async def open_session(self, user_id: str, session_id: str, *, owner: bool, pool: Any) -> Optional[EasySessionView]:
        """이 사람의 대화. 없거나 남의 것이면 None (주인은 모든 대화를 엽니다)."""
        async with self._factory() as db:
            session = await repo.owned_session(db, user_id, session_id, owner=owner)
            if session is None:
                return None
            return EasySessionView(
                session=session,
                agents=await session_roster_agents(db, session, pool),
                messages=await repo.load_messages(db, session_id),
            )
