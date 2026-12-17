"""체험 화면이 기록을 읽고 쓰는 입구(컨트롤러) `TrialRecords`.

동작 하나마다 DB 세션을 열고 닫으며, 실제 질의는 `db` 를 받는 저장소 함수(`store`·`auth`·`stats`·`catalog`·
`templates`)가 합니다. 화면(`app.trial.pages`, 로그인 폼 `app.trial.web`)은 `db` 도 SQLAlchemy 도 모릅니다.
끊긴 턴처럼 세 화면이 같이 쓰는 턴 단위의 일은 `app.services.turn_records.TurnRecords` 가 맡습니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.agents.personas import session_roster_agents
from app.database.models import SessionModel
from app.database.session import get_session_factory
from app.services.feed_messages import load_plain_messages
from app.trial import store
from app.trial.auth import LoginOutcome, login_or_register, record_saved_login, user_from_cookie
from app.trial.catalog import ResolvedTemplate, resolve_template
from app.trial.models import TrialSessionModel, TrialTemplateCopyModel
from app.trial.stats import UsageReport, usage_report
from app.trial.templates import TemplateError, TrialTemplate, create_trial_session


@dataclass(frozen=True)
class TrialSessionView:
    """체험 대화 화면을 처음 그리는 데 드는 값."""

    trial: TrialSessionModel
    session: SessionModel
    agents: List[Any]
    messages: List[Dict[str, Any]]
    resolved: Optional[ResolvedTemplate]


class TrialRecords:
    """`session_factory` 는 시험이 다른 DB 를 줄 때만 넘깁니다. 생략하면 앱의 DB 입니다."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = session_factory or get_session_factory()

    # ------------------------------------------------------------ 로그인

    async def visitor_from_cookie(self, cookie: Optional[str]) -> Optional[Tuple[str, str]]:
        """쿠키가 가리키는 방문자의 (id, 이름). 없거나 풀렸으면 None.

        저장된 로그인으로 들어온 것도 로그인이므로 마지막 로그인 시각을 적습니다 (`record_saved_login`).
        """
        async with self._factory() as db:
            user = await user_from_cookie(db, cookie)
            if user is None:
                return None
            await record_saved_login(db, user)
            return user.id, user.name

    async def login(self, name: str, pin: str, confirm: Optional[str], *, min_pin_length: int) -> LoginOutcome:
        async with self._factory() as db:
            return await login_or_register(db, name, pin, confirm, min_pin_length=min_pin_length)

    # ------------------------------------------------------------ 관리자

    async def usage_report(self) -> UsageReport:
        async with self._factory() as db:
            return await usage_report(db)

    async def unlock_user(self, user_id: str) -> bool:
        async with self._factory() as db:
            return await store.unlock_user(db, user_id)

    async def reset_pin(self, user_id: str) -> bool:
        async with self._factory() as db:
            return await store.reset_pin(db, user_id)

    # ------------------------------------------------------------ 템플릿·사본

    async def resolve_template(self, visitor_id: str, ref: str) -> Optional[ResolvedTemplate]:
        async with self._factory() as db:
            return await resolve_template(db, visitor_id, ref)

    async def copies(self, visitor_id: str) -> List[TrialTemplateCopyModel]:
        async with self._factory() as db:
            return await store.list_copies(db, visitor_id)

    async def copy_template(self, visitor_id: str, copy_id: str) -> Optional[TrialTemplate]:
        """방문자의 사본을 템플릿으로. 없거나 읽을 수 없으면 None."""
        async with self._factory() as db:
            copy = await store.get_copy(db, visitor_id, copy_id)
        try:
            return store.copy_template(copy) if copy is not None else None
        except TemplateError:
            return None

    async def create_copy(self, visitor_id: str, template: TrialTemplate, base_ref: str) -> TrialTemplateCopyModel:
        async with self._factory() as db:
            return await store.create_copy(db, visitor_id, template, base_ref)

    async def save_copy(self, visitor_id: str, copy_id: str, template: TrialTemplate) -> bool:
        """사본을 고친 템플릿으로 덮어씁니다. 그 사이 사본이 지워졌으면 False."""
        async with self._factory() as db:
            row = await store.get_copy(db, visitor_id, copy_id)
            if row is None:
                return False
            await store.save_copy(db, row, template)
            return True

    async def delete_copy(self, visitor_id: str, copy_id: str) -> bool:
        async with self._factory() as db:
            return await store.delete_copy(db, visitor_id, copy_id)

    # ------------------------------------------------------------ 대화

    async def sessions(self, visitor_id: str) -> List[store.SessionRow]:
        async with self._factory() as db:
            return await store.list_user_sessions(db, visitor_id)

    async def delete_session(self, visitor_id: str, session_id: str) -> bool:
        async with self._factory() as db:
            return await store.delete_trial_session(db, visitor_id, session_id)

    async def create_session(
        self, *, user_id: str, template: TrialTemplate, template_ref: str, values: Dict[str, str], pool: Any,
    ) -> str:
        """체험 대화를 만듭니다 (`templates.create_trial_session`). 값이 맞지 않으면 `TemplateError`."""
        async with self._factory() as db:
            return await create_trial_session(
                db, user_id=user_id, template=template, template_ref=template_ref, values=values, pool=pool,
            )

    async def open_session(self, visitor_id: str, session_id: str, pool: Any) -> Optional[TrialSessionView]:
        """방문자의 대화. 없거나 남의 것이면 None."""
        async with self._factory() as db:
            trial = await store.owned_session(db, visitor_id, session_id)
            session = await db.get(SessionModel, session_id) if trial is not None else None
            if trial is None or session is None:
                return None
            return TrialSessionView(
                trial=trial,
                session=session,
                agents=await session_roster_agents(db, session, pool),
                messages=await load_plain_messages(db, session_id),
                resolved=await resolve_template(db, visitor_id, trial.template_ref),
            )

    async def result(self, visitor_id: str, session_id: str) -> Tuple[store.SessionResult, Any]:
        """결과 탭: (대화 결과, 이 방문자가 남긴 의견 또는 None)."""
        async with self._factory() as db:
            return await store.session_result(db, session_id), await store.get_feedback(db, visitor_id, session_id)

    async def save_feedback(
        self, visitor_id: str, session_id: str, template_ref: str, rating: int, comment: str,
    ) -> None:
        async with self._factory() as db:
            await store.save_feedback(db, visitor_id, session_id, template_ref, rating, comment)
