"""에이전트 라이브러리 — `agent_library/*.json`에 모아 둔 에이전트를 찾고, 고치고, 풀에 복사할 준비를 합니다.

폴더 바로 아래의 모든 `.json` 파일에서 `agents` 객체를 읽습니다. 파일 이름과 개수에는 제한이 없고, 항목의 모양은
conf.json의 `agents`와 같습니다 (`//` 주석 키, 문자열 배열로 적은 여러 줄 글, `${VAR}` 원문 보존까지). 라이브러리에만
있는 항목은 `category`(분야)와 `tags`(태그) 둘이며, 풀에 복사할 때는 뺍니다.

## 파일이 잘못되어도 앱은 멈추지 않습니다

라이브러리는 사람이 직접 편집하거나 다른 곳에서 받아 온 파일입니다. `scan_library()`는 **예외를 던지지 않습니다.**
파일 하나가 깨졌으면 그 파일만, 항목 하나가 잘못되었으면 그 항목만 빼고, 무엇을 왜 뺐는지 `issues`에 적습니다.
화면에 그리거나 conf.json에 복사한 **뒤에** 문제가 되는 값(화면 스타일을 깨는 색, JSON으로 다시 쓸 수 없는 글자)도
여기서 걸러 냅니다.

쓰기는 반대로 엄격합니다. 읽지 못한 파일에는 아무것도 쓰지 않고, 화면이 본 뒤로 항목이 바뀌었으면 덮어쓰지 않으며,
저장할 항목은 쓰기 전에 검증합니다. 고치는 항목 밖의 내용(주석, 다른 에이전트, 다른 최상위 항목)은 그대로 둡니다.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from pydantic import ValidationError

from app.config import (
    BARE_KEY_PATTERN,
    DEBATE_STANCES,
    ORCHESTRATOR_KEY,
    PROJECT_ROOT,
    SKILL_NAME_PATTERN,
    AgentConfig,
    join_text_lines,
    resolve_env_vars,
    strip_comment_keys,
    write_conf_file,
)

logger = logging.getLogger(__name__)

LIBRARY_DIR = PROJECT_ROOT / "agent_library"
DEFAULT_LIBRARY_FILE = "agent_library.json"

# 패키지가 실어 보내는 파일의 꼬리표. 대상 PC에 같은 이름의 라이브러리가 없을 때만 본 이름으로 바꿉니다
# (`install_shipped_files`). 그래야 압축을 덮어써 풀어도 화면에서 고친 파일이 남습니다.
SHIPPED_SUFFIX = ".new"

# 이보다 큰 파일은 읽지 않습니다. 잘못 놓인 데이터 파일 하나가 화면을 몇 초씩 붙잡지 않게 합니다.
MAX_LIBRARY_BYTES = 8 * 1024 * 1024

# 라이브러리에만 있는 항목입니다. conf.json에는 복사하지 않습니다.
LIBRARY_ONLY_FIELDS = ("category", "tags")
# 복사할 때 함께 빼는 항목입니다. 발언 순서는 풀마다 다르므로 '에이전트 추가'와 같이 맨 뒤에 붙고,
# 꺼 둔 채로 복사되면 추가했는데 카드가 보이지 않습니다.
COPY_DROPPED_FIELDS = LIBRARY_ONLY_FIELDS + ("debate_priority", "enabled")

# 입력 양식이 다루는 항목. 나머지는 고급 JSON 칸에서 고칩니다. 별칭(`color`, `avatar`)은 저장할 때 본 이름으로 바꿉니다.
BASIC_FIELDS = (
    "name", "role", "category", "tags", "card_color", "icon", "debate_stance",
    "allowed_mcp_servers", "allowed_skills", "system_prompt",
)
_ALIASES = {"card_color": ("card_color", "color"), "icon": ("icon", "avatar", "icon_path")}
_BASIC_AND_ALIASES = frozenset(BASIC_FIELDS) | {name for names in _ALIASES.values() for name in names}

UNCATEGORIZED = "미분류"

_FILE_NAME_RE = re.compile(r"^[A-Za-z0-9_가-힣][A-Za-z0-9_가-힣 .-]{0,59}\.json$")
_WINDOWS_RESERVED = frozenset(
    ["con", "prn", "aux", "nul"] + [f"{name}{n}" for name in ("com", "lpt") for n in range(1, 10)]
)
# 카드 테두리에 CSS로 그대로 들어가므로 색의 모양만 받습니다.
_COLOR_RE = re.compile(r"^(#[0-9A-Fa-f]{3}|#[0-9A-Fa-f]{6}|#[0-9A-Fa-f]{8}|[a-z]+(-[a-z]+)*(-\d{1,2})?)$")
_CONTROL_RE = re.compile(r"[\x00-\x1f]")

# 파일 하나를 읽고-고치고-쓰는 동안 다른 화면의 저장이 끼어들지 않게 합니다.
_write_lock = threading.Lock()


class LibraryError(ValueError):
    """라이브러리를 고치지 못한 이유 (화면에 그대로 표시합니다)."""


@dataclass(frozen=True)
class LibraryIssue:
    """읽지 못한 파일이나 항목 하나. `key`가 비어 있으면 파일 전체의 문제입니다."""

    file: str
    message: str
    key: str = ""


@dataclass(frozen=True)
class LibraryAgent:
    """라이브러리의 에이전트 하나. `block`은 파일에 적힌 원문입니다 (주석 키와 `${VAR}` 포함)."""

    file: str
    key: str
    block: Dict[str, Any] = field(hash=False)
    name: str = ""
    role: str = ""
    category: str = UNCATEGORIZED
    tags: Tuple[str, ...] = ()
    stance: str = "neutral"
    servers: Tuple[str, ...] = ()
    skills: Tuple[str, ...] = ()
    card_color: str = ""
    icon: str = ""
    system_prompt: str = ""

    @property
    def id(self) -> str:
        """목록 안에서의 식별자. 같은 키가 다른 파일에 있을 수 있어 파일 이름과 함께 씁니다."""
        return f"{self.file}/{self.key}"

    @property
    def haystack(self) -> str:
        return "\n".join((
            self.key, self.name, self.role, self.category, " ".join(self.tags), " ".join(self.servers),
            " ".join(self.skills), self.file, self.system_prompt,
        )).casefold()


@dataclass(frozen=True)
class LibraryView:
    """한 번 훑어본 결과."""

    agents: Tuple[LibraryAgent, ...] = ()
    issues: Tuple[LibraryIssue, ...] = ()
    # 읽을 수 있었던 파일 (에이전트를 더 넣을 수 있는 파일).
    files: Tuple[str, ...] = ()

    def find(self, agent_id: str) -> Optional[LibraryAgent]:
        return next((a for a in self.agents if a.id == agent_id), None)

    @property
    def categories(self) -> List[str]:
        return sorted({a.category for a in self.agents}, key=lambda c: (c == UNCATEGORIZED, c))

    @property
    def tags(self) -> List[str]:
        return sorted({t for a in self.agents for t in a.tags})


# ---------------------------------------------------------------------------
# 읽기
# ---------------------------------------------------------------------------


def _reject_constant(name: str) -> Any:
    raise ValueError(f"JSON에 쓸 수 없는 값입니다: {name}")


def _parse(path: Path) -> Tuple[Dict[str, Any], List[str]]:
    """파일 하나를 원문 그대로 읽어 (내용, 한 객체 안에 두 번 적힌 항목 이름)을 반환합니다. 읽지 못하면 예외입니다."""
    size = path.stat().st_size
    if size > MAX_LIBRARY_BYTES:
        raise ValueError(
            f"파일이 너무 큽니다 ({size / 1024 / 1024:.1f}MB, 최대 {MAX_LIBRARY_BYTES // 1024 // 1024}MB)."
        )
    repeated: List[str] = []

    def collect(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        node: Dict[str, Any] = {}
        for name, value in pairs:
            if name in node:
                repeated.append(name)
            node[name] = value
        return node

    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("UTF-8로 저장된 파일이 아닙니다.") from exc
    try:
        data = json.loads(text, object_pairs_hook=collect, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 문법이 잘못되었습니다 (줄 {exc.lineno}, 칸 {exc.colno}): {exc.msg}") from exc
    except RecursionError as exc:
        raise ValueError("객체가 너무 깊게 중첩되어 있습니다.") from exc
    if not isinstance(data, dict):
        raise ValueError("최상위는 JSON 객체여야 합니다.")
    _require_writable_json(data)
    return data, repeated


def _require_writable_json(value: Any) -> None:
    """다시 JSON 파일로 쓸 수 있고 화면으로 보낼 수 있는 값인지 확인합니다 (짝이 없는 서로게이트, 무한대 등)."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError) as exc:  # UnicodeEncodeError도 ValueError입니다
        raise ValueError(f"JSON으로 저장할 수 없는 값이 들어 있습니다: {exc}") from exc


