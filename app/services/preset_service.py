"""토론 프리셋(Debate Preset) 저장·미리보기·적용·복구·워크플로 팩 승격 내보내기 서비스 (ADR-072).

* 저장: 현재 로스터(`conf.json` + `SessionSettings`) 또는 이미 시작(잠금)된 대화의 스냅샷에서
  비밀값·엔드포인트를 제거한 깔끔한 프리셋 JSON을 `data/presets/<id>.json`에 기록합니다.
* 불러오기: Diff 미리보기 → 직전 구성 자동 백업(`_last_before_load.json`) → 단일 트랜잭션
  `conf.json` 전환 → 미잠금 대화 갱신 또는 새 대화 생성.
* 워크플로 팩 승격: 선택한 프리셋 + 참조 스킬 + 참조 그래프를 ADR-071 표준 `.zip`으로 패키징하고
  `validate_pack_zip()`으로 자가 검증한 뒤 반환합니다.
"""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.agents.pool import get_agent_pool
from app.agents.skills import scan_skills, skills_root
from app.common import graph_store
from app.common.errors import NotFoundError, StateConflictError, UserInputError
from app.common.names import ORCHESTRATOR_KEY
from app.config import (
    TIGHTEN_SECURITY_EFFECTS,
    apply_preset_to_conf_file,
    join_text_lines,
    read_conf_file,
    restore_preset_backup_to_conf_file,
)
from app.orchestration.graphs.graph_files import load_graph
from app.services import roster_reads
from app.services.pack_schema import validate_pack_zip
from app.services.preset_schema import (
    DebatePreset,
    PresetAgentDecisionLLM,
    PresetAgentSecurity,
    PresetAgentSpec,
    PresetDebateConfig,
    PresetRosterConfig,
    PresetSecurityTighten,
    PresetToolingConfig,
    backup_path,
    parse_preset_json,
    presets_dir,
    scan_presets,
    slugify_preset_id,
)
from app.services.session_records import SessionRecords, SessionSettings


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _sanitize_decision_llm(raw: Mapping[str, Any], include_models: bool) -> Optional[PresetAgentDecisionLLM]:
    dec = raw.get("decision_llm")
    if not (include_models and isinstance(dec, Mapping)):
        return None
    return PresetAgentDecisionLLM(
        enabled=bool(dec.get("enabled", False)),
        backend=str(dec.get("backend") or ""),
        model=str(dec.get("model") or ""),
        threshold=dec.get("threshold"),
        timeout=dec.get("timeout"),
    )


def _sanitize_agent_spec(
    raw: Mapping[str, Any],
    *,
    include_prompt: bool,
    include_models: bool,
) -> PresetAgentSpec:
    """에이전트 설정 블록에서 비밀·엔드포인트 필드를 완전히 제거하고 `PresetAgentSpec`을 생성합니다."""
    prompt = join_text_lines(raw.get("system_prompt") or "") if include_prompt else ""
    peer = raw.get("peer_consultation")
    color = raw.get("card_color") or raw.get("color") or ""
    icon = raw.get("icon") or raw.get("avatar") or ""
    model = str(raw["model"]) if (include_models and raw.get("model")) else None
    return PresetAgentSpec(
        name=str(raw.get("name") or "Agent"),
        role=str(raw.get("role") or "Specialist"),
        enabled=bool(raw.get("enabled", True)),
        debate_priority=int(raw.get("debate_priority") or 100),
        debate_stance=str(raw.get("debate_stance") or "neutral"),
        allowed_mcp_servers=list(raw.get("allowed_mcp_servers") or []),
        allowed_skills=list(raw.get("allowed_skills") or []),
        allowed_modalities=list(raw.get("allowed_modalities") or []),
        peer_consultation=dict(peer) if isinstance(peer, Mapping) else None,
        temperature=raw.get("temperature"),
        max_tokens=raw.get("max_tokens"),
        card_color=str(color),
        icon=str(icon),
        system_prompt=str(prompt or ""),
        model=model,
        decision_llm=_sanitize_decision_llm(raw, include_models),
    )


