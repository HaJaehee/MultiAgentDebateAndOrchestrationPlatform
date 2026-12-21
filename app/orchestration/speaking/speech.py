"""단일 에이전트 발언 생명주기 관리: 스트리밍, 도구 실행 로그, 한도 결정 요청, 확정 커밋 처리.

LLM 이 응답하지 못하거나 발언이 오류로 끊기면, 대신 지어내지 않고 그 사실을 적은 실패 발언을
남긴 뒤 토론을 이어 갑니다.
"""

import asyncio
import logging
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple

from app.agents.llm import fallback as llm_fallback, usage as llm_usage
from app.agents.base import Agent
from app.agents.llm.types import LLMUnavailableError
from app.agents.media import attachments_for, recording_sent
from app.agents.skills import with_designated_skills
from app.common.names import ORCHESTRATOR_KEY
from app.database.models import utc_now
from app.common.events import EventCallback, EventType
from app.orchestration import session_title, turns
from app.orchestration.speaking import speech_asks, speech_comments, speech_evidence
from app.orchestration.context import EngineContext
from app.orchestration.gates.control import TurnControl
from app.orchestration.recording import TurnRecorder
from app.orchestration.speaking.speech_live import LiveSpeech
from app.orchestration.speaking.speech_retry import SpeechRevision
from app.orchestration.state import DebateMessage, DebateState

logger = logging.getLogger(__name__)


