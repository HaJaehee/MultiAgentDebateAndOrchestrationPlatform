"""화면 목록의 시각(`app.ui.shared.page.local_time`)은 이 PC 의 시간대로 적습니다.

DB 에서 읽은 시각은 시간대가 없는 UTC 입니다. 예전에는 그것을 PC 시각으로 여겨, 한국에서는 쉬운 화면
홈과 체험 화면의 시각이 9시간 이르게 나왔습니다(15:24 가 06:24).
"""

from datetime import datetime, timedelta, timezone

from app.ui.shared.page import local_time


def _pc(value: datetime) -> datetime:
    return value.astimezone()  # 인자 없는 astimezone(): 이 PC 의 시간대


def test_naive_value_from_the_db_is_utc():
    aware = datetime(2026, 3, 4, 6, 24, tzinfo=timezone.utc)
    naive = aware.replace(tzinfo=None)  # SQLite 가 돌려주는 모양
    assert local_time(naive) == local_time(aware)
    assert local_time(naive, with_date=False) == _pc(aware).strftime("%H:%M")


def test_other_days_show_the_pc_date_and_time():
    aware = datetime(2026, 3, 4, 23, 50, tzinfo=timezone.utc)
    assert local_time(aware.replace(tzinfo=None)) == _pc(aware).strftime("%m-%d %H:%M")


def test_today_in_the_pc_time_zone_says_today():
    now = datetime.now(timezone.utc) - timedelta(minutes=1)
    expected = _pc(now)
    label = local_time(now.replace(tzinfo=None))
    if expected.date() == datetime.now().astimezone().date():
        assert label == expected.strftime("오늘 %H:%M")


def test_missing_value_is_blank():
    assert local_time(None) == ""
