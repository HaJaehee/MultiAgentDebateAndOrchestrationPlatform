"""HTTP 엔드포인트: `/api/*` 와 에이전트 아이콘.

화면은 NiceGUI(웹소켓)로 돌고, 여기 있는 것은 상태 확인·진단 보고·아이콘처럼 HTTP 로 받는 편이 나은
것들입니다. 접근 제어는 앱 바깥 계층(`app/common/security.py` 의 `AccessMiddleware`)이 모든 경로에 똑같이 겁니다.

`/api/sessions/...` 는 UI 없이 토론 세션을 실행하는 헤드리스 REST API 엔드포인트입니다 (v1.5, `app/services/headless.py`). 로컬 환경에서는 직접 호출 가능하며, 원격 환경에서는 마스터 토큰을 `Authorization: Bearer` 헤더로 전달합니다.
"""

import asyncio
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.common.errors import MadoError, NotFoundError
from app.common.security import request_is_local
from app.common.about import APP_VERSION_LABEL, AUTHOR, AUTHOR_EMAIL
from app.agents.personas import effective_personas
from app.agents.pool import get_agent_pool
from app.agents.skills import scan_skills, skills_root
from app.config import DEFAULT_SUB_DEBATE_ROUNDS, get_config, resolve_agent_icon
from app.common.paths import PROJECT_ROOT
from app.database.models import SessionModel
from app.database.session import get_session_factory
from app.services.diagnostics import MAX_CLIENT_REPORT_BYTES, loop_health, parse_client_body, record_client_report
from app.services import headless, pack_service, preset_service
from app.services.roster_apply import RosterApply
from app.mcp.pool import get_runtime_pool
from app.orchestration.run.runner import get_debate_runner
from app.orchestration.strategies import DEFAULT_STRATEGY
from app.services.plugins import plugin_records

router = APIRouter()

# 아이콘 파일을 못 찾았을 때 대신 내려주는 그림. 아바타가 깨진 이미지로 남는
# 것보다, 아무 말 없이 기본 로봇이 서 있는 편이 낫습니다.
FALLBACK_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="#94a3b8">'
    '<path d="M20 9V7a2 2 0 0 0-2-2h-3V3.5a1.5 1.5 0 0 0-3 0V5H9a2 2 0 0 0-2 2v2H5.5a1.5 1.5 0 0 0 0 3H7v5'
    'a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-5h1.5a1.5 1.5 0 0 0 0-3H20zm-8.5 2.5a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0z'
    'm7 0a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0zM9 16h9v1.5H9V16z"/></svg>'
)


@router.get("/api/health")
async def health_check():
    cfg = get_config()
    pool = get_agent_pool()
    return {
        "status": "healthy",
        "version": APP_VERSION_LABEL,
        "author": {"name": AUTHOR, "email": AUTHOR_EMAIL},
        "app": {"host": cfg.app.host, "port": cfg.app.port, "debug": cfg.app.debug},
        "registered_agents": [a.key for a in pool.list_all()],
        # 이벤트 루프가 붙잡혔던 기록의 요약 (`app/services/diagnostics.py`). 감시가 꺼져 있으면 null.
        "event_loop": loop_health(),
    }


@router.post("/api/diagnostics/client")
async def diagnostics_client(request: Request) -> Response:
    """브라우저가 보내는 진단 보고 — 긴 작업, 연결 끊김과 그 사유 (`app/ui/diagnostics_script.py`).

    웹소켓이 아니라 HTTP 로 받습니다. 소켓이 끊긴 그 순간의 보고가 가장 중요한데, 그때는 소켓으로
    보낼 수 없기 때문입니다. 접근 제어는 다른 `/api/*` 와 같습니다 (주인만, 같은 출처만).
    """
    if int(request.headers.get("content-length") or 0) > MAX_CLIENT_REPORT_BYTES:
        return Response(status_code=413)
    report, problem = parse_client_body(await request.body())
    if problem:
        return Response(status_code=400)
    if isinstance(report, dict):
        report.setdefault("user_agent", request.headers.get("user-agent", ""))
    record_client_report(report, request.client.host if request.client else "")
    return Response(status_code=204)


