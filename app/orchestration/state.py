from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field

from app.agents.ask_user import MAX_QUESTIONS_PER_TURN
from app.agents.llm.usage import Usage


class ArtifactItem(BaseModel):
    id: Optional[str] = None
    artifact_type: str = "markdown"  # 'code', 'markdown', 'mermaid', 'json'
    title: str
    content: str
    language: str = "markdown"


FALLBACK_BADGE = "기본 모델로 응답"


def fallback_sentence(llm_meta: Any) -> str:
    """전역 기본 모델이 대신 답한 발언이면 그 사실을 한 문장으로. 아니면 빈 문자열.

    발언 카드의 툴팁과 저장 문서가 같은 문장을 씁니다 (`MessageModel.llm_meta`, ADR-030).
    """
    if not isinstance(llm_meta, dict) or not llm_meta.get("fallback"):
        return ""
    intended = llm_meta.get("intended_model") or "정해 둔 모델"
    model = llm_meta.get("model") or "기본 모델"
    reason = llm_meta.get("reason_label") or "연결 실패"
    return f"`{intended}` 에 연결하지 못해({reason}) 기본 모델 `{model}` 이 대신 답했습니다."


class DebateMessage(BaseModel):
    id: Optional[str] = None
    sender_key: str
    sender_name: str
    sender_role: str
    content: str
    round_number: int = 0
    msg_type: str = "agent"  # 'user', 'orchestrator', 'agent', 'system', 'error'
    tool_calls: List[Dict[str, Any]] = Field(default_factory=list)
    # 발언이 실제로 시작·종료된 시각 (`MessageModel.started_at` / `finished_at`).
    # 걸리는 시간이 없는 기록(사람 발언, 지명 결과)은 두 값이 같습니다.
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    # 이 발언이 턴을 마무리한 합성 발언이면 그 턴이 시작된 시각 (`MessageModel.turn_started_at`).
    turn_started_at: Optional[datetime] = None
    # 메시지가 속한 턴 ID (`MessageModel.turn_id`). UI에서 라운드 묶음 식별 키(턴 ID, 라운드 번호)로 사용합니다.
    turn_id: Optional[str] = None
    # 발언 일련번호 (`MessageModel.speech_no`, ADR-052). 사용자 발언 및 시스템 메모는 None입니다.
    speech_no: Optional[int] = None
    # 그래프 토론에서 이 발언을 낸 노드 (`MessageModel.graph_node_id`).
    graph_node_id: Optional[str] = None
    # 노드의 출력으로 나간 핀 (`MessageModel.graph_port`). 출력이 아닌 기록은 None.
    graph_port: Optional[str] = None
    # 이 기록이 턴의 흐름에서 맡은 자리 (`MessageModel.turn_meta`, `app/orchestration/turns.py`).
    turn_meta: Optional[Dict[str, Any]] = None
    # 모델 실행 메타데이터 (`MessageModel.llm_meta`): 폴백 모델 적용 여부(`fallback` 등),
    # 해당 발언의 소모 토큰 및 호출 소요 시간(`usage`, `app/agents/llm/usage.py`). 메타데이터가 없으면 None.
    llm_meta: Optional[Dict[str, Any]] = None

    @property
    def speaker(self) -> str:
        """프롬프트에 적는 발언자 — "System Architect (High-Level …)".

        역할이 없으면 이름만 씁니다. 유저 발언이 그렇습니다 — 이 앱의 유저는 한 명이고
        요청하는 쪽도 늘 그 유저라, 역할 칸이 이름을 되풀이할 뿐입니다.
        """
        return f"{self.sender_name} ({self.sender_role})" if self.sender_role else self.sender_name

    @property
    def tag(self) -> str:
        """발언 번호 라벨 (예: `S14`). 발언 번호가 없으면 빈 문자열을 반환합니다."""
        return f"S{self.speech_no}" if self.speech_no else ""

    @property
    def speaker_label(self) -> str:
        """프롬프트 헤더에 표기될 발언자 라벨 — 예: "System Architect (High-Level …) · S14" (ADR-052).

        발언 번호는 메시지 레코드에 불변으로 저장되므로 후속 라운드에서도 동일한 텍스트가 유지되어 프롬프트 캐시 접두부를 온전히 활용할 수 있습니다 (ADR-045).
        """
        return f"{self.speaker} · {self.tag}" if self.tag else self.speaker


