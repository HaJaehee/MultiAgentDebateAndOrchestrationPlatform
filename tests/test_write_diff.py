"""쓰기 도구 호출별 실시간 변경 diff 기록 및 표시 테스트 (ADR-066).

1. 쓰기 전후 비교 및 diff 렌더링 (`write_diff`·`code_diff`·`diff_viewer`): 변경 구간 ±3줄 문맥, 헝크 구분선(`⋯ N줄 생략 · L행`), 새 파일 앞부분 200줄 상한, 비교 생략·변경 없음 처리.
2. 도구 루프·DB 기록·실행기 스냅샷: 성공한 쓰기 호출에만 `file_change`를 기록(미기록 시 SQL `NULL`)하고, 스트리밍 중인 발언 스냅샷에 도구 호출을 반영.
3. 파일 변경 내역 창의 목록 필터 (`ChangeFilter`).
4. 피드 카드 및 발언 모아 보기 창 연동: 스트리밍 중 도구 카드 즉시 추가, 확정 시 펼침 유지, `FocusFilter`의 `TOOL_EXECUTED` 통과.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from app.agents.llm import write_diff
from app.agents.llm.caller import LLMCaller
from app.common.code_diff import NEW_FILE_PREVIEW_LINES, parse_unified
from app.common.events import EventType
from app.mcp.policy import ToolMeta
from app.orchestration.recording import TurnRecorder
from app.ui.changes.entries import ChangeFilter, call_key, entry_for, status_text, write_tool
from app.ui.components.diff_viewer import (
    UNIFIED,
    change_diff,
    change_message,
    change_summary,
    hunk_label,
    render_change,
    render_diff,
)
from tests.test_turn_restore import _coder, _DiskMCP, _install


def _meta(tool: str = "write_file", **kwargs: Any) -> ToolMeta:
    return ToolMeta(server="filesystem", tool=tool, **kwargs)


def _numbered(n: int, changed: Dict[int, str] | None = None) -> str:
    changed = changed or {}
    return "".join(f"{changed.get(i, f'line {i}')}\n" for i in range(1, n + 1))


def _change(tmp_path, before_text: str | None, after_text: str, name: str = "a.py") -> Dict[str, Any]:
    target = tmp_path / name
    if before_text is not None:
        target.write_text(before_text, encoding="utf-8", newline="\n")
    before = write_diff.read_before(_meta(), {"path": name, "content": after_text}, tmp_path)
    target.write_text(after_text, encoding="utf-8", newline="\n")
    return write_diff.describe_change(before)


# =============================================================== 1. 쓰기 전후 비교


def test_an_edit_keeps_only_the_changed_lines_and_three_around_them(tmp_path):
    change = _change(tmp_path, _numbered(40), _numbered(40, {20: "line 20 고침"}))

    assert change["path"] == "a.py" and not change["new_file"]
    assert (change["added"], change["removed"]) == (1, 1)
    diff = change_diff(change)
    (hunk,) = diff.hunks
    kept = [line.text for line in hunk.lines]
    assert kept[0] == "line 17" and kept[-1] == "line 23", "변경 구간 전후 3줄만 유지됩니다"
    assert "line 1" not in kept and "line 40" not in kept


def test_two_far_edits_are_two_hunks_with_the_gap_between_them(tmp_path):
    change = _change(tmp_path, _numbered(60), _numbered(60, {10: "열", 50: "오십"}))
    diff = change_diff(change)
    assert len(diff.hunks) == 2

    first, prev_end = hunk_label(diff.hunks[0], 1)
    second, _ = hunk_label(diff.hunks[1], prev_end)
    assert first == "⋯ 6줄 생략 · 7행"
    assert second == "⋯ 33줄 생략 · 47행"

    html = render_diff(diff, UNIFIED)
    assert "⋯ 33줄 생략 · 47행" in html
    assert 'title="@@ -47,7 +47,7 @@"' in html, "원본 헝크 헤더는 툴팁으로 유지됩니다"


def test_a_change_at_the_top_of_the_file_has_no_gap():
    diff = parse_unified("@@ -1,4 +1,4 @@\n-a\n+b\n c\n d\n e")
    assert hunk_label(diff.hunks[0], 1) == ("1행", 5)


def test_a_new_file_keeps_its_first_lines_and_counts_the_rest(tmp_path):
    total = NEW_FILE_PREVIEW_LINES + 50
    change = _change(tmp_path, None, _numbered(total))

    assert change["new_file"] and change["added"] == total
    assert change["diff"].count("\n+") == NEW_FILE_PREVIEW_LINES, "저장 시에도 미리 보기 줄 수만큼만 기록합니다"
    diff = change_diff(change)
    assert diff.added == total and diff.omitted == 50 and not diff.truncated
    assert len(diff.hunks[0].lines) == NEW_FILE_PREVIEW_LINES
    assert change_summary(change) == f"새 파일 +{total}"
    html = render_change(change, UNIFIED)
    assert "새 파일" in html and "나머지 50줄은 표시하지 않았습니다" in html


def test_a_new_file_from_git_is_clipped_the_same_way():
    total = NEW_FILE_PREVIEW_LINES + 7
    text = "diff --git a/n.py b/n.py\nnew file mode 100644\n--- /dev/null\n+++ b/n.py\n"
    text += f"@@ -0,0 +1,{total} @@\n" + "\n".join(f"+{i}" for i in range(total)) + "\n"
    diff = parse_unified(text)
    assert diff.added == total and diff.omitted == 7 and not diff.truncated
    assert len(diff.hunks[0].lines) == NEW_FILE_PREVIEW_LINES


def test_a_hunk_cut_short_is_truncated_not_omitted():
    diff = parse_unified("@@ -1,5 +1,5 @@\n a\n-b\n+c")
    assert diff.truncated and diff.omitted == 0


@pytest.mark.parametrize("before, after, note", [
    ("same\n", "same\n", "unchanged"),
    ("no newline", "no newline\n", "unchanged"),
])
def test_writes_that_change_no_line_say_so(tmp_path, before, after, note):
    change = _change(tmp_path, before, after)
    assert change["note"] == note
    assert change_summary(change) == "변경 없음"
    assert "바뀐 줄이 없습니다" in change_message(change)


def test_a_binary_file_is_not_compared(tmp_path):
    (tmp_path / "a.bin").write_bytes(b"\x00\x01")
    before = write_diff.read_before(_meta(), {"path": "a.bin", "content": "x"}, tmp_path)
    (tmp_path / "a.bin").write_bytes(b"\x00\x02")
    change = write_diff.describe_change(before)
    assert change["note"] == "binary" and "바이너리" in change_message(change)


def test_a_huge_file_is_not_compared(tmp_path, monkeypatch):
    monkeypatch.setattr(write_diff, "MAX_COMPARE_CHARS", 10)
    change = _change(tmp_path, "0123456789abc\n", "x\n")
    assert change["note"] == "too_large"


@pytest.mark.parametrize("meta, arguments", [
    (_meta("read_file"), {"path": "a.py"}),
    (_meta(trusted=False), {"path": "a.py", "content": "x"}),
    (_meta(remote_host="example.com"), {"path": "a.py", "content": "x"}),
    (_meta(), {"path": "../outside.py", "content": "x"}),
    (_meta("edit_file"), {"path": "a.py", "edits": [], "dryRun": True}),
    (_meta(), {"content": "x"}),
])
def test_writes_it_cannot_follow_are_skipped(tmp_path, meta, arguments):
    assert write_diff.read_before(meta, arguments, tmp_path) is None


def test_a_long_diff_is_stored_up_to_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(write_diff, "MAX_STORED_DIFF_CHARS", 300)
    change = _change(tmp_path, _numbered(200), "".join(f"고침 {i}\n" for i in range(200)))
    assert len(change["diff"]) < 400 and (change["added"], change["removed"]) == (200, 200)
    diff = change_diff(change)
    assert diff.truncated and diff.added == 200, "추가 줄 수는 잘리기 전의 전체 값을 유지합니다"


# =============================================================== 2. 도구 루프


WRITE = ("write_file", {"path": "a.py", "content": "print('둘')\n"})


async def _run(monkeypatch, workspace, calls, gate=None) -> List[Dict[str, Any]]:
    _install(monkeypatch, [{"content": "파일을 수정합니다", "calls": calls}, {"content": "완료"}])
    logs: List[Dict[str, Any]] = []

    async def on_tool_call(call_log):
        logs.append(call_log)

    await LLMCaller(mcp_manager=_DiskMCP(workspace)).call_agent(
        _coder(), [{"role": "user", "content": "구현"}], on_tool_call=on_tool_call, tool_gate=gate,
    )
    return logs


@pytest.mark.asyncio
async def test_a_successful_write_carries_its_change(monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("print('하나')\n", encoding="utf-8", newline="\n")
    (log,) = await _run(monkeypatch, tmp_path, [WRITE])
    change = log["file_change"]
    assert change["path"] == "a.py" and (change["added"], change["removed"]) == (1, 1)
    assert "-print('하나')" in change["diff"] and "+print('둘')" in change["diff"]


@pytest.mark.asyncio
async def test_a_denied_write_has_no_change_and_is_not_read(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(write_diff, "read_before", lambda *a, **k: pytest.fail("거부된 호출에서는 대상 파일을 읽지 않아야 합니다"))

    class Gate:
        async def check(self, agent, name, args, mcp, tainted_by=()):
            return SimpleNamespace(allowed=False, output="거부", status="denied", audit={})

        def filter_tools(self, key, tools, mcp):
            return tools

    (log,) = await _run(monkeypatch, tmp_path, [WRITE], gate=Gate())
    assert log["status"] == "denied" and "file_change" not in log


@pytest.mark.asyncio
async def test_a_failed_read_does_not_stop_the_write(monkeypatch, tmp_path):
    def broken(*args, **kwargs):
        raise RuntimeError("디스크 오류")

    monkeypatch.setattr(write_diff, "read_before", broken)
    (log,) = await _run(monkeypatch, tmp_path, [WRITE])
    assert log["status"] == "success" and "file_change" not in log
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "print('둘')\n"


def test_the_change_is_recorded_with_the_tool_call():
    from types import SimpleNamespace

    state = SimpleNamespace(session_id="s", turn_id="t")
    change = {"path": "a.py", "new_file": True, "added": 1, "removed": 0, "diff": "@@ -0,0 +1,1 @@\n+x"}
    row = TurnRecorder.tool_row(
        state, _coder(), {"tool_name": "filesystem__write_file", "file_change": change}, message_id=None,
    )
    assert row.file_change == change
    assert TurnRecorder.tool_row(state, _coder(), {"tool_name": "x"}, message_id=None).file_change is None


def test_a_call_without_a_change_stores_sql_null_not_json_null():
    """변경 기록이 없는 도구 행은 JSON `'null'`이 아니라 SQL `NULL`로 저장되어야 `IS NULL` 조건으로 조회할 수 있습니다."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.database.models import Base, SessionModel, ToolCallRecordModel

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(SessionModel(id="s", title="t"))
        db.add(ToolCallRecordModel(session_id="s", agent_key="coder", tool_name="x", file_change=None))
        db.commit()
        raw = db.connection().exec_driver_sql("select file_change is null from tool_calls").scalar()
    assert raw == 1


