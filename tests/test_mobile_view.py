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
