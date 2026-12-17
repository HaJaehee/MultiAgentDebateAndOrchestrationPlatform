"""토론 피드의 상수와 순수 함수 (카드 시각 표기, 접기 기준, 승인 카드 모양, 다시 불러온 도구 출력 자르기)."""

import logging
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple

from app.agents.llm.usage import Usage, format_tokens, usage_line
from app.common.events import Event, EventType
from app.orchestration import turns
from app.orchestration.speaking.speech_retry import live_number
from app.common.timestamps import format_duration, speech_time_text, speech_timing, to_local


logger = logging.getLogger(__name__)

# @언급 후보를 제공하는 콜백. 입력된 문자열을 받아 [{kind, label, detail, insert}] 목록을 반환합니다.
MentionProvider = Callable[[str], Coroutine[None, None, List[Dict[str, str]]]]
# 업로드한 파일을 작업 공간에 저장하는 콜백. (파일 이름, 내용) → 작업 공간 기준 경로.
UploadHandler = Callable[[str, bytes], Coroutine[None, None, str]]
# 도구 승인 카드의 응답을 처리하는 콜백. (요청 ID, 결정, 허용 범위, 거부 사유) → 수락 여부.
ToolApprovalHandler = Callable[[str, str, List[str], str], Coroutine[None, None, bool]]
# 계획 승인 카드의 응답을 처리하는 콜백 (ADR-028).
# (요청 ID, 결정, 전문가별 태스크, 계획 전체 의견, 태스크별 의견) → 수락 여부.
PlanApprovalHandler = Callable[
    [str, str, List[Dict[str, Any]], str, Dict[str, str]], Coroutine[None, None, bool]
]

def apply_speech_event(target: Any, event: Event) -> bool:
    """발언 카드가 바뀌는 이벤트 — 스트리밍 시작과 조각, 폴백 배지, 끝난 발언. 처리했으면 True.

    `target` 은 `CardTimeline` 이나 `ChatFeed` 입니다 (같은 이름의 메서드를 가집니다). 화면마다 같은 일을
    하던 곳을 하나로 모았습니다. 도구 실행 카드(`TOOL_EXECUTED`)는 화면마다 다르게 다룹니다.
    """
    etype = event.get("type")
    if etype == EventType.MESSAGE_STREAM_START:
        target.start_streaming_message(event.get("message") or {})
    elif etype == EventType.MESSAGE_STREAM_CHUNK:
        target.append_stream_chunk(event.get("message_id", ""), event.get("delta", ""))
    elif etype == EventType.LLM_FALLBACK:
        target.mark_fallback(event.get("message_id", ""), event.get("llm_meta"))
    elif etype == EventType.MESSAGE_ADDED:
        target.append_message(event.get("message") or {})
    else:
        return False
    return True


# 스트리밍 중인 카드를 다시 그리는 간격(초).
#
# 예전에는 청크가 올 때마다 카드 **전체 내용**으로 `set_content()`를 호출했습니다.
# NiceGUI는 그때마다 서버의 이벤트 루프 위에서 마크다운 전체를 HTML로 다시 변환하고
# (코드 블록이면 하이라이팅까지), 전체 HTML을 브라우저로 다시 보냅니다. 스크롤도
# 청크마다 별도 메시지로 나갔습니다. 20,000자 보고서 한 편이면 전체 변환 6,667번에
# 서버 CPU 82초였고, 뒤로 갈수록 이벤트 루프의 절반 이상을 점유했습니다.
#
# 그러면 서버와 브라우저가 둘 다 바빠 웹소켓이 끊기고, NiceGUI는 다시 연결될 때 이미
# 지운 화면이거나(3초 초과) 끊긴 사이 보낸 메시지가 1,000건을 넘으면 **페이지를
# 새로고침**합니다. 0.25초마다 한 번이면 변환은 10분의 1로 줄고 서식은 그대로 유지됩니다.
STREAM_RENDER_INTERVAL = 0.25


# DB에서 다시 그릴 때 도구 출력의 상한(글자).
#
# 파일 읽기나 샌드박스 실행 결과는 수십 KB가 되기도 합니다. 지난 대화를 다시
# 열면 그 세션의 모든 도구 출력이 한꺼번에 들어오는데, 아코디언이 접혀 있어도
# 내용은 DOM에 그대로 만들어집니다. 화면에서는 앞부분만 보여주고, 전문은 세션
# 저장 파일에 남깁니다 (저장은 DB에서 직접 읽습니다).
MAX_RELOADED_TOOL_OUTPUT = 4000


