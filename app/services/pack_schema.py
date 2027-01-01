"""워크플로 팩(Workflow Pack) 스키마·탐색·ZIP 검증 (ADR-071).

워크플로 팩은 `workflow_packs/<pack_id>/` 디렉터리에 놓이는 선언형 번들입니다.
에이전트·스킬·실행 그래프·MCP 서버 템플릿·보안 강화 규칙·환경변수 명세·세션 프리셋·
시작 프롬프트를 한 폴더(또는 `.zip`)로 묶어 폐쇄망·팀 간 공유를 표준화합니다.

* 선언형 전용: 호스트 Python 코드를 실행하지 않습니다(`plugins/`와 분리).
* 보안 강화 전용: `tool_security`는 `deny`·`ask`·`untrusted_sources`만 허용하며 `allow`는 금지합니다.
* 무중단 탐색: 손상된 팩이 있어도 `scan_packs()`는 예외를 올리지 않고 `PackIssue`로 격리합니다.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.agents.library import UNCATEGORIZED, LibraryAgent, LibraryError, pool_block, validate_block
from app.agents.skills import SKILL_FILE, scan_skills
from app.common.errors import UserInputError
from app.common.names import RESERVED_SERVER_NAMES
from app.common.paths import PROJECT_ROOT
from app.common.tool_rules import parse_rules
from app.config import BARE_KEY_PATTERN, SKILL_NAME_PATTERN, strip_comment_keys
from app.mcp.policy import MODES as TOOL_MODES
from app.orchestration import completion_gate
from app.orchestration.graphs.graph import GraphSpec, parse_graph
from app.orchestration.strategies import STRATEGY_MAP

PACKS_DIR = PROJECT_ROOT / "workflow_packs"
PACK_MANIFEST_FILE = "pack.json"
PACK_SCHEMA_VERSION = 1

MAX_PACK_JSON_BYTES = 1 * 1024 * 1024
MAX_ZIP_BYTES = 10 * 1024 * 1024
MAX_ZIP_FILES = 200
MAX_ZIP_UNCOMPRESSED_BYTES = 20 * 1024 * 1024

_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def packs_dir() -> Path:
    """워크플로 팩 루트 디렉터리. 테스트에서 monkeypatch할 수 있도록 함수로 둡니다."""
    return PACKS_DIR


# ---------------------------------------------------------------------------
# Pydantic 매니페스트 스키마
# ---------------------------------------------------------------------------


class EnvRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    required: bool = True
    description: str = ""
    example: str = ""

    @field_validator("name")
    @classmethod
    def _check_env_name(cls, v: str) -> str:
        text = (v or "").strip()
        if not _ENV_NAME_RE.fullmatch(text):
            raise ValueError(f"올바른 환경변수 이름이 아닙니다: {v!r}")
        return text


class PackMcpServer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str = ""
    args: List[str] = Field(default_factory=list)
    env: Dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: Dict[str, str] = Field(default_factory=dict)
    transport: str = "auto"
    enabled: bool = True
    note: str = ""

    @model_validator(mode="after")
    def _check_transport_shape(self) -> "PackMcpServer":
        has_cmd = bool(self.command.strip())
        has_url = bool(self.url.strip())
        if has_cmd == has_url:
            raise ValueError("MCP 서버는 command 또는 url 중 정확히 하나만 지정해야 합니다.")
        if has_url and not self.url.strip().lower().startswith(("http://", "https://")):
            raise ValueError("원격 MCP 서버 URL은 http:// 또는 https://로 시작해야 합니다.")
        return self

    def to_conf_block(self, *, enabled_override: Optional[bool] = None) -> Dict[str, Any]:
        flag = self.enabled if enabled_override is None else bool(enabled_override)
        if self.url.strip():
            block: Dict[str, Any] = {"url": self.url.strip()}
            if self.headers:
                block["headers"] = dict(self.headers)
            if self.transport and self.transport != "auto":
                block["transport"] = self.transport
        else:
            block = {"command": self.command.strip(), "args": list(self.args)}
            if self.env:
                block["env"] = dict(self.env)
        block["enabled"] = flag
        return block


class PackToolSecurity(BaseModel):
    """보안 강화 전용 규칙. `allow` 필드는 `extra="forbid"`로 원천 차단합니다."""

    model_config = ConfigDict(extra="forbid")

    deny: List[str] = Field(default_factory=list)
    ask: List[str] = Field(default_factory=list)
    untrusted_sources: List[str] = Field(default_factory=list)

    @field_validator("deny", "ask", "untrusted_sources")
    @classmethod
    def _check_rules(cls, v: List[str]) -> List[str]:
        cleaned = [str(item).strip() for item in (v or []) if str(item or "").strip()]
        parse_rules(cleaned)
        return list(dict.fromkeys(cleaned))


class PackSessionPreset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    strategy: str = "sequential_debate"
    graph_id: str = ""
    agents: List[str] = Field(default_factory=list)
    max_rounds: int = Field(default=3, ge=1, le=10)
    round_mode: str = completion_gate.ROUND_MODE_FIXED
    safety_max_rounds: int = Field(
        default=completion_gate.DEFAULT_SAFETY_MAX_ROUNDS,
        ge=completion_gate.MIN_SAFETY_MAX_ROUNDS,
        le=completion_gate.MAX_SAFETY_MAX_ROUNDS,
    )
    parallel_limit: int = Field(default=3, ge=1, le=10)
    tool_mode: str = ""
    converge_early: bool = True
    sub_debates: bool = False
    sub_debate_rounds: int = Field(default=2, ge=1, le=5)
    custom_instructions: str = ""

    @field_validator("strategy")
    @classmethod
    def _check_strategy(cls, v: str) -> str:
        name = (v or "").strip()
        if name not in STRATEGY_MAP:
            raise ValueError(f"지원되지 않는 전략입니다: {v}")
        return name

    @field_validator("round_mode")
    @classmethod
    def _check_round_mode(cls, v: str) -> str:
        mode = (v or completion_gate.ROUND_MODE_FIXED).strip().lower()
        if mode not in completion_gate.ROUND_MODES:
            raise ValueError(f"지원되지 않는 round_mode 입니다: {v}")
        return mode

    @field_validator("tool_mode")
    @classmethod
    def _check_tool_mode(cls, v: str) -> str:
        mode = (v or "").strip()
        if mode and mode not in TOOL_MODES:
            raise ValueError(f"지원되지 않는 tool_mode 입니다: {v}")
        return mode


class StarterVariable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    label: str = ""
    placeholder: str = ""
    default: str = ""


class StarterPrompt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    prompt: str
    variables: List[StarterVariable] = Field(default_factory=list)


class PackManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = PACK_SCHEMA_VERSION
    id: str
    version: str = "1.0.0"
    name: str
    summary: str = ""
    category: str = UNCATEGORIZED
    tags: List[str] = Field(default_factory=list)
    icon: str = "extension"
    color: str = "#6366f1"
    min_mado_version: str = "2.5"

    env_requirements: List[EnvRequirement] = Field(default_factory=list)
    mcp_servers: Dict[str, PackMcpServer] = Field(default_factory=dict)
    requires_builtin_mcp: List[str] = Field(default_factory=list)
    optional_mcp: List[str] = Field(default_factory=list)
    tool_security: PackToolSecurity = Field(default_factory=PackToolSecurity)

    agents_file: str = "agents.json"
    skills_dir: str = "skills"
    graphs_dir: str = "graphs"

    session_preset: Optional[PackSessionPreset] = None
    starter_prompts: List[StarterPrompt] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _check_pack_id(cls, v: str) -> str:
        text = (v or "").strip()
        if not _PACK_ID_RE.fullmatch(text):
            raise ValueError(f"pack id는 영소문자·숫자·하이픈(1~64자)만 허용합니다: {v!r}")
        return text

    @field_validator("mcp_servers")
    @classmethod
    def _check_mcp_names(cls, v: Dict[str, PackMcpServer]) -> Dict[str, PackMcpServer]:
        for name in v:
            if not BARE_KEY_PATTERN.fullmatch(name):
                raise ValueError(f"올바른 MCP 서버 키가 아닙니다: {name!r}")
            if name in RESERVED_SERVER_NAMES:
                raise ValueError(f"예약된 서버 이름은 사용할 수 없습니다: {name!r}")
        return v

    @field_validator("agents_file", "skills_dir", "graphs_dir")
    @classmethod
    def _check_rel_path(cls, v: str) -> str:
        text = (v or "").strip().replace("\\", "/")
        if not text:
            return ""
        p = PurePosixPath(text)
        if p.is_absolute() or ".." in p.parts:
            raise ValueError(f"팩 내부 상대 경로만 허용됩니다: {v!r}")
        return text


# ---------------------------------------------------------------------------
# 스캔 결과 모델 및 로더
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PackIssue:
    pack_id: str
    message: str


@dataclass(frozen=True)
class PackSkillRef:
    name: str
    title: str
    description: str
    path: Path


@dataclass(frozen=True)
class LoadedPack:
    manifest: PackManifest
    root: Path
    readme: str = ""
    agents: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    agent_meta: Dict[str, LibraryAgent] = field(default_factory=dict)
    skills: Tuple[PackSkillRef, ...] = ()
    graphs: Dict[str, GraphSpec] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.manifest.id


@dataclass(frozen=True)
class PackCatalog:
    packs: Tuple[LoadedPack, ...] = ()
    issues: Tuple[PackIssue, ...] = ()

    def get(self, pack_id: str) -> Optional[LoadedPack]:
        for pack in self.packs:
            if pack.id == pack_id:
                return pack
        return None


def _safe_subpath(root: Path, rel: str) -> Optional[Path]:
    if not rel:
        return None
    resolved_root = root.resolve()
    target = (resolved_root / rel).resolve()
    try:
        target.relative_to(resolved_root)
    except ValueError:
        return None
    return target


def _load_pack_agents(root: Path, rel: str) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, LibraryAgent]]:
    path = _safe_subpath(root, rel)
    if path is None or not path.is_file():
        return {}, {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("agents.json 최상위는 JSON 객체여야 합니다.")
    agents_obj = raw.get("agents")
    if not isinstance(agents_obj, dict):
        raise ValueError("agents.json에는 'agents' 객체가 필요합니다.")
    blocks: Dict[str, Dict[str, Any]] = {}
    meta: Dict[str, LibraryAgent] = {}
    for key, raw_block in agents_obj.items():
        if str(key).startswith("//"):
            continue
        if not isinstance(raw_block, dict):
            raise ValueError(f"에이전트 '{key}' 정의가 객체가 아닙니다.")
        try:
            validate_block(str(key), raw_block)
        except LibraryError as exc:
            raise ValueError(f"에이전트 '{key}' 오류: {exc}") from exc
        entry = LibraryAgent(
            file=path.name,
            key=str(key),
            block=dict(raw_block),
            name=str(raw_block.get("name") or key),
            role=str(raw_block.get("role") or ""),
        )
        blocks[str(key)] = pool_block(entry)
        meta[str(key)] = entry
    return blocks, meta


def _load_pack_skills(root: Path, rel: str) -> Tuple[PackSkillRef, ...]:
    folder = _safe_subpath(root, rel)
    if folder is None or not folder.is_dir():
        return ()
    refs: List[PackSkillRef] = []
    for item in scan_skills(folder, disabled=()):
        if not SKILL_NAME_PATTERN.fullmatch(item.name):
            raise ValueError(f"잘못된 스킬 폴더 이름입니다: {item.name}")
        if item.problem:
            raise ValueError(f"스킬 '{item.name}' 오류: {item.problem}")
        refs.append(PackSkillRef(name=item.name, title=item.title, description=item.description, path=item.path))
    return tuple(refs)


def _load_pack_graphs(root: Path, rel: str) -> Dict[str, GraphSpec]:
    folder = _safe_subpath(root, rel)
    if folder is None or not folder.is_dir():
        return {}
    graphs: Dict[str, GraphSpec] = {}
    for path in sorted(folder.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        spec = parse_graph(raw)
        if spec.id != path.stem:
            raise ValueError(f"그래프 파일 '{path.name}'의 id({spec.id})가 파일명과 다릅니다.")
        graphs[spec.id] = spec
    return graphs


def _load_single_pack(folder: Path) -> LoadedPack:
    manifest_path = folder / PACK_MANIFEST_FILE
    if not manifest_path.is_file():
        raise ValueError(f"{PACK_MANIFEST_FILE} 파일이 없습니다.")
    if manifest_path.stat().st_size > MAX_PACK_JSON_BYTES:
        raise ValueError(f"{PACK_MANIFEST_FILE} 크기가 상한(1MB)을 초과했습니다.")
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{PACK_MANIFEST_FILE} 최상위는 JSON 객체여야 합니다.")
    manifest = PackManifest.model_validate(strip_comment_keys(raw))
    if manifest.id != folder.name:
        raise ValueError(f"pack.json의 id('{manifest.id}')가 폴더 이름('{folder.name}')과 다릅니다.")

    readme_path = folder / "README.md"
    readme = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else ""
    agents, agent_meta = _load_pack_agents(folder, manifest.agents_file)
    skills = _load_pack_skills(folder, manifest.skills_dir)
    graphs = _load_pack_graphs(folder, manifest.graphs_dir)

    if manifest.session_preset and manifest.session_preset.strategy == "graph_debate":
        gid = (manifest.session_preset.graph_id or "").strip()
        if not gid:
            raise ValueError("graph_debate 프리셋에는 graph_id가 필요합니다.")
    return LoadedPack(
        manifest=manifest,
        root=folder,
        readme=readme,
        agents=agents,
        agent_meta=agent_meta,
        skills=skills,
        graphs=graphs,
    )


def scan_packs(directory: Optional[Path] = None) -> PackCatalog:
    """`workflow_packs/`를 스캔합니다. 손상된 팩이 있어도 예외를 올리지 않고 `issues`에 기록합니다."""
    root = directory or packs_dir()
    if not root.is_dir():
        return PackCatalog()
    packs: List[LoadedPack] = []
    issues: List[PackIssue] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        try:
            packs.append(_load_single_pack(entry))
        except (OSError, ValueError, json.JSONDecodeError, ValidationError) as exc:
            issues.append(PackIssue(pack_id=entry.name, message=str(exc)))
    return PackCatalog(packs=tuple(packs), issues=tuple(issues))


# ---------------------------------------------------------------------------
# 폐쇄망 .zip 검증 (Zip Slip / 크기 / 매니페스트 사전 검증)
# ---------------------------------------------------------------------------


def _clean_zip_member(raw_name: str) -> Optional[PurePosixPath]:
    text = raw_name.replace("\\", "/")
    if not text or text.endswith("/"):
        return None
    path = PurePosixPath(text)
    if path.is_absolute() or ".." in path.parts:
        raise UserInputError(f"ZIP 안에 허용되지 않는 경로가 포함되어 있습니다: {raw_name}")
    if any(":" in part for part in path.parts):
        raise UserInputError(f"ZIP 안에 드라이브 경로가 포함되어 있습니다: {raw_name}")
    if any(part.startswith("__MACOSX") for part in path.parts):
        return None
    return path


def _strip_single_prefix(members: List[Tuple[PurePosixPath, bytes]]) -> List[Tuple[str, bytes]]:
    top_parts = {p.parts[0] for p, _ in members}
    has_root_manifest = any(p.as_posix() == PACK_MANIFEST_FILE for p, _ in members)
    if not has_root_manifest and len(top_parts) == 1:
        trimmed = [(PurePosixPath(*p.parts[1:]).as_posix(), content) for p, content in members if len(p.parts) > 1]
        return trimmed
    return [(p.as_posix(), content) for p, content in members]


def validate_pack_zip(data: bytes) -> Tuple[str, List[Tuple[str, bytes]]]:
    """업로드된 `.zip` 바이트를 안전하게 검증하고 `(pack_id, [(rel_path, bytes), ...])`를 반환합니다."""
    if not data:
        raise UserInputError("업로드된 ZIP 파일이 비어 있습니다.")
    if len(data) > MAX_ZIP_BYTES:
        raise UserInputError(f"ZIP 크기가 상한({MAX_ZIP_BYTES // (1024 * 1024)}MB)을 초과했습니다.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise UserInputError("올바른 ZIP 아카이브 파일이 아닙니다.") from exc

    raw_members: List[Tuple[PurePosixPath, bytes]] = []
    total_bytes = 0
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_FILES:
            raise UserInputError(f"ZIP 파일 개수가 상한({MAX_ZIP_FILES}개)을 초과했습니다.")
        for info in infos:
            cleaned = _clean_zip_member(info.filename)
            if cleaned is None:
                continue
            total_bytes += int(info.file_size or 0)
            if total_bytes > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise UserInputError("압축 해제 크기가 상한(20MB)을 초과했습니다.")
            raw_members.append((cleaned, zf.read(info)))

    files = _strip_single_prefix(raw_members)
    by_path = dict(files)
    if PACK_MANIFEST_FILE not in by_path:
        raise UserInputError(f"ZIP 최상위(또는 단일 하위 폴더)에 {PACK_MANIFEST_FILE}이 없습니다.")
    try:
        raw_manifest = json.loads(by_path[PACK_MANIFEST_FILE].decode("utf-8"))
        manifest = PackManifest.model_validate(strip_comment_keys(raw_manifest))
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise UserInputError(f"pack.json 검증 실패: {exc}") from exc

    # 스킬 파일이 있다면 SKILL.md가 있는지 최소 확인.
    prefix = (manifest.skills_dir.rstrip("/") + "/") if manifest.skills_dir else ""
    if prefix:
        skill_dirs = {
            PurePosixPath(rel).parts[1]
            for rel in by_path
            if rel.startswith(prefix) and len(PurePosixPath(rel).parts) >= 3
        }
        for sname in skill_dirs:
            if f"{prefix}{sname}/{SKILL_FILE}" not in by_path:
                raise UserInputError(f"스킬 '{sname}'에 {SKILL_FILE}이 없습니다.")
    return manifest.id, files
