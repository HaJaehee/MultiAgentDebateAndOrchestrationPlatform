"""한 턴을 처음부터 끝까지 돌리는 엔진: 준비 → 계획 → (승인) → 토론 → 합성.

일은 서비스(`recording`·`speech`·`conversation`·`turn_setup`)와 단계 실행기(`phases/`)가 합니다.
엔진은 그것들을 조립하고, 턴의 수명 — 작업 공간 런타임 대여와 반납, 턴 기록, 끊긴 턴의 재개 —
을 맡습니다.
"""

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy import delete, select, update

from app import workspace_checkpoint

from app.agents.consultation import consultation_scope
from app.agents.llm import LLMCaller
from app.agents.llm_loop import SPEECH_STATE_VERSION
from app.agents.llm_gate import LLM_HOLDER
from app.agents.llm_usage import Usage, measuring
from app.agents.pool import AgentPool, get_agent_pool
from app.config import resolve_workspace_dir
from app.database.models import (
    TURN_INTERRUPTED,
    TURN_RUNNING,
    TURN_UNFINISHED,
    SessionModel,
    SpeechDraftModel,
    ToolCallRecordModel,
    TurnModel,
    utc_now,
)
from app.database.session import get_session_factory
from app.events import EventCallback, EventType
from app.mcp.pool import get_runtime_pool
from app.orchestration import kernel_replay, ledger_history, project_instructions, speech_retry, turns
from app.orchestration.context import EngineContext
from app.orchestration.control import TurnControl
from app.orchestration.conversation import ConversationMemory
from app.orchestration.graph import GraphSpec, GraphTurnError, parse_graph
from app.orchestration.phases.debate import DebatePhaseExecutor
from app.orchestration.phases.planning import PlanningPhaseExecutor
from app.orchestration.phases.retry import SpeechRevisionExecutor
from app.orchestration.phases.synthesis import SynthesisPhaseExecutor
from app.orchestration.recording import TurnRecorder
from app.orchestration.speech import SpeechRunner
from app.orchestration.state import DebateMessage, DebateState
from app.orchestration.strategies import get_strategy, resolve_strategy_name
from app.orchestration.turn_setup import TurnPreparer, TurnSetup, new_state, restore_turn_state

logger = logging.getLogger(__name__)


def _queue_notice(on_event: Optional[EventCallback]) -> Optional[Callable[[int], Awaitable[None]]]:
    """대기열 순번 변동 시 UI에 상태를 브로드캐스트하는 콜백 (`MCPRuntimePool.acquire`의 `on_wait`)."""
    if on_event is None:
        return None

    async def notice(ahead: int) -> None:
        await on_event({"type": EventType.RUNTIME_QUEUED, "ahead": ahead})

    return notice


