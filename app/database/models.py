import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, JSON, UniqueConstraint
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from app.config import DEFAULT_SUB_DEBATE_ROUNDS


@compiles(String, "postgresql")
def _postgres_strings_have_no_limit(element, compiler, **kw) -> str:
    """PostgreSQL 에서는 `String(n)` 도 TEXT 입니다 (ADR-041).

    SQLite 는 길이를 검사하지 않아 이 앱의 어떤 값도 길이를 지켜 본 적이 없습니다 (conf.json 의 역할 설명, MCP 도구 이름,
    산출물 제목은 모두 사람이나 모델이 정합니다). PostgreSQL 이 `VARCHAR(n)` 을 검사하면 긴 역할 설명 하나로 그 에이전트의
    발언 기록이 전부 실패합니다. 두 타입은 성능 차이가 없습니다.
    """
    return "TEXT"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


# 발언 기록의 정렬 시각(`MessageModel.created_at`)은 이 프로세스 안에서 늘 앞으로만 갑니다.
_ORDER_STEP = timedelta(milliseconds=1)
_order_lock = threading.Lock()
_last_order_time: Optional[datetime] = None


def order_time(slots: int = 1) -> datetime:
    """기록 정렬 시각을 `slots` 칸(1ms 간격) 예약하고 첫 칸을 돌려줍니다.

    벽시계를 그대로 쓰면 Windows 에서는 약 15ms 단위로만 움직여, 병렬 단계가 `시작 시각 + 순번(ms)` 으로 예약한
    시각보다 **다음** 단계의 시각이 같거나 앞설 수 있습니다. 그러면 다시 읽을 때 다음 단계 발언이 앞 단계 발언 사이에
    끼어듭니다. 그래서 지금 시각과 마지막으로 예약한 시각 다음 칸 중 늦은 쪽을 씁니다 — 벽시계보다 앞서는 것은
    몇 ms 이고, 사람에게 보여 줄 시각은 따로 적는 `started_at`·`finished_at` 입니다.
    """
    global _last_order_time
    with _order_lock:
        start = utc_now()
        if _last_order_time is not None and start <= _last_order_time:
            start = _last_order_time + _ORDER_STEP
        _last_order_time = start + _ORDER_STEP * (max(1, slots) - 1)
        return start


def next_order_time() -> datetime:
    """발언 한 줄의 정렬 시각 (`MessageModel.created_at` 기본값)."""
    return order_time(1)



def new_id() -> str:
    """기본 키로 쓰는 UUID 문자열."""
    return str(uuid.uuid4())

class Base(DeclarativeBase):
    pass