def clip_reloaded_output(text: str, limit: int = MAX_RELOADED_TOOL_OUTPUT) -> str:
    """긴 도구 출력을 화면용으로 자릅니다. 자른 사실과 전문의 위치를 함께 알립니다."""
    body = text or ""
    if len(body) <= limit:
        return body
    hidden = len(body) - limit
    return (
        f"{body[:limit]}\n\n"
        f"… {hidden:,}자 생략 — 전문은 세션 저장(💾) 파일에 있습니다."
    )


# 인용 링크 이벤트 핸들러 (ADR-052). 발언 카드 본문의 `[S14]`, `[I-3]` 표기는 `#mado-ref-…` 앵커 링크로 렌더링됩니다 (`math_markdown.link_refs`).
# 클릭 시 브라우저 기본 해시 이동(URL '#' 변경 및 급격한 스크롤 점프)을 차단하고 커스텀 이벤트를 서버로 전송합니다. 화면 이동은 서버의 `reveal` 로직으로 단일화되어 일관되게 처리됩니다.
# 카드가 동적으로 재렌더링되더라도 이벤트가 유실되지 않도록 전역 document 레벨에 단일 리스너를 등록합니다 (`speech_actions.SPEECH_COMMENT_JS`와 동일한 방식).
CITATION_EVENT = "mado_cite"
CITATION_JS = """
(function () {
    if (window.MadoCitations) return;
    window.MadoCitations = true;
    var PREFIX = '#mado-ref-';
    document.addEventListener('click', function (e) {
        var link = e.target && e.target.closest ? e.target.closest('a[href^="' + PREFIX + '"]') : null;
        if (!link) return;
        e.preventDefault();
        emitEvent('""" + CITATION_EVENT + """', { ref: link.getAttribute('href').slice(PREFIX.length) });
    }, true);
})();
"""

# 입력창 플레이스홀더. 토론 실행 중에는 동일 입력 필드가 "새 요청"이 아닌 "개입"으로
# 동작하므로, 현재 입력 모드를 명확히 고지합니다. props로 전달되므로
# 큰따옴표는 사용하지 않습니다.
IDLE_PLACEHOLDER = "멀티 에이전트에게 토론 및 설계를 요청할 목표나 질문을 입력하십시오... (Shift+Enter 줄바꿈)"
INTERJECT_PLACEHOLDER = "토론 진행 중 — 지금 전송하시면 다음 발언 순서에 개입 메시지로 전달됩니다 (Shift+Enter 줄바꿈)"

# 문장을 드래그해 코멘트를 달 수 있는 발언 카드에 붙이는 속성 (값은 발언 id, `speech_actions.SPEECH_COMMENT_JS`).
SPEECH_ATTRIBUTE = "data-mado-speech"

# 입력칸에서 무엇이 '보내기' 인가.
#
# `.exact`는 Ctrl·Shift·Alt·Meta가 하나라도 눌려 있으면 핸들러를 아예 건너뜁니다.
# 그래서 Shift+Enter는 여기 걸리지 않고 브라우저의 기본 동작(줄바꿈)으로 갑니다 —
# 입력칸이 autogrow라 실제로 여러 줄을 쓸 수 있는데, 예전에는 `keydown.enter`가
# 조합 키를 가리지 않아 줄을 바꾸려 할 때마다 요청을 보내 버렸습니다.
#
# `.prevent`는 그 다음에 옵니다. 순서가 중요합니다: Vue는 적힌 순서대로
# 수식어를 적용하므로 `.prevent.exact`로 쓰면 Shift+Enter에서도 기본 동작이
# 막혀 줄바꿈이 사라집니다.
SUBMIT_KEY_EVENT = "keydown.enter.exact.prevent"


