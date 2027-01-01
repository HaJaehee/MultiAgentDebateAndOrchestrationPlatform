"""턴 준비: 구성과 참여자, 스킬 지정, 도구 보안 문지기, 턴 상태의 초기화와 복원.
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Coroutine, Dict, List, Optional

from app.agents.base import Agent
from app.agents.llm.context import context_budget
from app.agents.personas import frozen_agents, prepare_agents_for_turn
from app.config import DEFAULT_SUB_DEBATE_ROUNDS, SKILL_NAME_PATTERN, clamp_sub_debate_rounds
from app.database.models import SessionModel
from app.common.events import EventCallback
from app.orchestration.gates import plan_gate
from app.orchestration import completion_gate, project_instructions, turns
from app.orchestration.context import EngineContext
from app.orchestration.gates.control import TurnControl
from app.orchestration.graphs.graph import GraphSpec, GraphTurnError
from app.orchestration.state import DebateState
from app.orchestration.strategies import get_strategy, resolve_strategy_name
from app.orchestration.gates.tool_gate import ToolGate

logger = logging.getLogger(__name__)


@dataclass
class TurnSetup:
    """한 턴의 구성과 참여자 (`TurnPreparer.setup`)."""

    strategy_name: str
    max_rounds: int
    parallel_limit: int
    active_keys: List[str]
    custom_instructions: str
    active_agents: List[Agent]
    orchestrator: Agent
    graph_spec: Optional[GraphSpec]
    memory_budget: int
    # 입력창에서 @전문가 @스킬 로 지정한 것 (전문가 키 → 스킬). 이 턴에만 겁니다.
    skill_designations: Dict[str, List[str]] = field(default_factory=dict)
    # 입력창에서 @언급한 파일 (작업 공간 기준 경로). 이 턴에만 겁니다.
    attachments: List[str] = field(default_factory=list)
    # 동료 자문(peers)의 상대가 될 수 있는 이 대화의 에이전트 전부. 참여자는 이번 턴의 사본이고,
    # 참여하지 않는 에이전트는 첫 턴에 고정한 스냅샷입니다 — 자문 상대를 고른 에이전트는 이번
    # 토론에 참여하지 않는 전문가에게도 물을 수 있습니다 (`peer_consultation.targets`).
    consult_pool: List[Agent] = field(default_factory=list)
    # 결정 장부 수렴 시 조기 종료 여부 및 턴 토큰 예산 한도(0: 무제한) (v1.5).
    converge_early: bool = True
    token_budget: int = 0
    # 종료 방식(`fixed` | `until_verified`), 완료 모드 안전 상한 라운드, 정체 재설계 회로 차단 상한.
    round_mode: str = completion_gate.ROUND_MODE_FIXED
    safety_max_rounds: int = completion_gate.DEFAULT_SAFETY_MAX_ROUNDS
    max_redesigns: int = completion_gate.DEFAULT_MAX_REDESIGNS
    # 전문가 에이전트의 사용자 질문 허용 여부 (`ask__ask_user`, v1.5).
    ask_user: bool = False
    # 쟁점을 전문가 두 명이 따로 다루는 서브 토론을 허용하는지와 한 번의 최대 라운드 수, 오케스트레이터가 그리는
    # 그래프의 기준이 될 그래프 파일 id (ADR-034).
    sub_debates: bool = False
    sub_debate_rounds: int = DEFAULT_SUB_DEBATE_ROUNDS
    base_graph_id: str = ""
    # 이번 턴에 넣을 AGENTS.md 판 (ADR-064). 새 턴은 엔진이 턴을 열기 전에 정하고
    # (`project_instructions.resolve_for_turn`), 끊긴 턴은 고정해 둔 것을 씁니다. None 이면 넣지 않습니다.
    project_instructions: Optional[Dict[str, Any]] = None

    def config(self, workspace: Path) -> Dict[str, Any]:
        """턴 기록에 고정해 둘 구성 (`TurnModel.config`). 끊긴 턴은 이 구성으로 마칩니다."""
        return {
            "strategy": self.strategy_name,
            "max_rounds": self.max_rounds,
            "parallel_limit": self.parallel_limit,
            "active_agents": list(self.active_keys),
            "custom_instructions": self.custom_instructions,
            "workspace_dir": str(workspace),
            "skill_designations": {k: list(v) for k, v in self.skill_designations.items()},
            "attachments": list(self.attachments),
            "converge_early": self.converge_early,
            "token_budget": self.token_budget,
            "round_mode": self.round_mode,
            "safety_max_rounds": self.safety_max_rounds,
            "max_redesigns": self.max_redesigns,
            "ask_user": self.ask_user,
            "sub_debates": self.sub_debates,
            "sub_debate_rounds": self.sub_debate_rounds,
            "graph_id": self.base_graph_id,
            # 대화에는 마지막 턴의 그래프만 남으므로(`sessions.graph_snapshot`), 지난 턴을 다시 볼 때는 이것을 씁니다.
            # 오케스트레이터가 그리는 그래프는 아직 없고, 그린 뒤 턴의 기록에 남습니다 (`turns.drawn_graph`).
            "graph": self.graph_spec.dump() if self.graph_spec is not None else None,
            "project_instructions": self.project_instructions,
        }


@dataclass(frozen=True)
class TurnScope:
    """한 턴 동안 단계 실행기들이 함께 들고 다니는 것.

    계획·토론·서브 토론·그래프·병렬 라운드·합성·커널 재현의 단계는 모두 같은 DB 세션, 턴 상태, 턴 구성,
    정지·승인 통로, 이벤트 콜백을 씁니다. 엔진이 턴을 열 때 하나 만들어 내려보내고, 단계는 여기서 꺼내 씁니다.
    오케스트레이터·참여자·그래프처럼 턴 구성에 있는 값도 `setup` 에서 읽습니다.

    `setup` 은 같은 객체를 가리킵니다. 오케스트레이터가 그래프를 그리면(`setup.graph_spec`) 그 뒤 단계도 그것을 봅니다.
    """

    db: Any
    state: DebateState
    setup: TurnSetup
    control: Optional[TurnControl]
    on_event: Optional[EventCallback]


def clean_skill_designations(
    designations: Optional[Dict[str, Any]], active_keys: List[str],
) -> Dict[str, List[str]]:
    """스킬 지정에서 이 턴에 쓸 수 있는 것만 남깁니다.

    참여하지 않는 전문가와 오케스트레이터(지목 대상이 아닙니다), 스킬 이름 규칙에 맞지 않는
    이름은 뺍니다. 지정은 화면이 보낸 값이고, 이름은 그대로 `allowed_skills` 에 더해지므로
    폴더 이름 규칙으로 거릅니다. 스킬이 실제로 있는지·켜져 있는지는 발언할 때 봅니다 (실시간).
    """
    active = set(active_keys) - {"orchestrator"}
    out: Dict[str, List[str]] = {}
    for key, names in (designations or {}).items():
        if key not in active or not isinstance(names, (list, tuple)):
            continue
        kept = [
            n for n in dict.fromkeys(str(x) for x in names)
            if SKILL_NAME_PATTERN.fullmatch(n)
        ]
        if kept:
            out[key] = kept
    return out


def clean_attachments(paths: Optional[Any]) -> List[str]:
    """첨부 경로의 빈 값과 중복을 뺍니다. 작업 공간 안인지는 읽을 때 봅니다 (`media.attachments_for`)."""
    if not isinstance(paths, (list, tuple)):
        return []
    return [p for p in dict.fromkeys(str(x).strip() for x in paths) if p]


def new_state(
    session_id: str,
    user_prompt: str,
    workspace: Path,
    setup: "TurnSetup",
    *,
    has_run_command: bool = False,
) -> DebateState:
    return DebateState(
        session_id=session_id,
        user_prompt=user_prompt,
        workspace_dir=str(workspace),
        strategy=setup.strategy_name,
        orchestrated=get_strategy(setup.strategy_name).uses_orchestrator,
        max_rounds=setup.max_rounds,
        round_mode=setup.round_mode,
        current_round=0,
        custom_instructions=setup.custom_instructions,
        project_instructions=project_instructions.render_block(
            setup.project_instructions, has_run_command=has_run_command,
        ),
        active_agent_keys=setup.active_keys,
        status="planning",
        memory_budget=setup.memory_budget,
        skill_designations={k: list(v) for k, v in setup.skill_designations.items()},
        attachments=list(setup.attachments),
        ask_user=setup.ask_user,
    )


def restore_turn_state(state: DebateState) -> None:
    """끊긴 턴의 기록에서, 도는 동안 상태가 들고 있던 값을 다시 셉니다."""
    turn_messages = state.messages[state.turn_message_start:]
    state.plan_index = turns.plan_position(state.messages, state.turn_message_start)
    # 승인은 그것이 가리키는 계획에만 유효합니다 (ADR-028). 승인 뒤에 계획이 바뀐 기록이면
    # 승인받지 않은 것으로 봅니다.
    state.plan_tasks, state.approval_index = [], None
    approval = plan_gate.approval_record(state.messages, state.turn_message_start)
    if approval is not None and state.plan_index is not None:
        index, meta = approval
        if meta.get("plan_id") == state.messages[state.plan_index].id:
            state.plan_tasks = plan_gate.clean_tasks(meta.get("tasks"))
            state.approval_index = index
    state.failed_agent_keys = turns.failed_agents(turn_messages)
    state.fallback_agent_keys = turns.fallback_agents(turn_messages)
    state.interjection_count = turns.count_kind(turn_messages, turns.KIND_INTERJECTION)
    state.current_round = max(
        (m.round_number for m in turn_messages if m.sender_key != "user"), default=0
    )
    state.acceptance_criteria = completion_gate.first_plan_criteria(state.messages, state.turn_message_start)
    early = turns.early_end(turn_messages)
    if early is not None:
        reason, round_number = early
        state.converged_round = round_number if reason == turns.EARLY_END_CONVERGED else None
        state.verified_round = round_number if reason == turns.EARLY_END_VERIFIED else None
        state.budget_stopped = reason == turns.EARLY_END_BUDGET
        state.stagnation_stopped = reason == turns.EARLY_END_STAGNATION
        state.cap_reached = reason == turns.EARLY_END_ROUND_CAP


def _apply_round_mode(strategy: Any, round_mode: str, max_rounds: int, safety_max_rounds: int) -> tuple[str, int]:
    if strategy.fixed_rounds:
        max_rounds = strategy.fixed_rounds
    if round_mode == completion_gate.ROUND_MODE_UNTIL_VERIFIED:
        if completion_gate.supports_until_verified(strategy):
            return round_mode, safety_max_rounds
        return completion_gate.ROUND_MODE_FIXED, max_rounds
    return round_mode, max_rounds


def _ensure_completion_roster(round_mode: str, active_agents: List[Agent]) -> None:
    if round_mode == completion_gate.ROUND_MODE_UNTIL_VERIFIED and not completion_gate.has_diagnostician(active_agents):
        raise ValueError(
            "진단 완료 모드('진단 완료까지')를 사용하려면 진단자(diagnostician) 진영의 "
            "전문가 에이전트를 1명 이상 활성화해야 합니다."
        )


class TurnPreparer:
    """턴의 구성과 참여자를 세우고, 이 턴의 도구 보안 문지기를 세웁니다."""

    def __init__(
        self, ctx: EngineContext, graph_for_turn: Callable[..., Awaitable[GraphSpec]],
    ) -> None:
        self.ctx = ctx
        # 그래프 토론이면 이 턴에 쓸 그래프를 읽고 검사해 고정합니다 (`GraphRunner.graph_for_turn`).
        self.graph_for_turn = graph_for_turn

    def rule_saver(
        self, session_id: str,
    ) -> Callable[[List[str], List[str]], Coroutine[Any, Any, None]]:
        """"이 대화에서 허용·거부" 목록을 세션에 저장하는 함수. 다음 턴의 게이트가 읽습니다."""

        async def save(grants: List[str], denials: List[str]) -> None:
            async with self.ctx.session_factory() as db:
                row = await db.get(SessionModel, session_id)
                if row is not None:
                    row.tool_grants = list(grants)
                    row.tool_denials = list(denials)
                    await db.commit()

        return save

    async def setup(
        self,
        db,
        session_model: SessionModel,
        *,
        control: Optional[TurnControl],
        on_event: Optional[EventCallback],
        config: Optional[Dict[str, Any]] = None,
        graph_spec: Optional[GraphSpec] = None,
        skill_designations: Optional[Dict[str, List[str]]] = None,
        attachments: Optional[List[str]] = None,
    ) -> "TurnSetup":
        """턴의 구성과 참여자를 세웁니다. 도구 보안 문지기도 여기서 섭니다.

        `config` 가 없으면 지금 대화 설정으로(새 턴), 있으면 그 구성으로(끊긴 턴) 세웁니다.
        스킬 지정과 첨부도 같습니다 — 새 턴은 넘겨받은 것을, 끊긴 턴은 고정해 둔 것을 씁니다.
        도구 보안(모드·허용·거부)은 어느 쪽이든 **지금** 대화 설정을 따릅니다 — 사람이 끊긴
        사이에 조인 보안을 이어 가는 턴이 우회하면 안 됩니다.
        """
        session_id = session_model.id
        if config is None:
            # 옛 이름으로 저장된 대화도 지금 쓰는 전략으로 옮겨 돌립니다.
            strategy_name = resolve_strategy_name(session_model.strategy)
            max_rounds = session_model.max_rounds
            # 병렬 지시 전략에서만 읽힙니다. 0 이나 음수는 "동시에 아무도 못 돈다"
            # 는 뜻이 되어 라운드가 통째로 비므로 최소 1 로 올립니다.
            parallel_limit = max(1, int(session_model.parallel_limit or 3))
            active_keys = session_model.active_agents or ["orchestrator", "architect", "coder", "critic"]
            custom_instructions = session_model.custom_instructions or ""
            designations = skill_designations
            attached = attachments
            converge_early = bool(session_model.converge_early)
            token_budget = max(0, int(session_model.token_budget or 0))
            round_mode = completion_gate.resolve_round_mode(getattr(session_model, "round_mode", None))
            safety_max_rounds = completion_gate.clamp_safety_max_rounds(
                getattr(session_model, "safety_max_rounds", completion_gate.DEFAULT_SAFETY_MAX_ROUNDS)
            )
            max_redesigns = completion_gate.DEFAULT_MAX_REDESIGNS
            ask_user = bool(session_model.ask_user)
            sub_debates = bool(session_model.sub_debates)
            sub_debate_rounds = clamp_sub_debate_rounds(session_model.sub_debate_rounds)
            base_graph_id = (session_model.graph_id or "").strip()
            frozen_instructions = None
        else:
            strategy_name = resolve_strategy_name(config.get("strategy"))
            max_rounds = int(config.get("max_rounds") or session_model.max_rounds or 3)
            parallel_limit = max(1, int(config.get("parallel_limit") or 3))
            active_keys = list(config.get("active_agents") or session_model.active_agents or [])
            custom_instructions = str(config.get("custom_instructions") or "")
            designations = config.get("skill_designations")
            attached = config.get("attachments")
            converge_early = bool(config.get("converge_early", True))
            token_budget = max(0, int(config.get("token_budget") or 0))
            round_mode = completion_gate.resolve_round_mode(config.get("round_mode"))
            safety_max_rounds = completion_gate.clamp_safety_max_rounds(
                config.get("safety_max_rounds", max_rounds)
            )
            max_redesigns = max(
                0,
                int(config.get("max_redesigns", completion_gate.DEFAULT_MAX_REDESIGNS)),
            )
            ask_user = bool(config.get("ask_user", False))
            sub_debates = bool(config.get("sub_debates", False))
            sub_debate_rounds = clamp_sub_debate_rounds(config.get("sub_debate_rounds"))
            base_graph_id = str(config.get("graph_id") or "")
            frozen_instructions = config.get("project_instructions")

        # 도구 보안: 이 대화의 모드와 "이 대화에서 허용·거부" 목록으로 문지기를 세웁니다.
        self.ctx.tool_gates[session_id] = ToolGate(
            session_id=session_id,
            mode=session_model.tool_mode or "",
            grants=list(session_model.tool_grants or []),
            denials=list(session_model.tool_denials or []),
            control=control,
            on_event=on_event,
            save_rules=self.rule_saver(session_id),
        )

        # 라운드 수가 정해진 전략은 대화 설정의 '최대 라운드' 를 쓰지 않습니다 (단일 에이전트 채팅은 1).
        strategy = get_strategy(strategy_name)
        round_mode, max_rounds = _apply_round_mode(strategy, round_mode, max_rounds, safety_max_rounds)

        # Ensure orchestrator is in active keys
        # 오케스트레이터를 쓰지 않는 전략에서도 넣어 둡니다. 안내 기록의 발신자와 턴 구성이 이 자리를 전제로 하고,
        # 라운드의 발언자는 전략이 전문가 중에서만 고릅니다 (`specialists_of`).
        if "orchestrator" not in active_keys:
            active_keys = ["orchestrator"] + list(active_keys)
        if not strategy.uses_orchestrator and not [k for k in active_keys if k != "orchestrator"]:
            # 전략이 아무도 고르지 못하면 엔진은 우선순위 순으로 물러서는데, 그 끝에는 오케스트레이터만 남습니다.
            # 페르소나를 고정하기 전에 멈춥니다 — 첫 턴이면 아래에서 이 대화의 구성이 잠깁니다.
            raise ValueError("단일 에이전트 채팅으로 대화할 전문가 에이전트를 한 명 선택해 주십시오.")

        # 그래프 토론은 그래프에 놓인 에이전트가 곧 참여자입니다 (로스터 체크박스가 아니라). 오케스트레이터가
        # 그리는 전략은 체크한 전문가로 토론 직전에 그립니다 (`GraphDrafter`).
        if get_strategy(strategy_name).uses_graph_file:
            if graph_spec is None:
                graph_spec = await self.graph_for_turn(db, session_model, max_rounds)
            active_keys = ["orchestrator"] + graph_spec.agent_keys()
        else:
            graph_spec = None

        # 세션 페르소나를 적용합니다. 첫 턴이면 이 시점에 기록되고 잠깁니다.
        active_agents = await prepare_agents_for_turn(
            db, session_model, self.ctx.agent_pool, active_keys
        )
        _ensure_completion_roster(round_mode, active_agents)
        if graph_spec is not None:
            present = {a.key for a in active_agents}
            missing = [k for k in graph_spec.agent_keys() if k not in present]
            if missing:
                raise GraphTurnError(
                    f"그래프의 에이전트를 준비하지 못했습니다: {', '.join(missing)}"
                )
        orchestrator_agent = next(
            (a for a in active_agents if a.key == "orchestrator"),
            self.ctx.agent_pool.get_orchestrator(),
        )
        present_keys = {a.key for a in active_agents}
        consult_pool = list(active_agents) + [
            a for a in await frozen_agents(db, session_id, self.ctx.agent_pool) if a.key not in present_keys
        ]
        # 장부와 요약은 모든 참여자의 프롬프트에 실립니다. 상한을 가장 작은 창에 맞춥니다.
        memory_budget = min(
            (context_budget(a) for a in active_agents), default=context_budget(orchestrator_agent)
        )
        return TurnSetup(
            strategy_name=strategy_name,
            max_rounds=max_rounds,
            parallel_limit=parallel_limit,
            active_keys=list(active_keys),
            custom_instructions=custom_instructions,
            active_agents=active_agents,
            orchestrator=orchestrator_agent,
            graph_spec=graph_spec,
            memory_budget=memory_budget,
            skill_designations=clean_skill_designations(designations, active_keys),
            attachments=clean_attachments(attached),
            consult_pool=consult_pool,
            converge_early=converge_early,
            token_budget=token_budget,
            round_mode=round_mode,
            safety_max_rounds=safety_max_rounds,
            max_redesigns=max_redesigns,
            ask_user=ask_user,
            sub_debates=sub_debates,
            sub_debate_rounds=sub_debate_rounds,
            base_graph_id=base_graph_id,
            project_instructions=frozen_instructions if isinstance(frozen_instructions, dict) else None,
        )
