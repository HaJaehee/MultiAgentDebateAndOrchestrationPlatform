"""턴 제어 카드 공용 처리 (`app.ui.shared.turn_controls`).

전문가·체험·쉬운 화면이 같은 함수로 승인 카드의 답을 러너에 넘깁니다. 받아들여지지 않은 답은 카드를
걷고 안내하며, 틀린 답은 카드를 남겨 고칠 수 있게 합니다.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from app.common.errors import UserInputError
from app.ui.shared import turn_controls as tc


class _Runner:
    def __init__(self, result: Any = True) -> None:
        self.result = result
        self.calls: List[tuple] = []

    def _answer(self, name: str, *args: Any, **kwargs: Any) -> bool:
        self.calls.append((name, args, kwargs))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def resolve_tool_approval(self, *args: Any, **kwargs: Any) -> bool:
        return self._answer("tool", *args, **kwargs)

    def resolve_plan_approval(self, *args: Any, **kwargs: Any) -> bool:
        return self._answer("plan", *args, **kwargs)

    def interject(self, *args: Any, **kwargs: Any) -> bool:
        return self._answer("interject", *args, **kwargs)


class _Feed:
    def __init__(self) -> None:
        self.removed: List[str] = []
        self.cleared: List[str] = []
        self.restored: List[str] = []

    def remove_approval(self, request_id: str) -> None:
        self.removed.append(request_id)

    def clear_plan_approval(self, request_id: str) -> None:
        self.cleared.append(request_id)

    def restore_input(self, text: str) -> None:
        self.restored.append(text)


@pytest.fixture
def notices(monkeypatch) -> List[Dict[str, Any]]:
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(tc.ui, "notify", lambda message, **kw: seen.append({"message": message, **kw}))
    return seen


def test_accepted_tool_answer_passes_through_and_keeps_quiet(notices):
    runner, feed = _Runner(True), _Feed()
    assert tc.answer_tool_approval(
        runner, "s1", feed, "r1", "allow", ["once"], "ok", approver="local", stale_message="늦음",
    ) is True
    assert runner.calls == [("tool", ("s1", "r1", "allow"), {"scope": ["once"], "reason": "ok", "approver": "local"})]
    assert feed.removed == [] and notices == []


def test_stale_answers_drop_the_card_and_say_so(notices):
    feed = _Feed()
    assert tc.answer_tool_approval(
        _Runner(False), "s1", feed, "r1", "allow", [], "", approver="remote", stale_message="늦음",
        position="bottom-right",
    ) is False
    assert tc.answer_plan_approval(
        _Runner(False), "s1", feed, "p1", "approve", [], "", {}, approver="remote", stale_message="끝남",
    ) is False
    assert feed.removed == ["r1"] and feed.cleared == ["p1"]
    assert notices == [
        {"message": "늦음", "type": "warning", "position": "bottom-right"},
        {"message": "끝남", "type": "warning"},
    ]


def test_wrong_answers_keep_the_card_so_it_can_be_fixed(notices):
    feed = _Feed()
    assert tc.answer_plan_approval(
        _Runner(UserInputError("의견을 적어 주세요")), "s1", feed, "p1", "revise", [], "", {},
        approver="local", stale_message="끝남",
    ) is False
    assert feed.cleared == []
    assert notices == [{"message": "의견을 적어 주세요", "type": "warning", "multi_line": True}]


def test_stale_answer_without_a_feed_still_tells_the_user(notices):
    assert tc.answer_tool_approval(
        _Runner(False), "s1", None, "r1", "deny", [], "", approver="remote", stale_message="늦음",
    ) is False
    assert [n["message"] for n in notices] == ["늦음"]


def test_late_interjection_goes_back_to_the_input(notices):
    feed = _Feed()
    assert tc.interject_or_restore(_Runner(True), "s1", feed, "보안도 봐 주세요", gone_message="끝남") is True
    assert feed.restored == [] and notices == []
    assert tc.interject_or_restore(_Runner(False), "s1", feed, "보안도 봐 주세요", gone_message="끝남") is False
    assert feed.restored == ["보안도 봐 주세요"]
    assert notices == [{"message": "끝남", "type": "warning"}]


def test_viewer_check_treats_unknown_clients_as_remote():
    assert tc.is_server_pc_viewer(object()) is False
    assert tc.approver_of(True) == "local" and tc.approver_of(False) == "remote"


# ---------------------------------------------------------------- 턴 시작·재개·정지·한도 결정

TEXTS = tc.TurnTexts(
    running="진행 중", start_failed="시작 못 함", resume_failed="재개 못 함", resume_stale="이미 처리됨",
    decision_stale="결정 늦음", stop_requested="정지 요청함", no_run="토론 없음",
    error_badge="오류", idle_badge="대기", position="bottom-right",
)


class _TurnRunner:
    """시작·재개·정지·결정을 기록하는 러너 대역. `fail` 이면 시작·재개가 그 예외를 냅니다."""

    def __init__(self, *, running: bool = False, fail: Exception | None = None, accept: bool = True) -> None:
        self.running, self.fail, self.accept = running, fail, accept
        self.calls: List[tuple] = []

    def is_running(self, session_id: str) -> bool:
        return self.running

    def start(self, *args: Any, **kwargs: Any) -> str:
        self.calls.append(("start", args, kwargs))
        if self.fail:
            raise self.fail
        return "run"

    def resume(self, *args: Any, **kwargs: Any) -> str:
        self.calls.append(("resume", args, kwargs))
        if self.fail:
            raise self.fail
        return "run"

    def request_stop(self, session_id: str) -> bool:
        self.calls.append(("stop", session_id))
        return self.accept

    def resolve_decision(self, *args: Any) -> bool:
        self.calls.append(("decide", args))
        return self.accept


class _TurnFeed:
    def __init__(self) -> None:
        self.busy: List[tuple] = []
        self.unfinished: List[Any] = []
        self.cleared_budget: List[Any] = []

    def set_busy(self, busy: bool, status: str = "", badge: str = "") -> None:
        self.busy.append((busy, status, badge))

    def set_unfinished_turn(self, info: Any) -> None:
        self.unfinished.append(info)

    def clear_budget_request(self, request_id: Any = None) -> None:
        self.cleared_budget.append(request_id)


class _Info:
    def __init__(self, turn_id: str = "t1", workspace_dir: str = "") -> None:
        self.turn_id, self.prompt, self.workspace_dir = turn_id, "원래 요청", workspace_dir

    def to_dict(self) -> Dict[str, Any]:
        return {"turn_id": self.turn_id}


class _NoDb:
    async def __aenter__(self) -> "_NoDb":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


@pytest.fixture
def unfinished(monkeypatch):
    """`unfinished_turn` 이 돌려줄 끊긴 턴을 정합니다."""
    box: Dict[str, Any] = {"info": _Info()}

    async def fake(db, session_id):
        return box["info"]

    monkeypatch.setattr(tc, "unfinished_turn", fake)
    return box


def test_start_hands_the_prompt_over_and_clears_the_unfinished_notice(notices):
    runner, feed = _TurnRunner(), _TurnFeed()
    assert tc.start_turn(runner, "s1", feed, "요청", texts=TEXTS, workspace="w", announce_waiting=False) == "run"
    assert runner.calls == [("start", ("s1", "요청"), {"workspace": "w", "announce_waiting": False})]
    assert feed.unfinished == [None] and feed.busy == [] and notices == []


def test_start_refused_while_running_unlocks_the_input(notices):
    runner, feed = _TurnRunner(running=True), _TurnFeed()
    assert tc.start_turn(runner, "s1", feed, "요청", texts=TEXTS) is None
    assert runner.calls == [] and feed.unfinished == []
    assert feed.busy == [(False, "진행 중", "대기")]
    assert notices == [{"message": "진행 중", "type": "warning", "position": "bottom-right"}]


def test_failed_start_unlocks_the_input_and_says_why(notices):
    runner, feed = _TurnRunner(fail=RuntimeError("슬롯 없음")), _TurnFeed()
    assert tc.start_turn(runner, "s1", feed, "요청", texts=TEXTS) is None
    assert feed.busy == [(False, "시작 못 함: 슬롯 없음", "오류")]
    assert notices == [{"message": "시작 못 함: 슬롯 없음", "type": "negative", "position": "bottom-right"}]


@pytest.mark.asyncio
async def test_resume_uses_the_recorded_prompt_and_falls_back_to_the_screen_workspace(notices, unfinished):
    runner, feed = _TurnRunner(), _TurnFeed()
    run, info = await tc.resume_turn(
        runner, _NoDb, "s1", feed, "t1", "continue", texts=TEXTS, workspace="w", announce_waiting=False,
    )
    assert run == "run" and info is unfinished["info"]
    assert runner.calls == [("resume", ("s1", "t1", "continue"),
                             {"user_prompt": "원래 요청", "workspace": "w", "announce_waiting": False})]
    unfinished["info"] = _Info(workspace_dir="기록된 폴더")
    await tc.resume_turn(runner, _NoDb, "s1", feed, "t1", "finish", texts=TEXTS, workspace="w")
    assert runner.calls[-1][2]["workspace"] == "기록된 폴더"
    assert notices == []


@pytest.mark.asyncio
async def test_resume_of_a_handled_turn_refreshes_the_notice_or_calls_the_screen(notices, unfinished):
    runner, feed = _TurnRunner(), _TurnFeed()
    unfinished["info"] = _Info(turn_id="다른 턴")
    assert await tc.resume_turn(runner, _NoDb, "s1", feed, "t1", "continue", texts=TEXTS) is None
    assert feed.unfinished == [{"turn_id": "다른 턴"}] and runner.calls == []

    reloaded: List[str] = []

    async def reload() -> None:
        reloaded.append("s1")

    unfinished["info"] = None
    assert await tc.resume_turn(runner, _NoDb, "s1", feed, "t1", "continue", texts=TEXTS, on_stale=reload) is None
    assert reloaded == ["s1"] and feed.unfinished == [{"turn_id": "다른 턴"}]
    assert [n["message"] for n in notices] == ["이미 처리됨", "이미 처리됨"]


@pytest.mark.asyncio
async def test_failed_resume_unlocks_and_brings_the_notice_back(notices, unfinished):
    runner, feed = _TurnRunner(fail=RuntimeError("꺼짐")), _TurnFeed()
    assert await tc.resume_turn(runner, _NoDb, "s1", feed, "t1", "continue", texts=TEXTS) is None
    assert feed.busy == [(False, "재개 못 함: 꺼짐", "오류")]
    assert feed.unfinished == [{"turn_id": "t1"}]
    assert notices[0]["type"] == "negative"


@pytest.mark.asyncio
async def test_resume_refused_while_running(notices, unfinished):
    runner, feed = _TurnRunner(running=True), _TurnFeed()
    assert await tc.resume_turn(runner, _NoDb, "s1", feed, "t1", "continue", texts=TEXTS) is None
    assert runner.calls == [] and [n["message"] for n in notices] == ["진행 중"]


def test_stop_tells_the_user_or_releases_the_pending_stop(notices):
    feed = _TurnFeed()
    assert tc.request_stop(_TurnRunner(), "s1", feed, texts=TEXTS) is True
    assert feed.busy == [] and notices == [{"message": "정지 요청함", "position": "bottom-right"}]
    assert tc.request_stop(_TurnRunner(accept=False), "s1", feed, texts=TEXTS) is False
    assert tc.request_stop(_TurnRunner(), None, feed, texts=TEXTS) is False
    assert feed.busy == [(False, "토론 없음", "대기")] * 2

    quiet = tc.TurnTexts(**{**TEXTS.__dict__, "stop_requested": None})
    notices.clear()
    assert tc.request_stop(_TurnRunner(), "s1", feed, texts=quiet) is True
    assert notices == []


def test_late_decision_drops_the_limit_bar_and_says_so(notices):
    feed = _TurnFeed()
    runner = _TurnRunner()
    assert tc.answer_decision(runner, "s1", feed, 5, "r1", texts=TEXTS) is True
    assert runner.calls == [("decide", ("s1", 5, "r1"))] and feed.cleared_budget == [] and notices == []
    assert tc.answer_decision(_TurnRunner(accept=False), "s1", feed, 0, "", texts=TEXTS) is False
    assert tc.answer_decision(_TurnRunner(), None, feed, 0, "r2", texts=TEXTS) is False
    assert feed.cleared_budget == [None, "r2"]
    assert [n["message"] for n in notices] == ["결정 늦음", "결정 늦음"]
