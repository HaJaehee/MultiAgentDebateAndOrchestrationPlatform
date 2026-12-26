"""3D 토론장의 시간 막대: 끝난 턴을 재생하고, 멈추고, 원하는 때로 옮깁니다. 계산은 `replay.py` 가 합니다."""

from __future__ import annotations

from html import escape
from typing import Any, Callable, List, Optional

from nicegui import ui
from nicegui.events import KeyEventArguments

from app.ui.stage.replay import DEFAULT_SPEED, HOLD, SPEEDS, Player, Replay, Segment, clock_text

BAR_CSS = """
.stage-time { position: relative; height: 24px; }
.stage-time-strip { position: absolute; inset: 0; border-radius: 4px; overflow: hidden; background: #1e293b; }
.stage-time-strip i { position: absolute; min-width: 2px; border-radius: 2px; opacity: .85; }
/* 양 끝에서도 점이 잘리지 않게 안쪽으로 붙입니다. */
.stage-time-strip b { position: absolute; bottom: 1px; left: clamp(1px, var(--at) - 3px, 100% - 7px); width: 6px; height: 6px;
                      border-radius: 50%; background: #fde68a; box-shadow: 0 0 0 1px #0f172a; }
/* 막대 자체는 비우고 발언 띠를 비쳐 보이게 합니다. 지나간 만큼만 옅게 덮습니다. */
.stage-time .q-slider { position: absolute; inset: 0; }
.stage-time .q-slider__track-container { padding: 0; height: 24px; }
.stage-time .q-slider__track { background: transparent; }
.stage-time .q-slider__selection { border-radius: 0; opacity: .22; }
"""
# 막대에 겹쳐 그리는 발언의 최대 줄 수.
MAX_LANES = 6


def strip_html(segments: List[Segment], marks: List[float], length: float) -> str:
    """발언 띠. 색은 에이전트의 색이고, 동시에 한 발언은 줄을 나누며, 점은 결정 장부가 갱신된 때입니다."""
    lanes = min(MAX_LANES, max((s.lane for s in segments), default=0) + 1)
    share = 100 / length if length > 0 else 0
    parts = [
        f'<i style="left:{s.start * share:.3f}%;width:{(s.end - s.start) * share:.3f}%;'
        f'top:{s.lane % lanes * 100 / lanes:.2f}%;height:{100 / lanes:.2f}%;background:{escape(s.color, quote=True)}"></i>'
        for s in segments
    ]
    parts += [f'<b style="--at:{at * share:.3f}%"></b>' for at in marks]
    return "".join(parts)