class DebateState(BaseModel):
    session_id: str
    user_prompt: str
    # 이 턴의 기록 (`TurnModel`). 발언·도구 기록이 모두 이것을 가리킵니다.
    turn_id: Optional[str] = None
    # 끊긴 턴을 다시 세운 경우 (ADR-024). `stopped_early` 와 함께 켜지면 사람이 아니라 서버
    # 중단으로 덜 논의된 것이라, 합성 지시와 보고서가 그렇게 적습니다.
    interrupted: bool = False
    # 이 턴이 끊긴 채로 있던 시간의 합(초)과 이어 간 횟수. 보고서의 총 경과에 함께 적습니다.
    paused_seconds: int = 0
    resumed_count: int = 0
    # 도구 단위로 이어 갈 발언의 초안 (ADR-025). 키는 `turns.draft_key`, 값은 {id, kind, started_at,
    # state}. `SpeechRunner.speak` 이 자기 자리의 초안을 꺼내 이어 가고, 쓰이지 않은 것은 턴이 끝날 때 정리됩니다.
    resume_drafts: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # 이 턴이 빌린 MCP 런타임의 작업 공간. 런타임 객체 자체가 아니라 **키**를
    # 들고 다닙니다 — 살아 있는 프로세스 묶음의 소유권은 풀에 있고, 상태는
    # 직렬화되어 화면과 기록으로 흘러가기 때문입니다 (`app/mcp/pool.py`).
    workspace_dir: str = ""
    strategy: str = "sequential_debate"
    # 오케스트레이터가 이 턴을 맡는지 (`BaseDebateStrategy.uses_orchestrator`). False 면 결정 장부를
    # 발언 프롬프트에 싣지 않고 고치지도 않습니다 — 단일 에이전트 채팅(ADR-067).
    orchestrated: bool = True
    max_rounds: int = 3
    round_mode: str = "fixed"
    current_round: int = 0
    # `until_verified` 모드에서 최초 계획으로부터 추출해 고정 유지하는 완료 기준 `[("AC-1", "..."), ...]`.
    acceptance_criteria: List[Tuple[str, str]] = Field(default_factory=list)
    custom_instructions: str = ""
    # 이번 턴에 고정한 작업 공간 AGENTS.md 블록 (ADR-064, `project_instructions.render_block`). 발언의 시스템
    # 프롬프트에만 오릅니다. 빈 문자열이면 넣지 않습니다.
    project_instructions: str = ""
    active_agent_keys: List[str] = Field(default_factory=list)
    # 입력창에서 `@전문가 @스킬` 로 지정한 스킬 (전문가 키 → 스킬). 이 턴에만 걸리고, 그 전문가의
    # 발언마다 미리 불립니다 (`SpeechRunner.speak`). 개입 메모로 더해질 수 있습니다.
    skill_designations: Dict[str, List[str]] = Field(default_factory=dict)
    # 입력창에서 @언급한 파일 (작업 공간 기준 경로). 받을 형식을 켠 에이전트의 이번 턴 발언마다 내용째 실립니다
    # (`app/agents/media.py`). 개입 메모로 더해질 수 있습니다.
    attachments: List[str] = Field(default_factory=list)
    messages: List[DebateMessage] = Field(default_factory=list)
    tool_records: List[Dict[str, Any]] = Field(default_factory=list)
    is_consensus_reached: bool = False
    # 사용자가 남은 라운드를 건너뛰고 합성으로 넘어가도록 요청했는지. 합성
    # 프롬프트가 "덜 논의된 상태" 를 알고 쓰도록 여기에 남깁니다.
    stopped_early: bool = False
    # 결정 장부 수렴으로 남은 라운드를 조기 종료한 라운드 번호 (v1.5). 정상 합의 도달로 처리됩니다.
    converged_round: Optional[int] = None
    # `until_verified` 모드에서 진단 에이전트 완료 검증으로 정상 종료된 라운드 번호.
    verified_round: Optional[int] = None
    # `until_verified` 모드에서 재설계 한도 초과로 정체 회로 차단기가 발동했는지 여부.
    stagnation_stopped: bool = False
    # `until_verified` 모드에서 완료 검증 없이 안전 상한 라운드에 도달했는지 여부.
    cap_reached: bool = False
    # 턴 토큰 예산 초과로 인한 조기 종료 여부. `stopped_early`와 함께 설정됩니다 (불완전 종료).
    budget_stopped: bool = False
    # 전문가 에이전트의 사용자 질문 허용 여부 및 잔여 질문 횟수 (`app/agents/ask_user.py`). 잔여 횟수는 단일
    # 요소 리스트로 턴 전체에서 공유 참조됩니다.
    ask_user: bool = False
    questions_left: List[int] = Field(default_factory=lambda: [MAX_QUESTIONS_PER_TURN])
    # 토론 도중 끼어든 사용자 개입 발언의 수.
    interjection_count: int = 0
    # 컨텍스트 창이 넘쳐 사람에게 물어본 결과. 한 턴에 한 번만 묻고 그 답을
    # 나머지 발언에 그대로 씁니다 — 발언마다 물으면 토론을 진행할 수 없습니다.
    # None 이면 아직 묻지 않은 것이고, 값이 있으면 넓혀 준 토큰 수입니다.
    context_grant: Optional[int] = None
    # 컨텍스트 한도로 생략된 기록의 누적 건수 (발언·도구 관측·합성 전사 전부).
    context_dropped: int = 0
    # `messages` 중 **이번 턴**이 시작되는 자리. 앞쪽은 이전 턴 기록을 맥락으로 불러온
    # 것입니다. 산출물(전문가 코드, 합성 실패 시의 대체 결론)은 이번 턴 발언에서만 모읍니다.
    turn_message_start: int = 0
    # LLM 응답을 받지 못해 이번 턴에서 발언하지 못한 에이전트. 합성 프롬프트와
    # 요약 아티팩트가 "없는 의견"을 있는 것처럼 다루지 않도록 여기에 남깁니다.
    failed_agent_keys: List[str] = Field(default_factory=list)
    # 이번 턴에 자기 모델이 아니라 전역 기본 모델로 발언한 에이전트 (`llm.fallback`, ADR-030).
    # 실패가 아닙니다 — 발언은 받았습니다. 다만 여러 모델을 섞어 얻으려던 다양성이 그만큼 줄었으므로
    # 턴이 끝날 때 사람에게 알립니다.
    fallback_agent_keys: List[str] = Field(default_factory=list)
    # ---- 대화 기억 (`app/orchestration/memory/context_memory.py`) ----
    # 이번 턴 오케스트레이터 계획 발언의 자리. 목표 메시지에 고정합니다.
    plan_index: Optional[int] = None
    # 유저가 승인한 태스크 분담과 그 승인 기록의 자리 (ADR-028, `app/orchestration/gates/plan_gate.py`).
    # 비어 있으면 승인을 거치지 않은 턴입니다 — 그때는 예전처럼 계획 발언만 고정됩니다.
    plan_tasks: List[Dict[str, Any]] = Field(default_factory=list)
    approval_index: Optional[int] = None
    # 결정 장부와, 장부에 반영된 발언의 수 (`messages[:ledger_through]`).
    decision_ledger: str = ""
    ledger_through: int = 0
    # 세션의 쟁점 색인 (`ledger_history.IssueIndex`, ADR-051). 턴 내 최초 장부 갱신 시 DB 개정 이력으로부터 한 번 구축하며,
    # 이후에는 메모리 상에서 갱신합니다. 직렬화에서 제외됩니다.
    issue_index: Optional[Any] = Field(default=None, exclude=True)
    # 발언 번호 카운터 (ADR-052). 가장 최근에 발급된 번호입니다. 턴 내 최초 발급 시 DB 최댓값 및 현재 턴 초안의 예약
    # 번호와 동기화하며(`turns.ensure_speech_counter`), 이후에는 인메모리에서 순차 증가합니다.
    speech_counter: int = 0
    speech_counter_ready: bool = Field(default=False, exclude=True)
    # 앞선 기록의 누적 요약과, 요약이 덮는 발언의 수 (`messages[:summary_through]`).
    transcript_summary: str = ""
    summary_through: int = 0
    # 이번 턴 참여자 중 가장 작은 컨텍스트 예산. 장부·요약의 크기 상한이 여기에 맞춰집니다.
    # 0 이면 모름 — 그때는 부르는 쪽의 예산을 씁니다.
    memory_budget: int = 0
    artifacts: List[ArtifactItem] = Field(default_factory=list)
    status: str = "idle"  # 'idle', 'planning', 'debating', 'synthesizing', 'completed', 'error'
    current_speaker: Optional[str] = None
    error_message: Optional[str] = None
    # 해당 턴의 LLM 누적 사용량 계측기 (`llm_usage.measuring`). 발언 및 보조 호출(장부, 요약, 라우팅) 전체를 합산하며,
    # 재개된 턴의 경우 이전 누적값부터 합산하여 턴 레코드(`TurnModel.usage`)에 보존됩니다.
    usage: Usage = Field(default_factory=Usage)

    @property
    def prompt_ledger(self) -> str:
        """발언 프롬프트에 실을 결정 장부. 오케스트레이터가 없는 턴에서는 비어 있습니다."""
        return self.decision_ledger if self.orchestrated else ""