def _text(value: Any) -> str:
    joined = join_text_lines(value)
    return joined.strip() if isinstance(joined, str) else ""


def _first(block: Mapping[str, Any], field_name: str) -> Any:
    for name in _ALIASES.get(field_name, (field_name,)):
        if name in block:
            return block[name]
    return None


def _names(value: Any) -> Tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(v.strip() for v in value if isinstance(v, str) and v.strip()))


def parse_tags(value: Any) -> Tuple[str, ...]:
    """태그 목록. 쉼표로 이은 글도 받습니다 (입력 칸)."""
    if isinstance(value, str):
        value = value.split(",")
    return _names(value)


def validate_block(key: Any, block: Any) -> None:
    """라이브러리 항목 하나를 검증합니다. 잘못되었으면 `LibraryError`입니다."""
    if not isinstance(key, str) or not BARE_KEY_PATTERN.fullmatch(key):
        raise LibraryError(
            f"키 '{key}'는 사용할 수 없습니다. 영문, 숫자, 밑줄, 하이픈만 사용하고 하이픈으로 시작하지 마십시오."
        )
    if key == ORCHESTRATOR_KEY:
        raise LibraryError("오케스트레이터는 풀에 하나뿐인 필수 에이전트이므로 라이브러리에 둘 수 없습니다.")
    if not isinstance(block, dict):
        raise LibraryError("에이전트 설정은 JSON 객체여야 합니다.")
    try:
        _require_writable_json(block)
        resolved = resolve_env_vars(strip_comment_keys(block))
    except LibraryError:
        raise
    except Exception as exc:  # noqa: BLE001 - 어떤 값이 들어 있을지 모릅니다
        raise LibraryError(str(exc)) from exc

    for field_name, label in (("name", "이름"), ("role", "역할")):
        if not isinstance(resolved.get(field_name), str) or not resolved[field_name].strip():
            raise LibraryError(f"{label}({field_name})은 비어 있지 않은 문자열이어야 합니다.")
    color = _first(resolved, "card_color")
    if color not in (None, "") and not (isinstance(color, str) and _COLOR_RE.fullmatch(color.strip())):
        raise LibraryError(f"카드 색 '{color}'는 사용할 수 없습니다. '#rrggbb' 또는 Quasar 색 이름으로 적으십시오.")
    icon = _first(resolved, "icon")
    if isinstance(icon, str) and _CONTROL_RE.search(icon):
        raise LibraryError("아이콘에는 줄바꿈 같은 제어 문자를 사용할 수 없습니다.")
    for field_name, pattern, label in (
        ("allowed_mcp_servers", BARE_KEY_PATTERN, "MCP 서버"), ("allowed_skills", SKILL_NAME_PATTERN, "스킬"),
    ):
        names = resolved.get(field_name)
        if names is None:
            continue
        if not isinstance(names, list):
            raise LibraryError(f"{field_name}는 문자열 목록이어야 합니다.")
        for name in names:
            if not isinstance(name, str) or not pattern.fullmatch(name):
                raise LibraryError(f"{label} 이름 '{name}'은 사용할 수 없습니다.")
    # 빈 값(설정되지 않은 ${VAR} 포함)은 llm에서 상속되므로 검증에서 뺍니다.
    given = {k: v for k, v in resolved.items() if v is not None and v != "" and k not in LIBRARY_ONLY_FIELDS}
    try:
        AgentConfig.model_validate(given)
    except ValidationError as exc:
        raise LibraryError(_first_error(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 검증기가 예상하지 못한 값
        raise LibraryError(f"설정을 해석하지 못했습니다: {type(exc).__name__}") from exc


def _first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    where = ".".join(str(part) for part in error.get("loc", ()))
    return f"{where}: {error.get('msg', exc)}" if where else str(error.get("msg", exc))


def _agent_from_block(file: str, key: str, block: Dict[str, Any]) -> LibraryAgent:
    stance = block.get("debate_stance")
    return LibraryAgent(
        file=file,
        key=key,
        block=block,
        name=_text(block.get("name")),
        role=_text(block.get("role")),
        category=_text(block.get("category")) or UNCATEGORIZED,
        tags=parse_tags(block.get("tags")),
        stance=stance if isinstance(stance, str) and stance in DEBATE_STANCES else "neutral",
        servers=_names(block.get("allowed_mcp_servers")),
        skills=_names(block.get("allowed_skills")),
        card_color=_text(_first(block, "card_color")),
        icon=_text(_first(block, "icon")),
        system_prompt=_text(block.get("system_prompt")),
    )


def _is_comment(key: Any) -> bool:
    return isinstance(key, str) and key.lstrip().startswith("//")


def _scan_file(path: Path) -> Tuple[List[LibraryAgent], List[LibraryIssue], bool]:
    """파일 하나. (에이전트, 문제, 이 파일에 더 쓸 수 있는가)."""
    file = path.name
    data, repeated = _parse(path)
    issues: List[LibraryIssue] = []
    if repeated:
        names = ", ".join(dict.fromkeys(repeated))
        issues.append(LibraryIssue(
            file, f"한 객체 안에 같은 항목이 두 번 적혀 있습니다 ({names}). 마지막 값을 읽었으며, "
                  f"고칠 때 앞의 값이 사라지지 않도록 화면에서는 이 파일을 수정할 수 없습니다.",
        ))
    section = data.get("agents")
    if section is None:
        issues.append(LibraryIssue(file, "agents 객체가 없습니다."))
        return [], issues, not repeated
    if not isinstance(section, dict):
        issues.append(LibraryIssue(file, "agents는 JSON 객체여야 합니다."))
        return [], issues, False

    agents: List[LibraryAgent] = []
    for key, block in section.items():
        if _is_comment(key):
            continue
        try:
            validate_block(key, block)
            agents.append(_agent_from_block(file, key, block))
        except Exception as exc:  # noqa: BLE001 - 항목 하나 때문에 나머지를 잃지 않습니다
            issues.append(LibraryIssue(file, str(exc) or type(exc).__name__, str(key)))
    return agents, issues, not repeated


def scan_library(root: Optional[Path] = None) -> LibraryView:
    """라이브러리 폴더를 읽습니다. **예외를 던지지 않으며**, 읽지 못한 것은 `issues`에 남깁니다."""
    folder = Path(root) if root is not None else LIBRARY_DIR
    agents: List[LibraryAgent] = []
    issues: List[LibraryIssue] = []
    files: List[str] = []
    paths: List[Path] = []
    try:
        entries = list(folder.iterdir()) if folder.is_dir() else []
    except OSError as exc:
        logger.warning("Could not list the agent library folder %s: %s", folder, exc)
        return LibraryView(issues=(LibraryIssue("", f"라이브러리 폴더를 열지 못했습니다: {exc}"),))
    for entry in entries:
        try:
            if entry.suffix.lower() == ".json" and entry.is_file():
                paths.append(entry)
        except OSError as exc:
            issues.append(LibraryIssue(entry.name, f"파일을 읽지 못했습니다: {exc}"))
    # 기본 파일을 맨 앞에 둡니다.
    paths.sort(key=lambda p: (p.name != DEFAULT_LIBRARY_FILE, p.name.casefold()))

    for path in paths:
        try:
            path.name.encode("utf-8")
            found, problems, writable = _scan_file(path)
        except Exception as exc:  # noqa: BLE001 - 파일 하나 때문에 라이브러리 전체를 잃지 않습니다
            logger.warning("Could not read the agent library file %r: %s", path.name, exc)
            name = path.name.encode("utf-8", "replace").decode("utf-8")
            issues.append(LibraryIssue(name, f"파일을 읽지 못했습니다: {exc}" if str(exc) else type(exc).__name__))
            continue
        agents.extend(found)
        issues.extend(problems)
        if writable:
            files.append(path.name)
    return LibraryView(tuple(agents), tuple(issues), tuple(files))


# ---------------------------------------------------------------------------
# 검색과 필터
# ---------------------------------------------------------------------------


@dataclass
class LibraryFilter:
    """목록을 좁히는 조건. 비어 있는 조건은 적용하지 않으며, 나머지는 모두 만족해야 합니다."""

    query: str = ""
    category: str = ""
    stance: str = ""
    file: str = ""
    # 고른 태그를 모두 가진 에이전트만 남깁니다.
    tags: Sequence[str] = ()

    def matches(self, agent: LibraryAgent) -> bool:
        if self.category and agent.category != self.category:
            return False
        if self.stance and agent.stance != self.stance:
            return False
        if self.file and agent.file != self.file:
            return False
        if any(tag not in agent.tags for tag in self.tags):
            return False
        words = (self.query or "").casefold().split()
        return not words or all(word in agent.haystack for word in words)

    def apply(self, agents: Iterable[LibraryAgent]) -> List[LibraryAgent]:
        """조건에 맞는 에이전트. 검색어가 이름·키·역할에 있는 것을 앞에 둡니다."""
        found = [a for a in agents if self.matches(a)]
        words = (self.query or "").casefold().split()
        if words:
            found.sort(key=lambda a: not all(w in f"{a.key}\n{a.name}\n{a.role}".casefold() for w in words))
        return found


# ---------------------------------------------------------------------------
# 풀에 복사
# ---------------------------------------------------------------------------


def unique_key(wanted: str, taken: Iterable[str]) -> str:
    """풀에 이미 있는 키면 `_2`, `_3`…을 붙입니다."""
    used = set(taken) | {ORCHESTRATOR_KEY}
    if wanted not in used:
        return wanted
    n = 2
    while f"{wanted}_{n}" in used:
        n += 1
    return f"{wanted}_{n}"


def plan_copies(agents: Sequence[LibraryAgent], taken: Iterable[str]) -> List[Tuple[LibraryAgent, str]]:
    """고른 에이전트마다 풀에서 쓸 키를 정합니다. 서로 다른 파일의 같은 키도 겹치지 않게 합니다."""
    used = set(taken)
    plan: List[Tuple[LibraryAgent, str]] = []
    for agent in agents:
        key = unique_key(agent.key, used)
        used.add(key)
        plan.append((agent, key))
    return plan


def pool_block(agent: LibraryAgent) -> Dict[str, Any]:
    """conf.json에 적을 블록. 라이브러리 전용 항목만 빼고 원문을 그대로 옮깁니다 (`${VAR}`, 없는 서버·스킬 이름 포함)."""
    return {k: copy.deepcopy(v) for k, v in agent.block.items() if k not in COPY_DROPPED_FIELDS}


def missing_references(
    agent: LibraryAgent, servers: Iterable[str], skills: Iterable[str],
) -> Tuple[List[str], List[str]]:
    """이 PC에 없는 (도구 서버, 스킬) 이름. 복사는 그대로 하고 화면에 알리기만 합니다."""
    known_servers, known_skills = set(servers), set(skills)
    return (
        [s for s in agent.servers if s not in known_servers],
        [s for s in agent.skills if s not in known_skills],
    )


# ---------------------------------------------------------------------------
# 쓰기
# ---------------------------------------------------------------------------


def advanced_fields(block: Mapping[str, Any]) -> Dict[str, Any]:
    """입력 양식이 다루지 않는 항목 (고급 JSON 칸). 주석 키도 포함합니다."""
    return {k: copy.deepcopy(v) for k, v in block.items() if k not in _BASIC_AND_ALIASES}


def parse_advanced(text: str, base: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """고급 JSON 칸의 글을 읽습니다. 비어 있으면 빈 객체입니다.

    모르는 항목은 오타로 보고 거절하되, 파일에 이미 적혀 있던 것(`base`)은 그대로 둡니다.
    """
    if not (text or "").strip():
        return {}
    repeated: List[str] = []

    def collect(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        node: Dict[str, Any] = {}
        for name, value in pairs:
            if name in node:
                repeated.append(name)
            node[name] = value
        return node

    try:
        data = json.loads(text, object_pairs_hook=collect, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise LibraryError(f"고급 JSON의 문법이 잘못되었습니다 (줄 {exc.lineno}, 칸 {exc.colno}): {exc.msg}") from exc
    except (ValueError, RecursionError) as exc:
        raise LibraryError(f"고급 JSON을 읽지 못했습니다: {exc}") from exc
    if not isinstance(data, dict):
        raise LibraryError("고급 JSON은 객체({ })여야 합니다.")
    if repeated:
        raise LibraryError(f"고급 JSON에 같은 항목이 두 번 적혀 있습니다: {', '.join(dict.fromkeys(repeated))}")
    overlap = [k for k in data if k in _BASIC_AND_ALIASES]
    if overlap:
        raise LibraryError(f"위 양식에 있는 항목은 고급 JSON에 적을 수 없습니다: {', '.join(overlap)}")
    unknown = [k for k in data if not _is_comment(k) and k not in _known_advanced() and k not in (base or {})]
    if unknown:
        raise LibraryError(f"모르는 설정 항목입니다: {', '.join(unknown)}")
    return data


def _known_advanced() -> frozenset:
    names = set(AgentConfig.model_fields)
    for info in AgentConfig.model_fields.values():
        alias = info.validation_alias
        names.update(str(choice) for choice in getattr(alias, "choices", ()) or ())
    return frozenset(names - _BASIC_AND_ALIASES)


def compose_block(
    basic: Mapping[str, Any], advanced: Mapping[str, Any], base: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """양식과 고급 JSON의 값으로 저장할 블록을 만듭니다.

    빈 값은 적지 않습니다. `base`(고치기 전 블록)가 있으면 이미 있던 항목의 자리를 지켜, 한 항목만 고쳤을 때
    파일에서도 그 항목만 바뀌게 합니다.
    """
    values: Dict[str, Any] = {}
    for name in BASIC_FIELDS:
        value = basic.get(name)
        if name in ("tags", "allowed_mcp_servers", "allowed_skills"):
            items = list(parse_tags(value))
            if items or name == "allowed_mcp_servers":
                values[name] = items
            continue
        # 윈도우 브라우저에서 붙여 넣은 글의 줄바꿈을 파일 규칙에 맞춥니다.
        text = str(value or "").replace("\r\n", "\n").strip()
        if not text or (name == "debate_stance" and text == "neutral"):
            continue
        values[name] = text.split("\n") if "\n" in text else text
    values.update(copy.deepcopy(dict(advanced)))

    block: Dict[str, Any] = {}
    for name in base or ():
        # 별칭으로 적혀 있던 항목은 그 자리에 본 이름으로 적습니다.
        canonical = next((main for main, names in _ALIASES.items() if name in names), name)
        if canonical in values and canonical not in block:
            old = (base or {}).get(name)
            # 뜻이 같은 값은 적혀 있던 모양(문자열 배열 등)을 그대로 둡니다.
            same = join_text_lines(old) == join_text_lines(values[canonical]) if isinstance(
                values[canonical], (str, list)) and canonical in ("name", "role", "system_prompt") else False
            block[canonical] = copy.deepcopy(old) if same else values[canonical]
    for name, value in values.items():
        block.setdefault(name, value)
    return block


def check_file_name(name: str) -> str:
    """새 라이브러리 파일 이름을 검증해 반환합니다. `.json`을 빼고 적으면 붙입니다."""
    text = (name or "").strip()
    if text and not text.lower().endswith(".json"):
        text += ".json"
    stem = text[:-5]
    if not _FILE_NAME_RE.fullmatch(text) or ".." in text or stem != stem.rstrip(" ."):
        raise LibraryError(
            f"파일 이름 '{name}'은 사용할 수 없습니다. 한글, 영문, 숫자, 밑줄, 하이픈으로 60자 이내로 적으십시오."
        )
    if stem.split(".")[0].strip().lower() in _WINDOWS_RESERVED:
        raise LibraryError(f"'{stem}'은 Windows가 예약한 이름이라 파일 이름으로 사용할 수 없습니다.")
    return text


def _path_of(file: str, root: Optional[Path]) -> Path:
    """폴더 바로 아래의 라이브러리 파일 경로. 폴더 밖을 가리키는 이름은 거절합니다."""
    if not file or Path(file).name != file or not file.lower().endswith(".json"):
        raise LibraryError(f"라이브러리 파일 이름이 올바르지 않습니다: {file}")
    return (Path(root) if root is not None else LIBRARY_DIR) / file


def _load_for_write(path: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    try:
        data, repeated = _parse(path)
    except FileNotFoundError as exc:
        raise LibraryError(f"{path.name} 파일이 없습니다. 새로 고침 후 다시 시도하십시오.") from exc
    except Exception as exc:  # noqa: BLE001 - 읽지 못한 파일에는 쓰지 않습니다
        raise LibraryError(f"{path.name} 파일을 읽지 못해 저장하지 않았습니다: {exc}") from exc
    if repeated:
        raise LibraryError(
            f"{path.name}에 같은 항목이 두 번 적혀 있어 저장하지 않았습니다: {', '.join(dict.fromkeys(repeated))}"
        )
    agents = data.get("agents")
    if agents is None:
        agents = data["agents"] = {}
    if not isinstance(agents, dict):
        raise LibraryError(f"{path.name}의 agents가 JSON 객체가 아니어서 저장하지 않았습니다.")
    return data, agents


def _save(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_conf_file(path, data)
    except OSError as exc:
        raise LibraryError(f"{path.name} 파일을 저장하지 못했습니다: {exc}") from exc
    finally:
        # 갈아 끼우지 못했으면 임시 파일이 남습니다.
        try:
            path.with_name(path.name + ".tmp").unlink(missing_ok=True)
        except OSError:
            pass


def add_library_agent(
    file: str, key: str, block: Mapping[str, Any], *, new_file: bool = False, root: Optional[Path] = None,
) -> None:
    """라이브러리 파일에 에이전트를 추가합니다. `new_file`이면 파일을 새로 만듭니다."""
    entry = copy.deepcopy(dict(block))
    validate_block(key, entry)
    with _write_lock:
        if new_file:
            file = check_file_name(file)
            path = _path_of(file, root)
            siblings = {p.name.casefold() for p in path.parent.iterdir()} if path.parent.is_dir() else set()
            if file.casefold() in siblings:
                raise LibraryError(f"{file} 파일이 이미 있습니다.")
            data: Dict[str, Any] = {"agents": {}}
            agents = data["agents"]
        else:
            path = _path_of(file, root)
            data, agents = _load_for_write(path)
        if key in agents:
            raise LibraryError(f"'{key}' 키가 이미 {file}에 있습니다.")
        agents[key] = entry
        _save(path, data)


def _require_unchanged(agents: Mapping[str, Any], key: str, expected: Mapping[str, Any], file: str) -> None:
    if key not in agents:
        raise LibraryError(f"{file}에 '{key}' 에이전트가 없습니다. 다른 곳에서 삭제되었을 수 있으니 새로 고침 하십시오.")
    if agents[key] != expected:
        raise LibraryError(
            f"{file}의 '{key}' 에이전트가 그 사이 다른 곳에서 수정되었습니다. 새로 고침 후 다시 시도하십시오."
        )


def update_library_agent(
    file: str, key: str, new_key: str, block: Mapping[str, Any], *,
    expected: Mapping[str, Any], root: Optional[Path] = None,
) -> None:
    """에이전트를 고칩니다. `expected`(화면이 읽은 원문)와 지금 파일이 다르면 덮어쓰지 않습니다."""
    entry = copy.deepcopy(dict(block))
    validate_block(new_key, entry)
    path = _path_of(file, root)
    with _write_lock:
        data, agents = _load_for_write(path)
        _require_unchanged(agents, key, expected, file)
        if new_key != key and new_key in agents:
            raise LibraryError(f"'{new_key}' 키가 이미 {file}에 있습니다.")
        # 키를 바꿔도 파일 안의 자리와 다른 항목의 순서는 그대로 둡니다.
        data["agents"] = {
            (new_key if k == key else k): (entry if k == key else v) for k, v in agents.items()
        }
        _save(path, data)


def remove_library_agent(
    file: str, key: str, *, expected: Mapping[str, Any], root: Optional[Path] = None,
) -> None:
    """에이전트를 지웁니다. 파일과 `//` 설명은 남깁니다 (conf.json의 에이전트 삭제와 같은 규칙)."""
    path = _path_of(file, root)
    with _write_lock:
        data, agents = _load_for_write(path)
        _require_unchanged(agents, key, expected, file)
        del agents[key]
        _save(path, data)


# ---------------------------------------------------------------------------
# 패키지가 실어 온 파일
# ---------------------------------------------------------------------------


def install_shipped_files(root: Optional[Path] = None) -> List[str]:
    """패키지가 실어 온 `*.json.new` 중 이 PC에 없는 라이브러리만 들여놓고, 들여놓은 파일 이름을 반환합니다.

    같은 이름의 파일이 이미 있으면 건드리지 않고 실어 온 쪽을 지웁니다. 남겨 두면 사용자가 나중에 그 라이브러리를
    지웠을 때 다음 기동에서 되살아납니다. **예외를 던지지 않습니다** — 앱 기동 중에 불립니다.
    """
    folder = Path(root) if root is not None else LIBRARY_DIR
    installed: List[str] = []
    try:
        shipped = sorted(folder.glob(f"*.json{SHIPPED_SUFFIX}")) if folder.is_dir() else []
    except OSError as exc:
        logger.warning("Could not list the agent library folder %s: %s", folder, exc)
        return installed
    for path in shipped:
        target = path.with_name(path.name[: -len(SHIPPED_SUFFIX)])
        try:
            if target.exists():
                path.unlink()
            else:
                os.replace(path, target)
                installed.append(target.name)
        except OSError as exc:
            logger.warning("Could not install the shipped agent library %s: %s", path.name, exc)
    return installed