def _agent_sec_from_conf(conf_data: Dict[str, Any], keys: Sequence[str]) -> Dict[str, PresetAgentSecurity]:
    sec = conf_data.get("tool_security")
    agents_sec = sec.get("agents") if isinstance(sec, dict) else None
    if not isinstance(agents_sec, dict):
        return {}
    out: Dict[str, PresetAgentSecurity] = {}
    for k in keys:
        entry = agents_sec.get(k)
        if isinstance(entry, dict):
            out[k] = PresetAgentSecurity(
                mode=entry.get("mode"),
                deny=list(entry.get("deny") or []),
                ask=list(entry.get("ask") or []),
            )
    return out


def _collect_enabled_mcp_and_skills(
    specs: Mapping[str, PresetAgentSpec], conf_data: Dict[str, Any],
) -> Tuple[List[str], List[str]]:
    mcp_servers = conf_data.get("mcp_servers") if isinstance(conf_data.get("mcp_servers"), dict) else {}
    referenced_mcp = {
        s for spec in specs.values() for s in spec.allowed_mcp_servers if s in mcp_servers
    }
    referenced_skills = {s for spec in specs.values() for s in spec.allowed_skills}
    return sorted(referenced_mcp), sorted(referenced_skills)


def save_preset_file(preset: DebatePreset, *, directory: Optional[Path] = None) -> Path:
    root = directory or presets_dir()
    target = root / f"{preset.id}.json"
    _write_json_atomic(target, preset.model_dump())
    return target


def _debate_config_from_settings(settings: Optional[SessionSettings]) -> PresetDebateConfig:
    if settings is None:
        return PresetDebateConfig()
    return PresetDebateConfig(
        strategy=settings.strategy,
        graph_id=settings.graph_id,
        max_rounds=settings.max_rounds,
        round_mode=settings.round_mode,
        safety_max_rounds=settings.safety_max_rounds,
        parallel_limit=settings.parallel_limit,
        converge_early=settings.converge_early,
        token_budget=settings.token_budget,
        ask_user=settings.ask_user,
        project_instructions=settings.project_instructions,
        sub_debates=settings.sub_debates,
        sub_debate_rounds=settings.sub_debate_rounds,
        tool_mode=settings.tool_mode,
        custom_instructions=settings.custom_instructions,
    )


def _collect_agent_specs(
    source_agents: Mapping[str, Any],
    active_keys: List[str],
    *,
    active_only: bool,
    include_prompts: bool,
    include_models: bool,
) -> Dict[str, PresetAgentSpec]:
    chosen_keys = active_keys if (active_only and active_keys) else list(source_agents.keys())
    specs: Dict[str, PresetAgentSpec] = {}
    for key in chosen_keys:
        raw = source_agents.get(key)
        if isinstance(raw, Mapping):
            specs[key] = _sanitize_agent_spec(
                raw, include_prompt=include_prompts, include_models=include_models,
            )
    return specs


def _resolve_capture_inputs(
    conf_data: Dict[str, Any],
    settings: Optional[SessionSettings],
    session_agents_override: Optional[Mapping[str, Mapping[str, Any]]],
) -> Tuple[Dict[str, Any], List[str]]:
    source_agents = (
        dict(session_agents_override)
        if session_agents_override is not None
        else dict(conf_data.get("agents") or {})
    )
    if settings is not None:
        return source_agents, list(settings.active_agents)
    active = [k for k, v in source_agents.items() if isinstance(v, dict) and bool(v.get("enabled", True))]
    return source_agents, active