def test_a_streaming_speech_in_the_snapshot_gets_its_tools():
    from app.orchestration.run.turn_run import TurnRun

    run = TurnRun("s", "요청", turn_id="t")
    run.apply({"type": EventType.MESSAGE_STREAM_START, "message": {"id": "m1", "sender_key": "coder", "content": ""}})
    call = {"tool_name": "filesystem__write_file", "status": "success", "file_change": {"path": "a.py"}}
    run.apply({"type": EventType.TOOL_EXECUTED, "message_id": "m1", "tool_call": call})
    run.apply({"type": EventType.TOOL_EXECUTED, "message_id": "nope", "tool_call": call})
    (msg,) = run.snapshot()["messages"]
    assert msg["tool_calls"] == [call]


# =============================================================== 3. 파일 변경 내역 창의 목록


def _msg(mid: str, key: str, turn: str, calls: List[Dict[str, Any]], round_number: int = 1) -> Dict[str, Any]:
    return {
        "id": mid, "sender_key": key, "sender_name": key.title(), "turn_id": turn,
        "round_number": round_number, "tool_calls": calls,
    }


WROTE = {
    "tool_name": "filesystem__write_file", "status": "success", "arguments": {"path": "a.py"},
    "file_change": {"path": "a.py", "new_file": False, "added": 2, "removed": 1, "diff": "@@ -1 +1,2 @@\n-a\n+b\n+c"},
}
READ = {"tool_name": "filesystem__read_file", "status": "success", "arguments": {"path": "a.py"}}
DENIED = {"tool_name": "sandbox__append_workspace_file", "status": "denied", "arguments": {"filename": "b.txt"}}


