"""워크플로 팩 사전 점검(Preflight)·설치·제거·ZIP 가져오기·원클릭 세션 실행 서비스 (ADR-071).

Copy-on-Install + 설치 영수증(`data/packs/installed.json`) 모델을 구현합니다.
설치 시 `skills/`·`data/graphs/`·`conf.json`에 비파괴적으로 반영하고, 실패 시 파일 복사를
롤백합니다. 제거 시에는 다른 팩과 공유하거나 사용자가 수정한 파일을 보존합니다.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.agents.skills import skills_root
from app.common import graph_store
from app.common.errors import NotFoundError, StateConflictError, UserInputError
from app.common.paths import DATA_DIR
from app.config import (
    DEFAULT_TOOL_DENY_RULES,
    DEFAULT_UNTRUSTED_SOURCES,
    TIGHTEN_SECURITY_EFFECTS,
    apply_pack_to_conf_file,
    read_conf_file,
    remove_pack_from_conf_file,
)
from app.orchestration.graphs.graph_files import free_graph_id, save_graph
from app.services import headless, roster_reads
from app.services.pack_schema import (
    LoadedPack,
    PackCatalog,
    packs_dir,
    scan_packs,
    validate_pack_zip,
)

INSTALLED_RECEIPTS_FILE = DATA_DIR / "packs" / "installed.json"


def receipts_path() -> Path:
    """설치 영수증 파일 경로. 테스트에서 monkeypatch할 수 있습니다."""
    return INSTALLED_RECEIPTS_FILE


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dir_digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(folder).as_posix().encode("utf-8"))
            h.update(b"\x00")
            h.update(p.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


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


def load_receipts(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    target = path or receipts_path()
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    packs = data.get("packs") if isinstance(data, dict) else None
    return dict(packs) if isinstance(packs, dict) else {}


def save_receipts(receipts: Dict[str, Dict[str, Any]], path: Optional[Path] = None) -> None:
    target = path or receipts_path()
    _write_json_atomic(target, {"schema_version": 1, "packs": receipts})


def _free_agent_key(base: str, taken: set) -> str:
    if base not in taken:
        return base
    i = 2
    while f"{base}_{i}" in taken:
        i += 1
    return f"{base}_{i}"


def _conf_security_rules(conf_data: Dict[str, Any], effect: str) -> List[str]:
    sec = conf_data.get("tool_security")
    sec = sec if isinstance(sec, dict) else {}
    if effect not in sec:
        if effect == "deny":
            return list(DEFAULT_TOOL_DENY_RULES)
        if effect == "untrusted_sources":
            return list(DEFAULT_UNTRUSTED_SOURCES)
        return []
    raw = sec.get(effect)
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [str(v).strip() for v in raw if str(v or "").strip()]
    return []


def _env_check(pack: LoadedPack) -> Tuple[List[Dict[str, Any]], List[str]]:
    items: List[Dict[str, Any]] = []
    missing_req: List[str] = []
    for req in pack.manifest.env_requirements:
        present = bool(os.environ.get(req.name, "").strip())
        if req.required and not present:
            missing_req.append(req.name)
        items.append({
            "name": req.name,
            "required": req.required,
            "present": present,
            "description": req.description,
            "example": req.example,
        })
    return items, missing_req


def _load_pack_or_404(pack_id: str, packs_root: Optional[Path] = None) -> LoadedPack:
    catalog: PackCatalog = scan_packs(packs_root or packs_dir())
    pack = catalog.get((pack_id or "").strip())
    if pack is None:
        raise NotFoundError(f"워크플로 팩을 찾을 수 없습니다: {pack_id}")
    return pack


def _preflight_agents(pack: LoadedPack, existing_agents: Dict[str, Any]) -> List[Dict[str, Any]]:
    taken = set(existing_agents.keys())
    out: List[Dict[str, Any]] = []
    for key, meta in pack.agent_meta.items():
        conflict = key in existing_agents
        suggested = _free_agent_key(key, taken) if conflict else key
        taken.add(suggested)
        out.append({
            "key": key,
            "name": meta.name,
            "role": meta.role,
            "status": "conflict" if conflict else "add",
            "suggested_key": suggested,
        })
    return out


def _preflight_mcp(
    pack: LoadedPack, existing_mcp: Dict[str, Any], missing_req: Sequence[str],
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for name, cfg in pack.manifest.mcp_servers.items():
        existing = existing_mcp.get(name)
        if isinstance(existing, dict):
            status = "reuse" if bool(existing.get("enabled", True)) else "enable"
        else:
            status = "add"
        enabled_default = bool(cfg.enabled) and not bool(missing_req)
        out.append({
            "name": name,
            "status": status,
            "enabled_default": enabled_default,
            "note": cfg.note,
        })
    return out


def _preflight_security(pack: LoadedPack, conf_data: Dict[str, Any]) -> Dict[str, Dict[str, List[str]]]:
    sec = pack.manifest.tool_security
    wanted_map = {
        "deny": list(sec.deny),
        "ask": list(sec.ask),
        "untrusted_sources": list(sec.untrusted_sources),
    }
    diff: Dict[str, Dict[str, List[str]]] = {}
    for effect in TIGHTEN_SECURITY_EFFECTS:
        current = set(_conf_security_rules(conf_data, effect))
        wanted = wanted_map[effect]
        diff[effect] = {
            "add": [r for r in wanted if r not in current],
            "existing": [r for r in wanted if r in current],
        }
    return diff


def _preflight_skills_and_graphs(
    pack: LoadedPack, target_skills: Path, target_graphs: Path,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    skills_out = [
        {
            "name": s.name,
            "title": s.title,
            "description": s.description,
            "status": "reuse" if (target_skills / s.name).exists() else "add",
        }
        for s in pack.skills
    ]
    graphs_out = []
    for gid, spec in pack.graphs.items():
        exists = (target_graphs / f"{gid}.json").is_file()
        graphs_out.append({
            "id": gid,
            "name": spec.name or gid,
            "node_count": len(spec.nodes),
            "status": "conflict" if exists else "add",
            "suggested_id": free_graph_id(gid, target_graphs) if exists else gid,
        })
    return skills_out, graphs_out


def _compute_install_state(
    has_receipt: bool,
    agents_plan: List[Dict[str, Any]],
    mcp_plan: List[Dict[str, Any]],
    skills_plan: List[Dict[str, Any]],
    graphs_plan: List[Dict[str, Any]],
    security_plan: Dict[str, Dict[str, List[str]]],
) -> str:
    pending_adds = (
        any(a["status"] == "add" for a in agents_plan)
        or any(m["status"] == "add" for m in mcp_plan)
        or any(s["status"] == "add" for s in skills_plan)
        or any(g["status"] == "add" for g in graphs_plan)
        or any(security_plan[e]["add"] for e in TIGHTEN_SECURITY_EFFECTS)
    )
    if not pending_adds:
        return "installed"
    return "partial" if has_receipt else "not_installed"


def preflight_pack(
    pack_id: str,
    *,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    packs_root: Optional[Path] = None,
    receipts_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """팩 설치 전 환경변수·충돌·보안 규칙 diff를 계산합니다 (디스크를 수정하지 않음)."""
    pack = _load_pack_or_404(pack_id, packs_root)
    cpath = Path(conf_path) if conf_path else Path(roster_reads.conf_path())
    conf_data = read_conf_file(cpath) if cpath.is_file() else {}
    existing_agents = conf_data.get("agents") if isinstance(conf_data.get("agents"), dict) else {}
    existing_mcp = conf_data.get("mcp_servers") if isinstance(conf_data.get("mcp_servers"), dict) else {}

    env_status, missing_req = _env_check(pack)
    agents_plan = _preflight_agents(pack, existing_agents)
    mcp_plan = _preflight_mcp(pack, existing_mcp, missing_req)
    security_plan = _preflight_security(pack, conf_data)
    skills_plan, graphs_plan = _preflight_skills_and_graphs(
        pack, skills_dir or skills_root(), graphs_dir or graph_store.graphs_dir(),
    )

    has_receipt = pack.id in load_receipts(receipts_file)
    install_state = _compute_install_state(
        has_receipt, agents_plan, mcp_plan, skills_plan, graphs_plan, security_plan,
    )

    return {
        "id": pack.id,
        "version": pack.manifest.version,
        "name": pack.manifest.name,
        "summary": pack.manifest.summary,
        "category": pack.manifest.category,
        "tags": list(pack.manifest.tags),
        "icon": pack.manifest.icon,
        "color": pack.manifest.color,
        "readme": pack.readme,
        "install_state": install_state,
        "has_receipt": has_receipt,
        "ready_to_launch": install_state == "installed" and not missing_req,
        "env_status": env_status,
        "missing_required_env": missing_req,
        "agents": agents_plan,
        "mcp_servers": mcp_plan,
        "requires_builtin_mcp": list(pack.manifest.requires_builtin_mcp),
        "optional_mcp": list(pack.manifest.optional_mcp),
        "tool_security": security_plan,
        "skills": skills_plan,
        "graphs": graphs_plan,
        "session_preset": pack.manifest.session_preset.model_dump() if pack.manifest.session_preset else None,
        "starter_prompts": [sp.model_dump() for sp in pack.manifest.starter_prompts],
    }


def list_packs_summary(
    *,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    packs_root: Optional[Path] = None,
    receipts_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """모든 워크플로 팩의 요약 정보와 오류 목록을 반환합니다."""
    root = packs_root or packs_dir()
    catalog = scan_packs(root)
    summaries: List[Dict[str, Any]] = []
    for pack in catalog.packs:
        pf = preflight_pack(
            pack.id,
            conf_path=conf_path,
            skills_dir=skills_dir,
            graphs_dir=graphs_dir,
            packs_root=root,
            receipts_file=receipts_file,
        )
        summaries.append({
            "id": pf["id"],
            "version": pf["version"],
            "name": pf["name"],
            "summary": pf["summary"],
            "category": pf["category"],
            "tags": pf["tags"],
            "icon": pf["icon"],
            "color": pf["color"],
            "install_state": pf["install_state"],
            "ready_to_launch": pf["ready_to_launch"],
            "missing_required_env": pf["missing_required_env"],
            "counts": {
                "agents": len(pf["agents"]),
                "skills": len(pf["skills"]),
                "graphs": len(pf["graphs"]),
                "mcp_servers": len(pf["mcp_servers"]),
                "security_rules": sum(
                    len(pf["tool_security"][e]["add"]) + len(pf["tool_security"][e]["existing"])
                    for e in TIGHTEN_SECURITY_EFFECTS
                ),
            },
            "starter_prompts": pf["starter_prompts"],
        })
    return {
        "packs": summaries,
        "issues": [{"pack_id": i.pack_id, "message": i.message} for i in catalog.issues],
    }


def _rewrite_graph_agents(spec, agent_map: Dict[str, str]):
    if not any(k != v for k, v in agent_map.items()):
        return spec
    dumped = spec.dump()
    for node in dumped.get("nodes") or []:
        if node.get("agent") in agent_map:
            node["agent"] = agent_map[node["agent"]]
    from app.orchestration.graphs.graph import parse_graph

    return parse_graph(dumped)


def _rollback_copied(skill_paths: Sequence[Path], graph_paths: Sequence[Path]) -> None:
    for path in graph_paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    for folder in skill_paths:
        try:
            shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass


def _plan_conf_changes(
    pack: LoadedPack,
    pf: Dict[str, Any],
    conflict_policy: str,
    enable_mcp: Optional[Dict[str, bool]],
) -> Tuple[Dict[str, str], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], List[str], Dict[str, List[str]]]:
    agent_map: Dict[str, str] = {}
    add_agents: Dict[str, Dict[str, Any]] = {}
    for entry in pf["agents"]:
        orig = entry["key"]
        if entry["status"] == "add":
            agent_map[orig] = orig
            add_agents[orig] = pack.agents[orig]
        elif conflict_policy == "rename":
            new_key = entry["suggested_key"]
            agent_map[orig] = new_key
            add_agents[new_key] = pack.agents[orig]
        else:
            agent_map[orig] = orig

    add_mcp: Dict[str, Dict[str, Any]] = {}
    enable_existing_mcp: List[str] = []
    overrides = enable_mcp or {}
    for entry in pf["mcp_servers"]:
        name = entry["name"]
        want_enable = overrides[name] if name in overrides else entry["enabled_default"]
        if entry["status"] == "add":
            add_mcp[name] = pack.manifest.mcp_servers[name].to_conf_block(enabled_override=want_enable)
        elif entry["status"] == "enable" and want_enable:
            enable_existing_mcp.append(name)

    add_security = {
        effect: pf["tool_security"][effect]["add"]
        for effect in TIGHTEN_SECURITY_EFFECTS
        if pf["tool_security"][effect]["add"]
    }
    return agent_map, add_agents, add_mcp, enable_existing_mcp, add_security


def _copy_pack_assets(
    pack: LoadedPack,
    pf: Dict[str, Any],
    conflict_policy: str,
    agent_map: Dict[str, str],
    target_skills: Path,
    target_graphs: Path,
) -> Tuple[List[Path], List[Path], Dict[str, str], Dict[str, str], Dict[str, str]]:
    copied_skill_paths: List[Path] = []
    copied_graph_paths: List[Path] = []
    added_skills_hash: Dict[str, str] = {}
    added_graphs_hash: Dict[str, str] = {}
    graph_map: Dict[str, str] = {}

    for sref in pack.skills:
        dest = target_skills / sref.name
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(sref.path, dest)
            copied_skill_paths.append(dest)
            added_skills_hash[sref.name] = _dir_digest(dest)

    for entry in pf["graphs"]:
        orig_id = entry["id"]
        if entry["status"] == "add":
            dest_id = orig_id
        elif conflict_policy == "rename":
            dest_id = entry["suggested_id"]
        else:
            graph_map[orig_id] = orig_id
            continue
        graph_map[orig_id] = dest_id
        spec = _rewrite_graph_agents(pack.graphs[orig_id], agent_map)
        if dest_id != orig_id:
            dumped = spec.dump()
            dumped["id"] = dest_id
            from app.orchestration.graphs.graph import parse_graph

            spec = parse_graph(dumped)
        saved_path = save_graph(spec, target_graphs)
        copied_graph_paths.append(saved_path)
        added_graphs_hash[dest_id] = _sha256_bytes(saved_path.read_bytes())

    return copied_skill_paths, copied_graph_paths, added_skills_hash, added_graphs_hash, graph_map


def install_pack(
    pack_id: str,
    *,
    conflict_policy: str = "reuse",
    enable_mcp: Optional[Dict[str, bool]] = None,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    packs_root: Optional[Path] = None,
    receipts_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """워크플로 팩을 `skills/`·`data/graphs/`·`conf.json`에 비파괴적으로 설치하고 영수증을 기록합니다."""
    if conflict_policy not in ("reuse", "rename"):
        raise UserInputError(f"conflict_policy는 'reuse' 또는 'rename'이어야 합니다: {conflict_policy}")
    root = packs_root or packs_dir()
    pack = _load_pack_or_404(pack_id, root)
    cpath = Path(conf_path) if conf_path else Path(roster_reads.conf_path())
    target_skills = skills_dir or skills_root()
    target_graphs = graphs_dir or graph_store.graphs_dir()

    pf = preflight_pack(
        pack_id,
        conf_path=cpath,
        skills_dir=target_skills,
        graphs_dir=target_graphs,
        packs_root=root,
        receipts_file=receipts_file,
    )
    agent_map, add_agents, add_mcp, enable_existing_mcp, add_security = _plan_conf_changes(
        pack, pf, conflict_policy, enable_mcp,
    )

    copied_skills: List[Path] = []
    copied_graphs: List[Path] = []
    try:
        copied_skills, copied_graphs, added_skills_hash, added_graphs_hash, graph_map = _copy_pack_assets(
            pack, pf, conflict_policy, agent_map, target_skills, target_graphs,
        )
        conf_result = apply_pack_to_conf_file(
            cpath,
            add_agents=add_agents,
            add_mcp_servers=add_mcp,
            enable_mcp_servers=enable_existing_mcp,
            add_security_rules=add_security,
        )
    except (OSError, ValueError, UserInputError):
        _rollback_copied(copied_skills, copied_graphs)
        raise

    receipts = load_receipts(receipts_file)
    receipt = {
        "pack_id": pack.id,
        "version": pack.manifest.version,
        "installed_at": datetime.now(timezone.utc).isoformat(),
        "agent_map": agent_map,
        "graph_map": graph_map,
        "added_agents": conf_result["agents"],
        "added_mcp_servers": conf_result["mcp_servers"],
        "added_security_rules": conf_result["security_rules"],
        "added_skills": added_skills_hash,
        "added_graphs": added_graphs_hash,
    }
    receipts[pack.id] = receipt
    save_receipts(receipts, receipts_file)

    return {
        "pack_id": pack.id,
        "version": pack.manifest.version,
        "installed": receipt,
        "restart_mcp": bool(conf_result["mcp_servers"] or conf_result["enabled_mcp_servers"]),
    }


def _shared_items(receipts: Dict[str, Dict[str, Any]], exclude_pack: str) -> Dict[str, set]:
    shared: Dict[str, set] = {"agents": set(), "mcp": set(), "skills": set(), "graphs": set(), "security": set()}
    for pid, rec in receipts.items():
        if pid == exclude_pack:
            continue
        shared["agents"].update(rec.get("added_agents") or [])
        shared["mcp"].update(rec.get("added_mcp_servers") or [])
        shared["skills"].update((rec.get("added_skills") or {}).keys())
        shared["graphs"].update((rec.get("added_graphs") or {}).keys())
        for effect, rules in (rec.get("added_security_rules") or {}).items():
            for rule in rules or []:
                shared["security"].add((effect, rule))
    return shared


def _unshared_security(rec: Dict[str, Any], shared_sec: set) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for effect, rules in (rec.get("added_security_rules") or {}).items():
        unshared = [r for r in (rules or []) if (effect, r) not in shared_sec]
        if unshared:
            out[effect] = unshared
    return out


def _remove_unmodified_assets(
    rec: Dict[str, Any], shared: Dict[str, set], target_skills: Path, target_graphs: Path,
) -> Tuple[List[str], List[str], List[str]]:
    removed_skills: List[str] = []
    removed_graphs: List[str] = []
    preserved: List[str] = []
    for sname, orig_hash in (rec.get("added_skills") or {}).items():
        folder = target_skills / sname
        if not folder.is_dir():
            continue
        if sname in shared["skills"] or _dir_digest(folder) != orig_hash:
            preserved.append(f"skill:{sname}")
            continue
        shutil.rmtree(folder)
        removed_skills.append(sname)

    for gid, orig_hash in (rec.get("added_graphs") or {}).items():
        gfile = target_graphs / f"{gid}.json"
        if not gfile.is_file():
            continue
        if gid in shared["graphs"] or _sha256_bytes(gfile.read_bytes()) != orig_hash:
            preserved.append(f"graph:{gid}")
            continue
        gfile.unlink()
        removed_graphs.append(gid)
    return removed_skills, removed_graphs, preserved


def uninstall_pack(
    pack_id: str,
    *,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    receipts_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """설치 영수증을 바탕으로 비중복·미수정 항목만 안전하게 제거합니다."""
    receipts = load_receipts(receipts_file)
    rec = receipts.get(pack_id)
    if rec is None:
        raise NotFoundError(f"이 워크플로 팩의 설치 기록이 없어 제거할 수 없습니다: {pack_id}")

    shared = _shared_items(receipts, exclude_pack=pack_id)
    conf_removed = remove_pack_from_conf_file(
        Path(conf_path) if conf_path else Path(roster_reads.conf_path()),
        remove_agents=[k for k in (rec.get("added_agents") or []) if k not in shared["agents"]],
        remove_mcp_servers=[m for m in (rec.get("added_mcp_servers") or []) if m not in shared["mcp"]],
        remove_security_rules=_unshared_security(rec, shared["security"]),
    )
    removed_skills, removed_graphs, preserved = _remove_unmodified_assets(
        rec, shared, skills_dir or skills_root(), graphs_dir or graph_store.graphs_dir(),
    )

    del receipts[pack_id]
    save_receipts(receipts, receipts_file)
    return {
        "pack_id": pack_id,
        "removed": {**conf_removed, "skills": removed_skills, "graphs": removed_graphs},
        "preserved": preserved,
        "restart_mcp": bool(conf_removed["mcp_servers"]),
    }


def import_pack_zip(
    data: bytes,
    *,
    overwrite: bool = False,
    packs_root: Optional[Path] = None,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    receipts_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """`.zip` 아카이브를 검증 후 `workflow_packs/<pack_id>/`에 배치하고 Preflight 결과를 반환합니다."""
    pack_id, files = validate_pack_zip(data)
    root = packs_root or packs_dir()
    dest = root / pack_id
    if dest.exists() and not overwrite:
        raise StateConflictError(f"워크플로 팩 '{pack_id}'이(가) 이미 존재합니다. 덮어쓰려면 overwrite=true를 지정하십시오.")

    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".pack-{pack_id}-", dir=str(root)))
    candidate = staging / pack_id
    candidate.mkdir(parents=True, exist_ok=True)
    try:
        for rel, content in files:
            out_path = candidate / rel
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(content)
        # 스테이징 폴더에서 전체 팩 로더(agents/skills/graphs) 완전성을 사전 검증합니다.
        checked = scan_packs(staging)
        if checked.get(pack_id) is None:
            problem = next((i.message for i in checked.issues if i.pack_id == pack_id), "팩 검증 실패")
            raise UserInputError(f"업로드한 워크플로 팩이 유효하지 않습니다: {problem}")
        if dest.exists():
            shutil.rmtree(dest)
        candidate.rename(dest)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return preflight_pack(
        pack_id,
        conf_path=conf_path,
        skills_dir=skills_dir,
        graphs_dir=graphs_dir,
        packs_root=root,
        receipts_file=receipts_file,
    )


def resolve_pack_session_defaults(
    pack_id: str,
    *,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    packs_root: Optional[Path] = None,
    receipts_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """설치된 팩의 `session_preset`을 실제 설치된 에이전트·그래프 키로 해석해 반환합니다."""
    root = packs_root or packs_dir()
    pack = _load_pack_or_404(pack_id, root)
    pf = preflight_pack(
        pack_id,
        conf_path=conf_path,
        skills_dir=skills_dir,
        graphs_dir=graphs_dir,
        packs_root=root,
        receipts_file=receipts_file,
    )
    if pf["install_state"] != "installed":
        raise StateConflictError(
            f"워크플로 팩 '{pack_id}'이(가) 아직 설치되지 않았습니다. 먼저 서버 PC에서 설치를 완료해 주십시오."
        )
    preset = pack.manifest.session_preset
    if preset is None:
        return {"title": pack.manifest.name}

    rec = load_receipts(receipts_file).get(pack_id) or {}
    agent_map = rec.get("agent_map") or {}
    graph_map = rec.get("graph_map") or {}
    mapped_agents = [agent_map.get(k, k) for k in preset.agents] if preset.agents else None
    mapped_graph = graph_map.get(preset.graph_id, preset.graph_id) if preset.graph_id else ""
    return {
        "title": preset.title or pack.manifest.name,
        "strategy": preset.strategy,
        "graph_id": mapped_graph,
        "agents": mapped_agents,
        "max_rounds": preset.max_rounds,
        "round_mode": preset.round_mode,
        "safety_max_rounds": preset.safety_max_rounds,
        "parallel_limit": preset.parallel_limit,
        "tool_mode": preset.tool_mode,
        "converge_early": preset.converge_early,
        "sub_debates": preset.sub_debates,
        "sub_debate_rounds": preset.sub_debate_rounds,
        "custom_instructions": preset.custom_instructions,
    }


async def launch_pack_session(
    pack_id: str,
    *,
    title: str = "",
    workspace_dir: str = "",
    prompt: str = "",
    attended: bool = False,
    skill_designations: Optional[Dict[str, List[str]]] = None,
    attachments: Optional[List[str]] = None,
    webhook_url: Optional[str] = None,
    overrides: Optional[Dict[str, Any]] = None,
    conf_path: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    graphs_dir: Optional[Path] = None,
    packs_root: Optional[Path] = None,
    receipts_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """설치된 워크플로 팩으로 새 세션을 생성하고, `prompt`가 주어지면 첫 턴까지 시작합니다."""
    defaults = resolve_pack_session_defaults(
        pack_id,
        conf_path=conf_path,
        skills_dir=skills_dir,
        graphs_dir=graphs_dir,
        packs_root=packs_root,
        receipts_file=receipts_file,
    )
    params: Dict[str, Any] = {**defaults, **(overrides or {})}
    if title:
        params["title"] = title
    if workspace_dir:
        params["workspace_dir"] = workspace_dir

    created = await headless.create_session(**params)
    result: Dict[str, Any] = {"pack_id": pack_id, **created}
    if (prompt or "").strip():
        started = await headless.start_turn(
            created["session_id"],
            prompt,
            attended=attended,
            skill_designations=skill_designations,
            attachments=attachments,
            webhook_url=webhook_url,
        )
        result["turn"] = started
    return result
