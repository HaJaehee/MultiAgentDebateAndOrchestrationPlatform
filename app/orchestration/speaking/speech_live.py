"""진행 중인 발언 하나의 상태: 도구 기록, 초안 체크포인트, 대체 모델 알림, 기록할 행 (`speech.SpeechRunner`)."""

import asyncio
import json
import logging
import uuid
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Callable, Coroutine, Dict, List, Optional

from sqlalchemy import delete, update

from app.agents.base import Agent
from app.agents.llm import usage as llm_usage
from app.common.events import EventCallback, EventType
from app.database.models import MessageModel, SpeechDraftModel, ToolCallRecordModel, utc_now
from app.orchestration import observed, turns
from app.orchestration.recording import TurnRecorder
from app.orchestration.speaking import speech_comments
from app.orchestration.speaking.speech_retry import PROMPT_TAIL, SpeechRevision
from app.orchestration.speaking.speech_stream import ChunkStream
from app.orchestration.state import DebateState

logger = logging.getLogger(__name__)


class LiveSpeech:
    """발언 하나가 진행되는 동안의 상태와, 도구 루프에 넘기는 콜백들 (`SpeechRunner.speak`)."""

    def __init__(
        self,
        recorder: TurnRecorder,
        *,
        db,
        db_lock: Optional[asyncio.Lock],
        state: DebateState,
        agent: Agent,
        kind: str,
        round_number: int,
        msg_type: str,
        graph_node_id: Optional[str],
        graph_port: Optional[str],
        on_event: Optional[EventCallback],
        draft: Optional[Dict[str, Any]],
        revision: Optional[SpeechRevision] = None,
        speech_no: Optional[int] = None,
    ) -> None:
        self.recorder = recorder
        self.db, self.db_lock, self.state, self.agent = db, db_lock, state, agent
        self.kind, self.round_number, self.msg_type = kind, round_number, msg_type
        self.graph_node_id, self.graph_port = graph_node_id, graph_port
        self.on_event = on_event
        self.draft_state: Optional[Dict[str, Any]] = draft["state"] if draft else None
        # 끝난 발언을 다시 실행하는 중이면 그 발언의 자리입니다 (ADR-036). 새 행을 넣지 않고 그 행을 고칩니다.
        self.revision = revision
        self.id = revision.message_id if revision else (draft["id"] if draft else str(uuid.uuid4()))
        # 발언 번호 (ADR-052). `SpeechRunner.speak`에서 확정합니다.
        self.speech_no = speech_no
        extra_meta = (
            {"stance": agent.debate_stance}
            if kind == turns.KIND_SPEECH and agent.debate_stance != "neutral"
            else {}
        )
        self.turn_meta: Dict[str, Any] = (
            dict(revision.turn_meta) if revision else turns.meta(kind, **extra_meta)
        )
        # 이 발언에 실린 인라인 코멘트. 발언이 기록되는 커밋에서 전달됨으로 적습니다.
        self.comment_ids: List[str] = []
        # 벽시계 시작 시각. `created_at` 과 따로 둡니다 — 그쪽은 발언이 끝난 뒤에
        # 들어가는 정렬 키라서, 병렬 라운드에서는 실제 시각이 아닙니다.
        self.started_at = (draft.get("started_at") if draft else None) or utc_now()
        # 중단 후 재개된 발언의 시작 시각에는 중단되어 있던 유휴 시간이 포함되므로, 사용량 분석 시 소요 시간은 재개 시점부터 측정합니다 (ADR-048).
        self.resumed_at = utc_now() if draft else None
        # 끊기기 전에 이미 화면에 흘렀던 글과, 이미 기록된 도구 호출.
        self.prior_text = "\n\n".join((self.draft_state or {}).get("segments") or [])
        self.prior_record_ids: List[str] = list((self.draft_state or {}).get("tool_record_ids") or [])
        self.stream = ChunkStream(self.id, on_event, self.prior_text)

        # 이 발언이 실행한 도구. 실행하는 **즉시** 발언 id 를 비운 채 기록하고
        # (`TurnRecorder.record_tool_call`), 발언이 기록될 때 같은 커밋에서 이 발언에 잇습니다.
        # 예전에는 모아 두었다가 발언 행과 함께 넣었는데, 발언이 끝나기 전에 서버가
        # 내려가면 이미 실행된 도구(승인받은 파일 쓰기 포함)의 기록이 통째로 사라졌습니다
        # (ADR-024). 발언 id 를 비워 두는 것은, 아직 없는 발언을 가리키는 행을 만들지
        # 않기 위해서입니다 (SQLite 가 외래키를 검사하지 않아 통과할 뿐입니다).
        self.executed_tools: List[Dict[str, Any]] = []
        # 즉시 기록에 성공한 호출 (`id(call_log)` -> 기록 id). 실패한 것은 예전처럼 발언과 함께 넣습니다.
        self.recorded_tools: Dict[int, str] = {}
        # 지금 도는 도구가 실행에 들어간 시각과, 끝난 호출들의 시작 시각 (`id(call_log)` -> 시각). 한 발언의 도구는 하나씩
        # 차례로 돌므로 끝난 호출은 언제나 마지막에 시작한 것입니다. 실행되지 않은 호출(거부)은 시작이 없습니다.
        self.tool_started_at: Optional[datetime] = None
        self.tool_starts: Dict[int, Optional[datetime]] = {}
        # 이 발언에서 컨텍스트 한도로 생략된 수. 예전에는 logger 에만 남아,
        # 토론 기록이 사라지는 것을 보고 있는 사람이 알 방법이 없었습니다.
        self.trimmed: List[int] = []
        # 이 에이전트의 연결이 실패해 전역 기본 모델이 대신 답하게 됐다는 알림 (`llm.fallback`, ADR-030).
        self.fallback_notices: List[Any] = []
        # 도구 루프가 한 판을 마칠 때마다 이어 갈 수 있는 상태를 초안으로 남깁니다 (ADR-025).
        # 도구를 부르지 않는 발언은 한 번도 불리지 않으므로 초안이 생기지 않습니다.
        self.draft_saved = draft is not None
        # 개별 발언의 소모 토큰 및 호출 소요 시간 (`llm_usage`). 다이어그램 보정 등 후처리 호출도 해당 발언 통계에 포함됩니다.
        # 중단된 발언을 재개하는 경우 재개 이후 호출분만 측정합니다 (이전 사용량은 턴 누적 합계에 보존됨).
        self.usage = llm_usage.Usage()
        # 해당 발언 요청에 포함되어 전달된 첨부 파일 목록 (`media.recording_sent`). 다른 에이전트에게 전달될 앱 기록의 기초 데이터가 됩니다.
        self.sent_attachments: List[Dict[str, Any]] = []

    def start_event(self) -> Dict[str, Any]:
        return {
            "type": EventType.MESSAGE_STREAM_START,
            "message": {
                "id": self.id,
                "sender_key": self.agent.key,
                "sender_name": self.agent.name,
                "sender_role": self.agent.role,
                "content": f"{self.prior_text}\n\n" if self.prior_text else "",
                "round_number": self.round_number,
                "msg_type": self.msg_type,
                "started_at": self.started_at,
                # 라운드 묶음 식별 키 (턴 ID, 라운드 번호). 첫 번째 스트리밍 청크 수신 전에 카드가 속할 라운드 묶음을 지정합니다.
                "turn_id": self.state.turn_id,
                "speech_no": self.speech_no,
                "graph_node_id": self.graph_node_id,
                "graph_port": self.graph_port,
                "turn_meta": self.turn_meta,
            },
        }

    # ------------------------------------------------------------ 도구 루프에 넘기는 콜백

    def remember_prompt(self, prompt_messages: List[Dict[str, Any]]) -> None:
        """이번 차례의 지시를 기록에 남깁니다. 이 발언만 다시 실행할 때 같은 지시로 답하게 합니다 (ADR-036)."""
        last = prompt_messages[-1].get("content") if prompt_messages else None
        if self.kind == turns.KIND_SPEECH and self.revision is None and isinstance(last, str):
            self.turn_meta = {**self.turn_meta, PROMPT_TAIL: last}

    async def on_tool_start(self, call: Dict[str, Any]) -> None:
        """도구가 실행에 들어갔음을 화면에 알립니다. 기록은 끝났을 때 이 시각과 함께 한 번만 남깁니다 (`on_tool_call`)."""
        self.tool_started_at = utc_now()
        if self.on_event:
            await self.on_event({
                "type": EventType.TOOL_STARTED,
                "message_id": self.id,
                "agent_key": self.agent.key,
                "agent_name": self.agent.name,
                "tool_name": call.get("tool_name", ""),
            })

    async def on_tool_call(self, call_log: Dict[str, Any]) -> None:
        self.executed_tools.append(call_log)
        started_at, self.tool_started_at = self.tool_started_at, None
        self.tool_starts[id(call_log)] = started_at
        record_id = await self.recorder.record_tool_call(
            self.db, self.state, self.agent, call_log, self.db_lock, started_at,
        )
        if record_id:
            self.recorded_tools[id(call_log)] = record_id
        if self.on_event:
            await self.on_event({
                "type": EventType.TOOL_EXECUTED,
                # 스트리밍 중인 발언에 도구 카드를 즉시 붙이고, 진행 도중에 연결된 화면도 스냅샷에서 해당 도구 호출을 확인할 수 있도록 발언 ID를 함께 전달합니다.
                "message_id": self.id,
                "agent_key": self.agent.key,
                "agent_name": self.agent.name,
                "tool_call": call_log,
            })

    def on_context_trim(self, dropped: int) -> None:
        self.state.context_dropped += dropped
        self.trimmed.append(dropped)

    async def on_fallback(self, notice: Any) -> None:
        # 기본 모델을 부르기 전에 오므로, 흘러나오는 카드에 "누가 답하고 있는지" 를 먼저 붙입니다.
        self.fallback_notices.append(notice)
        if self.on_event:
            await self.on_event({
                "type": EventType.LLM_FALLBACK,
                "message_id": self.id,
                "agent_key": self.agent.key,
                "agent_name": self.agent.name,
                "llm_meta": notice.as_meta(),
            })

    async def checkpoint(self, loop_state: Dict[str, Any]) -> None:
        payload = json.loads(json.dumps(
            {**loop_state, "tool_record_ids": self.prior_record_ids + list(self.recorded_tools.values()),
             # 사전에 예약된 발언 번호. 중단 후 이어가는 발언에서 동일한 번호를 유지합니다 (ADR-052).
             turns.DRAFT_SPEECH_NO: self.speech_no},
            ensure_ascii=False, default=str,
        ))
        db = self.db
        async with (self.db_lock or nullcontext()):
            try:
                if self.draft_saved:
                    await db.execute(
                        update(SpeechDraftModel)
                        .where(SpeechDraftModel.id == self.id)
                        .values(state=payload, updated_at=utc_now())
                    )
                else:
                    db.add(SpeechDraftModel(
                        id=self.id, session_id=self.state.session_id, turn_id=self.state.turn_id,
                        agent_key=self.agent.key, kind=self.kind, round_number=self.round_number,
                        graph_node_id=self.graph_node_id, started_at=self.started_at, state=payload,
                    ))
                await db.commit()
                self.draft_saved = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 초안을 못 남겨도 발언은 계속됩니다
                logger.warning(f"Could not save the draft of {self.agent.name}'s speech: {exc}")
                try:
                    await db.rollback()
                except Exception:  # noqa: BLE001
                    logger.debug("Rollback after a failed draft save also failed", exc_info=True)

    # ------------------------------------------------------------ 기록

    def mark_failed(self) -> None:
        if self.agent.key not in self.state.failed_agent_keys:
            self.state.failed_agent_keys.append(self.agent.key)

    def fallback_meta(self, final_type: str) -> Optional[Dict[str, Any]]:
        """기본 모델이 대신 답한 발언이면 그 사실을 기록에 남깁니다.

        기본 모델까지 실패한 발언에는 남기지 않습니다 — 답한 모델이 없고, 두 이유는 실패 안내 본문에
        적혀 있습니다.
        """
        if not self.fallback_notices or final_type == "error":
            return None
        if self.agent.key not in self.state.fallback_agent_keys:
            self.state.fallback_agent_keys.append(self.agent.key)
        return self.fallback_notices[-1].as_meta()

    def llm_meta(
        self, final_type: str, tool_logs: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """발언 기록의 `llm_meta`: 기본 모델의 대체 응답 여부, 해당 발언의 리소스 사용량, 앱이 확인한 도구 실행 내역 및 첨부 파일 목록.
        모두 없으면 None을 반환합니다.

        도구 및 첨부 파일 내역은 다른 에이전트에게 해당 발언을 전달할 때 `[앱 기록]` 블록으로 첨부됩니다 (`observed.peer_view`).
        실패한 발언은 토론 컨텍스트에 포함되지 않으므로 기록을 남기지 않습니다.
        """
        meta = dict(self.fallback_meta(final_type) or {})
        if not self.usage.empty:
            meta["usage"] = self.usage.as_meta()
            if self.resumed_at is not None:
                meta["resumed_at"] = self.resumed_at.isoformat()
        if final_type != "error":
            seen = observed.observed_meta(
                self.agent, tool_logs or self.executed_tools, self.sent_attachments,
            )
            if seen is not None:
                meta[observed.OBSERVED_KEY] = seen
        return meta or None

    def message_rows(
        self,
        *,
        content: str,
        final_type: str,
        finished_at: datetime,
        created_at: Optional[datetime],
        turn_started_at: Optional[datetime],
        llm_meta: Optional[Dict[str, Any]],
    ) -> List[Any]:
        """발언 행과, 즉시 기록하지 못한 도구 행. 기록을 다시 시도할 때마다 새로 만듭니다.

        다시 실행하는 발언은 행을 새로 넣지 않습니다 (`after_rows`). 실패한 시도는 지금 발언을 바꾸지 않으므로
        그때의 도구 행은 발언에 잇지 않습니다.
        """
        rows: List[Any] = []
        if self.revision is None:
            rows.append(MessageModel(
                id=self.id,
                session_id=self.state.session_id,
                sender_key=self.agent.key,
                sender_name=self.agent.name,
                sender_role=self.agent.role,
                content=content,
                round_number=self.round_number,
                msg_type=final_type,
                started_at=self.started_at,
                finished_at=finished_at,
                turn_started_at=turn_started_at,
                graph_node_id=self.graph_node_id,
                graph_port=self.graph_port,
                turn_id=self.state.turn_id,
                speech_no=self.speech_no,
                turn_meta=self.turn_meta,
                llm_meta=llm_meta,
                **({"created_at": created_at} if created_at is not None else {}),
            ))
        tool_message_id = None if (self.revision is not None and final_type == "error") else self.id
        for call_log in self.executed_tools:
            if id(call_log) not in self.recorded_tools:
                rows.append(self.recorder.tool_row(
                    self.state, self.agent, call_log, message_id=tool_message_id,
                    started_at=self.tool_starts.get(id(call_log)),
                ))
        return rows

    def after_rows(
        self,
        *,
        content: str,
        final_type: str,
        finished_at: datetime,
        llm_meta: Optional[Dict[str, Any]],
    ) -> Callable[[], Coroutine[Any, Any, None]]:
        """발언 행과 같은 커밋에서 할 일: 먼저 기록해 둔 도구를 이 발언에 잇고, 실린 코멘트를 전달됨으로 적고, 초안을 지웁니다.

        응답을 받지 못한 발언에 실렸던 코멘트는 전달된 것이 아닙니다. 다음 발언을 기다립니다.
        """
        linked = self.prior_record_ids + list(self.recorded_tools.values())
        delivered = self.comment_ids if final_type != "error" else []

        async def run() -> None:
            if self.revision is not None:
                await self.revision.apply(
                    self.db, content=content, msg_type=final_type, started_at=self.started_at,
                    finished_at=finished_at, llm_meta=llm_meta, tool_ids=linked,
                )
            elif linked:
                await self.db.execute(
                    update(ToolCallRecordModel)
                    .where(ToolCallRecordModel.id.in_(linked))
                    .values(message_id=self.id)
                )
            await speech_comments.mark_delivered(self.db, delivered, self.id)
            # 발언이 기록되면 초안은 할 일을 마쳤습니다. 같은 커밋에서 지웁니다.
            if self.draft_saved:
                await self.db.execute(delete(SpeechDraftModel).where(SpeechDraftModel.id == self.id))

        return run