@router.get("/agent-icon")
async def agent_icon(src: str = ""):
    """에이전트 아이콘 이미지. `src` 는 conf.json 에 적힌 경로입니다.

    내려주는 것은 **프로젝트 폴더 안의 이미지 파일** 뿐입니다. 경로가 설정에서
    오는 값이라, 그 밖을 가리키면 (`../..`, 절대 경로) 파일을 읽어 주지 않습니다.

    못 찾으면 404 가 아니라 기본 그림을 200 으로 돌려줍니다. 화면은 이미 그려진
    뒤이고, 여기서 실패하면 아바타 자리가 깨진 이미지로 남습니다.
    """
    path = resolve_agent_icon(src)
    if path is not None:
        try:
            path.relative_to(PROJECT_ROOT)
        except ValueError:
            path = None

    if path is None:
        return Response(
            content=FALLBACK_ICON_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )
    # 파일 이름에 내용 해시가 들어가므로 오래 캐시해도 안전합니다. 손으로 적은
    # 경로까지 그렇지는 않아 하루로 둡니다.
    return FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/api/agents")
async def list_agents():
    pool = get_agent_pool()
    return [
        {
            "key": a.key,
            "name": a.name,
            "role": a.role,
            "model": a.model,
            "api_base": a.api_base,
            "api_version": a.api_version,
            "provider": a.provider,
            "has_api_key": bool(a.api_key and a.api_key.strip()),
            "mode": "live" if a.is_live else "unconfigured",
            "temperature": a.temperature,
            "max_tokens": a.max_tokens,
            "sequential_thinking": a.sequential_thinking.model_dump(exclude={"prompt_template"}),
            "decision_llm": {
                **a.decision_llm.model_dump(exclude={"api_key"}),
                "effective_model": a.decision_llm.effective_model,
                "effective_api_base": a.decision_llm.effective_api_base,
                "has_api_key": bool(a.decision_llm.effective_api_key),
                "has_conf_api_key": a.decision_llm.has_conf_api_key,
            },
            "allowed_mcp_servers": a.allowed_mcp_servers,
            "allowed_skills": a.allowed_skills,
            "allowed_modalities": a.allowed_modalities,
            "card_color": a.card_color,
            "icon": a.icon,
        }
        for a in pool.list_all()
    ]


@router.get("/api/sessions/{session_id}/personas")
async def session_personas(session_id: str):
    """세션에서 실제로 쓰이는 에이전트 페르소나와 잠금 여부."""
    async with get_session_factory()() as db:
        result = await db.execute(select(SessionModel).where(SessionModel.id == session_id))
        session_model = result.scalar_one_or_none()
        if session_model is None:
            return _error(NotFoundError(f"대화 세션을 찾을 수 없습니다: {session_id}"))
        personas = await effective_personas(db, session_id, get_agent_pool())

    return {
        "session_id": session_id,
        "personas_locked": bool(session_model.personas_locked),
        "agents": [p.model_dump() for p in personas.values()],
    }


@router.get("/api/mcp")
async def mcp_status():
    """MCP 서버별 연결 상태. conf.json 에서 비활성화한 서버도 함께 보고합니다.

    서버는 작업 공간마다 따로 뜹니다. 목록(평평한 모양)은 **기본 작업 공간**의 것이고,
    살아 있는 런타임 전부는 `runtimes` 에 담깁니다.
    """
    cfg = get_config()
    pool = get_runtime_pool()
    status = pool.default_runtime().connection_status()
    servers = [
        {
            "name": name,
            "enabled": server_cfg.enabled,
            "command": server_cfg.command,
            **(
                status.get(name)
                or {"connected": False, "available": False, "tool_count": 0, "error": None}
            ),
        }
        for name, server_cfg in cfg.mcp_servers.items()
    ]
    return {
        "servers": servers,
        "runtimes": pool.status(),
        "waiting": pool.waiting(),
        "max_runtimes": pool.max_runtimes,
        "idle_ttl_seconds": pool.idle_ttl,
    }


@router.get("/api/skills")
async def list_skills():
    """스킬 디렉터리의 현재 상태 목록을 반환합니다. 비활성화된 스킬 및 오류가 발생한 스킬(`problem`) 정보도 함께 반환합니다."""
    skills = await asyncio.to_thread(scan_skills)
    return {
        "dir": str(skills_root()),
        "skills": [
            {
                "name": s.name,
                "title": s.title,
                "description": s.description,
                "enabled": s.enabled,
                "usable": s.usable,
                "problem": s.problem or None,
                "files": list(s.files),
                "scripts": list(s.scripts),
            }
            for s in skills
        ],
    }