class OrchestratorEngine:
    """Multi-Agent Orchestration & Debate Execution Engine."""

    def __init__(self, agent_pool: Optional[AgentPool] = None, llm_caller: Optional[LLMCaller] = None):
        self.ctx = EngineContext(
            agent_pool=agent_pool or get_agent_pool(),
            llm_caller=llm_caller or LLMCaller(),
            session_factory=get_session_factory(),
        )
        self.recorder = TurnRecorder(self.ctx)
        self.speech = SpeechRunner(self.ctx, self.recorder)
        self.conversation = ConversationMemory(self.ctx)
        services = (self.ctx, self.recorder, self.speech, self.conversation)
        self.planning_phase = PlanningPhaseExecutor(*services)
        self.debate_phase = DebatePhaseExecutor(*services)
        self.synthesis_phase = SynthesisPhaseExecutor(*services)
        self.preparer = TurnPreparer(self.ctx, graph_for_turn=self.debate_phase.graph.graph_for_turn)
        self.revisions = SpeechRevisionExecutor(*services, preparer=self.preparer)
        self.kernel_replayer = kernel_replay.KernelReplayer(self.ctx, self.recorder)

    # 밖(MADOWarGame 구동기, 테스트)에서 쓰는 이름. 실제 값은 서비스들이 함께 보는 `ctx` 에 있습니다.
    @property
    def agent_pool(self) -> AgentPool:
        return self.ctx.agent_pool

    @property
    def llm_caller(self) -> LLMCaller:
        return self.ctx.llm_caller

    @llm_caller.setter
    def llm_caller(self, caller: LLMCaller) -> None:
        self.ctx.llm_caller = caller

    @property
    def session_factory(self):
        return self.ctx.session_factory

    # ------------------------------------------------------------------ 진행 중인 턴의 도구 보안

    async def set_tool_rules(self, session_id: str, grants: List[str], denials: List[str]) -> bool:
        """진행 중인 턴의 세션 도구 규칙을 갱신합니다. 실행 중인 턴이 없으면 False를 반환합니다.

        True 면 저장까지 게이트가 했습니다. 토론 중에는 게이트가 이 목록의 유일한
        기록자여야, 카드에서 방금 더한 규칙을 화면의 옛 목록이 덮지 않습니다.
        """
        gate = self.ctx.tool_gates.get(session_id)
        if gate is None:
            return False
        await gate.replace_rules(grants, denials)
        return True

    def set_tool_mode(self, session_id: str, mode: str) -> bool:
        """진행 중인 턴의 도구 보안 모드를 변경합니다. 실행 중인 턴이 없으면 False를 반환합니다.

        영속 저장은 UI(세션 DB)가 담당하며, 활성화된 게이트 인스턴스에 즉시 통지하여
        모드를 변경한 사용자가 다음 턴까지 대기할 필요 없이 즉시 적용되도록 합니다.
        """
        gate = self.ctx.tool_gates.get(session_id)
        if gate is None:
            return False
        gate.set_mode(mode)
        return True

    async def _session_workspace(self, session_id: str) -> Path:
        """이 대화가 쓰기로 한 작업 공간. 대화를 찾을 수 없으면 기본값."""
        async with self.session_factory() as db:
            res = await db.execute(
                select(SessionModel.workspace_dir).where(SessionModel.id == session_id)
            )
            return resolve_workspace_dir(res.scalar_one_or_none() or None)

    async def run_turn(
        self,
        session_id: str,
        user_prompt: str,
        on_event: Optional[EventCallback] = None,
        control: Optional[TurnControl] = None,
        skill_designations: Optional[Dict[str, List[str]]] = None,
        attachments: Optional[List[str]] = None,
    ) -> DebateState:
        """Executes a full multi-agent collaborative debate and synthesis turn.

        `skill_designations` 는 입력창에서 `@전문가 @스킬` 로 지정한 것입니다 (전문가 키 → 스킬).
        이 턴에 한해 그 전문가의 `allowed_skills` 밖이어도 주고, 발언마다 미리 불러 둡니다.

        `attachments` 는 입력창에서 @언급한 파일입니다 (작업 공간 기준 경로). 그 형식을 받도록 설정한
        에이전트에게만 이 턴의 발언마다 내용째 실립니다 (`app/agents/media.py`).

        `control` 이 주어지면 발언과 발언 사이마다 사용자의 정지 요청과 개입
        메모를 확인합니다. 정지는 태스크를 죽이는 것이 아니라 남은 라운드를
        건너뛰고 최종 합성으로 넘어가는 것이라, 지금까지의 토론으로도 산출물이
        나옵니다.

        **이 대화의 작업 공간에 해당하는 MCP 런타임을 빌린 채로** 돕니다.
        filesystem 은 허용 경로를 argv 로, sandbox 는 `SANDBOX_WORKSPACE` 를 env 로
        기동 시점에 받으므로 폴더마다 프로세스 묶음이 따로 있어야 합니다. 같은
        폴더를 쓰는 다른 대화가 이미 빌려 놓았으면 그것을 함께 씁니다.

        반납은 턴이 **어떻게 끝나든** 일어나야 합니다 — 정상 종료, 사용자 정지,
        취소, 예외 전부. 반납을 놓치면 그 런타임은 아무도 안 쓰는 채로 종료 때까지
        남고, 그만큼 다음 대화가 쓸 자리가 줄어듭니다.

        턴은 기록으로 남습니다 (`TurnModel`, ADR-024). 예외로 멈추면 "실패" 로 적고, 취소되면
        (서버 종료·긴급 종료) 그대로 둡니다 — 서버 종료였다면 다음 기동이 "끊김" 으로 적고,
        긴급 종료였다면 부른 쪽이 턴째로 지웁니다.
        """
        turn_id = str(uuid.uuid4())
        workspace = await self._session_workspace(session_id)
        return await self._recorded_turn(
            session_id, turn_id, workspace, on_event, control,
            lambda usage: self._run_turn(
                session_id, user_prompt, workspace, turn_id, on_event, control,
                skill_designations=skill_designations, attachments=attachments, usage=usage,
            ),
        )

    async def resume_turn(
        self,
        session_id: str,
        turn_id: str,
        mode: str,
        on_event: Optional[EventCallback] = None,
        control: Optional[TurnControl] = None,
    ) -> DebateState:
        """끊긴 턴을 다시 세워 마무리하거나(`finish`) 이어 갑니다(`continue`) (ADR-024).

        * `finish` — 기록된 발언만으로 합성합니다. 정지와 같은 의미라 합의로 적지 않고, 합성
          지시와 보고서에 서버 중단으로 덜 논의되었다고 적습니다.
        * `continue` — 기록에서 어디까지 돌았는지 다시 계산해 남은 발언부터 이어 갑니다.
        * `replay` — `continue`와 동일하되, 세션 재개에 앞서 이번 턴에서 정상 완료된 커널 코드 셀들을 선별 재실행합니다 (ADR-046).

        참여자·전략·라운드 수·지침·작업 공간은 **그 턴이 시작될 때의 구성**(`TurnModel.config`)을
        따릅니다. 끊긴 사이에 로스터를 바꿨더라도 그 턴은 시작할 때의 모습으로 마칩니다.
        """
        if mode not in ("finish", "continue", "replay"):
            raise ValueError(f"알 수 없는 재개 방식입니다: {mode}")
        async with self.session_factory() as db:
            turn = await db.get(TurnModel, turn_id)
            if turn is None or turn.session_id != session_id:
                raise ValueError("이어 갈 턴을 찾지 못했습니다.")
            if turn.status not in TURN_UNFINISHED:
                raise ValueError(f"끊긴 턴이 아닙니다 (상태: {turn.status}).")
            workspace = resolve_workspace_dir((turn.config or {}).get("workspace_dir") or None)

        return await self._recorded_turn(
            session_id, turn_id, workspace, on_event, control,
            lambda usage: self._resume_turn(
                session_id, turn_id, mode, workspace, on_event, control, usage=usage,
            ),
        )

    async def retry_speech(
        self,
        session_id: str,
        message_id: str,
        *,
        connection: str = speech_retry.OWN_CONNECTION,
        instruction: str = "",
        on_event: Optional[EventCallback] = None,
        control: Optional[TurnControl] = None,
    ) -> DebateMessage:
        """끝난 턴의 전문가 발언 하나만 다시 실행합니다 (ADR-036). 다른 발언과 합성은 다시 돌지 않습니다.

        `connection` 은 이 대화에서 고른 연결의 이름표(`speech_retry.connection_choices`), `instruction` 은 유저가
        이번 시도에만 더하는 지침입니다. 응답을 받지 못하면 지금 발언은 그대로 두고 실패한 시도만 버전으로 남습니다.
        """
        async def action(db, session_model, turn, row, workspace, usage) -> DebateMessage:
            return await self.revisions.retry(
                db, session_model, turn, row, workspace,
                connection=connection, instruction=instruction,
                control=control, on_event=on_event, usage=usage,
            )

        return await self._revising_speech(session_id, message_id, on_event, action)

    async def restore_speech(
        self,
        session_id: str,
        message_id: str,
        version: int,
        *,
        on_event: Optional[EventCallback] = None,
    ) -> None:
        """발언을 지난 버전으로 되돌립니다 (ADR-036). LLM 은 결정 장부를 맞출 때만 부릅니다."""
        async def action(db, session_model, turn, row, workspace, usage) -> None:
            await self.revisions.restore(db, session_model, turn, row, workspace, version, on_event=on_event)

        await self._revising_speech(session_id, message_id, on_event, action)

    async def _revising_speech(
        self,
        session_id: str,
        message_id: str,
        on_event: Optional[EventCallback],
        action: Callable[..., Awaitable[Any]],
    ) -> Any:
        """발언 하나를 고치는 실행의 수명 — 대상 확인, 그 턴의 작업 공간 런타임 대여와 반납, 체크포인트.

        턴을 새로 열거나 턴의 상태를 바꾸지 않습니다. 이 일이 실패해도 그 턴은 끝난 턴 그대로입니다.
        """
        async with self.session_factory() as db:
            _row, turn = await speech_retry.load_target(db, session_id, message_id)
            workspace = resolve_workspace_dir((turn.config or {}).get("workspace_dir") or None)
            turn_id = turn.id
            latest = await db.scalar(
                select(TurnModel.id).where(TurnModel.session_id == session_id)
                .order_by(TurnModel.started_at.desc()).limit(1)
            )

        async with self._runtime_lease(session_id, workspace, on_event):
            with measuring() as usage:
                async with self.session_factory() as db:
                    session_model = await db.get(SessionModel, session_id)
                    row, turn = await speech_retry.load_target(db, session_id, message_id)
                    result = await action(db, session_model, turn, row, workspace, usage)
            # 마지막 턴이면 "이 턴이 바꾼 파일" 에 이번 도구 실행을 포함합니다. 지난 턴의 끝 지점을 옮기면 그 뒤
            # 턴의 변경까지 그 턴의 것이 되므로 건드리지 않습니다.
            if turn_id == latest:
                await self._close_checkpoint(workspace, turn_id, on_event)
            return result

    async def _run_turn(
        self,
        session_id: str,
        user_prompt: str,
        workspace: Path,
        turn_id: str,
        on_event: Optional[EventCallback] = None,
        control: Optional[TurnControl] = None,
        *,
        skill_designations: Optional[Dict[str, List[str]]] = None,
        attachments: Optional[List[str]] = None,
        usage: Optional[Usage] = None,
    ) -> DebateState:
        """`run_turn` 의 본문. 런타임은 이미 빌린 상태로 들어옵니다."""
        async with self.session_factory() as db:
            # 1. Load session config from DB
            stmt = select(SessionModel).where(SessionModel.id == session_id)
            res = await db.execute(stmt)
            session_model = res.scalar_one_or_none()
            if not session_model:
                raise ValueError(f"Session with ID '{session_id}' not found.")

            # 그래프를 검사하고 참여자를 세웁니다. 돌 수 없는 턴이면 사용자 발언을 기록하기
            # **전에** 여기서 멈춥니다 — 답 없는 요청이 다음 턴의 맥락에 끼어들지 않게.
            setup = await self.preparer.setup(
                db, session_model, control=control, on_event=on_event,
                skill_designations=skill_designations, attachments=attachments,
            )

            # 작업 공간 AGENTS.md (ADR-064). 처음 보거나 바뀐 파일이면 사람에게 묻고, 고른 판을 이 턴에 고정합니다.
            # 사용자 발언을 기록하기 전이라 턴 구성에 함께 적힙니다.
            setup.project_instructions = await project_instructions.resolve_for_turn(
                db, session_model, workspace, control, on_event,
            )

            # 2. Initialize Debate State
            state = new_state(session_id, user_prompt, workspace, setup)
            state.turn_id = turn_id
            if usage is not None:
                state.usage = usage

            # 이전 턴의 대화 기록을 DB에서 로드하여 대화 맥락을 보존합니다.
            state.messages.extend(await self.recorder.load_history(db, session_id))
            # 여기서부터가 이번 턴입니다. 산출물은 이 뒤의 발언에서만 모읍니다.
            state.turn_message_start = len(state.messages)
            self.conversation.load_memory(state, session_model)

            # 끊긴 채로 둔 턴이 있으면 버린 것으로 적습니다. 기록은 남기되 더는 묻지 않습니다.
            try:
                if await turns.abandon_unfinished(db, session_id):
                    await db.commit()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 적지 못해도 새 턴은 돕니다
                logger.warning(f"Could not mark earlier unfinished turns as abandoned: {exc}")
                await db.rollback()

            # 3. Record User Message in DB
            #
            # 본 요청이 커밋된 시각이 해당 턴의 공식 시작 시각입니다. 최종 보고서의 총 소요 시간은
            # 이 시각을 기준으로 산출되어, 보고서를 열람하는 사용자가 요청 시각부터 합성 완료까지의
            # 경과 시간을 일관되게 재확인할 수 있습니다. 턴 메타데이터는 시작 요청과 동일 트랜잭션에 기록됩니다.
            turn_config = setup.config(workspace)
            opening = await self.recorder.record_user_message(
                db=db,
                state=state,
                content=user_prompt,
                round_number=0,
                on_event=on_event,
                kind=turns.KIND_OPENING,
                extra_rows=lambda msg_id, at: [TurnModel(
                    id=turn_id,
                    session_id=session_id,
                    status=TURN_RUNNING,
                    phase="planning",
                    opening_message_id=msg_id,
                    config=turn_config,
                    started_at=at,
                )],
            )
            turn_started_at = opening.started_at
            if on_event:
                await on_event({"type": EventType.TURN_OPENED, "turn_id": turn_id, "resumed": False})

            # 에이전트 작업 시작 전 워크스페이스 스냅샷을 생성합니다 (`app/workspace_checkpoint.py`).
            start = await self._snapshot(workspace, turn_id, workspace_checkpoint.START)
            if start:
                await self.recorder.set_turn(db, state, checkpoint={"start": start})

            # 4. Phase 1: Master Orchestrator Goal Analysis & Planning
            # 오케스트레이터를 쓰지 않는 전략(단일 에이전트 채팅, ADR-067)은 계획과 승인 없이 곧바로 발언합니다.
            plan_message = None
            if state.orchestrated:
                plan_message = await self.planning_phase.plan(db, state, setup, on_event=on_event, control=control)

                # 4-b. 계획 승인 (ADR-028). 사용자가 계획을 검토·승인하기 전에는 토론 발언을 개시하지 않습니다.
                # 수정을 요청하면 계획이 다시 쓰이므로, 토론은 여기서 돌려받은 계획에서 시작합니다.
                plan_message = await self.planning_phase.approve_plan(
                    db, state, setup, plan_message, on_event=on_event, control=control,
                )

            # 5. Phase 2: Multi-Round Specialist Debate Loop
            await self.recorder.set_turn(db, state, phase="debating")
            stopped_early = await self._run_debate(
                db, state, setup,
                session_id=session_id, turn_id=turn_id, workspace=workspace,
                start_id=(
                    plan_message.id
                    if plan_message is not None and plan_message.msg_type != "error"
                    else opening.id
                ),
                control=control, on_event=on_event,
            )

            # 6. Phase 3: Final Consensus & Artifact Synthesis (오케스트레이터가 없는 턴은 합성 없이 마칩니다)
            await self.synthesis_phase.conclude(
                db, state, setup, stopped_early=stopped_early, turn_started_at=turn_started_at,
                control=control, on_event=on_event,
            )
            return state

    async def _resume_turn(
        self,
        session_id: str,
        turn_id: str,
        mode: str,
        workspace: Path,
        on_event: Optional[EventCallback],
        control: Optional[TurnControl],
        *,
        usage: Optional[Usage] = None,
    ) -> DebateState:
        """`resume_turn` 의 본문. 런타임은 이미 빌린 상태로 들어옵니다.

        기록으로 턴을 다시 세우고(`_rebuild_turn`), 끊긴 시간을 적어 다시 열고(`_reopen_turn`), 이어 쓸 발언 초안을
        고른 뒤(`_take_resume_drafts`), 끊긴 발언을 안내합니다. 그다음 `finish` 면 바로 합성하고, 아니면 커널을
        되살리고 남은 토론을 이어 간 뒤(`_continue_debate`) 합성합니다.
        """
        async with self.session_factory() as db:
            session_model = await db.get(SessionModel, session_id)
            turn = await db.get(TurnModel, turn_id)
            if session_model is None or turn is None:
                raise ValueError("이어 갈 턴을 찾지 못했습니다.")
            setup, state, opening = await self._rebuild_turn(
                db, session_model, turn, workspace, control=control, on_event=on_event, usage=usage,
            )
            orphans, server_restarted = await self._reopen_turn(db, turn, state, mode, on_event=on_event)
            owned = await self._take_resume_drafts(db, state, turn_id, mode)

            # 미완료 발언에서 실행된 도구 로그는 "중단됨" 안내와 연계됩니다. 해당 발언 본문은
            # DB에 커밋되지 않아 보존되지 않음을 명시합니다. 턴 재개 시 해당 에이전트가 재발언할 때
            # 이 도구 실행 이력을 맥락으로 전달합니다.
            redo = await self.recorder.note_interrupted_speeches(
                db, state, setup, [o for o in orphans if o.id not in owned], on_event=on_event,
            )

            if mode == "finish":
                # 정지와 같은 의미입니다. 기록된 발언만으로 합성하고, 합의로 적지 않습니다.
                state.interrupted = True
                await self.recorder.set_turn(db, state, phase="debating")
                await self.synthesis_phase.conclude(
                    db, state, setup, stopped_early=True, turn_started_at=opening.started_at,
                    control=control, on_event=on_event,
                )
                return state

            if not turns.can_continue(setup.strategy_name, turn.phase):
                raise ValueError("이 전략의 턴은 아직 이어서 진행할 수 없습니다. 지금까지로 결론을 내거나 버려 주십시오.")

            await self._restore_kernels(
                db, state, setup, workspace, mode, server_restarted, control=control, on_event=on_event,
            )

            if turn.phase == "synthesizing":
                # 토론은 끝났고 합성만 남았습니다. 정지로 덜 논의된 턴이었는지는 턴 기록이 압니다.
                stopped_early = bool(turn.stopped_early)
            else:
                stopped_early = await self._continue_debate(
                    db, state, setup, turn, opening, workspace, redo, control=control, on_event=on_event,
                )
            await self.synthesis_phase.conclude(
                db, state, setup, stopped_early=stopped_early, turn_started_at=opening.started_at,
                control=control, on_event=on_event,
            )
            return state

    async def _rebuild_turn(
        self,
        db,
        session_model: SessionModel,
        turn: TurnModel,
        workspace: Path,
        *,
        control: Optional[TurnControl],
        on_event: Optional[EventCallback],
        usage: Optional[Usage],
    ) -> Tuple[TurnSetup, DebateState, DebateMessage]:
        """`(구성, 상태, 턴을 연 요청)`. 그 턴이 시작될 때의 구성(`TurnModel.config`)과 기록으로 상태를 다시 세웁니다.

        `state.turn_message_start` 가 이 턴의 첫 발언 위치입니다.
        """
        config = dict(turn.config or {})
        # 그래프는 그 턴이 시작될 때 고정해 둔 것입니다. 파일은 그 사이 바뀌었을 수 있습니다.
        # 오케스트레이터가 그린 그래프는 턴의 기록에 있어 토론에 들어갈 때 읽습니다 (`GraphDrafter`).
        graph_spec: Optional[GraphSpec] = None
        if get_strategy(resolve_strategy_name(config.get("strategy"))).uses_graph_file:
            if not session_model.graph_snapshot:
                raise GraphTurnError("이 턴이 돌던 그래프의 기록이 없어 다시 세울 수 없습니다.")
            graph_spec = parse_graph(session_model.graph_snapshot)
        setup = await self.preparer.setup(
            db, session_model, control=control, on_event=on_event,
            config=config, graph_spec=graph_spec,
        )

        history = await self.recorder.load_history(db, session_model.id, tools_for_turn=turn.id)
        start = next((i for i, m in enumerate(history) if m.id == turn.opening_message_id), None)
        if start is None:
            raise ValueError("이 턴을 연 요청이 기록에 없어 다시 세울 수 없습니다.")
        opening = history[start]

        state = new_state(session_model.id, opening.content, workspace, setup)
        state.turn_id = turn.id
        if usage is not None:
            # 중단 전까지 누적된 사용량에 이어서 측정합니다.
            usage.add(Usage.of(turn.usage))
            state.usage = usage
        state.messages = history
        state.turn_message_start = start
        self.conversation.load_memory(state, session_model)
        restore_turn_state(state)
        return setup, state, opening

    async def _reopen_turn(
        self, db, turn: TurnModel, state: DebateState, mode: str, *, on_event: Optional[EventCallback],
    ) -> Tuple[List[ToolCallRecordModel], bool]:
        """턴을 다시 '실행 중' 으로 적고 알립니다. `(발언에 붙지 못한 도구 기록, 서버가 다시 시작돼 끊긴 턴인지)`.

        끊긴 채로 있던 시간을 셉니다. 보고서의 총 경과에 "그중 서버 중단" 으로 함께 적습니다.
        """
        start = state.turn_message_start
        orphans = list((await db.execute(
            select(ToolCallRecordModel)
            .where(ToolCallRecordModel.turn_id == turn.id, ToolCallRecordModel.message_id.is_(None))
            .order_by(ToolCallRecordModel.created_at)
        )).scalars().all())
        stopped_at = turns.last_activity(turn, state.messages[start:], [o.created_at for o in orphans])
        paused = int((utc_now() - stopped_at).total_seconds()) if stopped_at is not None else 0
        server_restarted = turn.status == TURN_INTERRUPTED
        turn.status = TURN_RUNNING
        turn.error = ""
        turn.paused_seconds = int(turn.paused_seconds or 0) + max(0, paused)
        turn.resumed_count = int(turn.resumed_count or 0) + 1
        await db.commit()
        state.paused_seconds = turn.paused_seconds
        state.resumed_count = turn.resumed_count
        if on_event:
            # 끊기기 전의 기록도 싣습니다. 러너의 스냅샷이 턴 전체를 들고 있어야, 이어 가는 중에
            # 새로고침한 화면이 그래프 진행 표시를 처음부터 다시 그립니다.
            await on_event({
                "type": EventType.TURN_OPENED, "turn_id": turn.id, "resumed": True, "mode": mode,
                "messages": [m.model_dump() for m in state.messages[start:]],
            })
        return orphans, server_restarted

    @staticmethod
    async def _take_resume_drafts(db, state: DebateState, turn_id: str, mode: str) -> Set[str]:
        """도구 단위로 이어 갈 발언의 초안을 `state.resume_drafts` 에 싣고, 그 초안이 가진 도구 기록 id 를 돌려줍니다 (ADR-025).

        이어 가기에서만 씁니다 — 결론 내기는 발언을 더 하지 않으므로, 초안이 들고 있던 도구 기록도 "끊김" 안내로
        돌립니다. 쓰지 않는 초안(결론 내기, 옛 형식)은 지웁니다.
        """
        drafts = (await db.execute(
            select(SpeechDraftModel).where(SpeechDraftModel.turn_id == turn_id)
        )).scalars().all()
        usable = [
            d for d in drafts
            if mode != "finish" and (d.state or {}).get("version") == SPEECH_STATE_VERSION
        ]
        state.resume_drafts = {
            turns.draft_key(d.agent_key, d.kind, d.round_number, d.graph_node_id): {
                "id": d.id, "agent_key": d.agent_key, "kind": d.kind, "started_at": d.started_at,
                "state": d.state,
            }
            for d in usable
        }
        stale = [d.id for d in drafts if d not in usable]
        if stale:
            await db.execute(delete(SpeechDraftModel).where(SpeechDraftModel.id.in_(stale)))
            await db.commit()
        return {rid for d in usable for rid in (d.state or {}).get("tool_record_ids") or []}

    async def _continue_debate(
        self,
        db,
        state: DebateState,
        setup: TurnSetup,
        turn: TurnModel,
        opening: DebateMessage,
        workspace: Path,
        redo: Any,
        *,
        control: Optional[TurnControl],
        on_event: Optional[EventCallback],
    ) -> bool:
        """합성 전에 끊긴 턴의 남은 부분(계획, 승인, 토론)을 이어 갑니다. 정지 등으로 일찍 끝났으면 True."""
        # 계획이 기록되기 전에 끊겼으면 계획부터 다시 합니다.
        plan_expected = state.orchestrated and (setup.graph_spec is None or setup.graph_spec.start.plan)
        if plan_expected and not turns.count_kind(state.messages[state.turn_message_start:], turns.KIND_PLAN):
            await self.planning_phase.plan(db, state, setup, on_event=on_event, control=control)
        # 승인을 받기 전에 끊긴 턴은 (답이 없어 멈춰 둔 턴도) 승인부터 다시 받습니다
        # (ADR-028). 토론에 들어간 뒤에 끊긴 턴은 이미 승인됐거나 승인 없이 시작한 것입니다.
        if (
            turn.phase in ("planning", "approval")
            and state.plan_index is not None and state.approval_index is None
        ):
            await self.planning_phase.approve_plan(
                db, state, setup, state.messages[state.plan_index],
                on_event=on_event, control=control,
            )
        await self.recorder.set_turn(db, state, phase="debating")
        # 중단되기 전의 발언들을 장부에 먼저 반영하고 재개합니다 (라운드 도중 중단되었을 경우
        # 해당 라운드 내용이 아직 장부에 없을 수 있습니다). 신규 발언이 없다면 호출하지 않습니다.
        await self.conversation.update_ledger(
            db=db, state=state, orchestrator=setup.orchestrator, on_event=on_event, reason="재개",
            kind=ledger_history.KIND_RESUME,
        )
        stopped_early = await self._run_debate(
            db, state, setup,
            session_id=turn.session_id, turn_id=turn.id, workspace=workspace,
            start_id=(
                state.messages[state.plan_index].id
                if state.plan_index is not None else opening.id
            ),
            control=control, on_event=on_event,
            resume=True, redo=redo,
        )
        # 정지 등으로 다시 불리지 않은 발언의 초안은, 그 도구 기록을 "끊김" 안내로 돌립니다.
        # 합성의 초안은 바로 아래 합성이 씁니다.
        await self.recorder.settle_drafts(db, state, setup, on_event=on_event, keep=(turns.KIND_SYNTHESIS,))
        return stopped_early

    async def _run_debate(
        self,
        db,
        state: DebateState,
        setup: TurnSetup,
        *,
        session_id: str,
        turn_id: str,
        workspace: Path,
        start_id: str,
        control: Optional[TurnControl],
        on_event: Optional[EventCallback],
        resume: bool = False,
        redo: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> bool:
        """토론 단계 하나 — 동료 자문 범위 안에서 라운드를 돌리고, 끝 경계를 찍습니다.

        새 턴과 이어 가는 턴이 함께 씁니다. `start_id` 는 토론이 시작되는 메시지(계획 또는 첫
        유저 메시지)입니다. 사용자가 멈췄으면 True 를 돌려줍니다.
        """
        with consultation_scope(
            setup.active_agents,
            pool=setup.consult_pool,
            llm_caller=self.llm_caller,
            custom_instructions=setup.custom_instructions,
            session_id=session_id,
            mcp=self.ctx.mcp_for(state),
            tool_gate=self.ctx.gate_for(state),
            on_event=on_event,
        ):
            stopped_early = await self.debate_phase.debate(
                db, state, setup, control=control, on_event=on_event,
                start_value=[start_id],
                resume=resume, redo=redo,
                mark_boundary=partial(self._round_boundary, workspace, session_id, turn_id, on_event),
            )
        await self._mark_boundary(workspace, turn_id, workspace_checkpoint.DEBATE_END)
        return stopped_early

    async def _restore_kernels(
        self,
        db,
        state: DebateState,
        setup: TurnSetup,
        workspace: Path,
        mode: str,
        server_restarted: bool,
        *,
        control: Optional[TurnControl],
        on_event: Optional[EventCallback],
    ) -> None:
        """커널 복구 전략을 수립하고, 초안을 통해 재개되는 발언 프롬프트에 커널 상태를 전달합니다 (ADR-046).

        발언 초안의 대화 기록에는 소멸된 변수를 정의한 코드가 그대로 남아 있어, 사전에 안내하지 않으면 모델이
        해당 변수가 메모리에 존재한다고 오판하기 때문입니다. 단, 런타임 예외로 중단된 턴은 프로세스 커널이 살아있으므로
        `continue` 모드 시 추가 경고를 생략합니다.
        """
        if mode == "replay":
            notes = await self.kernel_replayer.replay(db, state, setup, workspace, control=control, on_event=on_event)
        elif server_restarted:
            cells = await turns.turn_kernel_cells(
                db, state.session_id, state.turn_id, state.messages[state.turn_message_start:],
            )
            notes = {key: kernel_replay.KERNEL_LOST_NOTE for key in kernel_replay.agents_of(cells)}
        else:
            notes = {}
        for draft in state.resume_drafts.values():
            note = notes.get(draft["agent_key"])
            if note:
                draft["state"] = {**draft["state"], "kernel_note": note}

    # ------------------------------------------------------------ MCP 런타임 슬롯 관리

    @asynccontextmanager
    async def _runtime_lease(
        self,
        session_id: str,
        workspace: Path,
        on_event: Optional[EventCallback],
        control: Optional[TurnControl] = None,
    ) -> AsyncIterator[None]:
        """이 대화가 LLM 을 부르는 동안의 수명 — 대기열 표시, 작업 공간 런타임 대여와 반납.

        `LLM_HOLDER` 는 이 실행의 LLM 호출이 어느 대화의 것인지 서버 전체 동시 요청 상한의 대기열에
        보이게 합니다. 병렬 발언 태스크는 만들어질 때 이 값을 물려받습니다.

        반납은 **어떻게 끝나든** 일어나야 합니다 — 정상 종료, 사용자 정지, 취소, 예외 전부. 반납을 놓치면
        그 런타임은 아무도 안 쓰는 채로 종료 때까지 남고, 그만큼 다음 대화가 쓸 자리가 줄어듭니다.
        빌리는 데 실패하면 반납할 것이 없습니다.
        """
        holder_token = LLM_HOLDER.set(session_id)
        pool = get_runtime_pool()
        try:
            await self._borrow_runtime(workspace, session_id, on_event, control)
            try:
                yield
            finally:
                self.ctx.tool_gates.pop(session_id, None)
                await pool.release(session_id, workspace)
        finally:
            LLM_HOLDER.reset(holder_token)

    async def _recorded_turn(
        self,
        session_id: str,
        turn_id: str,
        workspace: Path,
        on_event: Optional[EventCallback],
        control: Optional[TurnControl],
        body: Callable[[Usage], Awaitable[DebateState]],
    ) -> DebateState:
        """턴 하나(새 턴이든 이어 가는 턴이든)를 런타임을 빌린 채로 돌리고 끝을 기록합니다.

        턴의 모든 LLM 호출 사용량을 잽니다 (`llm_usage`). 병렬 발언 태스크도 이 측정을 물려받습니다.
        예외로 멈추면 "실패" 로 적고 그때까지의 작업 공간 체크포인트를 닫습니다. 취소(서버 종료·긴급
        종료)는 적지 않고 그대로 올립니다.
        """
        async with self._runtime_lease(session_id, workspace, on_event, control):
            try:
                with measuring() as usage:
                    state = await body(usage)
            except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:  # noqa: BLE001 - 적고 그대로 올립니다
                await self.recorder.mark_turn_failed(turn_id, exc)
                await self._close_checkpoint(workspace, turn_id, on_event)
                raise
            await self._close_checkpoint(workspace, turn_id, on_event, state)
            return state

    @staticmethod
    async def _borrow_runtime(
        workspace: Path,
        session_id: str,
        on_event: Optional[EventCallback],
        control: Optional[TurnControl] = None,
    ) -> None:
        """현재 턴의 작업 공간 MCP 런타임을 획득합니다. 슬롯 부족 시 대기열에 진입하며, 중단 요청 시 실행을 취소합니다."""
        await get_runtime_pool().acquire(
            workspace, holder=session_id,
            on_wait=_queue_notice(on_event),
            should_abort=(lambda: control.stop_requested) if control is not None else None,
        )

    async def _round_boundary(
        self, workspace: Path, session_id: str, turn_id: str, on_event: Optional[EventCallback], name: str,
    ) -> None:
        """라운드/단계 시작 시 경계 스냅샷을 기록하고, 대기열 대기 발생 시 슬롯을 협업적으로 양보합니다 (ADR-044)."""
        await self._mark_boundary(workspace, turn_id, name)
        await get_runtime_pool().yield_slot(workspace, session_id, on_wait=_queue_notice(on_event))

    # ------------------------------------------------------------ 작업 공간 체크포인트

    @staticmethod
    async def _snapshot(workspace: Path, turn_id: str, which: str) -> Optional[str]:
        """현재 워크스페이스 상태를 해당 턴의 체크포인트 `which`(start/end)로 기록합니다 (실패해도 턴 진행은 유지)."""
        try:
            return await asyncio.to_thread(
                workspace_checkpoint.snapshot, workspace, workspace_checkpoint.turn_ref(turn_id, which),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 스냅샷 실패가 턴 실행을 중단시키지 않도록 격리
            logger.warning(f"Could not checkpoint the workspace {workspace} ({which} of turn {turn_id}): {exc}")
            return None

    async def _mark_boundary(self, workspace: Path, turn_id: str, name: str) -> None:
        """라운드 및 적응형 그래프 단계 경계 스냅샷 기록 (ADR-043). 중단 후 재개된 턴은 이전 경계를 덮어쓰지 않습니다."""
        ref = workspace_checkpoint.turn_ref(turn_id, name)
        try:
            if await asyncio.to_thread(workspace_checkpoint.resolve, workspace, ref):
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 스냅샷 실패가 턴 실행을 중단시키지 않도록 격리
            logger.warning(f"Could not read the workspace checkpoint {ref}: {exc}")
            return
        await self._snapshot(workspace, turn_id, name)

    async def _close_checkpoint(
        self,
        workspace: Path,
        turn_id: str,
        on_event: Optional[EventCallback],
        state: Optional[DebateState] = None,
    ) -> None:
        """턴 종료 시점의 워크스페이스 스냅샷을 기록하고, 시작 시점과 비교한 변경 파일 수를 턴 레코드에 저장한 뒤 이벤트를 발행합니다.

        실패한 턴의 경우에도 실패 전까지 수정된 파일을 복원할 수 있도록 체크포인트를 기록합니다. 시작 스냅샷이
        없으면(git 미지원 또는 초기 중단) 기록을 생략합니다.
        """
        try:
            start = await asyncio.to_thread(
                workspace_checkpoint.resolve, workspace,
                workspace_checkpoint.turn_ref(turn_id, workspace_checkpoint.START),
            )
            if not start:
                return
            end = await self._snapshot(workspace, turn_id, workspace_checkpoint.END)
            if not end:
                return
            changed = await asyncio.to_thread(workspace_checkpoint.changes, workspace, start, end)
            count = len(changed) if changed is not None else None
            async with self.session_factory() as db:
                await db.execute(
                    update(TurnModel).where(TurnModel.id == turn_id)
                    .values(checkpoint={"start": start, "end": end, "changed": count})
                )
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 스냅샷 실패가 턴 실행을 중단시키지 않도록 격리
            logger.warning(f"Could not close the workspace checkpoint of turn {turn_id}: {exc}")
            return
        if on_event:
            synthesis: Any = None
            if state is not None:
                synthesis = turns.closing_message(
                    state.messages[state.turn_message_start:], orchestrated=state.orchestrated,
                )
            await on_event({
                "type": EventType.WORKSPACE_CHECKPOINTED,
                "turn_id": turn_id,
                "changed": count,
                "message_id": synthesis.id if synthesis is not None else None,
            })


_orchestrator_engine: Optional[OrchestratorEngine] = None


def get_orchestrator_engine() -> OrchestratorEngine:
    global _orchestrator_engine
    if _orchestrator_engine is None:
        _orchestrator_engine = OrchestratorEngine()
    return _orchestrator_engine