# 발언 카드와 계획 승인 카드의 마크다운 확장.
#
# NiceGUI 기본값(`fenced-code-blocks`, `tables`)만 쓰면 빈 줄 없는 줄바꿈이 같은 문단 안에
# 남아 화면에서 공백이 됩니다. 사용자가 Shift+Enter로 나눈 줄이 한 줄로 붙고, 오케스트레이터
# 계획의 `**1. 이름**` 바로 다음 줄 `- 지시`는 목록이 되지 못하고 제목 줄에 붙었습니다.
# `break-on-newline`은 그 줄바꿈을 `<br>`로, `cuddled-lists`는 글 줄 바로 아래 목록을
# 목록으로 그립니다. 표·코드 블록·번호 목록·문단 나눔은 그대로이고, 원문(`content`)과 복사도
# 그대로입니다.
FEED_MARKDOWN_EXTRAS = ["fenced-code-blocks", "tables", "cuddled-lists", "break-on-newline"]


# 접힌 카드가 보여주는 줄 수. 값 자체는 theme.py의 `.chat-body-clamped`가
# 정하고, 여기서는 문구에만 씁니다.
CLAMP_LINES = 3

# 펼치기 버튼을 달지 정하는 어림. 카드 폭에서 text-sm 한 줄이 대략 60~70자이므로
# 세 줄이면 200자쯤 됩니다. 실제 줄 수는 그려 봐야 알 수 있지만, 그걸 재려고 매
# 카드마다 브라우저에 물어보는 것보다 이 어림이 낫습니다. 짧은 글에 버튼이 하나
# 더 붙는 것이 최악이고, 그건 눈에 거슬리는 정도입니다.
CLAMP_MIN_CHARS = 200
CLAMP_MIN_NEWLINES = 3

# 맨 아래로 보낼 때 쓰는 픽셀 값. 실제 높이보다 크기만 하면 되고, 브라우저가
# 알아서 바닥으로 잘라 줍니다.
#
# `percent=1.0`을 쓰면 안 됩니다. Quasar는 퍼센트를 **자기가 캐시해 둔** 내용
# 높이로 환산하는데, 스트리밍으로 방금 늘어난 만큼은 아직 그 값에 반영되지
# 않아 늘 한 발 뒤에 섭니다 (측정해 보면 카드 하나 높이만큼, 200px 넘게).
SCROLL_TO_BOTTOM_PX = 10_000_000

# '발언 모아 보기' 버튼. 로스터 머리줄과 피드 상태 막대에 같은 모양으로 놓입니다.
FOCUS_BUTTON_LABEL = "발언 모아 보기"
FOCUS_BUTTON_ICON = "record_voice_over"
FOCUS_BUTTON_TOOLTIP = "선택한 에이전트의 발언만 새 브라우저 창에 모아 봅니다 (진행 중이면 실시간으로 표시됩니다)"
# '파일 변경 내역' 버튼. 위와 같이 두 곳에 놓입니다.
CHANGES_BUTTON_LABEL = "파일 변경 내역"
CHANGES_BUTTON_ICON = "difference"
CHANGES_BUTTON_TOOLTIP = (
    "에이전트가 쓰기 도구로 수정한 파일의 변경 내역을 호출별로 새 브라우저 창에서 확인합니다 (진행 중이면 실시간으로 따라갑니다)"
)


# ---------------------------------------------------------------- 라운드 묶음 (전문가 화면, docs/feature_ui_upgrade.md P3)

# 라운드 묶음에서 제외할 메시지 유형 집합. 턴 시작 및 종료 이벤트(사용자 요청, 계획 제안, 계획 승인, 그래프 설계, 최종 결론)와 턴 외부 작업(장부 직접 수정, 일반 안내 등)입니다.
# 사용자 요청과 최종 결론 카드가 항상 외부에 노출되어야 모든 묶음이 접힌 상태에서도 전체 흐름의 목표와 결과를 한눈에 파악할 수 있습니다.
UNGROUPED_KINDS = frozenset({
    turns.KIND_OPENING, turns.KIND_PLAN, turns.KIND_APPROVAL, turns.KIND_PLAN_REVISION, turns.KIND_GRAPH_DRAFT,
    turns.KIND_SYNTHESIS, turns.KIND_LEDGER_EDIT, turns.KIND_NOTE, turns.KIND_KERNEL_REPLAY,
})
# 독립적인 묶음을 생성하지 않고, 이미 열려 있는 기존 묶음에만 편입되는 메시지 유형입니다. 종합 단계 이후로 연기된 사용자 개입이 빈 묶음을 생성하는 문제를 방지합니다.
JOIN_ONLY_KINDS = frozenset({turns.KIND_INTERJECTION})
# 묶음 헤더의 '발언 n' 카운트에 포함할 메시지 유형 집합.
GROUP_SPEECH_KINDS = frozenset({
    turns.KIND_SPEECH, turns.KIND_MERGE, turns.KIND_SUBDEBATE_SPEECH, turns.KIND_SUBDEBATE_CONCLUSION,
})
# 묶음 헤더에 직접 표시할 최대 쟁점 식별자 개수 (초과 시 '외 n' 표기).
GROUP_HEADER_ISSUES = 3


