"""토론 피드 — 발언 카드 타임라인: 어느 카드가 있는지의 장부, 다시 그리기, 스트리밍과 확정, 찾아가기.

카드 하나를 그리는 일은 `speech_card`, 그려진 카드를 고치는 일은 `card_updates`, 사용자가 펼친 카드와 접기는
`card_folding`, 도구 아코디언은 `tool_cards` 가 맡습니다. 라운드 묶음은 `rounds.RoundGroups`, 스크롤 따라가기는
`scroll.ScrollFollow`, 카드의 인라인 코멘트 줄은 `comments.CommentRows` 가 맡습니다."""

from typing import Any, Callable, Coroutine, Dict, Iterable, List, Optional, Set, Tuple

from nicegui import ui

from app.agents.base import style_for_agent
from app.orchestration.graphs.graph_run import NodeBadges
from app.orchestration.speaking.speech_comments import commentable
from app.orchestration.speaking.speech_retry import retryable
from app.ui.components.chat_feed import card_updates
from app.ui.components.chat_feed.card_folding import CardFolding
from app.ui.components.chat_feed.comments import CommentRows
from app.ui.components.chat_feed.common import reveal_js
from app.ui.components.chat_feed.rounds import RoundGroups
from app.ui.components.chat_feed.scroll import ScrollFollow
from app.ui.components.chat_feed.speech_card import CardHooks, render_speech_card
from app.ui.components.chat_feed.tool_cards import ToolOwner, render_tool_accordion