@router.get("/api/plugins")
async def list_plugins():
    """로드된 토론 전략 및 호스트 도구 플러그인의 상태 목록입니다. 등록 실패 항목은 `problem` 필드에 사유가 기록됩니다."""
    return {
        "folders": {kind: str(path) for kind, path in get_config().plugins.folders.items()},
        "plugins": [
            {"kind": r.kind, "source": r.source, "name": r.name or None, "problem": r.problem or None}
            for r in plugin_records()
        ],
    }


# --------------------------------------------------------------------- 헤드리스 토론 세션 API (v1.5)


class NewSessionBody(BaseModel):
    title: str = ""
    strategy: str = DEFAULT_STRATEGY
    max_rounds: int = 3
    agents: Optional[List[str]] = Field(default=None, description="참여 에이전트 키 목록. 비워둘 경우 활성화된 모든 에이전트가 참여합니다.")
    custom_instructions: str = ""
    workspace_dir: str = ""
    converge_early: bool = True
    token_budget: int = 0
    round_mode: str = "fixed"
    safety_max_rounds: int = 10
    sub_debates: bool = False
    sub_debate_rounds: int = DEFAULT_SUB_DEBATE_ROUNDS
    graph_id: str = ""
    tool_mode: str = ""
    parallel_limit: int = 3


class TurnBody(BaseModel):
    prompt: str
    # 사용자가 UI 화면에서 승인 및 질문에 응답할지 여부(attended). False인 경우 대화형 입력 없이 무인 모드로 실행됩니다.
    attended: bool = False
    skill_designations: Optional[Dict[str, List[str]]] = None
    attachments: Optional[List[str]] = None
    webhook_url: Optional[str] = None


class InterjectBody(BaseModel):
    text: str
    skill_designations: Optional[Dict[str, List[str]]] = None
    attachments: Optional[List[str]] = None


class ResolveWaitingBody(BaseModel):
    kind: str = ""
    decision: str = ""
    scope: Optional[List[str]] = None
    reason: str = ""
    tasks: Optional[List[Dict[str, Any]]] = None
    comment: str = ""
    task_comments: Optional[Dict[str, str]] = None
    answer: str = ""
    extra: Optional[int] = None


def _error(exc: MadoError) -> JSONResponse:
    """도메인 예외를 JSON 오류 응답으로 변환합니다. HTTP 상태 코드는 예외 분류(`MadoError.http_status`)를 따릅니다."""
    return JSONResponse({"error": exc.user_message}, status_code=exc.http_status)


@router.get("/api/graphs")
async def api_list_graphs():
    return {"graphs": headless.list_graphs()}


@router.get("/api/graphs/{graph_id}")
async def api_get_graph(graph_id: str):
    try:
        return headless.get_graph(graph_id)
    except MadoError as exc:
        return _error(exc)


@router.get("/api/sessions")
async def api_list_sessions(limit: int = 50):
    return {"sessions": await headless.list_sessions(limit)}


@router.post("/api/sessions", status_code=201)
async def api_create_session(body: NewSessionBody):
    try:
        return await headless.create_session(**body.model_dump())
    except MadoError as exc:
        return _error(exc)


@router.post("/api/sessions/{session_id}/turns", status_code=202)
async def api_start_turn(session_id: str, body: TurnBody):
    try:
        return await headless.start_turn(
            session_id,
            body.prompt,
            attended=body.attended,
            skill_designations=body.skill_designations,
            attachments=body.attachments,
            webhook_url=body.webhook_url,
        )
    except MadoError as exc:
        return _error(exc)


@router.post("/api/sessions/{session_id}/interject")
async def api_interject_turn(session_id: str, body: InterjectBody):
    try:
        return await headless.interject_turn(
            session_id, body.text,
            skill_designations=body.skill_designations, attachments=body.attachments,
        )
    except MadoError as exc:
        return _error(exc)


@router.get("/api/sessions/{session_id}/waiting")
async def api_waiting(session_id: str):
    try:
        return await headless.waiting_snapshot(session_id)
    except MadoError as exc:
        return _error(exc)


