"""전문가 화면이 대화 하나를 그리고 그 설정을 저장하는 일.

- **다시 그리기** (`load`): DB 기록(`SessionRecords.load`)에 진행 중인 토론의 스냅샷을 얹어 로스터·피드·산출물
  뷰어를 다시 세웁니다. 끝난 토론의 스냅샷은 보지 않습니다 — 지난 턴의 산출물이 DB 기록을 덮어쓰기 때문입니다.
- **저장**: 로스터에서 바꾼 대화 설정, 도구 규칙, 결정 장부 편집, 고정된 에이전트 구성의 재동기화.

화면의 부품(로스터·피드·뷰어·사이드바·실행 구독)은 `ExpertPage` 가 만들어 두고, 여기서는 `page` 로 읽습니다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

from nicegui import ui

from app.orchestration.graphs.graph_run import GraphRunTracker, last_graph_turn, node_labels
from app.orchestration.session_title import DEFAULT_SESSION_TITLE
from app.orchestration.strategies import resolve_strategy_name
from app.services.session_records import SessionRecord, SessionSettings
from app.ui.components.artifact_viewer import merge_artifacts
from app.ui.feed_messages import merge_live_messages

if TYPE_CHECKING:
    from app.ui.expert.page import ExpertPage


class SessionView:
    def __init__(self, page: "ExpertPage") -> None:
        self.page = page

    # ------------------------------------------------------------ 설정 저장

    def settings(self) -> SessionSettings:
        """로스터에서 고른 지금의 대화 설정."""
        roster = self.page.roster_control
        state = roster.state
        return SessionSettings(
            active_agents=roster.get_active_agent_keys(),
            known_agents=roster.known_agent_keys(),
            strategy=state.strategy_name,
            max_rounds=state.max_rounds,
            round_mode=state.round_mode,
            safety_max_rounds=state.safety_max_rounds,
            parallel_limit=state.parallel_limit,
            converge_early=state.converge_early,
            token_budget=state.token_budget,
            ask_user=state.ask_user,
            project_instructions=state.project_instructions,
            sub_debates=state.sub_debates,
            sub_debate_rounds=state.sub_debate_rounds,
            tool_mode=state.tool_mode,
            custom_instructions=state.custom_instructions,
            workspace_dir=state.workspace_dir,
            graph_id=state.graph_id,
        )

    async def create(self, title: str = DEFAULT_SESSION_TITLE) -> str:
        """지금 로스터 설정으로 새 대화를 만듭니다. 그 대화의 id."""
        return await self.page.sessions.create(title, self.settings())

    async def on_config_changed(self) -> None:
        page = self.page
        if not page.current_session_id:
            return
        agent_count_changed = await page.sessions.save_settings(page.current_session_id, self.settings())
        # 도구 보안 모드는 진행 중인 턴에도 바로 걸립니다 (다음 도구 호출부터).
        page.runner.set_tool_mode(page.current_session_id, page.roster_control.state.tool_mode)
        # 세션 카드의 'N Agents'는 해당 대화에 실제 참여하는 에이전트 수(활성화된 에이전트, 그래프
        # 토론의 경우 그래프에 배치된 에이전트)를 표시합니다. 세션 목록을 갱신하지 않으면 세션 생성 시점의
        # 초기값(전원 활성화)이 첫 발언 전까지 잔존하여, 참여 변경이나 그래프 선택이 즉시 반영되지 않았습니다.
        # 본 함수는 지침 텍스트 수정 시에도 호출되므로, 실제 참여자 수에 변동이 발생했을 때만 목록을 다시 렌더링합니다.
        if agent_count_changed:
            await page.sidebar.refresh_list()

    async def on_resync_agents(self) -> None:
        """잠긴 대화가 고정해 둔 에이전트 구성을 현재 conf.json 값으로 다시 맞춥니다.

        대화가 자기완결적으로 스냅샷을 유지하는 데 따른 조치입니다. 엔드포인트나 API 키가 바뀌면
        기존 대화가 유효하지 않은 주소를 계속 호출하게 되므로, 페르소나는 유지한 채 연결·운영 설정만 다시 고정합니다.
        """
        page = self.page
        if not page.current_session_id:
            return
        resynced = await page.sessions.resync_agents(page.current_session_id, page.roster_control.state.agent_pool)
        if resynced is None:
            return
        updated = resynced.updated
        page.roster_control.set_session_agents(resynced.agents)
        page.roster_control.refresh_agent_cards(resynced.personas)
        if updated:
            ui.notify(
                f"에이전트 {len(updated)}개의 모델·엔드포인트·도구 설정을 conf.json 값으로 "
                f"갱신하였습니다 ({', '.join(sorted(updated))}). 페르소나는 유지됩니다.",
                type="positive", position="bottom-right", multi_line=True,
            )
        else:
            ui.notify(
                "갱신할 에이전트가 없습니다. 본 세션의 에이전트가 모두 conf.json에서 "
                "삭제되었습니다.",
                type="warning", position="bottom-right", multi_line=True,
            )

    async def on_tool_rules_changed(self, grants: List[str], denials: List[str]) -> None:
        """로스터의 규칙 창에서 지운 결과를 저장합니다.

        토론이 실행 중인 경우 해당 게이트가 직접 저장합니다 (UI의 지연된 목록이 신규 규칙을
        덮어쓰지 않도록). 실행 중이지 않은 경우 세션 엔티티에 직접 기록합니다.
        """
        page = self.page
        if not page.current_session_id:
            return
        if await page.runner.set_tool_rules(page.current_session_id, grants, denials):
            return
        await page.sessions.save_tool_rules(page.current_session_id, grants, denials)

    async def on_ledger_edited(self, expected: str, ledger: str) -> Optional[str]:
        """로스터에서 수정한 결정 장부를 저장하고, 변경 요약 안내를 피드에 발행합니다 (ADR-038).

        반환값은 저장 완료된 결정 장부 본문입니다. 신규 추가된 쟁점에 고정 번호가 새로 부여되므로(ADR-051) 입력한 텍스트와 다를 수 있습니다.
        """
        page = self.page
        if not page.current_session_id:
            return None
        saved = await page.turns.save_ledger_edit(page.current_session_id, expected, ledger)
        if saved is None:
            return None
        page.chat_feed.append_message(saved.note)
        page.chat_feed.add_ledger_revision(saved.revision)
        return saved.ledger

    # ------------------------------------------------------------ 다시 그리기

    async def load(self, sid: str) -> None:
        """세션 화면을 DB 기록과 진행 중인 토론 스냅샷으로 다시 구성합니다."""
        page = self.page
        feed = page.chat_feed
        page.binding.detach()
        page.events.graph_tracker = None
        feed.clear()
        page.artifact_viewer.render_artifacts([])

        record = await page.sessions.load(sid, page.roster_control.state.agent_pool)
        if record.session is not None:
            self._show_roster(sid, record)

        # 진행 중인 토론이 있으면, 아직 DB에 커밋되지 않은 발언까지 반영합니다.
        # 종료된 토론은 모든 내용이 DB에 저장되어 있으므로 스냅샷을 참조하지 않습니다.
        # (스냅샷을 계속 신뢰하면 지난 턴의 산출물이 DB 기록을 덮어씁니다.)
        run = page.runner.get(sid)
        running = run is not None and run.status == "running"
        snapshot: Dict[str, Any] = run.snapshot() if running else {}
        messages, artifacts = record.messages, record.artifacts
        streaming_ids: Set[str] = set()
        if running:
            messages, streaming_ids = merge_live_messages(messages, snapshot)
            if snapshot["artifacts"]:
                # 스냅샷은 이번 턴 것뿐입니다. 덮어쓰면 이전 턴 산출물이 화면에서 사라집니다.
                artifacts = merge_artifacts(artifacts, snapshot["artifacts"])

        self._show_graph_run(record.graph_spec, messages, snapshot if running else None)

        feed.set_ledger_revisions(record.ledger_revisions, record.ledger_text, record.converged_rounds)
        if running and snapshot.get("phase") == "synthesizing":
            feed.set_ledger_synthesizing(snapshot.get("turn_id"))
        if messages:
            # 완료된 이전 턴의 라운드 묶음은 접은 상태로, 현재 진행 중인 턴은 마지막 라운드 묶음만 펼친 상태로 초기화합니다.
            feed.render_all(
                messages, streaming_ids=streaming_ids, live_turn_id=run.turn_id if running else None,
            )
            # 결론 카드마다 그 턴이 작업 공간에서 바꾼 파일 수 (`TurnModel.checkpoint`).
            for message_id, turn_id, changed in record.closing_cards:
                feed.set_turn_actions(message_id, turn_id, changed)
        if artifacts:
            page.artifact_viewer.render_artifacts(artifacts)

        page.roster_control.refresh_mcp_lock()

        feed.set_single_speech(running and bool(run.retry_target))
        if running:
            self._show_live_run(run, snapshot)
        else:
            feed.set_busy(False, "대기 중", "Ready")
            feed.set_budget_request(None)
        await page.turn_control.refresh_unfinished()

    def _show_roster(self, sid: str, record: SessionRecord) -> None:
        """대화 설정과 참여 에이전트를 로스터에 옮깁니다."""
        s_obj = record.session
        self.page.roster_control.load_from_session(
            active_keys=s_obj.active_agents or [],
            known_keys=s_obj.known_agents or [],
            strategy=resolve_strategy_name(s_obj.strategy),
            max_rounds=s_obj.max_rounds or 3,
            round_mode=getattr(s_obj, "round_mode", "fixed") or "fixed",
            safety_max_rounds=getattr(s_obj, "safety_max_rounds", 10) or 10,
            parallel_limit=s_obj.parallel_limit or 3,
            converge_early=bool(s_obj.converge_early),
            token_budget=s_obj.token_budget or 0,
            ask_user=bool(s_obj.ask_user),
            project_instructions=bool(s_obj.project_instructions),
            sub_debates=bool(s_obj.sub_debates),
            sub_debate_rounds=s_obj.sub_debate_rounds,
            tool_mode=s_obj.tool_mode or "",
            tool_grants=list(s_obj.tool_grants or []),
            tool_denials=list(s_obj.tool_denials or []),
            instructions=s_obj.custom_instructions or "",
            session_id=sid,
            personas_locked=bool(s_obj.personas_locked),
            personas=record.personas,
            workspace_dir=s_obj.workspace_dir or "",
            session_agents=record.frozen_agents,
            decision_ledger=s_obj.decision_ledger or "",
            graph_id=s_obj.graph_id or "",
        )

    def _show_graph_run(
        self, graph_spec: Optional[Dict[str, Any]], messages: List[Dict[str, Any]], snapshot: Optional[Dict[str, Any]],
    ) -> None:
        """그래프 토론의 실행 표시와 노드 배지. `snapshot` 은 진행 중인 토론일 때만 줍니다."""
        page = self.page
        # 실행 중인 경우 러너가 관리하는 그래프 및 진행 상태를, 끝났으면 그 턴에 고정한
        # 그래프(`sessions.graph_snapshot`)와 기록을 씁니다.
        running = snapshot is not None
        graph_state = snapshot.get("graph") if running else None
        if graph_state and graph_state.get("spec"):
            graph_spec = graph_state["spec"]
        page.chat_feed.set_graph_labels(node_labels(graph_spec))
        if graph_spec:
            # 실행 중인 경우 러너가 수집한 현재 턴 발언을 참조합니다. DB 기록을 합성 발언으로 잘라 내면, 합성이
            # 막 기록되고 턴이 아직 닫히지 않은 순간에 이번 턴이 통째로 "지난 턴" 쪽으로 넘어갑니다.
            history = snapshot["messages"] if running else last_graph_turn(messages, running=False)
            page.events.graph_tracker = GraphRunTracker.from_history(graph_spec, history, state=graph_state)
        page.roster_control.set_graph_run(page.events.graph_tracker, active=running)

    def _show_live_run(self, run: Any, snapshot: Dict[str, Any]) -> None:
        """진행 중인 토론의 상태 줄과 기다리는 요청을 다시 띄우고 이벤트를 잇습니다."""
        feed = self.page.chat_feed
        feed.set_busy(run.busy, run.status_text, run.round_info)
        # 새로고침 뒤에도 "정지 중" 이라는 사실이 남아 있어야, 이미 접수된
        # 요청을 다시 누르지 않습니다.
        feed.set_stop_pending(bool(snapshot["stop_requested"]))
        # 사용자 응답을 대기 중인 요청은 UI가 아닌 활성 토론 인스턴스가 관리합니다. 새로
        # 진입한 클라이언트 화면에서도 동일한 선택지를 표시하여 새로고침 시에도 응답 통로를 보존합니다.
        feed.set_decision_request(snapshot.get("decision_request"))
        feed.set_approvals(snapshot.get("tool_approvals"))
        feed.set_questions(snapshot.get("user_questions"))
        feed.set_plan_approval(snapshot.get("plan_approval"))
        # 이번 턴에 갱신된 장부는 턴이 끝나야 DB 에 들어갑니다.
        if snapshot.get("decision_ledger") is not None:
            self.page.roster_control.set_decision_ledger(snapshot["decision_ledger"])
        self.page.binding.attach(run)
