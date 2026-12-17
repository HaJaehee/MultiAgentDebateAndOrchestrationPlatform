"""방문자 화면(체험·쉬운 화면)의 틀: 머리 설정, 꼬리 안내, 아바타, 시각 표기, 빈 상태.

CSS 클래스 이름이 `trial-` 로 시작하는 것은 체험 화면에서 먼저 쓰였기 때문입니다. 쉬운 화면도 같은
클래스를 씁니다.
"""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Optional

from nicegui import ui

from app.agents.base import style_for_agent
from app.common.timestamps import to_local
from app.config import get_config
from app.ui.mermaid_export import MERMAID_EXPORT_JS, MERMAID_IMAGE_JS
from app.ui.theme import CUSTOM_CSS

# 발언 본문을 그릴 때 켜는 마크다운 확장 (체험·쉬운 화면의 결과와 발언).
#
# 대화 피드의 `FEED_MARKDOWN_EXTRAS` 와 같은 이유로 `break-on-newline`·`cuddled-lists` 를 켭니다.
# 빠지면 빈 줄 없는 줄바꿈이 화면에서 공백이 되어, 여러 줄로 쓴 요청이 한 줄로 붙고
# 글 줄 바로 아래 `- 항목` 이 목록이 되지 못합니다. 이 화면들은 다이어그램을 본문에서
# 그리므로 `mermaid` 가 더 있습니다.
MARKDOWN_EXTRAS = ["fenced-code-blocks", "tables", "mermaid", "cuddled-lists", "break-on-newline"]

VISITOR_CSS = """
.trial-page { max-width: 1180px; margin: 0 auto; width: 100%; }
.trial-card { background: #0f172a; border: 1px solid #1e293b; border-radius: 12px; }
.trial-card-link { transition: border-color .15s ease, background .15s ease; cursor: pointer; }
.trial-card-link:hover { border-color: #6366f1; background: #111a33; }
.trial-avatar { width: 26px; height: 26px; border-radius: 9999px; display: inline-flex; align-items: center;
  justify-content: center; font-size: 12px; font-weight: 600; color: #fff; border: 2px solid #0f172a; }
.trial-avatars .trial-avatar + .trial-avatar { margin-left: -6px; }
.trial-chip { font-size: 12px; padding: 2px 10px; border-radius: 9999px; border: 1px solid #334155; color: #cbd5e1; }
.trial-chip-on { background: #312e81; border-color: #6366f1; color: #e0e7ff; }
.trial-step { font-size: 12px; padding: 3px 10px; border-radius: 9999px; background: #1e293b; color: #94a3b8; }
.trial-step-done { background: #064e3b; color: #a7f3d0; }
.trial-step-now { background: #4338ca; color: #fff; }
.trial-box-ok { background: rgba(16, 185, 129, .10); border: 1px solid rgba(16, 185, 129, .35); border-radius: 10px; }
.trial-box-warn { background: rgba(245, 158, 11, .10); border: 1px solid rgba(245, 158, 11, .35); border-radius: 10px; }
.trial-result .nicegui-markdown { font-size: 15px; line-height: 1.75; }
.trial-result .nicegui-markdown table { display: block; max-width: 100%; overflow-x: auto; }
.trial-result .nicegui-markdown pre { max-width: 100%; overflow-x: auto; }
"""


def page_setup(title: str = "") -> None:
    ui.dark_mode(True)
    ui.page_title(f"{title} · {get_config().trial.title}" if title else get_config().trial.title)
    ui.add_head_html(
        f"<style>{CUSTOM_CSS}{VISITOR_CSS}</style>"
        f"<script>{MERMAID_EXPORT_JS}</script>"
        f"<script>{MERMAID_IMAGE_JS}</script>"
    )
    ui.query("body").classes("bg-slate-950 text-slate-100")


def footer_notice() -> None:
    with ui.row().classes("trial-page px-4 py-6 items-center gap-2 text-xs text-slate-500"):
        ui.icon("visibility", size="xs")
        ui.label(get_config().trial.notice)


def participant_color(key: str, color: str = "", icon: str = "") -> str:
    return style_for_agent(key, color or None, icon or None).get("badge_color") or "#6366f1"


def avatar(name: str, color: str) -> None:
    initial = (name or "?").strip()[:1] or "?"
    ui.html(
        f'<span class="trial-avatar" style="background:{color}" title="">{_escape(initial)}</span>'
    )


def _escape(text: str) -> str:
    return escape(text)


def local_time(value: Optional[datetime], with_date: bool = True) -> str:
    """기록된 시각을 이 PC 의 시간대로. 오늘이면 `오늘 14:05`, 아니면 `12-03 14:05`.

    DB 에서 읽은 값은 시간대가 없는 UTC 입니다(SQLite 가 오프셋을 버림). 그대로 `astimezone()` 하면
    PC 시각으로 여겨 시간대만큼 어긋나므로 `to_local` 로 UTC 를 붙인 뒤 옮깁니다.
    """
    if value is None:
        return ""
    local = to_local(value)
    today = datetime.now().astimezone().date()
    if local.date() == today:
        return local.strftime("오늘 %H:%M")
    return local.strftime("%m-%d %H:%M" if with_date else "%H:%M")


def duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}초"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}분 {rest}초" if rest else f"{minutes}분"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}시간 {minutes}분"


def empty_state(icon: str, title: str, body: str = "") -> None:
    with ui.column().classes("w-full items-center justify-center py-10 gap-2 text-slate-400"):
        ui.icon(icon, size="lg").classes("text-slate-600")
        ui.label(title).classes("text-base text-slate-300")
        if body:
            ui.label(body).classes("text-sm text-center")


def disabled_page(owner: bool) -> None:
    page_setup()
    hint = (
        "conf.json의 trial.enabled 설정을 true로 변경한 후 서버를 재시작해 주십시오."
        if owner else "현재는 체험 화면을 이용하실 수 없습니다."
    )
    empty_state("block", "체험 화면이 비활성화되어 있습니다", hint)