@router.post("/api/sessions/{session_id}/waiting/{request_id}")
async def api_resolve_waiting(session_id: str, request_id: str, body: ResolveWaitingBody, request: Request):
    try:
        approver = "local" if request_is_local(request) else "remote"
        return await headless.resolve_waiting(
            session_id, request_id, approver=approver, **body.model_dump(),
        )
    except MadoError as exc:
        return _error(exc)


@router.post("/api/sessions/{session_id}/stop")
async def api_stop_turn(session_id: str):
    return {"session_id": session_id, "stop_requested": headless.stop_turn(session_id)}


@router.get("/api/sessions/{session_id}/status")
async def api_turn_status(session_id: str):
    try:
        return await headless.turn_status(session_id)
    except MadoError as exc:
        return _error(exc)


@router.get("/api/sessions/{session_id}/result")
async def api_turn_result(session_id: str, wait: float = 0):
    """마지막 턴의 결과. `wait` 초만큼 진행 중인 턴이 끝나기를 기다린 뒤 답합니다 (최대 600)."""
    try:
        if wait > 0:
            await headless.wait_for_turn(session_id, min(wait, 600.0))
        return await headless.turn_result(session_id)
    except MadoError as exc:
        return _error(exc)


@router.get("/api/sessions/{session_id}/events")
async def api_turn_events(session_id: str):
    """진행 중인 턴의 이벤트를 Server-Sent Events 로. 처음에 `snapshot`, 끝에 `run_finished`."""

    async def stream():
        async for event in headless.events(session_id):
            if event is None:
                yield ": keepalive\n\n"
                continue
            payload = json.dumps(event, ensure_ascii=False, default=str)
            yield f"event: {event.get('type', 'message')}\ndata: {payload}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# 워크플로 팩 (Workflow Packs, ADR-071)
# ---------------------------------------------------------------------------


class PackInstallBody(BaseModel):
    conflict_policy: str = "reuse"
    enable_mcp: Optional[Dict[str, bool]] = None


class PackLaunchBody(BaseModel):
    title: str = ""
    workspace_dir: str = ""
    prompt: str = ""
    attended: bool = False
    skill_designations: Optional[Dict[str, List[str]]] = None
    attachments: Optional[List[str]] = None
    webhook_url: Optional[str] = None
    overrides: Optional[Dict[str, Any]] = None


def _require_local_and_idle(request: Request) -> Optional[JSONResponse]:
    if not request_is_local(request):
        return JSONResponse(
            {"error": "워크플로 팩 설치·제거는 서버 PC 로컬 접속에서만 허용됩니다 (ADR-068)."},
            status_code=403,
        )
    if get_debate_runner().running_sessions():
        return JSONResponse(
            {"error": "진행 중인 토론이 있어 워크플로 팩 구성을 변경할 수 없습니다. 토론 종료 후 다시 시도하십시오."},
            status_code=409,
        )
    return None


@router.get("/api/packs")
async def api_list_packs():
    return pack_service.list_packs_summary()


@router.get("/api/packs/{pack_id}")
async def api_get_pack(pack_id: str):
    try:
        return pack_service.preflight_pack(pack_id)
    except MadoError as exc:
        return _error(exc)


@router.post("/api/packs/{pack_id}/install")
async def api_install_pack(pack_id: str, body: PackInstallBody, request: Request):
    blocked = _require_local_and_idle(request)
    if blocked is not None:
        return blocked
    try:
        res = pack_service.install_pack(
            pack_id, conflict_policy=body.conflict_policy, enable_mcp=body.enable_mcp,
        )
    except MadoError as exc:
        return _error(exc)
    await RosterApply.apply_to_running_app(
        f"워크플로 팩 '{pack_id}'을(를) 설치했습니다.", restart_servers=bool(res.get("restart_mcp")),
    )
    return res


@router.post("/api/packs/{pack_id}/uninstall")
async def api_uninstall_pack(pack_id: str, request: Request):
    blocked = _require_local_and_idle(request)
    if blocked is not None:
        return blocked
    try:
        res = pack_service.uninstall_pack(pack_id)
    except MadoError as exc:
        return _error(exc)
    await RosterApply.apply_to_running_app(
        f"워크플로 팩 '{pack_id}'을(를) 제거했습니다.", restart_servers=bool(res.get("restart_mcp")),
    )
    return res


@router.post("/api/packs/{pack_id}/launch", status_code=201)
async def api_launch_pack(pack_id: str, body: PackLaunchBody):
    try:
        return await pack_service.launch_pack_session(pack_id, **body.model_dump())
    except MadoError as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# 토론 프리셋 (Debate Presets, ADR-072)
