"""헤드리스(Headless) 토론 실행 코어: 세션 생성, 턴 시작·중단, 상태·결과 조회, 이벤트 스트리밍 (v1.5).

REST API(`app/services/api.py`의 `/api/sessions/...`)와 MADO MCP 서버(`app/services/mcp_server.py`)에서 이 모듈의 함수를 공통 사용합니다.
외부 스크립트, CI/CD, 타 AI 에이전트(Claude Code, Cursor 등)가 MADO를 '다중 에이전트 토론 팀' 도구로 활용할 수 있도록 지원합니다.

* 턴은 웹 화면에서 시작된 턴과 동일하게 `DebateRunner`가 백그라운드에서 비동기 실행합니다. 동일 세션을 웹 화면에서 열면
  진행 중인 토론이 실시간 표시되며 화면에서 수동 중단할 수도 있습니다.
* **비대면(Unattended) 턴 실행**: 기본적으로 `attended=False` 모드로 실행됩니다. 계획 승인 단계를 건너뛰고 자동 진행하며,
  도구 보안 정책상 "사용자 확인(Ask)" 대상 호출은 자동 차단(`unattended`)되고, 예산 한도 도달 시 별도 확인 없이 즉시 마무리합니다.
  사용자가 웹 UI에서 직접 개입하고자 할 때만 `attended=True`로 실행합니다.
* 결과 데이터는 데이터베이스로부터 조회하므로 서버 재기동이나 세션 재접속 후에도 동일한 상태가 일관되게 유지됩니다.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from sqlalchemy import desc, select

from app.agents.llm.usage import Usage
from app.agents.pool import get_agent_pool
from app.agents.skills import scan_skills
from app.config import DEFAULT_SUB_DEBATE_ROUNDS, MAX_SUB_DEBATE_ROUNDS, resolve_workspace_dir
from app.common.names import ORCHESTRATOR_KEY
from app.database.models import ArtifactModel, MessageModel, SessionModel, TurnModel
from app.database.session import get_session_factory
from app.mcp.policy import MODES as TOOL_MODES
from app.services import webhook
from app.services.new_session import API, add_new_session
from app.common.errors import NotFoundError, StateConflictError, UserInputError
from app.common.events import EventType
from app.orchestration.graphs.graph import validate_graph
from app.orchestration.graphs.graph_files import list_graphs as list_graph_files, load_graph
from app.orchestration import completion_gate, turns
from app.orchestration.run.runner import get_debate_runner
from app.orchestration.session_title import API_SESSION_TITLE
from app.orchestration.strategies import DEFAULT_STRATEGY, STRATEGY_MAP, get_strategy

# SSE 스트림 유휴 시 연결 유지를 위한 하트비트(빈 줄) 전송 간격 (프록시/클라이언트 타임아웃 방지).
KEEPALIVE_SECONDS = 15.0
MAX_ROUNDS_LIMIT = 10
MAX_PARALLEL_LIMIT = 10


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _clean_agents(keys: Optional[List[str]]) -> List[str]:
    """참여 에이전트 목록을 검증합니다. 미지정 시 활성화된 전체 에이전트가 배정되며 오케스트레이터는 자동 포함됩니다."""
    pool = get_agent_pool()
    enabled = [a.key for a in pool.list_all() if getattr(a, "enabled", True)]
    if not keys:
        chosen = enabled
    else:
        unknown = [k for k in keys if pool.get(k) is None]
        if unknown:
            raise UserInputError(f"존재하지 않거나 비활성화된 에이전트입니다: {', '.join(unknown)} (사용 가능: {', '.join(enabled)})")
        chosen = list(dict.fromkeys(keys))
    if ORCHESTRATOR_KEY not in chosen:
        chosen = [ORCHESTRATOR_KEY] + chosen
    return chosen


def _validate_round_mode(round_mode: str, safety_max_rounds: int, chosen: Any, keys: List[str]) -> str:
    mode = str(round_mode or completion_gate.ROUND_MODE_FIXED).strip().lower()
    if mode not in completion_gate.ROUND_MODES:
        raise UserInputError(f"지원되지 않는 round_mode 입니다: {round_mode} (지원: {', '.join(completion_gate.ROUND_MODES)})")
    if not completion_gate.MIN_SAFETY_MAX_ROUNDS <= int(safety_max_rounds) <= completion_gate.MAX_SAFETY_MAX_ROUNDS:
        raise UserInputError(
            f"safety_max_rounds 값은 {completion_gate.MIN_SAFETY_MAX_ROUNDS}~{completion_gate.MAX_SAFETY_MAX_ROUNDS} 사이여야 합니다."
        )
    if mode == completion_gate.ROUND_MODE_UNTIL_VERIFIED:
        if not completion_gate.supports_until_verified(chosen):
            raise UserInputError(f"전략 '{chosen.name}'에서는 진단 완료 모드(until_verified)를 사용할 수 없습니다.")
        pool = get_agent_pool()
        selected_objs = [pool.get(k) for k in keys if pool.get(k) is not None]
        if not completion_gate.has_diagnostician(selected_objs):
            raise UserInputError("진단 완료 모드(until_verified)는 diagnostician 진영 에이전트를 1명 이상 포함해야 합니다.")
    return mode


def _agent_enabled_map() -> Dict[str, bool]:
    return {a.key: bool(getattr(a, "enabled", True)) for a in get_agent_pool().list_all()}


def _graph_summary(graph_id: str) -> Dict[str, Any]:
    spec = load_graph(graph_id)
    report = validate_graph(spec, _agent_enabled_map())
    return {
        "id": spec.id,
        "name": spec.name or spec.id,
        "agents": spec.agent_keys(),
        "node_count": len(spec.nodes),
        "valid": report.ok,
        "problems": list(report.errors),
    }


def list_graphs() -> List[Dict[str, Any]]:
    """저장된 실행 그래프 목록과 각 그래프의 참여 에이전트·검증 상태를 반환합니다."""
    out: List[Dict[str, Any]] = []
    for gid, _name in list_graph_files():
        try:
            out.append(_graph_summary(gid))
        except (OSError, ValueError):
            continue
    return out


def get_graph(graph_id: str) -> Dict[str, Any]:
    """단일 실행 그래프의 요약과 노드 구성을 조회합니다."""
    gid = (graph_id or "").strip()
    try:
        spec = load_graph(gid)
    except FileNotFoundError as exc:
        raise NotFoundError(f"그래프를 찾을 수 없습니다: {gid}") from exc
    except (OSError, ValueError) as exc:
        raise UserInputError(f"그래프를 읽지 못했습니다: {gid} ({exc})") from exc
    report = validate_graph(spec, _agent_enabled_map())
    return {
        "id": spec.id,
        "name": spec.name or spec.id,
        "agents": spec.agent_keys(),
        "node_count": len(spec.nodes),
        "valid": report.ok,
        "problems": list(report.errors),
        "nodes": [{"id": n.id, "type": n.type, "agent": n.agent or None} for n in spec.nodes],
    }


def list_skills() -> List[Dict[str, Any]]:
    """현재 활성화된(사용 가능한) 스킬 목록을 반환합니다."""
    return [
        {
            "name": s.name,
            "title": s.title,
            "description": s.description,
            "has_scripts": bool(s.scripts),
        }
        for s in scan_skills()
        if s.usable
    ]


def _validate_tool_mode(tool_mode: str) -> str:
    mode = (tool_mode or "").strip()
    if mode and mode not in TOOL_MODES:
        raise UserInputError(f"지원되지 않는 tool_mode 입니다: {tool_mode} (지원: {', '.join(TOOL_MODES)})")
    return mode


def _validate_graph_choice(chosen: Any, graph_id: str, agents: Optional[List[str]]) -> Tuple[str, Optional[List[str]]]:
    gid = (graph_id or "").strip()
    if chosen.uses_graph_file and not gid:
        raise UserInputError(
            "graph_debate 전략은 저장된 그래프 ID(graph_id)를 지정해야 합니다 (`GET /api/graphs`로 목록 조회)."
        )
    if gid and not (chosen.uses_graph_file or chosen.draws_graph):
        raise UserInputError(f"전략 '{chosen.name}'에는 graph_id를 지정할 수 없습니다.")
    if not gid:
        return "", agents
    try:
        spec = load_graph(gid)
    except (OSError, ValueError) as exc:
        raise UserInputError(f"그래프를 읽지 못했습니다: {gid} ({exc})") from exc
    report = validate_graph(spec, _agent_enabled_map())
    if not report.ok:
        raise UserInputError(f"그래프 '{gid}' 검증 실패: {'; '.join(report.errors)}")
    if chosen.uses_graph_file:
        graph_keys = spec.agent_keys()
        if not agents:
            return gid, graph_keys
        missing = [k for k in graph_keys if k not in agents]
        if missing:
            raise UserInputError(f"그래프 '{gid}'가 필요로 하는 에이전트가 누락되었습니다: {', '.join(missing)}")
    return gid, agents


def _validate_skill_designations(raw: Optional[Dict[str, List[str]]]) -> Optional[Dict[str, List[str]]]:
    if not raw:
        return None
    pool = get_agent_pool()
    usable = {s.name for s in scan_skills() if s.usable}
    cleaned: Dict[str, List[str]] = {}
    for agent_key, skill_names in raw.items():
        if pool.get(agent_key) is None:
            raise UserInputError(f"skill_designations에 알 수 없는 에이전트가 있습니다: {agent_key}")
        names = [str(s).strip() for s in (skill_names or []) if str(s).strip()]
        bad = [s for s in names if s not in usable]
        if bad:
            raise UserInputError(f"사용할 수 없는 스킬입니다: {', '.join(bad)}")
        if names:
            cleaned[agent_key] = list(dict.fromkeys(names))
    return cleaned or None


def _validate_attachments(raw: Optional[List[str]], workspace_dir: Optional[str]) -> Optional[List[str]]:
    if not raw:
        return None
    ws = resolve_workspace_dir(workspace_dir or None).resolve()
    cleaned: List[str] = []
    for item in raw:
        text = str(item or "").strip().replace("\\", "/")
        if not text:
            continue
        if Path(text).is_absolute() or text.startswith("/") or (len(text) >= 2 and text[1] == ":"):
            raise UserInputError(f"attachments는 작업 공간 기준 상대 경로만 허용됩니다: {item}")
        target = (ws / text).resolve()
        try:
            rel = target.relative_to(ws).as_posix()
        except ValueError as exc:
            raise UserInputError(f"attachments 경로가 작업 공간을 벗어났습니다: {item}") from exc
        if not target.is_file():
            raise UserInputError(f"첨부 파일을 찾을 수 없습니다: {rel}")
        cleaned.append(rel)
    return list(dict.fromkeys(cleaned)) or None


async def create_session(
    *,
    title: str = "",
    strategy: str = DEFAULT_STRATEGY,
    max_rounds: int = 3,
    agents: Optional[List[str]] = None,
    custom_instructions: str = "",
    workspace_dir: str = "",
    converge_early: bool = True,
    token_budget: int = 0,
    round_mode: str = completion_gate.ROUND_MODE_FIXED,
    safety_max_rounds: int = completion_gate.DEFAULT_SAFETY_MAX_ROUNDS,
    sub_debates: bool = False,
    sub_debate_rounds: int = DEFAULT_SUB_DEBATE_ROUNDS,
    graph_id: str = "",
    tool_mode: str = "",
    parallel_limit: int = 3,
) -> Dict[str, Any]:
    """새 대화 세션을 생성합니다.

    `graph_debate`는 편집기로 저장해 둔 그래프 ID(`graph_id`)를 지정해야 하며, `adaptive_graph`는
    선택적 기준 그래프로 사용할 수 있습니다.
    """
    name = (strategy or "").strip()
    chosen = STRATEGY_MAP.get(name)
    if chosen is None:
        raise UserInputError(f"지원되지 않는 토론 전략입니다: {strategy} (지원 전략: {', '.join(STRATEGY_MAP)})")
    graph_id, agents = _validate_graph_choice(chosen, graph_id, agents)
    validated_tool_mode = _validate_tool_mode(tool_mode)
    if not 1 <= int(max_rounds) <= MAX_ROUNDS_LIMIT:
        raise UserInputError(f"max_rounds 값은 1~{MAX_ROUNDS_LIMIT} 사이여야 합니다.")
    if not 1 <= int(parallel_limit) <= MAX_PARALLEL_LIMIT:
        raise UserInputError(f"parallel_limit 값은 1~{MAX_PARALLEL_LIMIT} 사이여야 합니다.")
    if not 1 <= int(sub_debate_rounds) <= MAX_SUB_DEBATE_ROUNDS:
        raise UserInputError(f"sub_debate_rounds 값은 1~{MAX_SUB_DEBATE_ROUNDS} 사이여야 합니다.")
    keys = _clean_agents(agents)
    mode = _validate_round_mode(round_mode, safety_max_rounds, chosen, keys)
    if not chosen.uses_orchestrator and len([k for k in keys if k != ORCHESTRATOR_KEY]) != 1:
        raise UserInputError("단일 에이전트 채팅은 agents에 대화할 전문가 에이전트 한 명만 지정해야 합니다.")
    async with get_session_factory()() as db:
        sid = add_new_session(
            db, API,
            title=(title or "").strip()[:200] or API_SESSION_TITLE,
            strategy=name,
            max_rounds=int(max_rounds),
            round_mode=mode,
            safety_max_rounds=int(safety_max_rounds),
            parallel_limit=int(parallel_limit),
            active_agents=keys,
            known_agents=[a.key for a in get_agent_pool().list_all()],
            custom_instructions=custom_instructions or "",
            workspace_dir=(workspace_dir or "").strip(),
            tool_mode=validated_tool_mode,
            converge_early=bool(converge_early),
            token_budget=max(0, int(token_budget or 0)),
            sub_debates=bool(sub_debates),
            sub_debate_rounds=int(sub_debate_rounds),
            graph_id=graph_id,
        )
        await db.commit()
    return {
        "session_id": sid,
        "strategy": name,
        "agents": keys,
        "graph_id": graph_id or None,
        "tool_mode": validated_tool_mode or None,
        "parallel_limit": int(parallel_limit),
        "workspace_dir": str(resolve_workspace_dir(workspace_dir or None)),
    }


async def list_sessions(limit: int = 50) -> List[Dict[str, Any]]:
    runner = get_debate_runner()
    async with get_session_factory()() as db:
        rows = (await db.execute(
            select(SessionModel).order_by(desc(SessionModel.updated_at)).limit(max(1, min(limit, 500)))
        )).scalars().all()
    return [
        {"session_id": s.id, "title": s.title, "strategy": s.strategy, "agents": list(s.active_agents or []),
         "updated_at": _iso(s.updated_at), "running": runner.is_running(s.id)}
        for s in rows
    ]


async def _session_or_404(db, session_id: str) -> SessionModel:
    session = await db.get(SessionModel, session_id)
    if session is None:
        raise NotFoundError(f"대화 세션을 찾을 수 없습니다: {session_id}")
    return session


async def start_turn(
    session_id: str,
    prompt: str,
    *,
    attended: bool = False,
    skill_designations: Optional[Dict[str, List[str]]] = None,
    attachments: Optional[List[str]] = None,
    webhook_url: Optional[str] = None,
) -> Dict[str, Any]:
    """백그라운드에서 토론 턴을 시작하고 즉시 응답합니다. 이미 실행 중인 경우 409 반환."""
    prompt = (prompt or "").strip()
    if not prompt:
        raise UserInputError("사용자 요청 프롬프트(prompt)가 비어 있습니다.")
    validated_webhook = webhook.validate_webhook_url(webhook_url) if (webhook_url or "").strip() else None
    runner = get_debate_runner()
    async with get_session_factory()() as db:
        session = await _session_or_404(db, session_id)
        workspace = session.workspace_dir or None
    skills = _validate_skill_designations(skill_designations)
    files = _validate_attachments(attachments, workspace)
    if runner.is_running(session_id):
        raise StateConflictError("해당 대화 세션에서 이미 토론이 진행 중입니다. 완료 후 다시 시도해 주세요.")
    run = runner.start(
        session_id, prompt, workspace,
        skill_designations=skills, attachments=files, attended=attended,
    )
    if validated_webhook:
        webhook.attach_turn_webhook(run, validated_webhook, result_loader=turn_result)
    return {
        "session_id": session_id,
        "status": run.status,
        "attended": attended,
        **({"webhook": True} if validated_webhook else {}),
    }


async def interject_turn(
    session_id: str,
    text: str,
    *,
    skill_designations: Optional[Dict[str, List[str]]] = None,
    attachments: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """진행 중인 토론에 사용자 끼어들기 메시지를 전달합니다. 진행 중이 아니면 409."""
    body = (text or "").strip()
    if not body:
        raise UserInputError("끼어들기 메시지(text)가 비어 있습니다.")
    async with get_session_factory()() as db:
        session = await _session_or_404(db, session_id)
        workspace = session.workspace_dir or None
    skills = _validate_skill_designations(skill_designations)
    files = _validate_attachments(attachments, workspace)
    if not get_debate_runner().interject(session_id, body, skill_designations=skills, attachments=files):
        raise StateConflictError("진행 중인 토론이 없어 끼어들기를 전달할 수 없습니다.")
    return {"session_id": session_id, "accepted": True}


async def waiting_snapshot(session_id: str) -> Dict[str, Any]:
    """세션에서 현재 사람 응답을 기다리는 카드(계획·도구·질문·한도) 스냅샷을 반환합니다."""
    async with get_session_factory()() as db:
        await _session_or_404(db, session_id)
    run = get_debate_runner().get(session_id)
    if run is None or run.status != "running":
        return {
            "session_id": session_id, "running": False, "waiting": False,
            "plan": None, "tools": [], "questions": [], "decision": None,
        }
    snap = run.waiting.snapshot()
    plan = snap["plan_approval"]
    tools = snap["tool_approvals"]
    questions = snap["user_questions"]
    decision = snap["decision_request"]
    return {
        "session_id": session_id,
        "running": True,
        "waiting": bool(plan or tools or questions or decision),
        "plan": plan,
        "tools": tools,
        "questions": questions,
        "decision": decision,
    }


def _detect_waiting_kind(run: Any, request_id: str) -> str:
    if run.waiting.plan and str(run.waiting.plan.get("id") or "") == request_id:
        return "plan"
    if any(str(t.get("id") or "") == request_id for t in run.waiting.tools):
        return "tool"
    if any(str(q.get("id") or "") == request_id for q in run.waiting.questions):
        return "question"
    if run.waiting.decision and str(run.waiting.decision.get("id") or "") == request_id:
        return "decision"
    return ""


async def resolve_waiting(
    session_id: str,
    request_id: str,
    *,
    kind: str = "",
    decision: str = "",
    scope: Optional[List[str]] = None,
    reason: str = "",
    tasks: Optional[List[Dict[str, Any]]] = None,
    comment: str = "",
    task_comments: Optional[Dict[str, str]] = None,
    answer: str = "",
    extra: Optional[int] = None,
    approver: str = "remote",
) -> Dict[str, Any]:
    """대기 중인 승인·질문·한도 요청에 응답합니다 (`approver='remote'`에서는 `*_always` 차단)."""
    async with get_session_factory()() as db:
        await _session_or_404(db, session_id)
    runner = get_debate_runner()
    run = runner.get(session_id)
    if run is None or run.status != "running":
        raise StateConflictError("진행 중인 토론이 없어 응답을 전달할 수 없습니다.")
    resolved_kind = (kind or "").strip().lower() or _detect_waiting_kind(run, request_id)
    if resolved_kind not in ("tool", "plan", "question", "decision"):
        raise NotFoundError(f"대기 중인 요청을 찾을 수 없습니다: {request_id}")

    if resolved_kind == "tool":
        if decision.endswith("_always") and approver != "local":
            raise UserInputError("원격 호출에서는 '항상 허용/거부'(conf.json 저장) 규칙을 등록할 수 없습니다.")
        accepted = runner.resolve_tool_approval(
            session_id, request_id, decision,
            scope=scope or [], reason=reason or "", approver=approver,
        )
    elif resolved_kind == "plan":
        accepted = runner.resolve_plan_approval(
            session_id, request_id, decision,
            tasks=tasks, comment=comment or "", task_comments=task_comments, approver=approver,
        )
    elif resolved_kind == "question":
        accepted = runner.resolve_user_question(session_id, request_id, answer or "", approver=approver)
    else:
        if extra is None:
            raise UserInputError("한도 결정(decision) 응답에는 extra 정수 값이 필요합니다 (0=마무리, 양수=확장).")
        accepted = runner.resolve_decision(session_id, int(extra), request_id)

    if not accepted:
        raise NotFoundError(f"이미 처리되었거나 만료된 요청입니다: {request_id}")
    return {"session_id": session_id, "request_id": request_id, "kind": resolved_kind, "accepted": True}


def stop_turn(session_id: str) -> bool:
    """진행 중인 턴의 중단을 요청합니다 — 잔여 라운드를 건너뛰고 현재까지의 논의를 바탕으로 결론을 합성합니다."""
    return get_debate_runner().request_stop(session_id)


async def turn_status(session_id: str) -> Dict[str, Any]:
    """세션의 현재 상태를 조회합니다. 진행 중인 경우 실시간 진행 상태를, 유휴 상태인 경우 최종 턴 기록을 반환합니다."""
    async with get_session_factory()() as db:
        await _session_or_404(db, session_id)
    run = get_debate_runner().get(session_id)
    if run is not None and run.status == "running":
        return {
            "session_id": session_id, "running": True, "turn_id": run.turn_id, "phase": run.phase,
            "status_text": run.status_text, "round_info": run.round_info,
            "waiting_for_human": bool(
                run.waiting.plan or run.waiting.tools or run.waiting.questions or run.waiting.decision
            ),
        }
    result = await turn_result(session_id)
    return {"session_id": session_id, "running": False, **{k: result.get(k) for k in ("turn_id", "status", "error")}}


async def turn_result(session_id: str) -> Dict[str, Any]:
    """최종 턴의 실행 결과를 조회합니다: 최종 결론, 생성된 아티팩트, 결정 장부, 토큰 사용량, 조기 종료 여부, 작업 공간 변경 파일 통계."""
    async with get_session_factory()() as db:
        session = await _session_or_404(db, session_id)
        turn = (await db.execute(
            select(TurnModel).where(TurnModel.session_id == session_id)
            .order_by(desc(TurnModel.started_at)).limit(1)
        )).scalar_one_or_none()
        if turn is None:
            return {"session_id": session_id, "turn_id": None, "status": "none",
                    "conclusion": "", "artifacts": [], "decision_ledger": session.decision_ledger or ""}
        messages = (await db.execute(
            select(MessageModel).where(MessageModel.turn_id == turn.id).order_by(MessageModel.created_at)
        )).scalars().all()
        artifacts = (await db.execute(
            select(ArtifactModel)
            .where(ArtifactModel.session_id == session_id, ArtifactModel.created_at >= turn.started_at)
            .order_by(ArtifactModel.created_at)
        )).scalars().all()
    # 단일 에이전트 채팅의 턴은 합성이 없고 전문가의 답이 결론입니다 (ADR-067).
    orchestrated = get_strategy((turn.config or {}).get("strategy")).uses_orchestrator
    synthesis = turns.closing_message(messages, orchestrated=orchestrated)
    early = turns.early_end(messages)
    checkpoint = turn.checkpoint if isinstance(turn.checkpoint, dict) else {}
    return {
        "session_id": session_id,
        "turn_id": turn.id,
        "status": turn.status,
        "error": turn.error or None,
        "request": next((m.content for m in messages if turns.kind_of(m) == turns.KIND_OPENING), ""),
        "conclusion": synthesis.content if synthesis is not None else "",
        "artifacts": [
            {"type": a.artifact_type, "title": a.title, "language": a.language, "content": a.content}
            for a in artifacts
        ],
        "decision_ledger": session.decision_ledger or "",
        "failed_agents": turns.failed_agents(messages),
        "ended_early": {"reason": early[0], "round": early[1]} if early else None,
        "usage": Usage.of(turn.usage).as_meta() if turn.usage else None,
        "files_changed": checkpoint.get("changed"),
        "started_at": _iso(turn.started_at),
        "finished_at": _iso(turn.finished_at),
    }


async def wait_for_turn(session_id: str, timeout: float) -> bool:
    """진행 중인 턴이 완료될 때까지 대기합니다. 완료 시 True, 제한 시간 초과 시 False 반환."""
    run = get_debate_runner().get(session_id)
    if run is None or run.status != "running" or run.task is None:
        return True
    try:
        await asyncio.wait_for(asyncio.shield(run.task), timeout=timeout)
    except asyncio.TimeoutError:
        return False
    except Exception:  # noqa: BLE001 - 예외 발생 시에도 실행 종료로 간주하며 상세 사유는 결과 조회에서 확인합니다
        return True
    return True


def _jsonable(event: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(event)
    for key, value in list(out.items()):
        if isinstance(value, set):
            out[key] = sorted(value)
    return out


async def events(session_id: str) -> AsyncIterator[Dict[str, Any]]:
    """진행 중인 턴의 이벤트를 실시간 스트리밍합니다. 초기 연결 시 `snapshot`, 완료 시 `run_finished`를 전송합니다.

    진행 중인 턴이 없으면 `idle` 이벤트를 전송하고 종료합니다. 유휴 구간에서는 하트비트 유지를 위해 `None`을 yield합니다.
    """
    run = get_debate_runner().get(session_id)
    if run is None or run.status != "running":
        yield {"type": "idle", "session_id": session_id}
        return
    queue = run.subscribe()
    try:
        yield {"type": "snapshot", **_jsonable(run.snapshot())}
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_SECONDS)
            except asyncio.TimeoutError:
                yield None  # type: ignore[misc]
                continue
            yield _jsonable(event)
            if event.get("type") == EventType.RUN_FINISHED:
                return
    finally:
        run.unsubscribe(queue)
