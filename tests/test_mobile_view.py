"""휴대폰 화면(app/ui/mobile)의 고르는 규칙과 경로."""

from datetime import datetime, timedelta, timezone

from app.common.routes import MOBILE_PAGE, mobile_url
from app.ui.mobile.view import recent_turns, short_time, strategy_label


def _m(i, turn):
    return {"id": f"m{i}", "turn_id": turn}


def test_recent_turns_keeps_the_last_turns_and_counts_the_rest():
    msgs = [_m(1, "a"), _m(2, "a"), _m(3, "b"), _m(4, "c"), _m(5, "c")]
    shown, hidden = recent_turns(msgs, 2)
    assert [m["id"] for m in shown] == ["m3", "m4", "m5"] and hidden == 1
    shown, hidden = recent_turns(msgs, 5)
    assert len(shown) == 5 and hidden == 0


def test_messages_without_a_turn_id_stay_with_the_turn_before_them():
    msgs = [_m(1, None), _m(2, None), _m(3, "a"), _m(4, None), _m(5, "b")]
    shown, hidden = recent_turns(msgs, 2)
    assert [m["id"] for m in shown] == ["m3", "m4", "m5"], "턴 ID 없는 m4 는 턴 a 에 붙습니다"
    assert hidden == 1, "맨 앞의 턴 ID 없는 발언은 한 턴으로 셉니다"


def test_recent_turns_shows_at_least_one_turn_and_handles_empty():
    assert recent_turns([], 2) == ([], 0)
    shown, hidden = recent_turns([_m(1, "a"), _m(2, "b")], 0)
    assert [m["id"] for m in shown] == ["m2"] and hidden == 1


def test_strategy_label_drops_the_english_name():
    assert strategy_label("sequential_debate") == "순차 토론"
    assert strategy_label("single_agent_chat") == "단일 에이전트 채팅"


def test_short_time_is_clock_only_for_today():
    # 이 PC 의 시간대로 정오. 기록은 SQLite 처럼 시간대 없는 UTC 벽시계로 줍니다.
    now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    today = (now - timedelta(minutes=30)).astimezone(timezone.utc).replace(tzinfo=None)
    older = today - timedelta(days=3)
    assert len(short_time(today, now)) == 5 and ":" in short_time(today, now)
    assert len(short_time(older, now)) == len("12-10 14:30")
    assert short_time(older.isoformat(), now) == short_time(older, now)
    assert short_time(None) == "" and short_time("not a date") == ""


def test_mobile_urls():
    assert mobile_url() == MOBILE_PAGE == "/mobile"
    assert mobile_url("abc") == "/mobile/abc"


# ---------------------------------------------------------------------------- 원격 승인·개입 제어기


import pytest
from types import SimpleNamespace

from app.common.events import EventType
from app.ui.mobile.actions import MobileActions
from app.ui.mobile.page import MobileSessionPage


def _fake_client(host: str, *, via_proxy: bool = False):
    state = {"mado_via_proxy": True} if via_proxy else {}
    req = SimpleNamespace(client=SimpleNamespace(host=host), scope={"state": state}, headers={})
    return SimpleNamespace(request=req, on_delete=lambda _cb: None)


class _StubApprovals:
    def __init__(self) -> None:
        self._cards = {}

    def set_approvals(self, items) -> None:
        self._cards = {k: v for k, v in self._cards.items() if v.get("kind") == "question"}
        for it in items or []:
            self.add_approval(it)

    def set_questions(self, items) -> None:
        self._cards = {k: v for k, v in self._cards.items() if v.get("kind") != "question"}
        for it in items or []:
            self.add_question(it)

    def add_approval(self, info) -> None:
        self._cards[info["id"]] = {"kind": "tool", "info": info}

    def add_question(self, info) -> None:
        self._cards[info["id"]] = {"kind": "question", "info": info}

    def remove_approval(self, request_id) -> None:
        self._cards.pop(request_id, None)

    def tick_countdowns(self) -> None:
        pass


class _StubPlan:
    def __init__(self) -> None:
        self._card = None

    def set_plan_approval(self, info) -> None:
        self._card = dict(info) if info else None

    def clear_plan_approval(self, request_id=None) -> None:
        if not request_id or (self._card and self._card.get("id") == request_id):
            self._card = None

    def tick_countdown(self) -> None:
        pass


class _StubDecision:
    def __init__(self) -> None:
        self._request = None

    def set_request(self, info) -> None:
        self._request = dict(info) if info else None

    def clear_request(self, request_id=None) -> None:
        if not request_id or (self._request and self._request.get("id") == request_id):
            self._request = None

    def tick_countdown(self) -> None:
        pass


class _StubRunner:
    def __init__(self) -> None:
        self.calls = []
        self.abort_result = {
            "turn_id": "t-1",
            "message_ids": ["m1", "m2"],
            "artifact_ids": ["a1"],
            "prompt": "원래 요청",
            "retry_target": None,
        }

    def resolve_tool_approval(self, sid, rid, decision, **kw):
        self.calls.append(("tool", sid, rid, decision, kw["approver"]))
        return True

    def resolve_plan_approval(self, sid, rid, decision, **kw):
        self.calls.append(("plan", sid, rid, decision, kw["approver"]))
        return True

    def resolve_user_question(self, sid, rid, answer, **kw):
        self.calls.append(("question", sid, rid, answer, kw["approver"]))
        return True

    def resolve_decision(self, sid, extra, rid):
        self.calls.append(("decision", sid, extra, rid))
        return True

    async def abort(self, sid):
        self.calls.append(("abort", sid))
        return self.abort_result