class SessionModel(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(255), default="New Debate Session")
    strategy: Mapped[str] = mapped_column(String(50), default="sequential_debate")
    max_rounds: Mapped[int] = mapped_column(Integer, default=3)
    # 종료 방식: `fixed`(최대 라운드) | `until_verified`(진단 에이전트가 요청 완료 판정할 때까지).
    round_mode: Mapped[str] = mapped_column(String(24), default="fixed", nullable=False)
    # `until_verified` 모드의 안전 상한 라운드 수 (3..30, 기본 10). `fixed` 모드의 `max_rounds`와 분리 보존합니다.
    safety_max_rounds: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    # 병렬 지시 전략에서 한 라운드에 동시에 띄울 에이전트 수의 상한.
    #
    # 상한 설정이 필요한 이유는 엔드포인트 자원 한계 때문입니다. 로컬 단일 GPU 런타임
    # (Ollama/vLLM/LM Studio)에 과도한 동시 요청을 전송하면 OOM 예외가 발생하거나 요청이 적체되어
    # "에이전트가 응답하지 못했습니다" 오류로 이어집니다. 상한을 초과하는 병렬 태스크는
    # 누락 없이 순차적으로 큐잉되어 실행됩니다.
    parallel_limit: Mapped[int] = mapped_column(Integer, default=3)
    # 결정 장부가 수렴하면(2라운드 연속 미해결 쟁점이 없고 새 결정이 없음) 남은 라운드를 건너뛰고 결론
    # 합성으로 진행합니다 (v1.5). 그래프 토론은 전이 조건 게이트가 종료를 결정하므로 이 설정을 참조하지 않습니다.
    converge_early: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # 해당 턴의 최대 소모 토큰(입력+출력) 상한입니다. 상한 도달 시 다음 라운드 경계에서 결론 합성으로 이동합니다 (0: 무제한).
    token_budget: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 전문가 에이전트가 발언 도중 사용자에게 확인 질문을 요청할 수 있는지 여부 (`ask__ask_user`, v1.5). 질문 카드를 지원하는
    # 전문가 화면의 세션만 기본 활성화하며, 간이 UI(체험·쉬운 모드)에서는 응답 대기 블로킹을 방지하기 위해 기본 비활성화됩니다.
    ask_user: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 라운드·단계 경계에서 미해결 쟁점을 전문가 두 명이 따로 다루는 서브 토론을 허용하는지 (ADR-034). 사람이 고르지
    # 않은 LLM 호출이 늘어나는 기능이라 켜야 돕니다.
    sub_debates: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 서브 토론 한 번의 최대 라운드 수. `max_rounds`(본 토론)와 별개입니다. 한 라운드는 두 전문가가 한 번씩 말하는 것입니다.
    sub_debate_rounds: Mapped[int] = mapped_column(Integer, default=DEFAULT_SUB_DEBATE_ROUNDS, nullable=False)
    # 작업 공간 루트의 AGENTS.md 를 (사람이 승인한 판만) 발언의 시스템 프롬프트에 넣을지 (ADR-064). 승인 카드에서
    # '이번 대화에서 끄기' 를 고르거나 로스터에서 끄면 False 가 됩니다. 카드를 그리지 않는 간이 UI(체험·쉬운 모드)는
    # 꺼 둔 채로 만듭니다 — 아무도 볼 수 없는 카드 때문에 턴이 기다리지 않게.
    project_instructions: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # 다른 대화의 특정 턴에서 분기(fork) 생성된 세션인 경우 해당 원본 정보 `{"session_id", "turn_id", "title"}` (v1.5). 없으면 NULL.
    forked_from: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    active_agents: Mapped[List[str]] = mapped_column(JSON, default=list)
    # 이 대화의 로스터를 마지막으로 저장할 때 **존재하던** 에이전트 전부.
    #
    # `active_agents` 는 켜 둔 것만 담는 허용 목록이라, 목록에 없는 키가 "사용자가
    # 끈 에이전트" 인지 "그때는 없던 에이전트" 인지 구분할 수 없습니다. 그래서
    # conf.json 에 에이전트를 새로 추가하면 기존 대화에서 전부 꺼진 것으로 보였습니다.
    # 그때 무엇이 있었는지를 함께 적어 두면 둘을 가릴 수 있습니다.
    known_agents: Mapped[List[str]] = mapped_column(JSON, default=list)
    custom_instructions: Mapped[str] = mapped_column(Text, default="")
    # 결정 장부 — 오케스트레이터가 라운드마다 갱신하고, 시스템 프롬프트의 커스텀 지침 바로
    # 뒤에 들어갑니다 (`app/orchestration/memory/context_memory.py`). 턴이 정상 종료될 때만 씁니다.
    decision_ledger: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 장부에 반영된 마지막 발언. 비어 있으면 아직 아무것도 반영하지 않았습니다.
    ledger_through_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    # 컨텍스트 한도로 접은 앞선 기록의 누적 요약과, 요약이 덮는 마지막 발언.
    transcript_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    summary_through_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    # 첫 유저 메시지가 기록되는 순간 True 가 되며, 이후 페르소나 수정이 금지됩니다.
    personas_locked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 이 대화가 쓸 작업 공간. 비어 있으면 conf.json 의 WORKSPACE_DIR 기본값을 씁니다.
    # 페르소나와 달리 잠기지 않습니다 — 토론 도중에도 바꿀 수 있어야 합니다.
    workspace_dir: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 그래프 토론: 이 대화가 쓰는 그래프 파일 id (`data/graphs/<id>.json`), 그리고 **마지막 턴이
    # 실제로 돈** 그래프. 턴이 시작될 때 고정해 두어, 토론 중에 파일을 고치거나 지워도 흔들리지 않습니다.
    graph_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    graph_snapshot: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    # 도구 보안 모드 (`read_only` · `default` · `review` · `auto`). 비어 있으면 conf.json 의
    # `tool_security.mode` 를 따릅니다. 페르소나와 달리 잠기지 않습니다.
    tool_mode: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    # 승인 카드의 "이 대화에서 허용"·"이 대화에서 거부" 로 쌓인 규칙 (`read(src/**)` 같은
    # 문자열). 로스터의 규칙 창에서 보고 지울 수 있습니다.
    tool_grants: Mapped[List[str]] = mapped_column(JSON, default=list)
    tool_denials: Mapped[List[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    messages: Mapped[List["MessageModel"]] = relationship(
        "MessageModel", back_populates="session", cascade="all, delete-orphan", order_by="MessageModel.created_at", lazy="selectin"
    )
    artifacts: Mapped[List["ArtifactModel"]] = relationship(
        "ArtifactModel", back_populates="session", cascade="all, delete-orphan", order_by="ArtifactModel.created_at", lazy="selectin"
    )
    tool_calls: Mapped[List["ToolCallRecordModel"]] = relationship(
        "ToolCallRecordModel", back_populates="session", cascade="all, delete-orphan", order_by="ToolCallRecordModel.created_at", lazy="selectin"
    )
    agent_personas: Mapped[List["SessionAgentModel"]] = relationship(
        "SessionAgentModel", back_populates="session", cascade="all, delete-orphan", order_by="SessionAgentModel.agent_key", lazy="selectin"
    )
    # 턴 기록 (ADR-024). 세션을 ORM 으로 지울 때(`db.delete(session)`, 체험 서버) 함께 지워지도록
    # 관계를 둡니다. SQLite 가 외래키를 검사하지 않아, 관계가 없으면 턴 행만 남습니다 (PostgreSQL 은 ON DELETE CASCADE 가 지웁니다).
    turns: Mapped[List["TurnModel"]] = relationship(
        "TurnModel", back_populates="session", cascade="all, delete-orphan", order_by="TurnModel.started_at", lazy="selectin"
    )
    # 세션을 읽을 때 함께 싣지 않습니다 (lazy="select" — 지울 때만 불러옵니다).
    speech_comments: Mapped[List["SpeechCommentModel"]] = relationship(
        "SpeechCommentModel", back_populates="session", cascade="all, delete-orphan", lazy="select"
    )
    # 결정 장부의 개정 이력 (ADR-051). 세션 삭제 시 ORM cascade를 통해 함께 삭제됩니다.
    ledger_revisions: Mapped[List["LedgerRevisionModel"]] = relationship(
        "LedgerRevisionModel", back_populates="session", cascade="all, delete-orphan", lazy="select"
    )


# 턴의 상태 (`TurnModel.status`).
#
#   running     : 도는 중. 서버가 뜰 때 이 값으로 남아 있으면 죽은 턴입니다 (프로세스가 하나뿐).
#   completed   : 합성까지 마쳤습니다.
#   failed      : 엔진이 예외로 멈췄습니다. 끊긴 턴과 똑같이 이어 가거나 마무리할 수 있습니다.
#   interrupted : 서버가 턴 도중에 내려갔습니다.
#   abandoned   : 끊긴 채로 두고 새 요청을 보냈습니다. 기록은 남기되 더는 묻지 않습니다.
TURN_RUNNING = "running"
TURN_COMPLETED = "completed"
TURN_FAILED = "failed"
TURN_INTERRUPTED = "interrupted"
TURN_ABANDONED = "abandoned"
# 사람이 이어 가기·마무리·버리기를 고를 수 있는 턴.
TURN_UNFINISHED = (TURN_FAILED, TURN_INTERRUPTED)


class TurnModel(Base):
    """토론 한 턴 — 사람의 요청 하나로 시작해 합성으로 끝나는 단위 (ADR-024).

    예전에는 턴을 따로 기록하지 않았습니다. 턴이 끝났다는 표시는 합성 발언의
    `turn_started_at` 하나뿐이라, 서버가 턴 도중에 내려가면 그 턴은 흔적 없이 피드에 남아
    다음 요청의 맥락에 섞였습니다. 이 행이 있어야 끊긴 턴을 알아보고, 이어 가거나
    마무리하거나 버릴 수 있습니다.

    여는 요청과 **같은 커밋**에 들어갑니다. 턴에 딸린 발언과 도구 기록은 `turn_id` 로 이 행을
    가리킵니다.
    """

    __tablename__ = "turns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default=TURN_RUNNING, nullable=False)
    # planning · approval · debating · synthesizing · completed. 끊긴 턴을 어디서부터 이을지 정하는 첫
    # 근거입니다. `approval` 은 계획 승인을 기다리는 중입니다 (ADR-028) — 아직 아무도 발언하지 않았습니다.
    phase: Mapped[str] = mapped_column(String(20), default="planning", nullable=False)
    opening_message_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    # 턴이 시작될 때의 구성 — 참여자·전략·라운드 수·동시 실행 상한·커스텀 지침·작업 공간.
    # 끊긴 사이에 로스터를 바꿨더라도 그 턴은 이 구성으로 마칩니다.
    config: Mapped[Any] = mapped_column(JSON, default=dict)
    # 엔진이 예외로 멈췄을 때의 사유 (`failed`).
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 끊긴 채로 있던 시간의 합(초)과 이어 간 횟수. 보고서의 총 경과에 함께 적습니다.
    paused_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    resumed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 합성에 들어갈 때 정지(사람의 정지 요청)로 덜 논의된 턴이었는지. 합성 도중에 끊긴 턴을
    # 이어 갈 때 합성 지시와 합의 판정이 이 값을 씁니다 — 정지 요청 자체는 메모리에만 있었습니다.
    stopped_early: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 해당 턴의 LLM 토큰 및 호출 소요 시간 총합 (`app/agents/llm_usage.Usage` 구조). 발언과 보조 호출을 모두 합산하며,
    # 단계 전환 시마다 갱신 저장되어 중단되거나 실패한 턴에도 누적값이 보존됩니다.
    usage: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    # 작업 공간 체크포인트 (`app/workdir/checkpoint.py`): `{"start": 커밋, "end": 커밋, "changed": 변경 파일 수}`.
    # 체크포인트 커밋은 워크스페이스 저장소의 `refs/mado/turns/<턴 id>/{start,end}` 참조로 관리됩니다 (git 미설치 또는 비저장소는 NULL).
    checkpoint: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    # 턴 완료 시점의 대화 기억 스냅샷 (`decision_ledger`·`ledger_through_id`·`transcript_summary`·`summary_through_id`).
    # 세션 분기(fork, `app/services/session_fork.py`) 시 분기 기준 턴 시점의 기억을 복원하는 데 사용됩니다.
    memory: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    # 사용자가 해당 턴의 결론에 남긴 평가 정보 `{"score": 1 | -1, "note": "...", "at": ISO 시각}` (세션 비교 화면, v1.5).
    rating: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    session: Mapped["SessionModel"] = relationship("SessionModel", back_populates="turns")
    # 끝나지 못한 발언의 초안 (ADR-025). 턴을 ORM 으로 지우면 함께 지워집니다. 초안은 크므로
    # 턴을 읽을 때 함께 싣지 않습니다 (lazy="select" — 지울 때만 불러옵니다).
    drafts: Mapped[List["SpeechDraftModel"]] = relationship(
        "SpeechDraftModel", back_populates="turn", cascade="all, delete-orphan", lazy="select"
    )


class SpeechDraftModel(Base):
    """도구를 쓰는 중인 발언의 초안 — 서버가 내려가도 도구 단위로 이어 가기 위해 (ADR-025).

    도구 루프가 도구를 부를 때와 도구 결과를 받을 때마다 **모델이 보고 있던 메시지 그대로**와
    루프의 셈(부른 횟수, 사람이 늘려 준 상한, 넓혀 준 창, 판마다 나온 글)을 남깁니다. 발언이
    기록되면 같은 커밋에서 지워지므로, 남아 있는 초안은 곧 끝나지 못한 발언입니다. 끊긴 턴을
    이어 가면 그 발언은 처음부터가 아니라 마지막으로 남긴 판 다음부터 이어집니다.

    `id` 는 그 발언이 기록될 `messages.id` 입니다. 끊기기 전에 실행된 도구 기록이 이어 간 발언에
    그대로 이어지도록 미리 정해 둡니다.
    """

    __tablename__ = "speech_drafts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    turn_id: Mapped[str] = mapped_column(String(36), ForeignKey("turns.id", ondelete="CASCADE"), index=True)
    # 이어 갈 때 어느 발언의 초안인지 맞추는 값 (`SpeechRunner.speak`).
    agent_key: Mapped[str] = mapped_column(String(50))
    kind: Mapped[str] = mapped_column(String(20), default="speech")
    round_number: Mapped[int] = mapped_column(Integer, default=0)
    graph_node_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # 발언이 실제로 시작된 시각. 이어 간 발언의 카드는 처음 시작한 시각부터 셉니다.
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    # 도구 루프의 상태 (`app/agents/llm/loop_state.py` 의 `SPEECH_STATE_VERSION`)와, 그 발언이 이미 기록한
    # 도구 호출의 id (`tool_record_ids`).
    state: Mapped[Any] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    turn: Mapped["TurnModel"] = relationship("TurnModel", back_populates="drafts")


class MessageModel(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    sender_key: Mapped[str] = mapped_column(String(50))  # e.g., 'user', 'orchestrator', 'architect'
    sender_name: Mapped[str] = mapped_column(String(100))
    sender_role: Mapped[str] = mapped_column(String(100), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    round_number: Mapped[int] = mapped_column(Integer, default=0)
    msg_type: Mapped[str] = mapped_column(String(30), default="agent")  # 'user', 'orchestrator', 'agent', 'system'
    # **정렬 키**입니다. 발언 시작 시각이 아닙니다.
    #
    # 발언 행은 LLM 응답이 다 온 **뒤에** 들어가므로 이 값은 대략 끝난 시각이고,
    # 병렬 라운드에서는 아예 `라운드 기준 시각 + 지시 순번(ms)` 으로 덮어씁니다 —
    # 완료 순서가 제각각이라 커밋 시각을 그대로 쓰면 새로고침할 때마다 발언 순서가
    # 달라지기 때문입니다 (`SpeechRunner.speak`). 기록을 다시 읽을 때
    # `order_by(created_at)` 이 이것을 씁니다. 값은 `order_time` 이 정해 늘 앞으로만 갑니다.
    # 사람에게 보여줄 시각은 아래 둘입니다.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=next_order_time)
    # 발언이 실제로 시작된 시각과 끝난 시각 (벽시계). 병렬 라운드에서는 여러
    # 발언의 구간이 겹칩니다 — 그게 사실입니다.
    #
    # NULL 이면 이 컬럼이 생기기 전에 기록된 발언입니다. 그때는 `created_at` 하나만
    # 있고, 그것이 시작인지 끝인지 알 수 없으므로 화면과 문서는 한 시각만 적습니다.
    # 사람 발언이나 지명 기록처럼 걸리는 시간이 없는 것은 두 값이 같습니다.
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # 이 발언이 **한 턴을 마무리한 합성 발언**일 때만 채웁니다: 그 턴을 연 사람 요청이
    # 기록된 시각. `finished_at - turn_started_at` 이 그 턴의 총 경과 시간입니다.
    #
    # 기록에서 거꾸로 추론하지 않고 따로 적는 이유: 토론 도중의 사람 개입도 똑같이
    # `msg_type="user"` 로 들어가고, 계획 직후의 개입은 `round_number=0` 이라 턴을 연
    # 요청과 구분되지 않습니다. 추론하면 개입이 있던 턴의 총 경과가 조용히 짧아집니다.
    # 다른 발언은 NULL 이고, 그래서 이 값이 곧 "이 행이 턴을 마무리했다" 는 표시입니다.
    turn_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # 그래프 토론에서 이 발언을 낸 노드. 같은 에이전트가 여러 노드에 놓일 수 있어 발언자만으로는
    # 어느 노드였는지 알 수 없습니다. 그래프 토론이 아니면 NULL.
    graph_node_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # 이 발언이 노드의 **출력**으로 나간 핀 — 에이전트·취합은 `out`, 판정은 `yes`/`no`. 노드에 붙었지만
    # 출력이 아닌 기록(방문 상한 안내)은 NULL. 새로고침한 화면이 어느 선으로 흘렀는지 다시 그리는 근거입니다.
    graph_port: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    # 이 기록이 속한 턴 (`TurnModel`). 이 컬럼이 생기기 전의 기록은 NULL.
    turn_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    # 발언 일련번호 (ADR-052). 전문가 및 오케스트레이터의 실제 발언에만 부여되며 대화 세션 내에서 1부터 단조 증가합니다.
    # 프롬프트와 UI에서 `[S14]` 형태로 참조합니다. 사용자 발언, 시스템 메모 및 해당 컬럼 추가 이전의 발언은 NULL입니다.
    # 실패한 발언도 번호를 보존하여 번호 연속성이 유지됩니다 (결번 허용).
    speech_no: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # 이 기록이 턴의 흐름에서 맡은 자리 (`app/orchestration/turns.py` 의 KIND_*). 끊긴 턴을 다시
    # 세울 때 기록을 문장이 아니라 이것으로 읽습니다 — 지명·분배는 누가 불렸고 무엇을 맡았는지를
    # 값으로 함께 적습니다. 화면에 보이는 문장은 `content` 에 그대로 있습니다.
    turn_meta: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    # 모델 실행 메타데이터 (다음 두 가지를 포함):
    # * 폴백 모델 적용 여부 (`llm.fallback`, ADR-030):
    #   `{"fallback": true, "model": 실제 응답 모델, "intended_model": 원래 지정된 모델, "reason": 폴백 사유, …}`.
    #   대화 스냅샷에는 원래 모델만 기록되므로, 실제 응답 모델은 발언 레코드에 별도 기록합니다 (주소 및 API 키는 제외).
    # * 해당 발언의 토큰 소모량 및 소요 시간: `"usage": {...}` (`app/agents/llm_usage.Usage` 구조).
    # 메타데이터가 없는 일반 메시지(사용자 입력, 시스템 안내, 이전 레거시 메시지 등)는 NULL입니다.
    llm_meta: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    # 이 발언의 지금 보이지 않는 버전들 (`app/orchestration/speaking/speech_retry.py`, ADR-036). 발언 하나만 다시 실행하면
    # 이 행의 값이 새 버전으로 바뀌고 옛 값이 여기로 옮겨 갑니다. 다시 실행한 적 없는 발언은 NULL.
    revisions: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)

    session: Mapped["SessionModel"] = relationship("SessionModel", back_populates="messages")
    tool_calls: Mapped[List["ToolCallRecordModel"]] = relationship(
        "ToolCallRecordModel", back_populates="message", cascade="all, delete-orphan", lazy="selectin"
    )


# 인라인 코멘트의 상태 (`SpeechCommentModel.status`).
COMMENT_PENDING = "pending"      # 에이전트의 다음 발언을 기다리는 중
COMMENT_DELIVERED = "delivered"  # 그 에이전트의 발언에 실렸습니다


class SpeechCommentModel(Base):
    """발언의 한 부분에 유저가 단 코멘트 (`app/orchestration/speaking/speech_comments.py`, ADR-036).

    개입 메모(`TurnControl`)와 달리 메모리가 아니라 여기에 둡니다. 턴이 돌지 않을 때도 달 수 있고, 그 에이전트가
    이번 턴에 다시 말하지 않으면 다음 턴까지 기다려야 하기 때문입니다.
    """

    __tablename__ = "speech_comments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    # 코멘트가 달린 발언과 그 발언자. 코멘트는 이 에이전트에게만 전달됩니다.
    message_id: Mapped[str] = mapped_column(String(36), index=True)
    agent_key: Mapped[str] = mapped_column(String(50))
    round_number: Mapped[int] = mapped_column(Integer, default=0)
    quote: Mapped[str] = mapped_column(Text, default="")
    comment: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default=COMMENT_PENDING, nullable=False)
    # 코멘트를 받은 발언. 그 발언이 기록되는 커밋에서 함께 적습니다.
    delivered_message_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    session: Mapped["SessionModel"] = relationship("SessionModel", back_populates="speech_comments")


class LedgerRevisionModel(Base):
    """결정 장부가 갱신될 때마다 기록되는 개정 이력 모델 (`app/orchestration/memory/ledger_history.py`, ADR-051).

    장부 자체는 `sessions.decision_ledger`에 턴 종료 시에만 영속화되고, 라운드별 중간 장부는 턴 실행 중 메모리에만 유지되다 소멸되었습니다.
    본 테이블을 통해 라운드별 미해결 쟁점의 해결/추가 추이를 추적하고, 세션 전반에 걸쳐 쟁점 고정 번호의 연속성을 보장할 수 있습니다.
    쟁점 목록은 별도 테이블 대신 `open_issues` JSON 컬럼에 구조화하여 보관합니다.

    레코드의 모든 값(`id`, `seq`, `created_at`)은 기록 주체가 직접 생성하며, 커밋 후 재조회하지 않습니다.
    """

    __tablename__ = "ledger_revisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    # 해당 개정을 생성한 턴 ID. 턴 외부에서의 사용자 직접 편집은 NULL입니다. 외래 키 제약 조건은 두지 않습니다(`messages.turn_id`와 동일한 방식).
    turn_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    # 세션 내 개정 순번(정렬 키). Windows 환경의 타이머 해상도(약 15ms)로 인해 created_at이 동일할 수 있어 정렬 안정성을 위해 사용합니다.
    seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 라운드 번호 (그래프 워크플로의 경우 스텝 번호). 턴 외부에서의 직접 편집은 0입니다.
    round_number: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # round · step · subdebate · final · resume · retry · edit (`ledger_history.REVISION_KINDS`).
    kind: Mapped[str] = mapped_column(String(16), default="round", nullable=False)
    # 이벤트의 `reason` (예: "Round 2").
    reason: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    # 해당 시점의 결정 장부 전체 본문.
    ledger: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 미해결 쟁점 목록 (`[{"no": 3, "text": "…"}]`). 본문 텍스트에는 태그를 제외합니다. 장부 본문에서도 파싱할 수 있으나 색인 조회 및 상태 변화량 계산 시 매번 본문을 파싱하지 않도록 별도 보관합니다.
    open_issues: Mapped[Any] = mapped_column(JSON, default=list)
    # 결정 사항 및 기각된 대안의 개수. 세부 항목 텍스트는 동일 레코드의 `ledger` 본문에서 파싱합니다.
    decided: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rejected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 지금까지 발급된 최대 쟁점 번호. 번호 중복 발급 방지 및 연속성 유지의 기준이 됩니다.
    issue_high: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 직접 수정(`kind=edit`) 시 생성된 시스템 안내 메시지의 ID.
    message_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    session: Mapped["SessionModel"] = relationship("SessionModel", back_populates="ledger_revisions")


class ToolCallRecordModel(Base):
    __tablename__ = "tool_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    # 이 호출을 낸 발언. 도구는 실행하는 **즉시** 기록되고(발언이 끝나기 전에 서버가 죽어도
    # 무엇을 실행했는지 남도록), 발언이 기록될 때 같은 커밋에서 여기가 채워집니다. 턴이
    # 끊긴 뒤에도 NULL 이면 끝나지 못한 발언이 실행한 것입니다.
    message_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    turn_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    agent_key: Mapped[str] = mapped_column(String(50))
    tool_name: Mapped[str] = mapped_column(String(100))
    arguments: Mapped[Any] = mapped_column(JSON, default=dict)
    output: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="success")  # 'success', 'error', 'denied'
    # 도구 보안 판정 (`app/orchestration/gates/tool_gate.py`). 비어 있으면 판정 없이 실행된 호출.
    #   decision : allow · approved · deny · hard · rejected · timeout
    #   rule     : 걸린 규칙 원문, 허락한 범위, 또는 `mode:<모드>`
    #   approver : 사람이 답했으면 local · remote
    decision: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    risk: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    rule: Mapped[str] = mapped_column(Text, default="", nullable=False)
    approver: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    # 쓰기 도구가 파일에 남긴 변경 내역 (`app/agents/llm/write_diff.py`, ADR-066). 비교 대상 쓰기 호출이 아니거나 실패·거부된 호출(및 이전 기록)은 NULL.
    #   {path, new_file, added, removed, diff(변경 구간 ±3줄의 unified diff) | note(비교 생략·변경 없음 사유)}
    file_change: Mapped[Optional[Any]] = mapped_column(JSON(none_as_null=True), nullable=True)
    # 판정과 승인을 지나 실행에 들어간 시각. `created_at` 은 결과를 기록한 시각이라 곧 끝난 시각이고, 둘을 함께 알아야 다시
    # 보기(`app/ui/stage/replay.py`)가 실행 중인 도구와 자문을 보여 줍니다. 실행되지 않은 호출과 이전 기록은 NULL.
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    session: Mapped["SessionModel"] = relationship("SessionModel", back_populates="tool_calls")
    message: Mapped[Optional["MessageModel"]] = relationship("MessageModel", back_populates="tool_calls")


class ArtifactModel(Base):
    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    artifact_type: Mapped[str] = mapped_column(String(30), default="markdown")  # 'code', 'markdown', 'mermaid', 'json'
    title: Mapped[str] = mapped_column(String(255), default="Synthesized Artifact")
    content: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(50), default="markdown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    session: Mapped["SessionModel"] = relationship("SessionModel", back_populates="artifacts")


class SessionAgentModel(Base):
    """세션별 에이전트 페르소나 / 시스템 프롬프트 / 운영 설정 스냅샷.

    첫 유저 메시지 전에는 유저가 편집한 값을 담는 초안이고, 첫 메시지가 기록되는
    순간 그 시점의 유효값(초안이 없으면 conf.json 기본값)이 모든 에이전트에 대해
    기록되고 세션이 잠깁니다. 이후 세션을 다시 열면 여기 저장된 값이 사용됩니다.

    `config_snapshot` 은 그 시점의 `AgentConfig` 전체입니다 — 모델·엔드포인트·키·
    샘플링 값·도구 권한까지. 이것이 있어야 **시작한 대화가 자기완결적**입니다.
    conf.json 에서 그 에이전트를 지우거나 모델을 바꿔도 이 대화는 잠글 때의
    구성 그대로 이어집니다.
    """

    __tablename__ = "session_agents"
    __table_args__ = (UniqueConstraint("session_id", "agent_key", name="uq_session_agent"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    agent_key: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100), default="")
    role: Mapped[str] = mapped_column(String(150), default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    # 이 대화에서 이 에이전트가 갖는 겉모습. `config_snapshot` 안에도 같은 값이
    # 들어 있지만, 카드를 그리는 데 필요한 두 값만은 컬럼으로 따로 둡니다 —
    # 스냅샷이 없던 옛 대화에도 붙고, JSON 을 풀지 않고도 읽힙니다.
    card_color: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    icon_path: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 잠글 때 고정한 `AgentConfig` 전체. None 이면 이 컬럼이 생기기 전에 잠긴 대화라
    # 살아 있는 conf.json 을 그대로 씁니다 (지금까지 그래 왔던 대로).
    config_snapshot: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    session: Mapped["SessionModel"] = relationship("SessionModel", back_populates="agent_personas")


class ProjectInstructionApprovalModel(Base):
    """작업 공간마다 사람이 승인한 AGENTS.md 판 (ADR-064).

    승인된 판만 시스템 프롬프트에 오릅니다. 파일이 바뀌어 사람이 '이전 판 유지' 를 고르면 지금 파일이 아니라
    여기 적힌 본문을 씁니다. 그래서 해시만이 아니라 본문도 둡니다. 기본 작업 공간을 함께 쓰는 대화들은 같은
    승인을 나눠 씁니다 — 파일이 하나이기 때문입니다.
    """

    __tablename__ = "project_instruction_approvals"

    # 작업 공간의 절대 경로 (`project_instructions.workspace_key`: Windows 에서는 대소문자를 접은 값).
    workspace: Mapped[str] = mapped_column(Text, primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
