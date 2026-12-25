"""도구 루프가 판을 넘기며 들고 다니는 상태(`ToolLoop`)와, 끊긴 발언을 이어 가는 초안의 형식·규칙 (ADR-025, ADR-046).

LLM 을 부르지 않습니다. 오케스트레이션은 초안 형식 버전(`SPEECH_STATE_VERSION`)만 필요할 때 이 모듈을 씁니다.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from app.agents.llm import usage as llm_usage, write_probe
from app.agents.base import Agent
from app.agents.llm.context import context_budget, estimate_tokens, tool_schema_tokens
from app.agents.llm.tools import memory_search_tool, memory_write_tool
from app.agents.llm.types import SpeechCheckpoint
from app.agents.llm.tool_loading import (
    CALLED_BEFORE_LOADING_NOTE,
    ToolShelf,
    load_tools_answer,
    remember_loaded,
)
from app.mcp.manager import MCPManager

logger = logging.getLogger(__name__)


# 초안의 형식. 필드를 바꾸면 올립니다 — 모르는 형식의 초안은 이어 가지 않고 발언을 처음부터 합니다.
SPEECH_STATE_VERSION = 4


# 도구 단위로 이어 가는 발언의 첫 판 앞에 붙는 안내.
RESUMED_SPEECH_NOTICE = (
    "[재개] 서버가 다시 시작되어 이 발언이 잠시 끊겼다가 이어집니다. 위 대화는 끊기기 전까지의 "
    "진행 그대로입니다 — 앞서 쓴 글을 되풀이하거나 이미 결과를 받은 도구를 다시 실행하지 말고, "
    "멈춘 자리에서 이어 가세요."
)


# 끊긴 순간 실행 중이던 도구 호출에 채우는 결과. 짝 없는 tool_call 을 남기면 다음 요청이 400 입니다.
UNKNOWN_TOOL_RESULT = (
    "[결과 모름] 서버가 다시 시작되어 이 도구 호출의 결과를 받지 못했습니다. 실행되었는지 알 수 "
    "없습니다. 결과가 필요하면(특히 파일 쓰기·명령 실행) 먼저 지금 상태를 확인한 뒤 다시 호출할지 "
    "정하세요."
)

# 중단된 파일 쓰기를 디스크에서 확인했을 때 재개 안내에 덧붙이는 문구 (ADR-046).
WRITES_CHECKED_NOTICE = " 파일 쓰기 호출은 앱이 디스크를 확인해 그 결과를 도구 결과에 적었습니다."
FILES_DRIFTED_NOTICE = (
    " 이 발언이 마지막으로 쓴 뒤 내용이 달라진 파일: {paths}. 외부 도구나 사용자에 의해 수정되었을 수 있으니 "
    "메모리 캐시에 의존하지 말고 파일 내용을 다시 조회하십시오."
)


def close_open_tool_calls(
    messages: List[Dict[str, Any]], checked: Optional[Mapping[str, str]] = None,
) -> List[str]:
    """마지막 assistant 발언이 호출한 도구 중 결과가 없는 것에 실행 결과를 채웁니다. 채워진 도구 이름 목록 반환.

    도구를 호출한 발언과 그 결과는 반드시 쌍을 이루어야 합니다 (`_assistant_turn`). 서버가 도구를 실행하는
    도중에 비정상 종료되면 호출 기록만 남고 결과가 누락됩니다. 해당 위치를 비워 두면 LLM API 요청이
    거절되며, 임의로 결과를 지어내면 모델이 허위 관찰 결과를 사실로 인식합니다.

    `checked`는 디스크에서 검증된 쓰기 작업 결과 맵입니다 (호출 ID → 도구 결과 문자열, `write_probe.reconcile`).
    """
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        if msg.get("role") != "assistant":
            continue
        calls = msg.get("tool_calls") or []
        if not calls:
            return []
        answered = {
            m.get("tool_call_id") for m in messages[index + 1:] if m.get("role") == "tool"
        }
        missing: List[str] = []
        for call in calls:
            call_id = call.get("id")
            if call_id in answered:
                continue
            name = ((call.get("function") or {}).get("name")) or "unknown_tool"
            messages.append({
                "role": "tool", "tool_call_id": call_id, "name": name,
                "content": (checked or {}).get(call_id, UNKNOWN_TOOL_RESULT),
            })
            missing.append(name)
        return missing
    return []


@dataclass
class ToolLoop:
    """한 발언의 도구 루프가 판을 넘기며 들고 다니는 것.

    앞쪽은 발언 동안 그대로인 설정이고, 뒤쪽은 판마다 바뀌는 진행 상태입니다. 진행 상태는 판을 마칠
    때마다 체크포인트로 남고(`snapshot`), 끊긴 발언을 이어 갈 때 그대로 되살립니다(`restore`, ADR-025).
    """

    # --- 발언 동안 그대로인 것
    agent: Agent
    tools: List[Dict[str, Any]]
    on_chunk: Optional[Callable[[str], Any]] = None
    on_tool_call: Optional[Callable[[Dict[str, Any]], Any]] = None
    on_tool_start: Optional[Callable[[Dict[str, Any]], Any]] = None
    on_context_trim: Optional[Callable[[int], Any]] = None
    session_id: Optional[str] = None
    mcp: Optional[MCPManager] = None
    tool_gate: Optional[Any] = None
    checkpoint: Optional[SpeechCheckpoint] = None
    # 발언을 시작할 때의 마지막 사용자 메시지. 창에 맞추다 버리게 되면 다시 붙입니다 (`fit_tool_loop_context`).
    turn_anchor: str = ""
    # 도구 스키마 지연 로딩 관리 객체. 도구를 동적 로드하면 활성 `tools` 목록이 갱신됩니다 (`app/agents/llm/tool_loading.py`).
    shelf: Optional[ToolShelf] = None

    # --- 판마다 바뀌는 것 (체크포인트에 남습니다)
    messages: List[Dict[str, Any]] = field(default_factory=list)
    limit: int = 0
    # 컨텍스트 창은 사람이 넓혀 줄 수 있으므로 에이전트 설정을 그대로 쓰지 않고 이 발언 동안의 유효값으로
    # 들고 다닙니다.
    window: int = 0
    used: int = 0
    # 이터레이션마다 나온 본문을 모읍니다.
    #
    # 도구를 부르는 판의 텍스트("먼저 파일을 확인하겠습니다…", 도구 결과에 대한
    # 관측과 판단)도 엄연히 그 에이전트의 발언입니다. 화면에는 `on_chunk` 으로
    # 이미 흘러가 있고요. 그런데 예전에는 마지막 판(도구를 부르지 않은 판)의
    # content 만 돌려주었습니다. 그 값이 화면 카드를 통째로 덮어쓰고 DB 에도
    # 그대로 들어가므로, 도구를 많이 부른 긴 발언일수록 사람이 읽고 있던 글이
    # 발언이 끝나는 순간 사라졌습니다 (짧은 답변은 이터레이션이 한 번이라
    # 마지막 판 == 전체였고, 그래서 이 손실이 오래 눈에 띄지 않았습니다).
    segments: List[str] = field(default_factory=list)
    tool_logs: List[Dict[str, Any]] = field(default_factory=list)
    # 호출 표식이 본문으로 새어 나와 다시 부르게 한 횟수 (`MAX_LEAKED_TOOL_CALL_RETRIES`).
    leaked_retries: int = 0
    context_asked: bool = False
    announced_bands: Set[Any] = field(default_factory=set)
    # 현재 루프에서 도구가 반환한 미디어 파일 목록. 해당 라운드 종료 후 사용자 메시지로 주입됩니다 (`_flush_tool_media`).
    tool_media: List[Dict[str, Any]] = field(default_factory=list)
    # 실행 중인 쓰기 도구 호출의 사전 상태 (호출 ID → `write_probe.plan_write`). 중단 시 디스크 검증에 활용합니다.
    open_writes: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # 해당 발언이 마지막으로 작성한 파일의 SHA-256 해시 (절대 경로 → {path, sha256}). 세션 재개 시 사후 변경 여부를 판별합니다.
    known_files: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # 해당 발언이 읽은 외부 콘텐츠 출처 목록 (`policy.outside_source`). 메시지 이력에서 재계산하지 않고 별도로 보존합니다 —
    # 컨텍스트 한도에 맞춰 도구 결과가 절삭되더라도 읽은 내용은 이미 발언의 추론과 응답에 반영되어 있기 때문입니다.
    # 비어 있지 않으면 파일 삭제·코드 실행·네트워크 호출 시 사용자 승인을 요청합니다 (`policy.evaluate`, ADR-047).
    tainted_by: List[str] = field(default_factory=list)

    # --- 도구 목록에서 한 번 구해 두는 것
    memory_write: Optional[str] = field(init=False)
    memory_search: Optional[str] = field(init=False)
    # 도구 정의는 요청마다 나가는 입력이라 컨텍스트 예산에서 뺍니다 (`context_budget`).
    schema_tokens: int = field(init=False)

    def __post_init__(self) -> None:
        self._read_tools()

    def _read_tools(self) -> None:
        self.memory_write = memory_write_tool(self.tools)
        self.memory_search = memory_search_tool(self.tools)
        self.schema_tokens = tool_schema_tokens(self.agent.model, self.tools)

    def _refresh_shelf(self, loaded: Sequence[str]) -> None:
        """동적으로 로드된 도구 스키마를 다음 요청에 주입하고 세션 캐시에 보존합니다."""
        if not loaded or self.shelf is None:
            return
        self.tools = self.shelf.offered()
        self._read_tools()
        remember_loaded(self.session_id, self.agent.key, loaded)
        logger.info(
            f"{self.agent.name} loaded tool schemas ({', '.join(loaded)}): "
            f"tools={len(self.tools)}, schema≈{self.schema_tokens:,} tok"
        )

    def answer_load_tools(self, arguments: Any) -> Tuple[str, str]:
        """모델의 `tools__load_tools` 호출을 처리하여 요청된 도구 스키마들을 로드합니다."""
        output, status, loaded = load_tools_answer(self.shelf, arguments)
        self._refresh_shelf(loaded)
        llm_usage.note_tool_context(load_calls=1, loads=len(loaded))
        return output, status

    def note_direct_call(self, fn_name: str, output: str, status: str) -> str:
        """지연 로딩 목록에 있던 도구가 직접 호출된 경우 스키마를 즉시 로드하고 보정 안내를 추가합니다."""
        if self.shelf is None:
            return output
        loaded = self.shelf.load([fn_name])
        self._refresh_shelf(loaded)
        llm_usage.note_tool_context(loads=len(loaded))
        if loaded and status == "error":
            return f"{output}\n\n{CALLED_BEFORE_LOADING_NOTE}"
        return output

    def restore(self, saved: Dict[str, Any]) -> None:
        """끊긴 발언의 초안에서 진행 상태를 되살립니다. 상한은 줄이지 않습니다."""
        self.messages = [dict(m) for m in saved.get("messages") or self.messages]
        self.segments = list(saved.get("segments") or [])
        self.used = int(saved.get("used") or 0)
        self.limit = max(self.limit, int(saved.get("limit") or 0))
        self.window = int(saved.get("window") or self.window)
        self.tool_logs = [dict(log) for log in saved.get("tool_logs") or []]
        self.leaked_retries = int(saved.get("leaked_retries") or 0)
        self.context_asked = bool(saved.get("context_asked"))
        self.announced_bands = set(saved.get("announced_bands") or [])
        self.open_writes = {k: dict(v) for k, v in (saved.get("open_writes") or {}).items()}
        self.known_files = {k: dict(v) for k, v in (saved.get("known_files") or {}).items()}
        self.tainted_by = list(saved.get("tainted_by") or [])
        if self.shelf is not None:
            # 기억은 프로세스 안에만 있어 재시작하면 비어 있습니다. 불러온 도구는 초안이 압니다.
            self._refresh_shelf(self.shelf.load(saved.get("loaded_tools") or []))

    def snapshot(self) -> Dict[str, Any]:
        """이어 갈 수 있게 넘길 진행 상태 (형식 `SPEECH_STATE_VERSION`)."""
        return {
            "version": SPEECH_STATE_VERSION,
            "messages": self.messages,
            "segments": self.segments,
            "used": self.used,
            "limit": self.limit,
            "window": self.window,
            "tool_logs": self.tool_logs,
            "leaked_retries": self.leaked_retries,
            "context_asked": self.context_asked,
            "announced_bands": sorted(self.announced_bands, key=str),
            "turn_anchor": self.turn_anchor,
            "loaded_tools": self.shelf.loaded_names() if self.shelf is not None else [],
            "open_writes": self.open_writes,
            "known_files": self.known_files,
            "tainted_by": self.tainted_by,
        }

    def answer(self) -> Tuple[str, List[Dict[str, Any]]]:
        """지금까지의 발언 전체와 도구 기록."""
        return "\n\n".join(self.segments), self.tool_logs

    def over_budget(self) -> bool:
        """보낼 메시지가 이 발언의 컨텍스트 예산을 넘는지."""
        budget = context_budget(self.agent, self.window, self.tools)
        return budget > 0 and estimate_tokens(self.agent.model, self.messages) > budget


async def close_cut_speech(loop: ToolLoop, resume_state: Dict[str, Any]) -> str:
    """중단된 도구 호출의 결과를 채우고, 모델에게 전달할 세션 재개 안내문을 조립합니다.

    파일 쓰기 호출은 디스크에서 직접 검증한 결과를, 그 외 도구는 [결과 모름]을 채웁니다 (ADR-046). 커널 변수 상태는
    오케스트레이션 엔진이 전달한 복구 상태 안내문을 결합합니다 (`kernel_replay`).
    """
    checked, drifted = await asyncio.to_thread(write_probe.reconcile, loop.open_writes, loop.known_files)
    loop.open_writes = {}
    unknown = close_open_tool_calls(loop.messages, checked)
    notice = RESUMED_SPEECH_NOTICE
    if unknown:
        notice += f" 결과를 받지 못한 호출: {', '.join(unknown)}."
    if checked:
        notice += WRITES_CHECKED_NOTICE
    if drifted:
        notice += FILES_DRIFTED_NOTICE.format(paths=", ".join(f"`{path}`" for path in drifted))
    kernel_note = resume_state.get("kernel_note")
    if kernel_note:
        notice += f" {kernel_note}"
    return notice