class ReplayBar:
    """시간 막대와 조작 단추. 위치가 바뀌면 `on_move` 를, 다시 보기를 끝내면 `on_leave` 를 부릅니다."""

    def __init__(self, on_move: Callable[[], None], on_leave: Callable[[], Any]) -> None:
        self.on_move = on_move
        self.on_leave = on_leave
        self.replay: Optional[Replay] = None
        self.player = Player(0.0, [])
        self._speed = DEFAULT_SPEED
        # 재생에 맞춰 막대를 옮기는 중. 사람이 옮긴 것과 구별합니다.
        self._following = False

    @staticmethod
    def add_styles() -> None:
        ui.add_css(BAR_CSS)

    def build(self) -> None:
        with ui.row().classes(
            "w-full items-center gap-x-2 gap-y-1 px-3 py-2 bg-slate-900 border-t border-slate-800 flex-shrink-0 "
            "md:flex-nowrap"
        ) as self.root:
            with ui.element("div").classes("stage-time w-full md:w-auto md:flex-1 md:order-2 min-w-0"):
                self.strip = ui.html("", sanitize=False).classes("stage-time-strip").props("aria-hidden=true")
                self.slider = ui.slider(min=0, max=1, step=0.1, value=0, on_change=self._on_slide).props(
                    "track-size=24px thumb-size=16px color=white aria-label='재생 위치'"
                )
                self.slider.on("pan", self._on_pan)
            with ui.row().classes("items-center gap-1 no-wrap md:order-1"):
                self._button("skip_previous", "이전 발언", self.previous)
                self.play_button = self._button("play_arrow", "재생", self.toggle)
                self._button("skip_next", "다음 발언", self.next)
            with ui.row().classes("items-center gap-2 no-wrap flex-grow md:flex-grow-0 md:order-3"):
                self.time = ui.label("").classes("text-xs text-slate-300 whitespace-nowrap tabular-nums")
                ui.space()
                ui.select({s: f"{s}배속" for s in SPEEDS}, value=self._speed, on_change=self._on_speed).props(
                    "dense options-dense borderless dark aria-label='재생 속도'"
                ).classes("text-xs w-[68px]")
                with ui.button(on_click=lambda: self.on_leave()).props(
                    "dense no-caps unelevated size=12px"
                ).classes("px-2") as self.leave:
                    ui.icon("close", size="16px")
                    self.leave_text = ui.label("").classes("ml-1")
        # 단추나 입력 칸에 초점이 있을 때는 그 요소가 키를 받습니다 (`ui.keyboard` 의 기본값).
        self.keyboard = ui.keyboard(on_key=self._on_key, active=False)
        self.announce_run(False)
        self.root.set_visibility(False)

    @staticmethod
    def _button(icon: str, label: str, action: Callable[[], None]) -> ui.button:
        return ui.button(icon=icon, on_click=lambda: action()).props(
            f"flat dense round size=13px color=slate-3 aria-label='{label}'"
        )

    # ------------------------------------------------------------ 열고 닫기

    def open(self, replay: Replay) -> None:
        """턴 하나를 처음부터 재생합니다."""
        self.replay = replay
        self.player = Player(replay.length, replay.stops)
        self.player.speed = self._speed
        length = max(replay.length, 0.1)
        self.slider.props["max"] = length
        self.slider.props["step"] = max(0.1, round(length / 500, 1))
        self.strip.set_content(strip_html(replay.segments, replay.marks, length))
        self.root.set_visibility(True)
        self.keyboard.active = True
        self.player.play()
        self.show()

    def close(self) -> None:
        self.replay = None
        self.root.set_visibility(False)
        self.keyboard.active = False

    def announce_run(self, running: bool) -> None:
        """다시 보는 동안 새 토론이 시작되어도 화면을 바꾸지 않고, 돌아가는 단추로만 알립니다."""
        text = "진행 중인 토론 보기" if running else "다시 보기 끝내기"
        if text == self.leave_text.text:
            return
        self.leave_text.set_text(text)
        # 휴대폰에서 평소에는 아이콘만 두어 조작이 한 줄에 들어가게 합니다.
        self.leave_text.classes(remove="max-sm:hidden") if running else self.leave_text.classes("max-sm:hidden")
        self.leave.props(f"color={'amber-8' if running else 'slate-7'} aria-label='{text}'")

    # ------------------------------------------------------------ 조작

    def pause(self) -> None:
        self.player.pause()
        self.show()

    def toggle(self) -> None:
        if self.player.playing:
            self.player.pause()
        else:
            self.player.play()
        self._moved()

    def next(self) -> None:
        if self.replay is not None:
            self._seek(self.replay.next_speech(self.player.position))

    def previous(self) -> None:
        if self.replay is not None:
            # 재생 중에는 누르는 사이에도 나아가므로, 막 시작한 발언에서는 그 앞 발언으로 갑니다.
            margin = HOLD * self.player.speed if self.player.playing else 0.0
            self._seek(self.replay.previous_speech(self.player.position, margin))

    def _seek(self, position: float) -> None:
        self.player.seek(position)
        self._moved()

    def _moved(self) -> None:
        self.show()
        self.on_move()

    def _on_slide(self, event: Any) -> None:
        if not self._following and self.replay is not None and event.value is not None:
            self._seek(float(event.value))

    def _on_pan(self, event: Any) -> None:
        self.player.dragging = event.args == "start"

    def _on_speed(self, event: Any) -> None:
        self._speed = self.player.speed = event.value

    def _on_key(self, event: KeyEventArguments) -> None:
        if self.replay is None or not event.action.keydown or event.modifiers.ctrl or event.modifiers.alt:
            return
        if event.key == " " and not event.action.repeat:
            self.toggle()
        elif event.key.arrow_left:
            self.previous()
        elif event.key.arrow_right:
            self.next()

    # ------------------------------------------------------------ 그리기

    def tick(self) -> None:
        self.player.tick()
        self.show()

    def show(self) -> None:
        """막대, 시각, 재생 단추를 지금 위치에 맞춥니다. 같은 값은 다시 보내지 않습니다."""
        if self.replay is None:
            return
        self._following = True
        if not self.player.dragging:
            self.slider.set_value(round(self.player.position, 3))
        self._following = False
        self.time.set_text(
            f"{clock_text(self.replay.elapsed(self.player.position))} / {clock_text(self.replay.total)}"
        )
        icon, label = ("pause", "일시 정지") if self.player.playing else ("play_arrow", "재생")
        if self.play_button.props.get("icon") != icon:
            self.play_button.props(f"icon={icon} aria-label='{label}'")