def round_group_key(msg: Dict[str, Any]) -> Optional[Tuple[str, int]]:
    """해당 메시지가 속할 라운드 묶음 식별 키 (턴 ID, 라운드 번호)를 반환합니다. 묶음 대상이 아닌 경우 None을 반환합니다.

    라운드 0이거나 턴 ID가 누락된 레거시 기록도 묶음에서 제외합니다.
    """
    turn_id = msg.get("turn_id")
    round_number = int(msg.get("round_number") or 0)
    if not turn_id or round_number <= 0:
        return None
    if turns.kind_of(msg) in UNGROUPED_KINDS:
        return None
    return turn_id, round_number


def counts_as_speech(msg: Dict[str, Any]) -> bool:
    """묶음 헤더의 발언 카운트에 포함되는지 여부를 판별합니다. 실패한 오류 메시지는 집계에서 제외합니다."""
    if msg.get("msg_type") == "error":
        return False
    kind = turns.kind_of(msg)
    if kind is None:
        return msg.get("sender_key") not in ("user", "system") and msg.get("msg_type") in ("agent", "orchestrator")
    return kind in GROUP_SPEECH_KINDS


def _issue_list(numbers: List[int]) -> str:
    shown = ", ".join(f"I-{n}" for n in numbers[:GROUP_HEADER_ISSUES])
    rest = len(numbers) - GROUP_HEADER_ISSUES
    return shown + (f" 외 {rest}" if rest > 0 else "")


def round_group_header(
    word: str, number: int, speeches: int, tools: int, delta: Optional[Dict[str, Any]] = None,
) -> str:
    """라운드 묶음 헤더 텍스트를 생성합니다. (예: `Round 2 · 발언 3 · 결정 +1 · 닫힘 I-3 · 새 I-5 · 도구 4회`).

    `delta`는 `ledger_history.round_deltas`의 라운드별 상태 변화량 딕셔너리입니다. 마지막 라운드의 경우 최종 종합 개정까지 반영되어 표기됩니다.
    """
    parts = [f"{word} {number}", f"발언 {speeches}"]
    if delta:
        if delta.get("decided"):
            parts.append(f"결정 {int(delta['decided']):+d}")
        if delta.get("closed"):
            parts.append(f"닫힘 {_issue_list(list(delta['closed']))}")
        if delta.get("opened"):
            parts.append(f"새 {_issue_list(list(delta['opened']))}")
    if tools:
        parts.append(f"도구 {tools}회")
    text = " · ".join(parts)
    if delta and delta.get("final"):
        text += " (최종 합성 반영)"
    return text


# `reveal_js` 스크롤 애니메이션 대기 최대 프레임 수 (60fps 기준 약 0.75초). 타임아웃 시 현재 위치로 스크롤합니다.
REVEAL_MAX_FRAMES = 45