@pytest.mark.asyncio
async def test_mobile_actions_events_security_and_confirm_abort(monkeypatch):
    from nicegui import ui

    monkeypatch.setattr(ui, "notify", lambda *a, **kw: None)
    runner = _StubRunner()
    changes = []
    aborted_prompts = []

    async def on_aborted(prompt: str) -> None:
        aborted_prompts.append(prompt)

    actions = MobileActions(
        session_id="s1",
        runner=runner,
        client=_fake_client("10.0.0.25"),
        alive=lambda: True,
        style_for=lambda _k: {"color": "indigo"},
        on_changed=lambda: changes.append(True),
        on_aborted=on_aborted,
    )
    actions.approvals = _StubApprovals()
    actions.plan = _StubPlan()
    actions.decision = _StubDecision()

    # 원격 접속은 viewer_is_local() == False, 프록시 루프백도 False.
    assert actions.viewer_is_local() is False
    actions.client = _fake_client("127.0.0.1", via_proxy=True)
    assert actions.viewer_is_local() is False

    # 스냅샷 동기화 및 이벤트 반영.
    actions.sync_snapshot({
        "tool_approvals": [{"id": "t1"}],
        "user_questions": [{"id": "q1"}],
        "plan_approval": {"id": "p1"},
        "decision_request": {"id": "d1", "kind": "tool_budget"},
    })
    assert actions.pending_count() == 4

    assert actions.handle_event({"type": EventType.TOOL_APPROVAL_RESOLVED, "id": "t1"}) is True
    assert actions.pending_count() == 3
    assert actions.handle_event({"type": EventType.TOOL_BUDGET_RESOLVED, "id": "d1"}) is True
    assert actions.pending_count() == 2
    assert actions.handle_event({"type": EventType.CONTEXT_WINDOW_EXHAUSTED, "id": "d2", "kind": "context_window"}) is True
    assert actions.pending_count() == 3

    # 원격 승인 응답은 approver="remote" 로 전달됩니다.
    assert await actions._on_tool_approval("t1", "allow_once", [], "") is True
    assert await actions._on_plan_approval("p1", "approve", [], "", {}) is True
    assert await actions._on_user_question("q1", "네") is True
    await actions._on_decision(5, "d2")
    assert ("tool", "s1", "t1", "allow_once", "remote") in runner.calls
    assert ("plan", "s1", "p1", "approve", "remote") in runner.calls
    assert ("question", "s1", "q1", "네", "remote") in runner.calls
    assert ("decision", "s1", 5, "d2") in runner.calls

    # 긴급 종료 확인 다이얼로그 확정 → runner.abort + turns.discard + on_aborted 호출.
    discarded = []

    async def fake_discard(sid, msg_ids, art_ids, turn_id=None):
        discarded.append((sid, msg_ids, art_ids, turn_id))

    monkeypatch.setattr(actions.turns, "discard", fake_discard)
    closed = []
    actions._abort_dialog = SimpleNamespace(close=lambda: closed.append(True), open=lambda: None, is_deleted=False)

    await actions._confirm_abort()
    assert closed == [True]
    assert ("abort", "s1") in runner.calls
    assert discarded == [("s1", ["m1", "m2"], ["a1"], "t-1")]
    assert aborted_prompts == ["원래 요청"]
    assert actions.pending_count() == 0

    # RUN_FINISHED 이벤트는 남은 카드를 모두 정리합니다.
    actions.handle_event({"type": EventType.PLAN_APPROVAL_REQUESTED, "id": "p2"})
    assert actions.pending_count() == 1
    actions.handle_event({"type": EventType.RUN_FINISHED})
    assert actions.pending_count() == 0


@pytest.mark.asyncio
async def test_mobile_session_page_send_interject_and_followup(monkeypatch):
    from nicegui import ui

    monkeypatch.setattr(ui, "notify", lambda *a, **kw: None)
    monkeypatch.setattr(type(ui.context), "client", property(lambda _self: _fake_client("10.0.0.25")))

    # initial_tab 정규화 확인.
    p_action = MobileSessionPage("s1", initial_tab="action")
    assert p_action._active_tab == "action"
    p_bad = MobileSessionPage("s1", initial_tab="invalid")
    assert p_bad._active_tab == "feed"

    # 진행 중일 때는 interject, 유휴일 때는 start_turn(workspace=..., attended=True).
    sent = []

    class _FakeRunner:
        def __init__(self) -> None:
            self.running = True

        def is_running(self, _sid):
            return self.running

        def interject(self, sid, text):
            sent.append(("interject", sid, text))
            return True

        def start(self, sid, prompt, **kw):
            sent.append(("start", sid, prompt, kw))
            return SimpleNamespace(status="running")

        def request_stop(self, sid):
            sent.append(("stop", sid))
            return True

    fake_runner = _FakeRunner()
    p_action.runner = fake_runner
    p_action._workspace_dir = "/ws/demo"
    p_action.prompt_input = SimpleNamespace(value="진행 중 메모", is_deleted=False)
    loaded = []

    async def fake_load():
        loaded.append(True)

    p_action.load = fake_load

    await p_action._on_send()
    assert sent[-1] == ("interject", "s1", "진행 중 메모")
    assert p_action.prompt_input.value == ""

    await p_action._on_stop()
    assert sent[-1] == ("stop", "s1")

    fake_runner.running = False
    p_action.prompt_input.value = "후속 질문입니다"
    await p_action._on_send()
    assert sent[-1] == ("start", "s1", "후속 질문입니다", {"workspace": "/ws/demo", "attended": True})
    assert loaded == [True]