def capture_preset(
    *,
    name: str,
    description: str = "",
    category: str = "일반",
    tags: Sequence[str] = (),
    preset_id: str = "",
    settings: Optional[SessionSettings] = None,
    session_agents_override: Optional[Mapping[str, Mapping[str, Any]]] = None,
    session_tool_grants: Sequence[str] = (),
    session_tool_denials: Sequence[str] = (),
    active_only: bool = True,
    pool_mode: str = "overlay",
    include_prompts: bool = True,
    include_models: bool = False,
    starter_prompt: str = "",
    conf_path: Optional[Path] = None,
    directory: Optional[Path] = None,
) -> DebatePreset:
    """현재 `conf.json` + 세션 설정(또는 잠긴 대화 스냅샷)을 비밀 없이 `DebatePreset`으로 저장합니다."""
    root = directory or presets_dir()
    existing = scan_presets(root)
    clean_id = (preset_id or "").strip() or slugify_preset_id(name, [p.id for p in existing.presets])

    cpath = Path(conf_path) if conf_path else Path(roster_reads.conf_path())
    conf_data = read_conf_file(cpath) if cpath.is_file() else {}
    source_agents, active_keys = _resolve_capture_inputs(conf_data, settings, session_agents_override)
    specs = _collect_agent_specs(
        source_agents, active_keys,
        active_only=active_only, include_prompts=include_prompts, include_models=include_models,
    )
    mcp_enabled, skills_enabled = _collect_enabled_mcp_and_skills(specs, conf_data)

    now = _utc_now()
    prev = existing.get(clean_id)
    clean_tags = list(dict.fromkeys(str(t).strip() for t in tags if str(t or "").strip()))
    preset = DebatePreset(
        id=clean_id,
        name=name.strip(),
        description=(description or "").strip(),
        category=(category or "일반").strip() or "일반",
        tags=clean_tags,
        created_at=prev.created_at if prev else now,
        updated_at=now,
        include_models=bool(include_models),
        starter_prompt=(starter_prompt or "").strip(),
        debate=_debate_config_from_settings(settings),
        tooling=PresetToolingConfig(
            mcp_enabled=mcp_enabled,
            skills_enabled=skills_enabled,
            agent_tool_security=_agent_sec_from_conf(conf_data, list(specs.keys())),
            security_tighten=PresetSecurityTighten(),
            session_tool_grants=list(session_tool_grants or []),
            session_tool_denials=list(session_tool_denials or []),
        ),
        roster=PresetRosterConfig(
            active_agents=active_keys,
            pool_mode="exclusive" if pool_mode == "exclusive" else "overlay",
            agents=specs,
        ),
    )
    save_preset_file(preset, directory=root)
    return preset


def _settings_from_session_model(sess: Any) -> SessionSettings:
    return SessionSettings(
        active_agents=list(sess.active_agents or []),
        known_agents=list(sess.known_agents or []),
        strategy=sess.strategy or "sequential_debate",
        max_rounds=int(sess.max_rounds or 3),
        parallel_limit=int(sess.parallel_limit or 3),
        converge_early=bool(sess.converge_early),
        token_budget=int(sess.token_budget or 0),
        ask_user=bool(sess.ask_user),
        project_instructions=bool(sess.project_instructions),
        sub_debates=bool(sess.sub_debates),
        sub_debate_rounds=int(sess.sub_debate_rounds or 2),
        tool_mode=sess.tool_mode or "",
        custom_instructions=sess.custom_instructions or "",
        workspace_dir=sess.workspace_dir or "",
        graph_id=sess.graph_id or "",
        round_mode=sess.round_mode or "fixed",
        safety_max_rounds=int(sess.safety_max_rounds or 10),
    )