def reveal_js(element_id: int, block: str = "center") -> str:
    """대상 요소를 화면 중앙으로 부드럽게 스크롤하는 자바스크립트 코드를 생성합니다. 방금 펼쳐진 아코디언이 완전한 레이아웃 높이를 확보한 후 스크롤을 실행합니다.

    NiceGUI는 DOM 요소 갱신과 `run_javascript` 호출을 단일 웹소켓 프레임에 묶어 전송하므로, Vue가 가상 DOM을 실제 브라우저 DOM에 반영하기 전에 스크립트가 실행될 수 있습니다.
    또한 Quasar의 QExpansionItem은 애니메이션 종료 시까지 인라인 height 스타일을 유지하므로, 즉시 스크롤하면 잘못된 위치로 이동할 위험이 있습니다.
    따라서 대상 요소와 상위 아코디언 컨테이너의 크기 및 위치가 2프레임 연속 안정화될 때까지 대기한 후 정확하게 스크롤을 수행합니다 (최대 `REVEAL_MAX_FRAMES`).
    """
    return (
        "(() => { let last = '', still = 0, frames = 0;"
        " const held = (el) => { for (let n = el; n; n = n.parentElement) {"
        " if (n.classList && n.classList.contains('q-expansion-item')) {"
        " const c = n.querySelector(':scope > .q-expansion-item__container > .q-expansion-item__content');"
        " if (c && c.style.height) return true; } } return false; };"
        " const tick = () => {"
        f" const el = getHtmlElement({int(element_id)}); if (!el) return;"
        " const box = el.getBoundingClientRect(); const now = `${box.top}:${box.height}`;"
        " still = (now === last && !held(el)) ? still + 1 : 0; last = now;"
        f" if (still >= 2 || ++frames > {REVEAL_MAX_FRAMES})"
        f' el.scrollIntoView({{block: "{block}", behavior: "smooth"}});'
        " else requestAnimationFrame(tick); };"
        " requestAnimationFrame(tick); })()"
    )


def is_clampable(content: str) -> bool:
    """세 줄을 넘길 만한 글인지 (펼치기 버튼을 달지 결정)."""
    body = content or ""
    return len(body) > CLAMP_MIN_CHARS or body.count("\n") >= CLAMP_MIN_NEWLINES


# 결정 요청 줄의 종류별 모양. 도구 상한(앰버)과 컨텍스트 창(주황)은 다른
# 물음이므로, 문구를 읽기 전에 색으로 먼저 구분되어야 합니다.
DECISION_STYLES = {
    "tool_budget": {
        "timeout_label": "자동 마무리",
        "icon": "build_circle",
        "bar": "bg-amber-950/50 border-amber-700/70",
        "icon_color": "text-amber-300",
        "label": "text-amber-100",
        "countdown": "text-amber-300",
        "extend": "unelevated dense no-caps color=amber-7 text-color=grey-10 size=12px",
        "wrap_up": "flat dense no-caps color=amber-3 size=12px",
    },
    "context_window": {
        # 컨텍스트의 무응답은 마무리가 아닙니다 — 오래된 것부터 생략하고 계속
        # 진행합니다. 사용자 무응답 시에도 토론을 임의 종료하지 않고 기본 트리밍을 적용합니다.
        "timeout_label": "자동 생략",
        "icon": "compress",
        "bar": "bg-orange-950/50 border-orange-600/70",
        "icon_color": "text-orange-300",
        "label": "text-orange-100",
        "countdown": "text-orange-300",
        "extend": "unelevated dense no-caps color=orange-8 text-color=grey-10 size=12px",
        "wrap_up": "flat dense no-caps color=orange-3 size=12px",
    },
}

