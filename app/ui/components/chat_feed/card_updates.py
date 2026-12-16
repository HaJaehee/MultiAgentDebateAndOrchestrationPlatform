"""이미 그려진 발언 카드 하나를 고쳐 그리는 함수들: 종류·시각·대체 모델 배지, 접기, 버전 넘기기, 결론 카드 버튼.

카드의 위젯은 `speech_card.render_speech_card` 가 만든 딕셔너리(`info`)에 들어 있습니다. 여기 함수들은 그 딕셔너리만
받아 고치고 타임라인이나 다른 카드를 모릅니다. 스트리밍 재시작·확정·지난 버전 보기가 같은 위젯을 같은 방식으로
고치도록 한곳에 모았습니다.
"""

from typing import Any, Callable, Dict, Optional

from app.orchestration.state import fallback_sentence
from app.ui.components.chat_feed.common import (
    CLAMP_LINES,
    card_class_string,
    card_time_text,
    is_clampable,
    version_caption,
)


def _live(info: Dict[str, Any], key: str) -> Any:
    """카드의 위젯 하나. 없거나 이미 지워졌으면 None."""
    element = info.get(key)
    if element is None or element.is_deleted:
        return None
    return element


def set_card_type(info: Dict[str, Any], msg_type: str) -> None:
    """카드의 색(발언 종류)과 '응답 없음' 배지를 `msg_type` 에 맞춥니다."""
    info["msg_type"] = msg_type
    card = _live(info, "card")
    if card is not None:
        card.classes(replace=card_class_string(msg_type, info.get("sender_key", "")))
    failed_badge = _live(info, "failed_badge")
    if failed_badge is not None:
        failed_badge.set_visibility(msg_type == "error")


def set_time(info: Dict[str, Any], msg: Dict[str, Any]) -> None:
    """이름 밑의 발언 시각 줄과 그 툴팁을 `msg` 의 시각으로 고칩니다. 시각이 없으면 줄을 숨깁니다."""
    time_text, time_full = card_time_text(msg)
    time_label = _live(info, "time_label")
    if time_label is not None:
        time_label.set_text(time_text)
        time_label.set_visibility(bool(time_text))
    time_tip = _live(info, "time_tip")
    if time_tip is not None:
        time_tip.set_text(time_full)


def set_fallback(info: Dict[str, Any], llm_meta: Any) -> None:
    """카드의 '기본 모델로 응답' 배지를 기록에 맞춥니다. 어느 모델이 왜 대신 답했는지는 툴팁에 둡니다."""
    badge = _live(info, "fallback_badge")
    if badge is None:
        return
    sentence = fallback_sentence(llm_meta).replace("`", "")
    tip = _live(info, "fallback_tip")
    if tip is not None:
        tip.set_text(sentence)
    badge.set_visibility(bool(sentence))


def apply_clamp(info: Dict[str, Any], collapsed: bool) -> None:
    """카드를 접거나 폅니다.

    접을 것이 없는 짧은 발언에는 펼치기 버튼 자체를 달지 않습니다. 한 줄짜리
    발언마다 아무 일도 하지 않는 버튼이 붙으면 그게 더 거슬립니다.

    도구 호출 기록도 함께 감춥니다. 본문만 세 줄로 줄이고 아코디언 다섯 개가
    그대로 남으면 접은 보람이 없습니다.
    """
    clampable = is_clampable(info.get("content", ""))
    collapsed = collapsed and clampable

    expand_btn = _live(info, "expand_btn")
    if expand_btn is not None:
        expand_btn.set_visibility(clampable)
        expand_btn.props(f"icon={'unfold_more' if collapsed else 'unfold_less'}")
    tip = _live(info, "expand_tip")
    if tip is not None:
        tip.set_text("펼치기" if collapsed else f"{CLAMP_LINES}줄만 보기")

    body = _live(info, "body")
    if body is not None:
        if collapsed:
            body.classes(add="chat-body-clamped")
        else:
            body.classes(remove="chat-body-clamped")

    tool_container = _live(info, "tool_container")
    if tool_container is not None:
        tool_container.set_visibility(not collapsed)

    footer = _live(info, "footer")
    if footer is not None:
        footer.set_visibility(clampable and not collapsed)

    info["collapsed"] = collapsed


# ------------------------------------------------------------ 지난 버전 (ADR-036)


def show_version_label(info: Dict[str, Any]) -> None:
    """버전 넘기기의 `n/전체` 와, 지난 버전을 볼 때의 안내 띠·되돌리기 버튼을 지금 보는 버전에 맞춥니다."""
    versions = info.get("versions") or []
    version = next((v for v in versions if int(v["n"]) == int(info.get("view_n") or 0)), None)
    if version is None:
        return
    info["version_label"].set_text(f"{version['n']}/{len(versions)}")
    banner = not version.get("live")
    info["version_banner"].set_visibility(banner)
    info["version_text"].set_text(version_caption(version, len(versions)))
    info["restore_btn"].set_visibility(banner and version.get("msg_type") != "error")


def step_version(
    info: Dict[str, Any],
    step: int,
    *,
    render_tools: Callable[[Dict[str, Any]], None],
    expand: Callable[[Dict[str, Any]], None],
) -> None:
    """버전 넘기기. 기록은 바뀌지 않고 이 카드가 무엇을 보여 주는지만 바뀝니다.

    `render_tools(version)` 은 비워 둔 도구 칸에 그 버전의 도구 기록을 그리고, `expand(info)` 는 접힌 카드를
    사용자가 편 것처럼 폅니다 (넘겨 본 글은 읽으려는 글입니다).
    """
    versions = info.get("versions") or []
    numbers = [int(v["n"]) for v in versions]
    if int(info.get("view_n") or 0) not in numbers:
        return
    at = numbers.index(int(info["view_n"])) + step
    if not 0 <= at < len(numbers):
        return
    version = versions[at]
    info["view_n"] = int(version["n"])
    info["content"] = version.get("content", "")
    info["markdown"].set_content(info["content"])
    set_card_type(info, version.get("msg_type", "agent"))
    set_fallback(info, version.get("llm_meta"))
    set_time(info, version)
    info["tool_container"].clear()
    with info["tool_container"]:
        render_tools(version)
    show_version_label(info)
    if info.get("collapsed"):
        expand(info)
    else:
        apply_clamp(info, collapsed=False)


# ------------------------------------------------------------ 결론 카드


def show_turn_actions(
    info: Dict[str, Any],
    changed: Optional[int],
    *,
    can_fork: bool,
    can_draft_skill: bool,
    can_open_changes: bool,
) -> None:
    """결론 카드의 분기·스킬·바꾼 파일 버튼을 보이게 합니다. 갈 곳(콜백)이 없는 버튼은 숨긴 채 둡니다."""
    fork = _live(info, "fork_btn")
    if fork is not None:
        fork.set_visibility(can_fork)
    skill = _live(info, "skill_btn")
    if skill is not None:
        skill.set_visibility(can_draft_skill and info.get("msg_type") != "error")
    button = _live(info, "changes_btn")
    if button is None or not can_open_changes:
        return
    button.set_text(f"{changed}" if changed else "")
    tip = _live(info, "changes_tip")
    if tip is not None:
        tip.set_text(f"이 턴에서 변경된 작업 공간 파일 {changed}개 — 클릭하여 Diff를 확인하고 롤백할 수 있습니다.")
    button.set_visibility(bool(changed))
