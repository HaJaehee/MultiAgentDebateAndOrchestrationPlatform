"""발언 모아 보기 창의 필터링 규칙 테스트 (`app/ui/focus/filter.py`)."""

from app.common.events import EventType
from app.ui.focus.filter import FocusFilter, latest_turn_id, parse_agent_keys, speaker_line


def _msg(msg_id, sender, turn="t1"):
    return {"id": msg_id, "sender_key": sender, "turn_id": turn, "content": ""}


def test_parse_agent_keys_keeps_order_and_drops_blanks_and_repeats():
    assert parse_agent_keys(" coder, critic,,coder ") == ["coder", "critic"]
    assert parse_agent_keys("") == []


def test_select_keeps_chosen_agents_and_requests():
    messages = [_msg("u1", "user"), _msg("o1", "orchestrator"), _msg("c1", "coder"), _msg("x1", "critic")]
    assert [m["id"] for m in FocusFilter(["coder"]).select(messages)] == ["u1", "c1"]
    assert [m["id"] for m in FocusFilter(["coder"], with_requests=False).select(messages)] == ["c1"]
    assert [m["id"] for m in FocusFilter(["critic", "coder"]).select(messages)] == ["u1", "c1", "x1"]


def test_latest_turn_only_uses_the_last_turn_of_the_whole_record():
    messages = [_msg("u1", "user", "t1"), _msg("c1", "coder", "t1"), _msg("u2", "user", "t2"), _msg("o2", "orchestrator", "t2")]
    # 선택한 에이전트가 마지막 턴에서 아직 발언하지 않았더라도 이전 턴의 발언을 대신 가져오지 않습니다.
    assert [m["id"] for m in FocusFilter(["coder"], latest_turn_only=True).select(messages)] == ["u2"]
    assert latest_turn_id(messages) == "t2"
    assert latest_turn_id([{"id": "old", "sender_key": "user"}]) is None


def test_chunks_follow_the_stream_start_of_a_chosen_agent():
    focus = FocusFilter(["coder"])
    start = {"type": EventType.MESSAGE_STREAM_START, "message": _msg("c1", "coder")}
    other = {"type": EventType.MESSAGE_STREAM_START, "message": _msg("x1", "critic")}
    assert focus.accepts(start)
    assert not focus.accepts(other)
    assert focus.accepts({"type": EventType.MESSAGE_STREAM_CHUNK, "message_id": "c1", "delta": "a"})
    assert not focus.accepts({"type": EventType.MESSAGE_STREAM_CHUNK, "message_id": "x1", "delta": "b"})
    assert focus.accepts({"type": EventType.LLM_FALLBACK, "message_id": "c1"})
    # 발언이 끝나면 추적을 해제합니다. 이후 뒤늦게 도착한 스트리밍 청크는 반영하지 않습니다.
    assert focus.accepts({"type": EventType.MESSAGE_ADDED, "message": _msg("c1", "coder")})
    assert not focus.accepts({"type": EventType.MESSAGE_STREAM_CHUNK, "message_id": "c1", "delta": "late"})
    assert focus.tracked == set()


def test_message_added_without_stream_and_other_events():
    focus = FocusFilter(["coder"])
    assert focus.accepts({"type": EventType.MESSAGE_ADDED, "message": _msg("u1", "user")})
    assert not focus.accepts({"type": EventType.MESSAGE_ADDED, "message": _msg("o1", "orchestrator")})
    assert not focus.accepts({"type": EventType.ROUND_STARTED, "round": 1})


def test_track_on_attach_mid_stream_only_takes_shown_messages():
    focus = FocusFilter(["coder"])
    messages = [_msg("c1", "coder"), _msg("x1", "critic")]
    focus.track({"c1", "x1"}, messages)
    assert focus.tracked == {"c1"}
    assert focus.accepts({"type": EventType.MESSAGE_STREAM_CHUNK, "message_id": "c1", "delta": "a"})


def test_speaker_line():
    assert speaker_line({"type": EventType.STATUS_CHANGED, "speaker": "System Architect"}) == "System Architect 발언 중"
    assert speaker_line({"type": EventType.STATUS_CHANGED, "status": "synthesizing"}) == "결론 합성 중"
    assert speaker_line({"type": EventType.ROUND_STARTED}) is None