# 도구 실행 승인 카드. 한도 결정 요청(앰버/주황)과 구분하기 위해 스카이블루 색상을 적용합니다.
APPROVAL_CARD_CLASSES = (
    "w-full gap-1.5 px-3 py-2 rounded-lg text-xs border bg-sky-950/50 border-sky-700/70"
)
# 에이전트 사용자 질문 카드 (v1.5). 승인이 아닌 질의응답이므로 보라색 테마로 구분합니다.
QUESTION_CARD_CLASSES = (
    "w-full gap-1.5 px-3 py-2 rounded-lg text-xs border bg-violet-950/50 border-violet-600/70"
)
# 계획 승인 카드 (ADR-028). 도구 승인(하늘색) 및 한도 결정 요청(앰버/주황)과 구분하기 위해 녹색 계열을 적용합니다.
PLAN_CARD_CLASSES = (
    "w-full gap-2 px-3 py-2 rounded-lg text-xs border bg-emerald-950/40 border-emerald-700/70"
)
PLAN_TASK_CLASSES = "w-full gap-1 pl-2.5 relative"
# 전문가 섹션 왼쪽의 세로 막대. 섹션의 테두리가 아니라 따로 둔 칸이라, 아바타와 똑같은 방법으로
# 칠할 수 있습니다 (`background_paint`).
PLAN_TASK_BAR_CLASSES = "absolute left-0 top-0 bottom-0 w-0.5 rounded"
# 전문가 섹션 사이에 두는 빈 줄 하나 (카드 글씨 text-xs 의 한 줄 = 1rem). 붙어 있으면 어느 칸이
# 누구의 것인지 한눈에 갈리지 않습니다.
PLAN_TASK_GAP = "mt-4"
# 승인 · 거부처럼 답을 정하는 버튼의 글씨 크기 (계획 승인 카드와 도구 승인 카드). 카드 본문
# (text-xs)과 같은 12px 입니다. Quasar 의 `md`(14px)는 카드의 다른 글씨보다 두드러지게 컸습니다.
DECISION_BUTTON_SIZE = "size=12px"
# 권장안·대안을 고르는 라디오 버튼의 크기. 동그라미가 옆 글씨(text-xs, 12px)와 같은 크기가
# 되게 합니다. 라디오·체크박스·토글의 `size` 는 버튼과 뜻이 다릅니다 — 버튼은 글씨 크기이지만
# 이쪽은 바깥 칸의 크기이고, `dense` 일 때 동그라미는 그 절반입니다. 그래서 24px 입니다.
PLAN_RADIO_SIZE = "size=24px"
# 접어 둔 칸(완료 기준 · 의견)을 여는 버튼. 평평하면 글자처럼 보여 눌리는 것인 줄 모르므로,
# 그림자가 있는 기본 모양에 굵은 글씨로 둡니다.
PLAN_TOGGLE_PROPS = "dense no-caps size=12px color=blue-grey-9 text-color=grey-3"
# 칸 이름은 짧게 두고, 적으면 어떻게 되는지는 툴팁에 둡니다.
PLAN_TASK_HINT = "비워 두면 계획 본문을 따릅니다."
PLAN_DONE_WHEN_HINT = "작성하면 태스크 완료 여부를 기준에 맞추어 평가합니다."
PLAN_COMMENT_HINT = "작성하면 오케스트레이터가 계획을 다시 씁니다."


def toggled_visibility(visible: bool, value: Any) -> bool:
    """접는 버튼을 눌렀을 때 그 칸이 보일지. 글이 적힌 칸은 접지 않습니다.

    축소된 필드의 내용도 전송 페이로드에 포함됩니다. 입력한 내용이 화면에 보이지 않은 채 전달되면
    사용자가 전송 내용을 확인하기 어렵기 때문입니다.
    """
    if visible and str(value or "").strip():
        return True
    return not visible


def background_paint(color: str) -> Tuple[str, str]:
    """에이전트의 색으로 배경을 칠하는 (클래스, 인라인 스타일). 아바타가 칠해지는 것과 같은 규칙입니다.

    에이전트 테마 색상은 Quasar 컬러 키워드(`teal-8`) 또는 사용자 지정 CSS 컬러 코드(`#009688`)입니다. 키워드이면
    Quasar 배경 유틸리티 클래스를, CSS 컬러 코드이면 인라인 스타일을 적용합니다.
    """
    value = (color or "").strip()
    if not value:
        return "", ""
    if value.startswith("#") or "(" in value:
        return "", f"background-color: {value}"
    return f"bg-{value}", ""


# 위험 등급별 배지 색 (`app/mcp/policy.py` 의 RISK_LABELS 와 같은 키).
RISK_BADGE_COLORS = {
    "read": "blue-grey-7", "state": "blue-grey-7", "write": "amber-9", "exec": "amber-9",
    "outside": "deep-orange-8", "delete": "deep-orange-8", "exec_flagged": "red-8",
    "net": "red-8", "unknown": "red-8",
}
# 도구 기록 아코디언의 결과 배지 (`policy.tool_outcome`): (배지 색, 아이콘, 아이콘 색).
OUTCOME_STYLES = {
    "success": ("teal-8", "build", "text-slate-400"),
    "error": ("amber-9", "build", "text-amber-400"),
    "blocked": ("red-8", "gpp_bad", "text-red-400"),
}

BAR_CLASSES = "w-full items-center gap-2 px-3 py-2 rounded-lg text-xs flex-nowrap"
# 중단된 턴 복구 안내 배너 (ADR-024). 한도/승인 요청과 달리 토론 유휴 상태에서 노출되므로 보라색 계열로 구분합니다.
UNFINISHED_BAR_CLASSES = (
    "w-full items-center gap-2 px-3 py-2 rounded-lg text-xs border "
    "bg-violet-950/50 border-violet-700/70"
)
LABEL_CLASSES = "font-semibold min-w-0 flex-grow"
COUNTDOWN_CLASSES = "font-mono flex-shrink-0 whitespace-nowrap"


