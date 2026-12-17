"""발언 카드 하나를 그립니다: 머리 줄(이름·배지·시각, 버튼), 지난 버전 띠, 본문·도구·사용량·코멘트, 끝 줄.

그린 위젯은 딕셔너리(`info`) 하나에 담아 돌려줍니다. 그 뒤의 고쳐 그리기는 `card_updates` 가, 어느 카드가
있는지의 장부는 `cards.CardTimeline` 이 맡습니다. 카드의 버튼이 하는 일은 `CardHooks` 로 받습니다 — 이 모듈은
타임라인을 모릅니다.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from nicegui import ui

from app.orchestration.speaking.speech_comments import commentable
from app.orchestration.state import FALLBACK_BADGE
from app.orchestration.turns import in_main_record, sub_debate_label
from app.ui.clipboard import copy_to_clipboard
from app.ui.components.chat_feed.card_updates import apply_clamp, set_fallback, show_version_label
from app.ui.components.chat_feed.common import (
    CLAMP_LINES,
    FEED_MARKDOWN_EXTRAS,
    SPEECH_ATTRIBUTE,
    card_class_string,
    card_time_text,
    is_agent_speech,
    speech_versions,
)
from app.ui.math_markdown import MathMarkdown

CardAction = Callable[[Dict[str, Any]], Any]


@dataclass
class CardHooks:
    """카드가 그려질 때와 버튼이 눌릴 때 타임라인에 묻거나 맡기는 것들."""

    # 발언자 카드의 색·아이콘 (`CardTimeline.style_for`).
    style_for: Callable[[str], Dict[str, Any]]
    # 그래프 토론 발언의 노드 배지. 기록 순서대로 불려야 방문 횟수가 맞습니다 (`NodeBadges.observe`).
    node_badge: Callable[[Dict[str, Any]], str]
    # 이 발언을 다시 실행할 수 있는가 (콜백이 있고 다시 실행할 수 있는 발언).
    can_retry: Callable[[Dict[str, Any]], bool]
    # 도구 기록 하나와 그 주인 (발언자 키, 발언 ID, 순번)을 그립니다.
    render_tool: Callable[[Dict[str, Any], Any], None]
    # 인라인 코멘트 한 줄을 그립니다 (`CommentRows.render`).
    render_comment: Callable[[Dict[str, Any]], None]
    # 본문 마크다운이 그려진 뒤 (스크롤 따라가기).
    on_markdown_rendered: Callable[[], Any]
    # 카드 버튼들.
    toggle: CardAction
    collapse_from_footer: CardAction
    step_version: Callable[[Dict[str, Any], int], Any]
    retry: CardAction
    restore: CardAction
    open_turn_changes: CardAction
    fork_turn: CardAction
    draft_skill: CardAction
    # 해당 발언자의 발언만 모아 보는 창 (발언자 키). 없으면 버튼을 두지 않습니다.
    on_focus_agent: Optional[Callable[[str], Any]] = None
    # 카드에 `S14` 칩을 달고 본문의 `[S14]`·`[I-3]` 을 링크로 그릴지 (ADR-052).
    link_citations: bool = False
    # 다 쓴 발언을 세 줄로 접을지.
    collapse_finished: bool = True


def render_speech_card(msg: Dict[str, Any], hooks: CardHooks, streaming: bool = False) -> Dict[str, Any]:
    """발언 카드 하나. 스트리밍 중이든 확정된 것이든 같은 모양입니다.

    `streaming=True` 면 펼친 채로 둡니다. 생성되는 글을 지켜보는 것이 이 화면의
    핵심인데, 쓰이는 도중에 접어 버리면 세 줄만 계속 갈아 끼우는 꼴이 됩니다.
    """
    sender_key = msg.get("sender_key", "agent")
    msg_type = msg.get("msg_type", "agent")
    content = msg.get("content", "")
    tool_calls = msg.get("tool_calls", [])
    style = hooks.style_for(sender_key)

    # 버튼 핸들러가 이 딕셔너리를 통해 카드 상태를 봅니다. 그리는 동안 위젯을 하나씩
    # 채우지만, 핸들러는 클릭될 때 읽으므로 아직 비어 있어도 됩니다.
    info: Dict[str, Any] = {}

    card = ui.card().classes(card_class_string(msg_type, sender_key))
    # 색을 직접 정한 에이전트는 말풍선 테두리도 그 색으로 칠합니다. 실패
    # 안내(붉은 테두리)만은 덮지 않습니다 — 그 색이 곧 내용이기 때문입니다.
    if style.get("custom") and msg_type != "error":
        card.style(f"border-color: {style['badge_color']}")
    # 서브 토론 안의 발언은 한 칸 들여 그립니다. 본 토론에서 갈라져 나왔다는 것이 눈에 보여야 합니다.
    if not in_main_record(msg):
        card.style("width: calc(100% - 2rem); margin-left: 2rem")

    with card:
        with ui.row().classes("w-full items-center justify-between mb-1.5 no-wrap"):
            _card_identity(info, msg, style)
            # 기록 순서대로 불려야 방문 횟수가 맞습니다 — 카드는 늘 그 순서로 그려집니다.
            versions = _card_actions(info, msg, hooks.node_badge(msg), streaming, hooks)
        _card_version_banner(info, hooks)
        _card_body(info, msg, content, tool_calls, hooks)
        _card_footer(info, hooks)

    info.update({
        # 펼쳐 둔 카드를 세려면 카드마다 이름표가 있어야 합니다.
        "id": msg.get("id", ""),
        "card": card,
        "content": content,
        "tools_drawn": len(tool_calls),
        "started_at": msg.get("started_at"),
        "msg_type": msg_type,
        "sender_key": sender_key,
        "commentable": commentable(msg),
        "collapsed": False,
    })
    # 문장을 드래그해 코멘트를 달 수 있는 카드 (`speech_actions.SPEECH_COMMENT_JS`).
    if info["id"] and info["commentable"]:
        card.props(f'{SPEECH_ATTRIBUTE}="{info["id"]}"')
    if versions:
        info["versions"] = versions
        info["view_n"] = next(int(v["n"]) for v in versions if v.get("live"))
        show_version_label(info)
    set_fallback(info, msg.get("llm_meta"))
    apply_clamp(info, collapsed=hooks.collapse_finished and not streaming)
    return info


def copy_card(info: Dict[str, Any]) -> None:
    """이 발언을 클립보드에 넣습니다.

    화면에 그려진 결과가 아니라 마크다운 원문입니다. 이 글을 다시 쓸 곳은
    대부분 마크다운을 읽는 곳이고, 접혀 있어도 전문이 그대로 갑니다.
    """
    text = info.get("content", "")
    if not text.strip():
        ui.notify("복사할 내용이 없습니다.", type="warning", position="bottom-right")
        return
    copy_to_clipboard(text)
    ui.notify("클립보드에 복사하였습니다.", type="positive", position="bottom-right")


def _card_identity(info: Dict[str, Any], msg: Dict[str, Any], style: Dict[str, Any]) -> None:
    """머리 줄 왼쪽 — 아바타, 이름, 역할·실패·대체 모델 뱃지, 발언 시각."""
    sender_name = msg.get("sender_name", "Agent")
    sender_role = msg.get("sender_role", "")
    with ui.row().classes("items-center gap-2 min-w-0"):
        ui.avatar(style["avatar"], color=style["color"], text_color="white", size="sm")
        with ui.column().classes("gap-0"):
            with ui.row().classes("items-center gap-2"):
                ui.label(sender_name).classes("text-sm font-bold text-slate-100")
                if sender_role:
                    ui.badge(sender_role, color=style["color"]).props("dense text-[12px]")
                info["failed_badge"] = ui.badge("응답 없음", color="red-9").props("dense text-[12px]")
                info["failed_badge"].set_visibility(msg.get("msg_type", "agent") == "error")
                # 이 에이전트의 모델이 아니라 전역 기본 모델이 대신 답한 발언 (ADR-030).
                # 숨겨 둔 채로 만들어 두고, 스트리밍 중에 전환되면 그때 보입니다.
                info["fallback_badge"] = ui.badge(FALLBACK_BADGE, color="amber-9").props(
                    "dense text-[12px]"
                )
                with info["fallback_badge"]:
                    info["fallback_tip"] = ui.tooltip("")
            # 발언 시작·종료 시각. 이름 밑에 작게 둡니다 — 오른쪽 버튼 줄에
            # 넣으면 좁은 화면에서 라운드 배지와 버튼을 밀어냅니다.
            time_text, time_full = card_time_text(msg)
            time_label = ui.label(time_text).classes(
                "text-[12px] font-mono text-slate-400 leading-tight"
            )
            with time_label:
                info["time_tip"] = ui.tooltip(time_full)
            time_label.set_visibility(bool(time_text))
            info["time_label"] = time_label


def _card_actions(
    info: Dict[str, Any], msg: Dict[str, Any], node_badge: str, streaming: bool, hooks: CardHooks,
) -> List[Dict[str, Any]]:
    """머리 줄 오른쪽 — 모아 보기, 노드·서브 토론·라운드·발언 번호 뱃지, 결론 카드 버튼, 버전 넘기기,
    다시 실행, 복사, 펼치기. 이 발언의 지난 버전 목록을 돌려줍니다."""
    sender_key = msg.get("sender_key", "agent")
    sender_name = msg.get("sender_name", "Agent")
    msg_type = msg.get("msg_type", "agent")
    round_num = msg.get("round_number", 0)
    side_label = sub_debate_label(msg)
    with ui.row().classes("items-center gap-1 no-wrap flex-shrink-0"):
        if hooks.on_focus_agent is not None and is_agent_speech(msg_type, sender_key):
            ui.button(
                icon="open_in_new", on_click=lambda k=sender_key: hooks.on_focus_agent(k),
            ).props("flat dense round size=11px color=slate-5").tooltip(
                f"{sender_name}의 발언만 새 창에 모아 봅니다 (진행 중이면 실시간으로 표시됩니다)"
            )
        if node_badge:
            ui.badge(node_badge, color="teal-10").props("dense text-[12px]").classes(
                "text-teal-100"
            ).tooltip("그래프 토론에서 해당 발언을 생성한 노드입니다.")
        if side_label:
            ui.badge(side_label, color="indigo-10").props("dense text-[12px]").classes(
                "text-indigo-100"
            ).tooltip(
                "전문가 두 명이 쟁점 하나를 따로 다룬 기록입니다. 다른 전문가에게는 결론만 전달됩니다."
            )
        _turn_action_buttons(info, hooks)
        # 서브 토론은 라운드(단계) 사이에 있어 번호를 붙이지 않습니다. 자리가 곧 그 경계입니다.
        if round_num > 0 and not side_label:
            # 그래프 토론의 라운드는 단계입니다 (상태 줄의 "N단계" 와 같은 수).
            round_word = "Step" if msg.get("graph_node_id") else "Round"
            ui.badge(f"{round_word} {round_num}", color="slate-700").props("dense text-[12px]")
        # 발언 번호 (ADR-052). 다른 발언이 본문에서 `[S14]`로 이 발언을 가리킵니다.
        if hooks.link_citations and msg.get("speech_no"):
            ui.badge(f"S{msg['speech_no']}", color="blue-grey-9").props(
                "dense text-[12px]"
            ).classes("font-mono text-slate-200").tooltip(
                f"발언 번호 — 다른 발언에서 [S{msg['speech_no']}]로 이 발언을 인용할 수 있습니다"
            )
        # 다시 실행한 발언의 버전 넘기기 (`card_updates.step_version`). 지난 버전이 있을 때만 보입니다.
        versions = speech_versions(msg)
        with ui.row().classes("items-center gap-0 no-wrap") as version_box:
            ui.button(
                icon="chevron_left", on_click=lambda: hooks.step_version(info, -1),
            ).props("flat dense round size=10px color=slate-4")
            info["version_label"] = ui.label("").classes("text-[12px] font-mono text-slate-300 px-0.5")
            ui.button(
                icon="chevron_right", on_click=lambda: hooks.step_version(info, 1),
            ).props("flat dense round size=10px color=slate-4")
        version_box.set_visibility(bool(versions))
        info["version_box"] = version_box
        # 이 발언만 다시 실행합니다 (전문가 발언에만, ADR-036).
        retry_btn = ui.button(
            icon="replay", on_click=lambda: hooks.retry(info),
        ).props("flat dense round size=12px color=indigo-3")
        retry_btn.tooltip("이 발언만 다시 실행합니다 — 모델과 지침을 바꿀 수 있고, 다른 발언은 그대로 둡니다.")
        retry_btn.set_visibility(hooks.can_retry(msg) and not streaming)
        info["retry_btn"] = retry_btn
        ui.button(
            icon="content_copy", on_click=lambda: copy_card(info)
        ).props("flat dense round size=12px color=slate-4").tooltip(
            "해당 발언을 클립보드에 복사합니다."
        )
        info["expand_btn"] = ui.button(
            icon="unfold_more", on_click=lambda: hooks.toggle(info)
        ).props("flat dense round size=12px color=slate-4")
        # 툴팁은 여기서 한 번만 만들고 이후에는 문구만 갈아 끼웁니다.
        # 접힘 상태가 바뀔 때마다 `tooltip()` 을 부르면 그때의 슬롯에
        # 새 q-tooltip 이 쌓입니다.
        with info["expand_btn"]:
            info["expand_tip"] = ui.tooltip("")
    return versions


def _turn_action_buttons(info: Dict[str, Any], hooks: CardHooks) -> None:
    """결론 카드에만 보이는 버튼 셋 — 바꾼 파일, 분기, 스킬로 저장. `card_updates.show_turn_actions` 가 보이게 합니다."""
    # 이 턴이 작업 공간에서 바꾼 파일.
    changes_btn = ui.button(
        icon="folder_open", on_click=lambda: hooks.open_turn_changes(info),
    ).props("flat dense no-caps size=12px color=teal-4")
    with changes_btn:
        info["changes_tip"] = ui.tooltip("")
    changes_btn.set_visibility(False)
    info["changes_btn"] = changes_btn
    # 이 턴까지로 갈라 다른 전략·참여자로 다시 돌려 봅니다.
    fork_btn = ui.button(
        icon="call_split", on_click=lambda: hooks.fork_turn(info),
    ).props("flat dense round size=12px color=amber-4")
    fork_btn.tooltip("현재 턴까지의 상태를 새 세션으로 분기(Fork)합니다 — 전략, 참여자, 모델을 변경하여 재실행 및 비교 가능")
    fork_btn.set_visibility(False)
    info["fork_btn"] = fork_btn
    # 이 턴에서 정한 규칙을 스킬로 저장합니다.
    skill_btn = ui.button(
        icon="auto_stories", on_click=lambda: hooks.draft_skill(info),
    ).props("flat dense round size=12px color=teal-4")
    skill_btn.tooltip("이 턴에서 도출된 결론을 스킬로 저장합니다 — 초안을 검토·수정한 후 비활성화 상태로 저장")
    skill_btn.set_visibility(False)
    info["skill_btn"] = skill_btn


def _card_version_banner(info: Dict[str, Any], hooks: CardHooks) -> None:
    """지난 버전을 보고 있을 때 어느 버전인지 적고 되돌릴 길을 둡니다."""
    with ui.row().classes(
        "w-full items-center gap-2 px-2 py-1 mb-1 rounded bg-indigo-950/60 border border-indigo-800/70 no-wrap"
    ) as version_banner:
        info["version_text"] = ui.label("").classes("text-xs text-indigo-100 min-w-0 flex-grow")
        info["restore_btn"] = ui.button(
            "이 버전으로 되돌리기", icon="restore", on_click=lambda: hooks.restore(info),
        ).props("flat dense no-caps size=12px color=indigo-2").classes("flex-shrink-0")
    version_banner.set_visibility(False)
    info["version_banner"] = version_banner


def _card_body(
    info: Dict[str, Any], msg: Dict[str, Any], content: str, tool_calls: List[Dict[str, Any]], hooks: CardHooks,
) -> None:
    """본문, 도구 아코디언, 턴 사용량 자리, 인라인 코멘트."""
    body = ui.column().classes(
        "w-full prose prose-invert max-w-none text-sm text-slate-200"
    )
    with body:
        # 수식(`$…$`, `\(…\)` 등)은 MathML 로 그립니다 (`app/ui/math_markdown.py`).
        md = MathMarkdown(content, extras=FEED_MARKDOWN_EXTRAS, link_refs=hooks.link_citations)
        md.on_rendered = hooks.on_markdown_rendered
    info["body"], info["markdown"] = body, md

    tool_container = ui.column().classes("w-full mt-2 gap-1")
    if tool_calls:
        sender_key = msg.get("sender_key", "agent")
        with tool_container:
            for n, tc in enumerate(tool_calls):
                hooks.render_tool(tc, (sender_key, msg.get("id") or "", n))
    info["tool_container"] = tool_container

    # 해당 턴의 토큰·소요 시간 분석 패널 컨테이너 (결론 카드에만 표시되며, `CardTimeline.set_turn_actions`에서 렌더링).
    # 접힌 카드에서도 요약 정보가 표시됩니다.
    usage_box = ui.column().classes("w-full mt-2 gap-0")
    usage_box.set_visibility(False)
    info["usage_box"] = usage_box

    # 이 발언에 달린 인라인 코멘트 (ADR-036). 접힌 카드에서도 보입니다 — 전달을 기다리는 말이 있다는 표시입니다.
    comment_box = ui.column().classes("w-full mt-1 gap-1")
    for comment in msg.get("comments") or []:
        with comment_box:
            hooks.render_comment(comment)
    comment_box.set_visibility(bool(msg.get("comments")))
    info["comment_box"] = comment_box


def _card_footer(info: Dict[str, Any], hooks: CardHooks) -> None:
    """펼친 긴 카드의 끝에도 복사·접기를 둡니다."""
    # 다 읽은 자리는 카드의 끝인데 버튼이 머리에만 있어, 접거나 복사하려면 긴 글을 다시
    # 거슬러 올라가야 했습니다. 보이는 때는 `card_updates.apply_clamp` 가 정합니다 — 접을 수 있는 카드가 펼쳐져 있을 때만.
    footer = ui.row().classes("w-full justify-end items-center gap-1 mt-1 no-wrap")
    with footer:
        ui.button(
            icon="content_copy", on_click=lambda: copy_card(info)
        ).props("flat dense round size=12px color=slate-4").tooltip(
            "해당 발언을 클립보드에 복사합니다."
        )
        ui.button(
            icon="unfold_less", on_click=lambda: hooks.collapse_from_footer(info)
        ).props("flat dense round size=12px color=slate-4").tooltip(f"{CLAMP_LINES}줄만 보기")
    info["footer"] = footer