# ---------------------------------------------------------------------------


class PresetSaveBody(BaseModel):
    name: str
    description: str = ""
    category: str = "일반"
    tags: List[str] = Field(default_factory=list)
    preset_id: str = ""
    session_id: str = ""
    active_only: bool = True
    pool_mode: str = "overlay"
    include_prompts: bool = True
    include_models: bool = False
    starter_prompt: str = ""


class PresetApplyBody(BaseModel):
    target_session_id: Optional[str] = None
    create_session: bool = False
    overwrite_prompts: bool = True
    apply_models: Optional[bool] = None
    pool_mode: Optional[str] = None
    title: str = ""
    workspace_dir: str = ""


def _require_local_only(request: Request, action: str) -> Optional[JSONResponse]:
    if not request_is_local(request):
        return JSONResponse(
            {"error": f"{action}은(는) 서버 PC 로컬 접속에서만 허용됩니다 (ADR-068)."},
            status_code=403,
        )
    return None


@router.get("/api/presets")
async def api_list_presets():
    return preset_service.list_presets_summary()


@router.get("/api/presets/{preset_id}")
async def api_get_preset(preset_id: str, pool_mode: Optional[str] = None):
    try:
        return preset_service.preview_preset(preset_id, pool_mode=pool_mode)
    except MadoError as exc:
        return _error(exc)


@router.post("/api/presets", status_code=201)
async def api_save_preset(body: PresetSaveBody, request: Request):
    blocked = _require_local_only(request, "토론 프리셋 저장")
    if blocked is not None:
        return blocked
    try:
        if body.session_id.strip():
            preset = await preset_service.capture_preset_from_session(
                body.session_id.strip(),
                name=body.name,
                description=body.description,
                category=body.category,
                tags=body.tags,
                preset_id=body.preset_id,
                active_only=body.active_only,
                pool_mode=body.pool_mode,
                include_prompts=body.include_prompts,
                include_models=body.include_models,
                starter_prompt=body.starter_prompt,
            )
        else:
            preset = preset_service.capture_preset(
                name=body.name,
                description=body.description,
                category=body.category,
                tags=body.tags,
                preset_id=body.preset_id,
                active_only=body.active_only,
                pool_mode=body.pool_mode,
                include_prompts=body.include_prompts,
                include_models=body.include_models,
                starter_prompt=body.starter_prompt,
            )
        return preset.model_dump()
    except MadoError as exc:
        return _error(exc)


@router.post("/api/presets/restore-backup")
async def api_restore_preset_backup(request: Request):
    blocked = _require_local_and_idle(request)
    if blocked is not None:
        return blocked
    try:
        res = preset_service.restore_last_backup()
    except MadoError as exc:
        return _error(exc)
    await RosterApply.apply_to_running_app(
        "직전 로스터 구성으로 복구했습니다.", restart_servers=bool(res.get("restart_mcp")),
    )
    return res


@router.post("/api/presets/{preset_id}/apply")
async def api_apply_preset(preset_id: str, body: PresetApplyBody, request: Request):
    blocked = _require_local_and_idle(request)
    if blocked is not None:
        return blocked
    try:
        res = await preset_service.apply_preset(preset_id, **body.model_dump())
    except MadoError as exc:
        return _error(exc)
    await RosterApply.apply_to_running_app(
        f"토론 프리셋 '{preset_id}'을(를) 적용했습니다.", restart_servers=bool(res.get("restart_mcp")),
    )
    return res


@router.delete("/api/presets/{preset_id}")
async def api_delete_preset(preset_id: str, request: Request):
    blocked = _require_local_only(request, "토론 프리셋 삭제")
    if blocked is not None:
        return blocked
    try:
        preset_service.delete_preset(preset_id)
        return {"deleted": preset_id}
    except MadoError as exc:
        return _error(exc)


@router.post("/api/presets/{preset_id}/export-pack")
async def api_export_preset_as_pack(preset_id: str, request: Request):
    blocked = _require_local_only(request, "워크플로 팩 내보내기")
    if blocked is not None:
        return blocked
    try:
        filename, payload = preset_service.export_preset_as_pack_zip(preset_id)
    except MadoError as exc:
        return _error(exc)
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