def test_the_list_holds_write_calls_in_order_with_their_keys():
    messages = [
        _msg("m1", "coder", "t1", [READ, WROTE]),
        _msg("m2", "critic", "t2", [DENIED]),
        _msg("m3", "coder", "t2", [WROTE, READ, WROTE], round_number=2),
    ]
    entries = ChangeFilter([]).collect(messages)
    assert [e.key for e in entries] == ["m2:0", "m3:0", "m3:2"], "기본값은 최근 턴만 포함하며 읽기 도구는 제외합니다"
    denied = entries[0]
    assert not denied.applied and denied.path == "b.txt" and status_text(denied) == "거부됨"
    assert entries[1].round_number == 2 and entries[1].change == WROTE["file_change"]

    everything = ChangeFilter(["coder"], latest_turn_only=False).collect(messages)
    assert [e.key for e in everything] == ["m1:1", "m3:0", "m3:2"]


def test_a_live_tool_call_becomes_an_entry_with_the_card_key():
    msg = _msg("m9", "coder", "t", [])
    assert entry_for(msg, 0, READ) is None
    entry = entry_for(msg, 3, WROTE)
    assert entry.key == call_key("m9", 3) == "m9:3"
    assert write_tool("filesystem__edit_file") == "edit_file" and write_tool("git__git_commit") is None