def _all_decision_classes(slot: str) -> str:
    """모든 종류가 쓰는 색 클래스. 다시 칠하기 전에 통째로 걷어냅니다."""
    return " ".join(style[slot] for style in DECISION_STYLES.values())


def unfinished_turn_text(info: Dict[str, Any]) -> str:
    """끊긴 턴 안내 줄의 문장. 무엇이 남았고 무엇을 고를 수 있는지."""
    if info.get("phase") == "approval":
        # 계획 승인을 기다리다 멈춘 턴 (ADR-028). 답이 없었든 서버가 내려갔든 오류가 아니고,
        # 아무것도 실행되지 않았습니다.
        head = (
            "계획 승인을 받지 못한 턴이 멈춰 있습니다 — '이어서 진행'을 누르면 같은 계획으로 "
            "승인 카드가 다시 열립니다"
        )
    elif info.get("status") == "failed":
        head = "이전 턴이 오류로 멈췄습니다"
        if info.get("error"):
            head += f" ({str(info['error']).splitlines()[0][:160]})"
    else:
        head = "서버가 다시 시작되어 이전 턴이 끝나지 못했습니다"
    parts = [head + "."]
    facts = []
    started = info.get("started_at")
    if started:
        try:
            facts.append(f"{to_local(started).strftime('%m-%d %H:%M')} 요청")
        except (TypeError, ValueError):
            pass
    facts.append(f"전문가 발언 {int(info.get('speeches') or 0)}개 기록됨")
    if info.get("orphan_tools"):
        facts.append(f"미완료 발언에서 실행된 도구 {int(info['orphan_tools'])}건")
    if info.get("resumable_speeches") and info.get("can_continue"):
        facts.append(f"도구 단위로 이어 갈 발언 {int(info['resumable_speeches'])}개")
    if info.get("replayable_cells") and info.get("can_continue"):
        facts.append(f"재실행 대상 코드 셀 {int(info['replayable_cells'])}개")
    parts.append(" · ".join(facts) + ".")
    parts.append("새 요청을 보내면 이 턴은 기록에 그대로 남고 더는 묻지 않습니다.")
    return " ".join(parts)


def card_time_text(msg: Dict[str, Any]) -> Tuple[str, str]:
    """발언 카드에 적을 시각 한 줄과 툴팁. 시각이 전혀 없으면 둘 다 빈 문자열.

    발언의 토큰 수(`llm_meta.usage`)가 측정된 경우 타임스탬프 줄에 토큰 합계를, 툴팁에 입력·출력·LLM 시간을 표시합니다
    (`card_usage_text`).

    카드는 한 대화 안에서 위아래로 이어 읽으므로 **시각만** 짧게 적고, 날짜까지
    붙은 전체 시각은 툴팁에 둡니다 (저장 문서와 같은 문구 — `speech_time_text`).
    시작과 끝의 날짜가 다르면 끝쪽에만 날짜를 붙입니다. 자정을 넘긴 발언에서
    `23:59:50 → 00:00:12`만 적으면 거꾸로 흐른 것처럼 보입니다.
    """
    label, full = _card_clock_text(msg)
    if not label:
        return "", ""
    short, detail = card_usage_text(msg)
    if short:
        label += f" · {short}"
    if detail:
        full = f"{full} · {detail}" if full else detail
    return label, full


def card_usage_text(msg: Dict[str, Any]) -> Tuple[str, str]:
    """카드의 사용량 요약: 타임스탬프용 간략 표기('토큰 13.4k') 및 상세 툴팁 문자열을 반환합니다."""
    meta = msg.get("llm_meta")
    usage = Usage.of(meta.get("usage")) if isinstance(meta, dict) else Usage()
    if usage.empty:
        return "", ""
    short = f"토큰 {format_tokens(usage.total_tokens)}" if usage.total_tokens else ""
    return short, usage_line(usage)