class CardTimeline:
    """발언 카드 타임라인과 스크롤 영역. 이 컨테이너의 생존 여부(`alive`)가 곧 피드의 활성 상태를 나타냅니다."""

    def __init__(
        self,
        *,
        on_open_turn_changes: Optional[Callable[[str], Coroutine[None, None, None]]] = None,
        on_fork_turn: Optional[Callable[[str], Coroutine[None, None, None]]] = None,
        on_draft_skill: Optional[Callable[[str], Coroutine[None, None, None]]] = None,
        on_retry_speech: Optional[Callable[[str], Coroutine[None, None, None]]] = None,
        on_restore_version: Optional[Callable[[str, int], Coroutine[None, None, None]]] = None,
        on_delete_comment: Optional[Callable[[str], Coroutine[None, None, bool]]] = None,
        render_turn_usage: Optional[Callable[[str], None]] = None,
        group_rounds: bool = False,
        link_citations: bool = False,
        collapse_finished: bool = True,
        on_focus_agent: Optional[Callable[[str], Any]] = None,
        on_open_change: Optional[Callable[[str, str, int], Any]] = None,
    ):
        # 쓰기 도구 카드에서 파일 변경 내역 창을 여는 콜백 (발언자 키, 발언 ID, 발언 내 도구 순번 전달, ADR-066).
        # 미지정 시 버튼이 표시되지 않습니다.
        self.on_open_change = on_open_change
        # 완료된 발언을 3줄로 접을지 여부. 발언 모아 보기 창은 한 에이전트의 발언을 연속으로 읽는 용도이므로 접지 않습니다.
        self.collapse_finished = collapse_finished
        # 해당 발언자의 발언만 모아 보는 창을 여는 콜백 (발언자 키 전달). 미지정 시 카드에 버튼이 표시되지 않습니다.
        self.on_focus_agent = on_focus_agent
        # 결론 카드에 해당 턴의 토큰·시간 패널을 렌더링하는 콜백 (턴 ID 전달, ADR-048). 미지정 시 패널이 표시되지 않습니다.
        self.render_turn_usage = render_turn_usage
        # 이 발언만 다시 실행하는 창을 여는 콜백 (발언 ID, ADR-036). 미지정 시 카드에 버튼이 표시되지 않습니다.
        self.on_retry_speech = on_retry_speech
        # 지난 버전으로 되돌리는 콜백 (발언 ID, 버전 번호).
        self.on_restore_version = on_restore_version
        # 턴별 작업 공간 파일 변경 조회 및 되돌리기 콜백 (턴 ID). 미지정 시 결론 카드에
        # 파일 칩이 표시되지 않습니다 (`set_turn_actions`).
        self.on_open_turn_changes = on_open_turn_changes
        # 해당 턴 시점으로 세션을 분기(Fork)하는 콜백 (턴 ID, `app/services/session_fork.py`).
        self.on_fork_turn = on_fork_turn
        # 해당 턴의 결론 기반으로 스킬 초안을 생성하는 콜백 (턴 ID, `app/orchestration/skill_draft.py`).
        self.on_draft_skill = on_draft_skill
        # 렌더링된 카드 캐시 (message id → `render_speech_card`의 카드 상태).
        self._cards_by_id: Dict[str, Dict[str, Any]] = {}
        self.message_container: Optional[ui.column] = None
        # 이 대화의 에이전트별 색상·아이콘. 잠긴 대화는 conf.json이 아니라 잠금 시점에
        # 고정된 스냅샷의 스타일로 그려야, 이후에 색을 바꿔도 지난 기록이 그대로
        # 유지됩니다. 비어 있으면 기존처럼 키를 기준으로 결정됩니다.
        self._agent_styles: Dict[str, Dict[str, Any]] = {}
        self._active_streams: Dict[str, Dict[str, Any]] = {}
        self._placeholder: Optional[ui.column] = None
        # 그래프 토론 발언에 붙는 노드 배지 ("구현 · 2회차"). 이름은 화면이 해당 대화의 그래프에서 전달합니다.
        self._node_badges = NodeBadges()
        # 인라인 코멘트 줄 (ADR-036). 전달되면 그 줄만 고칩니다.
        self.comments = CommentRows(on_delete=on_delete_comment, alive=lambda: self.alive)
        # 자동 스크롤과 상태 줄의 두 버튼. 펼친 카드·묶음이 있거나 스크롤을 직접 움직였으면 따라가지 않습니다.
        self.scroll = ScrollFollow(
            expanded_count=lambda: len(self.folding) + len(self.rounds.user_expanded),
            alive=lambda: self.alive,
        )
        # 다시 그려야 할 스트리밍 카드가 있는지 여부. 청크는 내용에 덧붙이기만 하고,
        # 실제 렌더링은 UI 타이머(`flush_streams`)가 주기적으로 일괄 처리합니다.
        self._stream_dirty: bool = False
        # 인용 라벨 활성화 여부 (전문가 피드 전용, ADR-052). 카드에 `S14` 칩을 표시하고 본문의 `[S14]` 및 `[I-3]`을 링크로 렌더링합니다.
        self.link_citations = link_citations
        # 발언 번호 매핑 (발언 번호 → 카드 상태). 인용 링크 클릭 시 대상 카드를 탐색하는 데 사용됩니다.
        self._cards_by_speech_no: Dict[int, Dict[str, Any]] = {}
        # 라운드 묶음 (전문가 피드 전용, docs/feature_ui_upgrade.md P3). 꺼져 있으면 카드를 모두 타임라인 끝에 둡니다.
        self.rounds = RoundGroups(
            enabled=group_rounds,
            following=lambda: self.scroll.following,
            is_streaming=lambda msg_id: msg_id in self._active_streams,
            scroll_to_bottom=self.scroll.scroll_to_bottom,
            on_user_toggle=lambda opened: self.folding.round_toggled(opened),
        )
        # 사용자가 직접 펼쳐 둔 카드. 하나라도 있으면 자동 스크롤을 멈춥니다.
        self.folding = CardFolding(
            scroll=self.scroll, rounds=self.rounds, streaming=lambda: bool(self._active_streams),
        )

    @property
    def alive(self) -> bool:
        """이 타임라인이 아직 살아 있는 페이지에 붙어 있는지.

        토론은 백그라운드에서 계속 굴러가므로, 새로고침으로 버려진 화면에
        늦게 도착한 이벤트가 들어올 수 있습니다. 그때 조용히 무시합니다.
        """
        return self.message_container is not None and not self.message_container.is_deleted

    def build_status_buttons(self) -> None:
        """상태 줄에 놓이는 "카드 모두 접기" 와 "맨 아래로"."""
        # 펼쳐 둔 카드가 있을 때만 보입니다. 여러 개를 펼쳐 읽은 뒤 하나씩 찾아가
        # 접지 않아도 되게 — 다 접히면 자동 스크롤도 함께 풀립니다.
        collapse_all = (
            ui.button("카드 모두 접기", icon="unfold_less",
                      on_click=self.folding.collapse_all)
            .props("flat dense no-caps color=slate-4 size=12px")
            .tooltip("직접 펼쳐 두신 카드를 모두 세 줄로 접습니다. 생성 중인 발언은 그대로 둡니다.")
        )
        collapse_all.set_visibility(False)
        follow = (
            ui.button("맨 아래로", icon="vertical_align_bottom",
                      on_click=self.scroll.follow)
            .props("flat dense no-caps color=amber-4 size=12px")
            .tooltip(
                "새 발언 자동 스크롤이 비활성화된 상태입니다. 스크롤을 직접 이동하셨다면 "
                "이 버튼을 클릭하여 자동 스크롤을 재개할 수 있으며, 카드를 펼쳐 "
                "두셨다면 해당 카드를 접으면 다시 자동 스크롤됩니다."
            )
        )
        follow.set_visibility(False)
        self.scroll.collapse_all_button = collapse_all
        self.scroll.follow_button = follow

    def build_area(self) -> None:
        """남은 세로 칸을 다 쓰는 타임라인."""
        with ui.scroll_area().classes("debate-feed w-full flex-grow my-2 pr-2 min-h-0") as area:
            self.message_container = ui.column().classes("w-full gap-3 debate-timeline")
            with self.message_container:
                self.render_empty_placeholder()
        self.scroll.watch(area)

    def render_empty_placeholder(self) -> None:
        with ui.column().classes("w-full items-center justify-center py-16 text-center text-slate-500") as self._placeholder:
            ui.icon("forum", size="xl").classes("text-slate-700 mb-2")
            ui.label("새로운 토론을 시작해 보십시오.").classes("text-base font-bold text-slate-400")
            ui.label("요청을 입력하시면 Master Orchestrator가 목표를 분석하고 전문가 토론을 진행합니다.").classes("text-xs max-w-md")

    def set_graph_labels(self, labels: Dict[str, str]) -> None:
        """노드 배지에 쓸 {노드 id: 이름}. 대화를 열 때와 그래프가 돌기 시작할 때 받습니다."""
        self._node_badges.set_labels(labels)

    def _forget_cards(self) -> None:
        """그려 둔 카드에 대한 기억을 모두 버립니다. 화면은 호출하는 쪽이 비웁니다."""
        self._node_badges.reset()
        self._active_streams.clear()
        self._cards_by_id.clear()
        self._cards_by_speech_no.clear()
        self.comments.forget()
        # 카드가 사라지므로 펼침 기억도 함께 버립니다. 남겨 두면 다음 대화가
        # 있지도 않은 카드 때문에 자동 스크롤이 꺼진 채로 시작합니다.
        self.folding.forget()
        self.rounds.forget()
        self.scroll.reattach()

    def clear(self) -> None:
        self._forget_cards()
        if not self.alive:
            return
        self._placeholder = None
        self.message_container.clear()
        with self.message_container:
            self.render_empty_placeholder()

    def render_all(
        self,
        messages: List[Dict[str, Any]],
        streaming_ids: Optional[Iterable[str]] = None,
        live_turn_id: Optional[str] = None,
    ) -> None:
        """피드 전체를 다시 렌더링합니다.

        `streaming_ids`는 현재 실시간 생성 중인 발언 ID 목록입니다. 브라우저 새로고침 후 재연결 시
        후속 청크를 정상 수신할 수 있도록 스트리밍 카드로 등록합니다.

        라운드 묶음 기능이 활성화된 경우, 완료된 이전 턴의 라운드 묶음은 모두 접힌 상태로 렌더링합니다.
        `live_turn_id`는 현재 진행 중인 턴 ID이며, 해당 턴의 마지막 라운드 묶음 및 스트리밍 카드가 포함된 묶음만 펼쳐진 상태로 유지합니다.
        """
        if not self.alive:
            return
        streaming: Set[str] = set(streaming_ids or ())
        self._forget_cards()
        self._placeholder = None
        self.message_container.clear()

        if not messages:
            with self.message_container:
                self.render_empty_placeholder()
            return

        for m in messages:
            msg_id = m.get("id", "")
            is_streaming = bool(msg_id) and msg_id in streaming
            with self.rounds.container_for(m, self.message_container, live=False):
                handles = self._render_card(m, streaming=is_streaming)
            self.rounds.join(m, handles)
            if is_streaming:
                self._active_streams[msg_id] = handles

        self.rounds.fold_loaded(live_turn_id)

        # 방금 그린 화면입니다. 펼친 카드가 있을 수 없으므로 그냥 맨 아래로.
        self.scroll.scroll_to_bottom(force=True)

    # ------------------------------------------------------------ 카드 그리기

    def _render_card(self, msg: Dict[str, Any], streaming: bool = False) -> Dict[str, Any]:
        """발언 카드 하나를 그리고 장부에 올립니다."""
        info = render_speech_card(msg, self._card_hooks(), streaming=streaming)
        if info["id"]:
            self._cards_by_id[info["id"]] = info
        if msg.get("speech_no"):
            self._cards_by_speech_no[int(msg["speech_no"])] = info
        return info

    def _card_hooks(self) -> CardHooks:
        return CardHooks(
            style_for=self.style_for,
            node_badge=self._node_badges.observe,
            can_retry=self._can_retry,
            render_tool=self._render_tool,
            render_comment=self.comments.render,
            on_markdown_rendered=self.scroll.scroll_to_bottom,
            toggle=self.folding.toggle,
            collapse_from_footer=self.folding.collapse_from_footer,
            step_version=self._step_version,
            retry=self._request_retry,
            restore=self._request_restore,
            open_turn_changes=lambda info: self._turn_callback(self.on_open_turn_changes, info),
            fork_turn=lambda info: self._turn_callback(self.on_fork_turn, info),
            draft_skill=lambda info: self._turn_callback(self.on_draft_skill, info),
            on_focus_agent=self.on_focus_agent,
            link_citations=self.link_citations,
            collapse_finished=self.collapse_finished,
        )

    def _render_tool(self, tc: Dict[str, Any], owner: Optional[ToolOwner] = None) -> None:
        render_tool_accordion(tc, owner, self.on_open_change)

    def _drop_placeholder(self) -> None:
        """빈 상태 안내가 떠 있으면 치웁니다."""
        placeholder = self._placeholder
        if placeholder is None or placeholder.is_deleted:
            self._placeholder = None
            return
        self.message_container.remove(placeholder)
        self._placeholder = None

    def set_agent_styles(self, agents: Optional[List[Any]]) -> None:
        """이 대화의 에이전트 목록으로 카드 스타일을 맞춥니다.

        `Agent`는 이미 conf.json 값(또는 잠긴 대화의 스냅샷)으로 색상과 아이콘이
        해석되어 있으므로, 여기서는 키로 찾을 수 있게 옮겨 담기만 합니다.
        """
        self._agent_styles = {
            a.key: {"avatar": a.avatar, "color": a.color, "badge_color": a.badge_color,
                    "custom": bool(a.has_custom_appearance)}
            for a in (agents or [])
        }

    def style_for(self, sender_key: str) -> Dict[str, Any]:
        """발언자 카드의 색·아이콘. 이 대화의 값이 있으면 그것을 먼저 씁니다."""
        known = self._agent_styles.get(sender_key)
        if known is not None:
            return known
        # conf.json에 새로 추가한 에이전트는 이 표에 없습니다. 예전에는 그때
        # 사용자 스타일로 떨어져, 에이전트 발언이 사용자 말풍선처럼 보였습니다.
        return {**style_for_agent(sender_key), "custom": False}

    # ------------------------------------------------------------ 스트리밍과 확정

    def start_streaming_message(self, msg: Dict[str, Any]) -> None:
        """Starts a streaming message card in the feed."""
        if not self.alive:
            return
        msg_id = msg.get("id", "")
        if not msg_id or msg_id in self._active_streams:
            return

        # 끝난 발언을 다시 실행하는 중입니다 (ADR-036). 새 카드를 만들지 않고 그 자리에 다시 씁니다.
        existing = self._cards_by_id.get(msg_id)
        if existing is not None and existing["card"].is_deleted is False:
            self._restart_card(existing, msg)
            self._active_streams[msg_id] = existing
            # 접힌 묶음 안의 발언을 다시 실행하면, 흐르는 글이 보이게 그 묶음을 폅니다.
            self.rounds.open_around(msg_id)
            return

        self._drop_placeholder()
        with self.rounds.container_for(msg, self.message_container, live=True):
            handles = self._render_card(msg, streaming=True)
        self._active_streams[msg_id] = handles
        self.rounds.join(msg, handles)
        self.scroll.scroll_to_bottom()

    def _restart_card(self, info: Dict[str, Any], msg: Dict[str, Any]) -> None:
        """이미 그려진 카드를 다시 스트리밍 상태로 돌립니다. 끝나면 화면이 기록에서 다시 그립니다."""
        info["content"] = msg.get("content", "")
        info["markdown"].set_content(info["content"])
        info["started_at"] = msg.get("started_at")
        card_updates.set_card_type(info, msg.get("msg_type", "agent"))
        info["failed_badge"].set_visibility(False)
        card_updates.set_fallback(info, None)
        card_updates.set_time(info, msg)
        info["tool_container"].clear()
        info["tools_drawn"] = 0
        for key in ("retry_btn", "version_box", "version_banner"):
            info[key].set_visibility(False)
        info.pop("versions", None)
        self.folding.discard(info.get("id") or "")
        card_updates.apply_clamp(info, collapsed=False)

    def append_stream_chunk(self, msg_id: str, delta: str) -> None:
        """Appends a text chunk to an actively streaming message card."""
        if not self.alive:
            return
        info = self._active_streams.get(msg_id)
        if not info:
            return
        # 여기서 그리지 않습니다. 덧붙이기만 하고 깃발을 세웁니다 (`STREAM_RENDER_INTERVAL`).
        info["content"] += delta
        info["dirty"] = True
        self._stream_dirty = True

    def add_tool_call(self, msg_id: str, tool_call: Dict[str, Any]) -> None:
        """스트리밍 중인 발언에 실행이 끝난 도구 카드를 즉시 추가합니다 (ADR-066).

        발언이 모두 끝날 때까지 기다리지 않고 도구가 실행되는 즉시 결과를 표시하며, 쓰기 도구는 어떤 파일을 수정했는지 바로 보여 줍니다.
        """
        if not self.alive:
            return
        info = self._active_streams.get(msg_id)
        container = info.get("tool_container") if info else None
        if container is None or container.is_deleted:
            return
        n = int(info.get("tools_drawn") or 0)
        with container:
            self._render_tool(tool_call, owner=(info.get("sender_key") or "", msg_id, n))
        info["tools_drawn"] = n + 1
        self.scroll.scroll_to_bottom()

    def flush_streams(self) -> None:
        """바뀐 스트리밍 카드만 한 번씩 다시 그리고, 스크롤도 한 번만 합니다."""
        if not self._stream_dirty:
            return
        self._stream_dirty = False
        if not self.alive:
            return
        drew = False
        for info in list(self._active_streams.values()):
            if not info.get("dirty"):
                continue
            info["dirty"] = False
            markdown = info.get("markdown")
            if markdown is None or markdown.is_deleted:
                continue
            markdown.set_content(info["content"])
            drew = True
        if drew:
            self.scroll.scroll_to_bottom()

    def append_message(self, msg: Dict[str, Any]) -> None:
        if not self.alive:
            return

        msg_id = msg.get("id", "")
        if msg_id and msg_id in self._active_streams:
            self._finalize_streaming_message(msg)
            return

        self._drop_placeholder()
        with self.rounds.container_for(msg, self.message_container, live=True):
            handles = self._render_card(msg)
        self.rounds.join(msg, handles)
        self.scroll.scroll_to_bottom()

    def _finalize_streaming_message(self, msg: Dict[str, Any]) -> None:
        """스트리밍 카드를 최종 내용으로 확정합니다.

        연결이 끊기면 발언이 실패 안내(`msg_type="error"`)로 바뀝니다. 이미 그려진
        카드의 색과 배지도 그때 함께 바꿔야, 지어낸 발언처럼 보이지 않습니다.
        """
        msg_id = msg.get("id", "")
        info = self._active_streams.pop(msg_id, None)
        if info is None:
            self.append_message(msg)
            return

        # 확정본이 비어 있으면 스트리밍 중 표시한 내용을 그대로 둡니다. `.get(key, default)`는
        # 키가 있고 값이 ""일 때 기본값을 쓰지 않으므로, 예전에는 빈 확정본 하나 때문에
        # 사용자가 열람 중이던 발언 카드가 공백으로 치환되는 문제가 발생했습니다 — 게다가 축소된
        # 길이로 인해 펼치기 트리거가 비활성화되어 내용이 누락되었는지 확인하기 어려웠습니다.
        final_content = msg.get("content") or info["content"]
        info["markdown"].set_content(final_content)
        info["content"] = final_content

        # "진행 중" 이던 시각 줄을 종료 시각과 소요 시간으로 고쳐 씁니다. 확정본에
        # 시작 시각이 빠져 있으면 스트리밍을 시작할 때 받아 둔 값을 씁니다.
        timed = dict(msg)
        if not timed.get("started_at") and info.get("started_at"):
            timed["started_at"] = info["started_at"]
        card_updates.set_time(info, timed)

        msg_type = msg.get("msg_type", "agent")
        if msg_type != info.get("msg_type"):
            card_updates.set_card_type(info, msg_type)
        # 확정본의 기록을 따릅니다. 기본 모델까지 실패한 발언은 배지를 거둡니다 (답한 모델이 없습니다).
        card_updates.set_fallback(info, msg.get("llm_meta"))
        # 쓰이는 동안에는 다시 실행할 것이 없었습니다. 끝난 발언에서 버튼이 나타납니다 (ADR-036).
        retry_btn = info.get("retry_btn")
        if retry_btn is not None and not retry_btn.is_deleted:
            retry_btn.set_visibility(self._can_retry(msg))
        info["commentable"] = commentable(msg)

        # 도구 카드는 실행이 끝날 때마다 미리 추가해 두었습니다(`add_tool_call`). 확정 메시지의 도구 수와 일치하면
        # 사용자가 펼쳐 둔 카드가 닫히지 않도록 그대로 유지하고, 개수가 다를 때만(중단된 발언 재개 등) 확정 기록으로 다시 그립니다.
        tool_calls = msg.get("tool_calls", [])
        container = info.get("tool_container")
        if container is not None and len(tool_calls) != int(info.get("tools_drawn") or 0):
            container.clear()
            with container:
                for n, tc in enumerate(tool_calls):
                    self._render_tool(tc, owner=(info.get("sender_key") or "", msg_id, n))
            info["tools_drawn"] = len(tool_calls)
        self.rounds.count(msg_id, msg)

        # 발언이 끝났으므로 접습니다. 여기가 이 기능이 실제로 걸리는 자리입니다 —
        # 스트리밍 중에는 확장 렌더링하고, 작성이 완료되면 간략히 축소합니다. 단, 사용자가
        # 직접 수동 확장한 카드는 상태를 보존합니다. 열람 중인 카드가 임의로 축소되는
        # 사용성 저하를 방지하기 위함입니다.
        if self.collapse_finished and not self.folding.is_user_expanded(info.get("id") or ""):
            card_updates.apply_clamp(info, collapsed=True)
        self.scroll.scroll_to_bottom()

    def mark_fallback(self, msg_id: str, llm_meta: Any) -> None:
        """스트리밍 중인 발언에 '기본 모델로 응답' 배지를 표시합니다 (`llm_fallback` 이벤트)."""
        if not self.alive:
            return
        info = self._active_streams.get(msg_id)
        if info:
            card_updates.set_fallback(info, llm_meta)

    # ------------------------------------------------------------ 다시 실행과 버전 (ADR-036)

    def _can_retry(self, msg: Dict[str, Any]) -> bool:
        return self.on_retry_speech is not None and retryable(msg)

    async def _request_retry(self, info: Dict[str, Any]) -> None:
        if self.on_retry_speech is not None and info.get("id"):
            await self.on_retry_speech(info["id"])

    async def _request_restore(self, info: Dict[str, Any]) -> None:
        if self.on_restore_version is not None and info.get("id") and info.get("view_n"):
            await self.on_restore_version(info["id"], int(info["view_n"]))

    def _step_version(self, info: Dict[str, Any], step: int) -> None:
        """버전 넘기기. 지난 버전의 도구 기록은 파일 변경 창으로 이어지지 않습니다 (주인을 넘기지 않음)."""
        card_updates.step_version(
            info, step,
            render_tools=lambda version: [self._render_tool(tc) for tc in version.get("tool_calls") or []],
            expand=self.folding.toggle,
        )

    # ------------------------------------------------------------ 인라인 코멘트 (ADR-036)

    def can_comment(self, message_id: str) -> bool:
        """지금 코멘트를 달 수 있는 카드인가. 쓰이는 중인 글에는 달지 않습니다."""
        info = self._cards_by_id.get(message_id)
        return bool(info and info.get("commentable")) and message_id not in self._active_streams

    def add_comment(self, message_id: str, comment: Dict[str, Any]) -> None:
        info = self._cards_by_id.get(message_id)
        if not self.alive or info is None:
            return
        box = info.get("comment_box")
        if box is None or box.is_deleted:
            return
        with box:
            self.comments.render(comment)
        box.set_visibility(True)

    # ------------------------------------------------------------ 찾아가기

    def reveal_message(self, message_id: str) -> bool:
        """대상 발언 카드를 펼치고 화면 중앙으로 스크롤한 뒤 하이라이트 테두리를 표시합니다 (검색 결과 이동 시)."""
        info = self._cards_by_id.get(message_id)
        card = info.get("card") if info else None
        if card is None or card.is_deleted:
            return False
        # 접힌 라운드 묶음 안의 카드면 묶음부터 폅니다. 검색, 다시 실행, 인용 링크가 모두 이 길을 씁니다.
        self.rounds.open_around(message_id)
        if info.get("collapsed"):
            self.folding.toggle(info)
        # 사용자가 선택한 발언 카드로 이동합니다. 신규 발언 스트리밍 시에도 뷰포트가 최하단으로 강제 스크롤되지 않도록 자동 추적을 일시 해제합니다.
        self.scroll.detach()
        card.classes(add="ring-2 ring-amber-400")
        # 막 편 묶음은 Vue가 DOM을 고치기 전이라 아직 보이지 않습니다. 레이아웃이 안정화된 뒤 스크롤합니다 (`reveal_js`).
        ui.run_javascript(reveal_js(card.id, "center"))
        ui.timer(2.5, lambda: card.is_deleted or card.classes(remove="ring-2 ring-amber-400"), once=True)
        return True

    def reveal_speech(self, speech_no: int) -> bool:
        """발언 번호로 카드를 탐색하여 표시합니다 (본문의 `[S14]` 인용 링크 클릭 시 호출, ADR-052). 세션 내에 없으면 False를 반환합니다."""
        info = self._cards_by_speech_no.get(int(speech_no))
        return bool(info and info.get("id")) and self.reveal_message(info["id"])

    def reveal_round(self, turn_id: str, round_number: int) -> bool:
        """해당 라운드 묶음을 펼치고 헤더가 보이도록 스크롤합니다 (결정 장부 요약 띠의 라운드 칩 클릭 시 호출). 묶음이 없으면 False를 반환합니다."""
        expansion = self.rounds.open_round(turn_id, int(round_number))
        if expansion is None:
            return False
        self.scroll.detach()
        ui.run_javascript(reveal_js(expansion.id, "start"))
        return True

    def set_round_summaries(self, summaries: Dict[Tuple[str, int], Dict[str, Any]]) -> None:
        """라운드마다의 장부 변화량 (`ledger_history.round_deltas`). 타임라인은 DB를 모르므로 화면에서 전달합니다."""
        self.rounds.set_summaries(summaries)

    # ------------------------------------------------------------ 결론 카드

    def set_turn_actions(self, message_id: Optional[str], turn_id: str, changed: Optional[int] = None) -> None:
        """결론 카드에 해당 턴의 액션을 연결합니다 (세션 분기, 스킬 생성, 작업 공간 변경 파일 칩, 토큰·시간 패널)."""
        if not self.alive or not message_id or not turn_id:
            return
        info = self._cards_by_id.get(message_id) or self._active_streams.get(message_id)
        if not info:
            return
        info["turn_id"] = turn_id
        # 턴 완료 및 체크포인트 알림이 모두 이 경로로 전달되므로, 중복 렌더링을 방지하기 위해 패널은 1회만 그립니다.
        usage_box = info.get("usage_box")
        if self.render_turn_usage is not None and usage_box is not None and not usage_box.is_deleted \
                and not info.get("usage_drawn"):
            info["usage_drawn"] = True
            usage_box.set_visibility(True)
            with usage_box:
                self.render_turn_usage(turn_id)
        card_updates.show_turn_actions(
            info, changed,
            can_fork=self.on_fork_turn is not None,
            can_draft_skill=self.on_draft_skill is not None,
            can_open_changes=self.on_open_turn_changes is not None,
        )

    @staticmethod
    async def _turn_callback(
        callback: Optional[Callable[[str], Coroutine[None, None, None]]], info: Dict[str, Any],
    ) -> None:
        """결론 카드 버튼: 이 카드의 턴 ID 로 콜백을 부릅니다. 턴이 아직 연결되지 않았으면 아무것도 하지 않습니다."""
        turn_id = info.get("turn_id")
        if turn_id and callback is not None:
            await callback(turn_id)
