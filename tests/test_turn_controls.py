"""턴 제어 카드 공용 처리 (`app.ui.shared.turn_controls`).

전문가·체험·쉬운 화면이 같은 함수로 승인 카드의 답을 러너에 넘깁니다. 받아들여지지 않은 답은 카드를
걷고 안내하며, 틀린 답은 카드를 남겨 고칠 수 있게 합니다.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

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
        _Runner(ValueError("의견을 적어 주세요")), "s1", feed, "p1", "revise", [], "", {},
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