# =============================================================== 4. 피드 카드


def _speech(**extra: Any) -> Dict[str, Any]:
    return {
        "id": "m1", "sender_key": "coder", "sender_name": "Coder", "sender_role": "Impl", "content": "",
        "msg_type": "agent", "round_number": 1, **extra,
    }


def _timeline(**callbacks: Any):
    from app.ui.components.chat_feed.cards import CardTimeline

    timeline = CardTimeline(**callbacks)
    timeline.build_status_buttons()
    timeline.build_area()
    return timeline


def _texts(element: Any) -> List[str]:
    return [getattr(e, "text", "") for e in element.descendants() if getattr(e, "text", "")]


def test_a_tool_card_appears_while_the_speech_is_still_streaming():
    timeline = _timeline()
    timeline.start_streaming_message(_speech())
    info = timeline._active_streams["m1"]
    assert list(info["tool_container"]) == []

    timeline.add_tool_call("m1", READ)
    timeline.add_tool_call("m1", WROTE)
    timeline.add_tool_call("other", WROTE)

    cards = list(info["tool_container"])
    assert len(cards) == 2 and info["tools_drawn"] == 2
    texts = _texts(info["tool_container"])
    assert "filesystem__read_file" in texts
    assert "a.py" in texts and "+2 −1" in texts, "쓰기 도구 카드 헤더에 경로와 변경 줄 수가 표시됩니다"

    timeline.append_message(_speech(content="끝", tool_calls=[READ, WROTE]))
    assert list(info["tool_container"]) == cards, "확정 메시지와 도구 수가 같으면 펼쳐 둔 카드를 다시 그리지 않습니다"


def test_a_resumed_speech_is_redrawn_from_the_record_when_counts_differ():
    timeline = _timeline()
    timeline.start_streaming_message(_speech())
    info = timeline._active_streams["m1"]
    timeline.add_tool_call("m1", WROTE)

    timeline.append_message(_speech(content="끝", tool_calls=[READ, WROTE, WROTE]))

    assert len(list(info["tool_container"])) == 3 and info["tools_drawn"] == 3


def test_the_window_button_shows_only_with_a_callback():
    plain = _timeline()
    plain.append_message(_speech(tool_calls=[WROTE]))
    assert "파일 변경 내역 창" not in _texts(plain._cards_by_id["m1"]["tool_container"])

    calls: List[Any] = []
    linked = _timeline(on_open_change=lambda *args: calls.append(args))
    linked.append_message(_speech(tool_calls=[READ, WROTE]))
    assert "파일 변경 내역 창" in _texts(linked._cards_by_id["m1"]["tool_container"])


def test_the_focus_window_takes_tool_calls_of_a_followed_speech():
    from app.ui.focus.filter import FocusFilter

    focus = FocusFilter(["coder"])
    focus.accepts({"type": EventType.MESSAGE_STREAM_START, "message": _speech()})
    assert focus.accepts({"type": EventType.TOOL_EXECUTED, "message_id": "m1", "tool_call": WROTE})
    assert not focus.accepts({"type": EventType.TOOL_EXECUTED, "message_id": "x", "tool_call": WROTE})