class SpeechRunner:
    """한 에이전트의 발언을 스트리밍하고, 도구 호출을 기록하고, 확정본을 기록합니다.

    한도(도구 호출 상한·컨텍스트 창)에 닿으면 사람에게 묻는 통로도 여기서 만듭니다.
    """

    def __init__(self, ctx: EngineContext, recorder: TurnRecorder) -> None:
        self.ctx = ctx
        self.recorder = recorder

    @staticmethod
    def unavailable_notice(agent: Agent, exc: LLMUnavailableError, streamed: str) -> str:
        """응답을 받지 못했을 때 화면과 기록에 남는 문구.

        여기서 그럴듯한 대체 발언을 만들어 내면 다음 에이전트의 입력과 최종 합성
        보고서까지 그 거짓말 위에 쌓입니다. 못 받았다고 적는 편이 낫습니다.
        """
        notice = (
            f"> ⚠️ **연결 끊김 — {agent.name} 의 발언을 받지 못했습니다.**\n"
            f">\n"
            f"> - 모델: `{exc.model}`\n"
            f"> - 엔드포인트: `{exc.endpoint}`\n"
            f"> - 원인: `{exc.reason}`\n"
            f">\n"
            f"> 이 자리에 들어갈 내용을 임의로 생성하지 않았습니다. "
            f"엔드포인트를 복구하신 후 같은 요청을 다시 전달해 주십시오."
        )
        if streamed.strip():
            return (
                f"{streamed.rstrip()}\n\n---\n\n{notice}\n>\n"
                f"> (위 본문은 연결이 끊기기 전까지 수신된 내용입니다.)"
            )
        return notice

    @staticmethod
    def crashed_notice(agent: Agent, exc: BaseException, streamed: str) -> str:
        """발언이 예기치 못한 오류로 끊겼을 때 화면과 기록에 남는 문구.

        `LLMUnavailableError` 는 "엔드포인트에 닿지 못했다" 는 알려진 실패이고,
        이쪽은 우리가 예상하지 못한 실패입니다 — 도구 서버가 이상한 것을 돌려
        주었거나, 프로바이더 응답 모양이 달랐거나, 우리 코드가 틀렸거나.
        어느 쪽이든 **한 에이전트의 사고가 토론 전체를 끝낼 이유는 없습니다.**
        나머지 에이전트는 아직 말할 수 있고, 지금까지의 발언으로 합성도 됩니다.
        """
        notice = (
            f"> ⚠️ **발언 중단 — {agent.name} 의 발언이 오류로 끊겼습니다.**\n"
            f">\n"
            f"> - 모델: `{agent.model}`\n"
            f"> - 오류: `{type(exc).__name__}: {exc}`\n"
            f">\n"
            f"> 이 자리에 들어갈 내용을 임의로 생성하지 않았습니다. "
            f"토론은 나머지 에이전트로 계속 진행됩니다 (자세한 원인은 서버 로그를 확인해 주십시오)."
        )
        if streamed.strip():
            return (
                f"{streamed.rstrip()}\n\n---\n\n{notice}\n>\n"
                f"> (위 본문은 오류가 발생하기 전까지 수신된 내용입니다.)"
            )
        return notice

    async def speak(
        self,
        *,
        db,
        state: DebateState,
        agent: Agent,
        prompt_messages: List[Dict[str, Any]],
        custom_instructions: str,
        round_number: int,
        msg_type: str,
        on_event: Optional[EventCallback],
        control: Optional[TurnControl] = None,
        db_lock: Optional[asyncio.Lock] = None,
        created_at: Optional[datetime] = None,
        post_process: Optional[Callable[[str], Coroutine[Any, Any, str]]] = None,
        turn_started_at: Optional[datetime] = None,
        graph_node_id: Optional[str] = None,
        graph_port: Optional[str] = None,
        kind: str = turns.KIND_SPEECH,
        revision: Optional[SpeechRevision] = None,
        speech_no: Optional[int] = None,
    ) -> DebateMessage:
        """한 에이전트의 발언을 스트리밍하고, DB 에 기록하고, 상태에 반영합니다.

        `kind` 는 이 발언이 턴의 흐름에서 맡은 자리입니다 (`turns.KIND_*`). 끊긴 턴을 다시
        세울 때 기록을 이것으로 읽습니다.

        `turn_started_at` 은 이 발언이 턴을 마무리하는 합성 발언일 때만 줍니다.
        그 턴의 총 경과 시간을 기록에서 다시 계산할 수 있게 함께 적습니다.

        `db_lock` 은 이 발언이 다른 발언과 **동시에** 진행될 때만 필요합니다
        (병렬 지시 전략). `db` 는 세션 하나를 공유하는데 SQLAlchemy AsyncSession 은
        동시 사용을 허용하지 않습니다 — 두 발언이 같은 순간에 커밋하면
        `IllegalStateChangeError` 로 토론이 통째로 죽습니다. 락은 LLM 호출이 아니라
        기록 구간에만 걸리므로 병렬성은 그대로입니다.

        `revision` 을 주면 끝난 발언 하나를 다시 실행하는 것입니다 (ADR-036). 새 행을 넣지 않고 그 발언의 값을
        바꾸며, 실패로 끝나면 지금 발언은 그대로 둡니다 (`SpeechRevision.apply`).

        `speech_no`는 사전에 할당된 발언 번호입니다 (ADR-052). 병렬 실행 발언(병렬 라운드, 동시 활성화 그래프 노드 등)은 배정 및 활성화
        순서에 따라 사전에 번호를 예약합니다. 전달되지 않은 경우 본 메서드에서 다음 번호를 새로 발급합니다. 재생성 발언은 기존 번호를 유지하고, 초안에서
        이어가는 발언은 초안에 기록된 번호를 그대로 사용합니다.

        `created_at` 을 주면 그 시각으로 기록합니다. 병렬 라운드에서는 발언이 끝나는
        순서가 제각각이라, 커밋 시각을 그대로 쓰면 새로고침한 화면의 발언 순서가
        매번 달라집니다 (기록은 `created_at` 으로 정렬해 다시 읽힙니다). 지시받은
        순서를 시각에 박아 두면 실시간 화면과 다시 연 화면이 같은 순서를 보여줍니다.

        LLM 이 응답하지 못하면 실패 사실을 그대로 적은 `msg_type="error"` 발언을
        남기고 토론을 계속합니다 (다른 에이전트는 아직 살아 있을 수 있습니다).

        이 발언 중에 실행된 MCP 도구도 여기서 함께 기록합니다. 어느 발언이 부른
        도구인지는 이 자리에서만 알 수 있습니다 — 밖에서 기록하던 예전 방식은
        `message_id` 를 비워 둘 수밖에 없었고, 그래서 새로고침한 화면과 저장
        파일에서 도구 기록이 발언과 따로 놀았습니다.

        순서: 시작 알림 → LLM 에서 발언 받기(`_receive_speech`) → 남은 조각 내보내기 → 기록
        (`_record_speech`) → 생략 알림 → 상태에 반영하고 확정 알림(`_publish_speech`).
        """
        # 끊긴 턴을 이어 가는 중이고 이 발언의 초안이 남아 있으면, 처음부터가 아니라 초안의 마지막
        # 판 다음부터 이어 갑니다 (ADR-025). 발언 id 와 시작 시각은 초안의 것을 그대로 씁니다 —
        # 끊기기 전에 실행된 도구 기록이 이 발언에 이어지고, 카드는 처음 시작한 시각부터 셉니다.
        draft = state.resume_drafts.pop(
            turns.draft_key(agent.key, kind, round_number, graph_node_id), None
        )
        # 유저가 이 전문가에게 지정한 스킬 (입력창의 `@전문가 @스킬`). 이 발언에서만 `allowed_skills`
        # 에 더하고, 첫 판 전에 불러 둡니다. 대화에 고정된 에이전트 설정은 그대로입니다.
        designated = list(state.skill_designations.get(agent.key) or [])
        agent = with_designated_skills(agent, designated)
        speech = LiveSpeech(
            self.recorder, db=db, db_lock=db_lock, state=state, agent=agent, kind=kind,
            round_number=round_number, msg_type=msg_type, graph_node_id=graph_node_id,
            graph_port=graph_port, on_event=on_event, draft=draft, revision=revision,
            speech_no=await self._speech_number(db, db_lock, state, revision, draft, speech_no),
        )
        speech.remember_prompt(prompt_messages)
        # 유저가 이 에이전트의 발언에 달아 둔 코멘트 (ADR-036). 초안에서 이어 가는 발언은 프롬프트를 새로 만들지 않습니다.
        comments = (
            revision.comments if revision is not None
            else [] if draft is not None
            else await self._pending_comments(db, db_lock, state, agent)
        )
        speech.comment_ids = [c["id"] for c in comments]
        prompt_messages = speech_comments.with_comments(prompt_messages, comments)
        if on_event:
            await on_event(speech.start_event())

        await self._release_connection(db, db_lock)
        with (
            llm_usage.measuring(speech.usage),
            speech_asks.asking_for(state, control, on_event),
            recording_sent(agent.key, speech.sent_attachments),
        ):
            content, tool_logs, final_type = await self._receive_speech(
                speech, prompt_messages, custom_instructions, designated, control, post_process,
            )
        # 실패로 끝났어도 예약된 조각이 확정본 뒤에 도착하면 안 됩니다.
        await speech.stream.drain()

        llm_meta = speech.llm_meta(final_type, tool_logs)
        # 응답이 끝난 시각. 실패로 끝난 발언도 여기서 잽니다 — 언제 포기했는지는
        # 그 자체로 쓸모 있는 기록입니다 (엔드포인트가 몇 초 만에 끊었는지, 한도까지
        # 버텼는지). 기록 락을 기다린 시간이 섞이지 않도록 락 **밖에서** 잽니다.
        finished_at = utc_now()
        recorded = await self._record_speech(
            speech, content=content, final_type=final_type, finished_at=finished_at,
            created_at=created_at, turn_started_at=turn_started_at, llm_meta=llm_meta,
        )
        if recorded and speech.comment_ids and final_type != "error" and on_event:
            await on_event({
                "type": EventType.SPEECH_COMMENTS_DELIVERED,
                "ids": list(speech.comment_ids),
                "message_id": speech.id,
                "agent_name": agent.name,
            })
        if speech.trimmed and on_event:
            await on_event({
                "type": EventType.CONTEXT_TRIMMED,
                "agent_key": agent.key,
                "agent_name": agent.name,
                "dropped": sum(speech.trimmed),
                "total_dropped": state.context_dropped,
                "where": "speech",
            })
        if recorded:
            await self._title_new_session(speech, content, final_type)
        return await self._publish_speech(
            speech, content=content, final_type=final_type, tool_logs=tool_logs,
            finished_at=finished_at, turn_started_at=turn_started_at, llm_meta=llm_meta,
        )

    @staticmethod
    async def _speech_number(
        db, db_lock: Optional[asyncio.Lock], state: DebateState, revision: Optional[SpeechRevision],
        draft: Optional[Dict[str, Any]], reserved: Optional[int],
    ) -> Optional[int]:
        """발언 번호를 산출합니다 (ADR-052). 재생성 발언은 기존 번호, 초안에서 이어가는 발언은 초안 내 예약 번호, 사전 할당된 번호가 전달된 경우 해당 번호를 우선 사용합니다."""
        if revision is not None:
            return revision.speech_no
        drafted = ((draft or {}).get("state") or {}).get(turns.DRAFT_SPEECH_NO)
        if isinstance(drafted, int) and not isinstance(drafted, bool):
            return drafted
        if reserved is not None:
            return reserved
        async with (db_lock or nullcontext()):
            await turns.ensure_speech_counter(db, state)
        return turns.reserve_speech_no(state)

    async def _title_new_session(self, speech: LiveSpeech, content: str, final_type: str) -> None:
        """새 대화의 첫 제목을 이 발언으로 정합니다. 계획 승인 카드와 그 알림보다 먼저 적습니다."""
        state = speech.state
        if final_type == "error" or speech.agent.key != ORCHESTRATOR_KEY or speech.revision is not None:
            return
        if not session_title.is_new_conversation(state.messages[:state.turn_message_start]):
            return
        title = session_title.title_from_speech(content)
        if not title:
            return
        async with (speech.db_lock or nullcontext()):
            titled = await self.recorder.title_new_session(speech.db, state.session_id, title)
        if titled and speech.on_event:
            await speech.on_event({"type": EventType.SESSION_TITLED, "session_id": state.session_id, "title": title})

    @staticmethod
    async def _pending_comments(
        db, db_lock: Optional[asyncio.Lock], state: DebateState, agent: Agent,
    ) -> List[Dict[str, Any]]:
        """이 에이전트에게 전달할 코멘트. 못 읽어도 발언은 계속되고, 코멘트는 다음 발언을 기다립니다."""
        async with (db_lock or nullcontext()):
            try:
                return await speech_comments.pending_for(db, state.session_id, agent.key)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 코멘트 때문에 발언을 멈추지 않습니다
                logger.warning(f"Could not read the inline comments for {agent.name}: {type(exc).__name__}: {exc}")
                try:
                    await db.rollback()
                except Exception:  # noqa: BLE001
                    logger.debug("Rollback after a failed comment read also failed", exc_info=True)
                return []

    @staticmethod
    async def _release_connection(db, db_lock: Optional[asyncio.Lock]) -> None:
        """곧 LLM 응답을 기다리므로 지금까지 읽은 트랜잭션을 닫아 연결을 풀로 돌려줍니다 (ADR-041).

        응답은 몇 분씩 걸립니다. 그동안 연결을 쥐고 있으면 동시에 도는 턴이 풀 크기에 닿았을 때 다른 요청까지 멈추고, PostgreSQL 에는
        `idle in transaction` 이 쌓여 VACUUM 을 막습니다. 세션은 커밋해도 객체를 만료시키지 않습니다 (`expire_on_commit=False`).
        """
        async with (db_lock or nullcontext()):
            try:
                await db.commit()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 연결을 돌려주지 못했다고 발언을 멈추지 않습니다
                logger.warning(f"Could not close the read transaction before an LLM call: {type(exc).__name__}: {exc}")
                try:
                    await db.rollback()
                except Exception:  # noqa: BLE001
                    logger.debug("Rollback after a failed commit also failed", exc_info=True)

    async def _receive_speech(
        self,
        speech: LiveSpeech,
        prompt_messages: List[Dict[str, Any]],
        custom_instructions: str,
        designated: List[str],
        control: Optional[TurnControl],
        post_process: Optional[Callable[[str], Coroutine[Any, Any, str]]],
    ) -> Tuple[str, List[Dict[str, Any]], str]:
        """LLM 에서 발언을 받습니다. `(본문, 도구 기록, msg_type)`.

        응답을 받지 못했거나 발언이 오류로 끊기면 실패 안내를 본문으로 돌려줍니다 (`"error"`).
        취소만은 그대로 올립니다.
        """
        state, agent = speech.state, speech.agent
        try:
            with llm_fallback.listening(speech.on_fallback):
                content, tool_logs = await self.ctx.llm_caller.call_agent(
                    agent, prompt_messages, custom_instructions,
                    on_chunk=speech.stream.on_chunk,
                    **speech_asks.call_options(self.ctx, speech, control),
                    # 다시 실행하는 발언은 턴을 이어 가는 자리가 없으므로 초안을 남기지 않습니다.
                    checkpoint=speech.checkpoint if state.turn_id and speech.revision is None else None,
                    resume_state=speech.draft_state,
                    preload_skills=designated,
                    attachments=attachments_for(agent, state.attachments, state.workspace_dir),
                )
            # 다이어그램 교정 같은 후처리는 시간이 걸립니다. 그동안 카드가 마지막 조각
            # 직전에서 멈춰 보이지 않게, 흘러온 글을 먼저 다 내보냅니다.
            await speech.stream.drain()
            # 확정본이 비었는데 화면에는 글이 흘러갔다면 그 글을 남깁니다.
            # 여기서 정하는 `content` 가 DB 에 들어가는 값이라, 비워 둔 채로
            # 넘어가면 사람이 방금 읽던 발언이 새로고침 뒤에도 돌아오지 않습니다
            # (프로바이더가 텍스트를 reasoning 쪽으로만 주거나, 스트림 재조립이
            # 본문을 놓친 경우에 실제로 그렇게 됩니다).
            if not content.strip():
                content = speech.stream.text
            content, tool_logs = await speech_evidence.enforce_diagnostic_evidence(
                self.ctx, speech, prompt_messages, custom_instructions, control, content, tool_logs,
            )
            final_type = speech.msg_type
            if post_process is not None:
                # 기록과 화면에 남을 본문을 확정하기 **전에** 손봅니다. 스트리밍
                # 카드는 `message_added` 가 올 때 최종본으로 덮이므로, 여기서
                # 고치면 사람이 보는 것도 고쳐진 쪽입니다.
                try:
                    content = await post_process(content)
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:  # noqa: BLE001 - 후처리 실패로 발언을 잃지 않습니다
                    logger.error(
                        f"Post-processing {agent.name}'s message failed: "
                        f"{type(exc).__name__}: {exc}",
                        exc_info=True,
                    )
        except LLMUnavailableError as exc:
            logger.warning(f"Agent '{agent.key}' produced no response: {exc}")
            content = self.unavailable_notice(agent, exc, speech.stream.text)
            tool_logs = []
            final_type = "error"
            speech.mark_failed()
        except asyncio.CancelledError:
            # 사용자가 토론을 끊었거나 서버가 내려가는 중입니다. 실패로 적지 않고
            # 그대로 올려 보냅니다 — 여기서 삼키면 취소가 먹지 않습니다.
            speech.stream.cancel()
            raise
        except BaseException as exc:  # noqa: BLE001 - 한 발언의 사고로 토론을 끝내지 않습니다
            logger.error(
                f"Agent '{agent.key}' crashed while speaking: {type(exc).__name__}: {exc}",
                exc_info=True,
            )
            content = self.crashed_notice(agent, exc, speech.stream.text)
            tool_logs = []
            final_type = "error"
            speech.mark_failed()
        return content, tool_logs, final_type

    async def _record_speech(
        self,
        speech: LiveSpeech,
        *,
        content: str,
        final_type: str,
        finished_at: datetime,
        created_at: Optional[datetime],
        turn_started_at: Optional[datetime],
        llm_meta: Optional[Dict[str, Any]],
    ) -> bool:
        """발언 행을 기록하고, 같은 커밋에서 먼저 기록해 둔 도구를 잇고 초안을 지웁니다. 기록했으면 True."""
        agent = speech.agent
        after_rows = speech.after_rows(
            content=content, final_type=final_type, finished_at=finished_at, llm_meta=llm_meta,
        )
        # 최종 합성이면 파일 이름과 알림에서 그렇다고 밝힙니다. 사람이 먼저 찾는 것이
        # 그 보고서입니다. `turn_started_at` 은 합성 발언에만 주어집니다.
        is_synthesis = turn_started_at is not None
        async with (speech.db_lock or nullcontext()):
            return await self.recorder.persist(
                speech.db,
                lambda: speech.message_rows(
                    content=content, final_type=final_type, finished_at=finished_at,
                    created_at=created_at, turn_started_at=turn_started_at, llm_meta=llm_meta,
                ),
                what=("the final synthesis report" if is_synthesis else f"{agent.name}'s message"),
                label=("최종 합성 보고서" if is_synthesis else f"{agent.name} 의 발언"),
                kind=("synthesis" if is_synthesis else f"message-{agent.key}"),
                session_id=speech.state.session_id,
                fallback_title=f"{agent.name} ({agent.role}) — Round {speech.round_number}",
                fallback_body=content,
                on_event=speech.on_event,
                before_commit=after_rows,
                state=speech.state,
            )

    @staticmethod
    async def _publish_speech(
        speech: LiveSpeech,
        *,
        content: str,
        final_type: str,
        tool_logs: List[Dict[str, Any]],
        finished_at: datetime,
        turn_started_at: Optional[datetime],
        llm_meta: Optional[Dict[str, Any]],
    ) -> DebateMessage:
        """확정된 발언을 토론 상태에 더하고 화면에 알립니다."""
        agent = speech.agent
        message = DebateMessage(
            id=speech.id,
            sender_key=agent.key,
            sender_name=agent.name,
            sender_role=agent.role,
            content=content,
            round_number=speech.round_number,
            msg_type=final_type,
            turn_id=speech.state.turn_id,
            speech_no=speech.speech_no,
            # 발언이 실패로 끝나면 `call_agent` 는 도구 기록을 돌려주지 못합니다.
            # 그전에 실제로 실행된 것은 남아 있어야 합니다.
            tool_calls=tool_logs or speech.executed_tools,
            started_at=speech.started_at,
            finished_at=finished_at,
            turn_started_at=turn_started_at,
            graph_node_id=speech.graph_node_id,
            graph_port=speech.graph_port,
            turn_meta=speech.turn_meta,
            llm_meta=llm_meta,
        )
        speech.state.messages.append(message)

        if speech.on_event:
            await speech.on_event({"type": EventType.MESSAGE_ADDED, "message": message.model_dump()})
        return message