def _card_clock_text(msg: Dict[str, Any]) -> Tuple[str, str]:
    t = speech_timing(msg)
    started, finished = t["started"], t["finished"]
    if started is None and finished is None:
        return "", ""

    clock = "%H:%M:%S"
    if t["legacy"] or t["instant"]:
        at = started or finished
        return at.strftime(clock), at.strftime("%Y-%m-%d %H:%M:%S")
    if finished is None:
        # 스트리밍 중인 카드. 끝나면 `_finalize_streaming_message`가 고쳐 씁니다.
        return f"{started.strftime(clock)} 시작 · 진행 중", f"시작 {started.strftime('%Y-%m-%d %H:%M:%S')}"
    if started is None:
        return f"{finished.strftime(clock)} 종료", speech_time_text(msg)

    end = finished.strftime(clock if finished.date() == started.date() else "%m-%d " + clock)
    # 경과 시간은 종료 시각 **오른쪽에** 라벨과 함께 명시합니다. 숫자만 단독 표기할 경우
    # 소요 시간인지 잔여 시간인지 사용자가 혼동할 수 있습니다.
    label = f"{started.strftime(clock)} → {end} · 경과 {format_duration(t['seconds'])}"
    return label, speech_time_text(msg)


def speech_versions(msg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """다시 실행한 발언의 버전 전부 (번호 순). 다시 실행한 적 없으면 빈 목록 — 카드에 넘기는 칸을 달지 않습니다.

    지금 보이는 버전도 같은 모양으로 넣습니다. 번호는 지난 버전이 쓰지 않는 번호입니다 (`speech_retry.live_number`).
    """
    past = msg.get("revisions") or []
    if not past:
        return []
    live = {
        "n": live_number(past), "content": msg.get("content", ""), "msg_type": msg.get("msg_type", "agent"),
        "llm_meta": msg.get("llm_meta"), "started_at": msg.get("started_at"), "finished_at": msg.get("finished_at"),
        "tool_calls": msg.get("tool_calls") or [], "live": True,
    }
    return sorted([*past, live], key=lambda version: int(version.get("n") or 0))


def version_caption(version: Dict[str, Any], total: int) -> str:
    """버전 하나를 설명하는 한 줄 — 몇 번째인지, 어떤 모델과 지침으로 받았는지."""
    parts = [f"버전 {version.get('n')}/{total}"]
    if version.get("msg_type") == "error":
        parts.append("실패한 시도")
    if version.get("live"):
        parts.append("지금 버전")
    meta = version.get("llm_meta")
    retry = meta.get("retry") if isinstance(meta, dict) else None
    if isinstance(retry, dict):
        parts.append(f"모델 {retry.get('model')}")
        if retry.get("instruction"):
            parts.append(f"지침: {retry['instruction']}")
    elif not version.get("live") or int(version.get("n") or 0) == 1:
        parts.append("처음 발언")
    return " · ".join(parts)


def is_agent_speech(msg_type: str, sender_key: str) -> bool:
    """에이전트(오케스트레이터 포함)의 발언인지 판별합니다. 사용자 메시지와 시스템 안내는 제외합니다."""
    return msg_type in ("agent", "orchestrator", "error") and sender_key not in ("", "user")


def card_class_string(msg_type: str, sender_key: str) -> str:
    """발언 카드 컨테이너의 전체 CSS 클래스 문자열을 생성합니다. `mado-card` 클래스는 화면 밖 카드의 렌더링 연산을 최적화하는 CSS 규칙(`theme.py`)의 셀렉터입니다.

    카드가 라운드 묶음 아코디언 내부로 중첩되면서 타임라인의 직계 자식이 아니게 되었으므로, 계층 구조 대신 클래스 셀렉터로 스타일을 적용합니다.
    """
    return f"mado-card w-full p-3.5 rounded-xl border {_card_classes(msg_type, sender_key)} shadow-md"


def _card_classes(msg_type: str, sender_key: str) -> str:
    """말풍선 배경. 실패 안내는 발언과 확실히 구분되어야 합니다."""
    if msg_type == "error":
        return "bg-rose-950/40 border-rose-700/70"
    if msg_type == "user" or sender_key == "user":
        return "bg-blue-950/40 border-blue-800/60"
    if msg_type == "orchestrator" or sender_key == "orchestrator":
        return "bg-indigo-950/50 border-indigo-500/70"
    return "bg-slate-900/90 border-slate-800"