def _frozen_agents_map(frozen_agents: Sequence[Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for ag in frozen_agents:
        out[ag.key] = {
            "name": ag.name,
            "role": ag.role,
            "enabled": True,
            "debate_priority": ag.debate_priority,
            "debate_stance": ag.debate_stance,
            "allowed_mcp_servers": list(ag.allowed_mcp_servers or []),
            "allowed_skills": list(ag.allowed_skills or []),
            "allowed_modalities": list(ag.allowed_modalities or []),
            "temperature": ag.temperature,
            "max_tokens": ag.max_tokens,
            "card_color": ag.card_color or "",
            "icon": ag.icon or "",
            "system_prompt": ag.system_prompt or "",
            "model": ag.model,
        }
    return out


async def capture_preset_from_session(
    session_id: str,
    *,
    name: str,
    description: str = "",
    category: str = "일반",
    tags: Sequence[str] = (),
    preset_id: str = "",
    active_only: bool = True,
    pool_mode: str = "overlay",
    include_prompts: bool = True,
    include_models: bool = False,
    starter_prompt: str = "",
    conf_path: Optional[Path] = None,
    directory: Optional[Path] = None,
) -> DebatePreset:
    """지정된 대화 세션(잠긴 대화의 스냅샷 포함)에서 바로 프리셋을 추출해 저장합니다."""
    record = await SessionRecords().load(session_id, get_agent_pool())
    sess = record.session
    if sess is None:
        raise NotFoundError(f"대화 세션을 찾을 수 없습니다: {session_id}")
    agents_override = _frozen_agents_map(record.frozen_agents) if (sess.personas_locked and record.frozen_agents) else None
    return capture_preset(
        name=name,
        description=description,
        category=category,
        tags=tags,
        preset_id=preset_id,
        settings=_settings_from_session_model(sess),
        session_agents_override=agents_override,
        session_tool_grants=list(sess.tool_grants or []),
        session_tool_denials=list(sess.tool_denials or []),
        active_only=active_only,
        pool_mode=pool_mode,
        include_prompts=include_prompts,
        include_models=include_models,
        starter_prompt=starter_prompt,
        conf_path=conf_path,
        directory=directory,
    )


def _load_preset_or_404(preset_id: str, directory: Optional[Path] = None) -> DebatePreset:
    preset = scan_presets(directory).get((preset_id or "").strip())
    if preset is None:
        raise NotFoundError(f"토론 프리셋을 찾을 수 없습니다: {preset_id}")
    return preset


def list_presets_summary(
    *, directory: Optional[Path] = None, backup_file: Optional[Path] = None,
) -> Dict[str, Any]:
    catalog = scan_presets(directory)
    bpath = backup_file or backup_path()
    return {
        "presets": [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "category": p.category,
                "tags": list(p.tags),
                "updated_at": p.updated_at or p.created_at,
                "strategy": p.debate.strategy,
                "round_mode": p.debate.round_mode,
                "tool_mode": p.debate.tool_mode or "default",
                "pool_mode": p.roster.pool_mode,
                "active_agents": list(p.roster.active_agents),
                "agent_count": len(p.roster.agents),
                "include_models": p.include_models,
                "graph_id": p.debate.graph_id or None,
            }
            for p in catalog.presets
        ],
        "issues": [{"file": i.file, "message": i.message} for i in catalog.issues],
        "has_backup": bpath.is_file(),
    }


def _preview_agent_diffs(
    preset: DebatePreset, conf_agents: Dict[str, Any], effective_pool_mode: str,
) -> Tuple[List[str], List[str], List[str], List[str]]:
    to_update: List[str] = []
    to_create: List[str] = []
    prompt_diffs: List[str] = []
    for key, spec in preset.roster.agents.items():
        existing = conf_agents.get(key)
        if isinstance(existing, dict):
            to_update.append(key)
            cur_prompt = (join_text_lines(existing.get("system_prompt") or "") or "").strip()
            if spec.system_prompt.strip() and spec.system_prompt.strip() != cur_prompt:
                prompt_diffs.append(key)
        elif key != ORCHESTRATOR_KEY:
            to_create.append(key)

    to_disable: List[str] = []
    if effective_pool_mode == "exclusive":
        for key, block in conf_agents.items():
            if key == ORCHESTRATOR_KEY or key in preset.roster.agents or not isinstance(block, dict):
                continue
            if bool(block.get("enabled", True)):
                to_disable.append(key)
    return to_update, to_create, to_disable, prompt_diffs


def _preview_warnings(
    missing_mcp: Sequence[str], missing_skills: Sequence[str], missing_graph: bool, graph_id: str,
) -> List[str]:
    warnings: List[str] = []
    if missing_mcp:
        warnings.append(f"미등록 MCP 서버 (건너뜀): {', '.join(missing_mcp)}")
    if missing_skills:
        warnings.append(f"없는 스킬 폴더 (건너뜀): {', '.join(missing_skills)}")
    if missing_graph:
        warnings.append(f"실행 그래프 '{graph_id}' 파일이 data/graphs/에 없습니다.")
    return warnings


def preview_preset(
    preset_id: str,
    *,
    pool_mode: Optional[str] = None,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    directory: Optional[Path] = None,
) -> Dict[str, Any]:
    """프리셋 적용 전 변경 요약과 누락 리소스 경고를 계산합니다 (디스크를 수정하지 않음)."""
    preset = _load_preset_or_404(preset_id, directory)
    cpath = Path(conf_path) if conf_path else Path(roster_reads.conf_path())
    conf_data = read_conf_file(cpath) if cpath.is_file() else {}
    conf_agents = conf_data.get("agents") if isinstance(conf_data.get("agents"), dict) else {}
    conf_mcp = conf_data.get("mcp_servers") if isinstance(conf_data.get("mcp_servers"), dict) else {}

    eff_mode = pool_mode if pool_mode in ("overlay", "exclusive") else preset.roster.pool_mode
    to_update, to_create, to_disable, prompt_diffs = _preview_agent_diffs(preset, conf_agents, eff_mode)

    missing_mcp = [m for m in preset.tooling.mcp_enabled if m not in conf_mcp]
    mcp_to_enable = [
        m for m in preset.tooling.mcp_enabled
        if isinstance(conf_mcp.get(m), dict) and not bool(conf_mcp[m].get("enabled", True))
    ]

    installed_skills = {s.name for s in scan_skills(skills_dir or skills_root(), disabled=())}
    skills_sec = conf_data.get("skills")
    disabled_skills = set(skills_sec.get("disabled") or []) if isinstance(skills_sec, dict) else set()
    missing_skills = [s for s in preset.tooling.skills_enabled if s not in installed_skills]
    skills_to_enable = [s for s in preset.tooling.skills_enabled if s in disabled_skills]

    gdir = graphs_dir or graph_store.graphs_dir()
    missing_graph = bool(preset.debate.graph_id) and not (gdir / f"{preset.debate.graph_id}.json").is_file()
    warnings = _preview_warnings(missing_mcp, missing_skills, missing_graph, preset.debate.graph_id)

    return {
        "preset": preset.model_dump(),
        "effective_pool_mode": eff_mode,
        "agents_to_update": to_update,
        "agents_to_create": to_create,
        "agents_to_disable": to_disable,
        "prompt_diffs": prompt_diffs,
        "mcp_to_enable": mcp_to_enable,
        "missing_mcp": missing_mcp,
        "skills_to_enable": skills_to_enable,
        "missing_skills": missing_skills,
        "missing_graph": missing_graph,
        "warnings": warnings,
    }


def _session_settings_from_preset(preset: DebatePreset, known_agents: List[str], workspace_dir: str = "") -> SessionSettings:
    d = preset.debate
    return SessionSettings(
        active_agents=list(preset.roster.active_agents or preset.roster.agents.keys()),
        known_agents=known_agents,
        strategy=d.strategy,
        max_rounds=d.max_rounds,
        parallel_limit=d.parallel_limit,
        converge_early=d.converge_early,
        token_budget=d.token_budget,
        ask_user=d.ask_user,
        project_instructions=d.project_instructions,
        sub_debates=d.sub_debates,
        sub_debate_rounds=d.sub_debate_rounds,
        tool_mode=d.tool_mode,
        custom_instructions=d.custom_instructions,
        workspace_dir=workspace_dir,
        graph_id=d.graph_id,
        round_mode=d.round_mode,
        safety_max_rounds=d.safety_max_rounds,
    )


async def apply_preset(
    preset_id: str,
    *,
    target_session_id: Optional[str] = None,
    create_session: bool = False,
    overwrite_prompts: bool = True,
    apply_models: Optional[bool] = None,
    pool_mode: Optional[str] = None,
    title: str = "",
    workspace_dir: str = "",
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    directory: Optional[Path] = None,
    backup_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """프리셋을 `conf.json`에 단일 트랜잭션으로 적용하고, 직전 구성을 백업한 뒤 세션을 갱신/생성합니다."""
    preview = preview_preset(
        preset_id,
        pool_mode=pool_mode,
        conf_path=conf_path,
        skills_dir=skills_dir,
        graphs_dir=graphs_dir,
        directory=directory,
    )
    preset = DebatePreset.model_validate(preview["preset"])
    if preset.debate.strategy == "graph_debate" and preview["missing_graph"]:
        raise UserInputError(
            f"이 프리셋은 그래프 토론('{preset.debate.graph_id}')을 사용하지만 해당 그래프 파일이 없습니다."
        )

    cpath = Path(conf_path) if conf_path else Path(roster_reads.conf_path())
    use_models = preset.include_models if apply_models is None else bool(apply_models)
    eff_mode = preview["effective_pool_mode"]

    sec = preset.tooling.security_tighten
    sec_map = {
        eff: list(getattr(sec, eff))
        for eff in TIGHTEN_SECURITY_EFFECTS
        if getattr(sec, eff)
    }
    agent_sec_map = {k: v.model_dump() for k, v in preset.tooling.agent_tool_security.items()}

    conf_res = apply_preset_to_conf_file(
        cpath,
        agents={k: v.model_dump() for k, v in preset.roster.agents.items()},
        disable_other_agents=(eff_mode == "exclusive"),
        overwrite_prompts=overwrite_prompts,
        apply_models=use_models,
        enable_mcp=preview["mcp_to_enable"],
        enable_skills=preview["skills_to_enable"],
        agent_tool_security=agent_sec_map,
        security_tighten=sec_map,
    )
    _write_json_atomic(backup_file or backup_path(), {
        "saved_at": _utc_now(),
        "before_preset_id": preset.id,
        **conf_res["backup"],
    })

    updated_conf = read_conf_file(cpath)
    known_keys = list((updated_conf.get("agents") or {}).keys())
    session_settings = _session_settings_from_preset(preset, known_keys, workspace_dir=workspace_dir)

    session_id_out: Optional[str] = None
    records = SessionRecords()
    if create_session:
        session_id_out = await records.create(title.strip() or preset.name, session_settings)
        if preset.tooling.session_tool_grants or preset.tooling.session_tool_denials:
            await records.save_tool_rules(
                session_id_out, preset.tooling.session_tool_grants, preset.tooling.session_tool_denials,
            )
    elif target_session_id:
        await records.save_settings(target_session_id, session_settings)
        await records.save_tool_rules(
            target_session_id, preset.tooling.session_tool_grants, preset.tooling.session_tool_denials,
        )
        session_id_out = target_session_id

    return {
        "preset_id": preset.id,
        "session_id": session_id_out,
        "created_session": bool(create_session),
        "updated_agents": conf_res["updated_agents"],
        "created_agents": conf_res["created_agents"],
        "disabled_agents": conf_res["disabled_agents"],
        "enabled_mcp": conf_res["enabled_mcp"],
        "enabled_skills": conf_res["enabled_skills"],
        "warnings": preview["warnings"],
        "restart_mcp": conf_res["restart_mcp"],
        "starter_prompt": preset.starter_prompt,
    }


def restore_last_backup(
    *, conf_path: Optional[Path] = None, backup_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """직전 프리셋 불러오기 전 상태(`_last_before_load.json`)로 `conf.json`을 복구합니다."""
    bpath = backup_file or backup_path()
    if not bpath.is_file():
        raise NotFoundError("복구할 직전 구성 백업이 없습니다.")
    try:
        backup = json.loads(bpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UserInputError(f"백업 파일을 읽지 못했습니다: {exc}") from exc
    cpath = Path(conf_path) if conf_path else Path(roster_reads.conf_path())
    res = restore_preset_backup_to_conf_file(cpath, backup)
    bpath.unlink(missing_ok=True)
    return {**res, "before_preset_id": backup.get("before_preset_id")}


def delete_preset(preset_id: str, *, directory: Optional[Path] = None) -> bool:
    preset = _load_preset_or_404(preset_id, directory)
    target = (directory or presets_dir()) / f"{preset.id}.json"
    if not target.is_file():
        raise NotFoundError(f"토론 프리셋 파일을 찾을 수 없습니다: {preset_id}")
    target.unlink()
    return True


def import_preset_json(
    raw_bytes: bytes, *, overwrite: bool = False, directory: Optional[Path] = None,
) -> DebatePreset:
    """외부 공유된 프리셋 JSON을 검증하고 `data/presets/<id>.json`에 저장합니다."""
    preset = parse_preset_json(raw_bytes)
    root = directory or presets_dir()
    target = root / f"{preset.id}.json"
    if target.exists() and not overwrite:
        raise StateConflictError(f"프리셋 '{preset.id}'이(가) 이미 존재합니다. 덮어쓰려면 overwrite=true를 지정하십시오.")
    save_preset_file(preset, directory=root)
    return preset


def _pack_id_from_preset(preset_id: str) -> str:
    clean = re.sub(r"[^a-z0-9-]+", "-", preset_id.lower()).strip("-")[:64]
    if not clean or not clean[0].isalnum():
        return "exported-pack"
    return clean


def _pack_agents_payload(preset: DebatePreset) -> Dict[str, Any]:
    agents: Dict[str, Any] = {}
    for key, spec in preset.roster.agents.items():
        if key == ORCHESTRATOR_KEY:
            continue
        block: Dict[str, Any] = {
            "name": spec.name,
            "role": spec.role,
            "category": preset.category,
            "tags": list(preset.tags),
            "debate_stance": spec.debate_stance,
            "allowed_mcp_servers": list(spec.allowed_mcp_servers),
            "allowed_skills": list(spec.allowed_skills),
            "allowed_modalities": list(spec.allowed_modalities),
        }
        if spec.card_color:
            block["card_color"] = spec.card_color
        if spec.icon:
            block["icon"] = spec.icon
        if spec.temperature is not None:
            block["temperature"] = spec.temperature
        if spec.system_prompt:
            block["system_prompt"] = spec.system_prompt.split("\n")
        agents[key] = block
    return {"agents": agents}


def _build_pack_manifest(
    preset: DebatePreset, pack_id: str, *, has_agents: bool, has_skills: bool, graph_id: str,
) -> Dict[str, Any]:
    return {
        "schema_version": 1,
        "id": pack_id,
        "version": "1.0.0",
        "name": preset.name,
        "summary": preset.description or f"토론 프리셋 '{preset.name}'에서 내보낸 워크플로 팩",
        "category": preset.category,
        "tags": list(preset.tags),
        "icon": "extension",
        "color": "#6366f1",
        "min_mado_version": "2.5",
        "env_requirements": [],
        "mcp_servers": {},
        "requires_builtin_mcp": list(preset.tooling.mcp_enabled),
        "optional_mcp": [],
        "tool_security": preset.tooling.security_tighten.model_dump(),
        "agents_file": "agents.json" if has_agents else "",
        "skills_dir": "skills" if has_skills else "",
        "graphs_dir": "graphs" if graph_id else "",
        "session_preset": {
            "title": preset.name,
            "strategy": preset.debate.strategy,
            "graph_id": graph_id,
            "agents": [k for k in preset.roster.active_agents if k != ORCHESTRATOR_KEY],
            "max_rounds": preset.debate.max_rounds,
            "round_mode": preset.debate.round_mode,
            "safety_max_rounds": preset.debate.safety_max_rounds,
            "parallel_limit": preset.debate.parallel_limit,
            "tool_mode": preset.debate.tool_mode,
            "converge_early": preset.debate.converge_early,
            "sub_debates": preset.debate.sub_debates,
            "sub_debate_rounds": preset.debate.sub_debate_rounds,
            "custom_instructions": preset.debate.custom_instructions,
        },
        "starter_prompts": (
            [{"label": "기본 시작 요청", "prompt": preset.starter_prompt}] if preset.starter_prompt else []
        ),
    }


def _pack_zip_bytes(
    pack_id: str,
    manifest: Dict[str, Any],
    readme: str,
    agents_payload: Optional[Dict[str, Any]],
    skill_folders: Sequence[Tuple[str, Path]],
    graph_spec: Any,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{pack_id}/pack.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        zf.writestr(f"{pack_id}/README.md", readme)
        if agents_payload:
            zf.writestr(f"{pack_id}/agents.json", json.dumps(agents_payload, ensure_ascii=False, indent=2) + "\n")
        for sname, sfolder in skill_folders:
            for item in sorted(sfolder.rglob("*")):
                if item.is_file() and "__pycache__" not in item.parts:
                    rel = item.relative_to(sfolder).as_posix()
                    zf.writestr(f"{pack_id}/skills/{sname}/{rel}", item.read_bytes())
        if graph_spec is not None:
            zf.writestr(
                f"{pack_id}/graphs/{graph_spec.id}.json",
                json.dumps(graph_spec.dump(), ensure_ascii=False, indent=2) + "\n",
            )
    return buf.getvalue()


def export_preset_as_pack_zip(
    preset_id: str,
    *,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    directory: Optional[Path] = None,
) -> Tuple[str, bytes]:
    """토론 프리셋 + 참조 스킬 + 참조 그래프를 ADR-071 표준 워크플로 팩 `.zip`으로 패키징합니다."""
    preset = _load_preset_or_404(preset_id, directory)
    pack_id = _pack_id_from_preset(preset.id)
    sroot = skills_dir or skills_root()
    groot = graphs_dir or graph_store.graphs_dir()

    agents_payload = _pack_agents_payload(preset)
    has_agents = bool(agents_payload["agents"])
    skill_folders = [
        (s, sroot / s) for s in preset.tooling.skills_enabled if (sroot / s / "SKILL.md").is_file()
    ]
    graph_spec = (
        load_graph(preset.debate.graph_id, groot)
        if (preset.debate.graph_id and (groot / f"{preset.debate.graph_id}.json").is_file())
        else None
    )
    manifest = _build_pack_manifest(
        preset, pack_id,
        has_agents=has_agents,
        has_skills=bool(skill_folders),
        graph_id=graph_spec.id if graph_spec is not None else "",
    )
    readme = (
        f"# {preset.name}\n\n"
        f"{preset.description or '토론 프리셋에서 내보낸 워크플로 팩입니다.'}\n\n"
        f"- 전략: `{preset.debate.strategy}` (`{preset.debate.round_mode}`)\n"
        f"- 도구 모드: `{preset.debate.tool_mode or 'default'}`\n"
        f"- 참여 에이전트: {', '.join(preset.roster.active_agents) or '없음'}\n"
    )
    raw_zip = _pack_zip_bytes(
        pack_id, manifest, readme, agents_payload if has_agents else None, skill_folders, graph_spec,
    )
    validate_pack_zip(raw_zip)
    return f"{pack_id}.zip", raw_zip
