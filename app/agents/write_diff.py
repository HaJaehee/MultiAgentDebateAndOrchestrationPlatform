"""쓰기 도구 하나가 파일에 남긴 변경을 그 자리에서 diff 로 만듭니다 (ADR-066).

턴 변경 창은 체크포인트(턴·라운드 경계)끼리 비교하므로 발언이 끝나야 볼 수 있고, 한 라운드에 같은 파일을
여러 번 고치면 그 사이의 단계는 남지 않습니다. 감독하는 사람에게 필요한 것은 "방금 이 호출이 어디를
고쳤는가" 입니다. 그래서 쓰기 도구를 실행하기 직전에 파일을 읽어 두고(`read_before`), 성공한 뒤 다시 읽어
비교합니다(`describe_change`). 결과는 도구 기록(`call_log["file_change"]`)에 실려 화면과 DB 로 갑니다.

대상은 `write_probe.WRITE_MODES` 의 네 도구로, 조건도 `plan_write` 와 같습니다: 인자 규격을 아는 기본 서버,
로컬 서버, 작업 공간 안의 경로. 샌드박스 코드나 명령이 쓴 파일은 인자에 경로가 없어 여기서 잡지 못합니다.
그 변경은 턴 변경 창에만 나옵니다.

저장하는 diff 는 바뀐 줄과 앞뒤 `CONTEXT_LINES` 줄뿐입니다(git diff 와 같은 모양). 같은 파일을 여러 번 고쳐도
DB 가 파일 크기만큼씩 늘지 않게 하려는 것이고, 그래서 나중에 "주변 더 보기" 로 펼칠 수는 없습니다. 새 파일은
앞 `NEW_FILE_PREVIEW_LINES` 줄만 저장합니다.

함수는 디스크를 읽는 동기 함수입니다. 이벤트 루프 밖(`asyncio.to_thread`)에서 부릅니다.
"""

from __future__ import annotations

import difflib
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from app.agents.write_probe import WRITE_MODES
from app.code_diff import CONTEXT_LINES, MAX_COMPARE_CHARS, NEW_FILE_PREVIEW_LINES, TRUNCATION_MARK
from app.mcp.policy import KNOWN_TOOLS, ToolMeta, is_loopback_host, resolve_path

# 저장하는 diff 텍스트의 상한. 턴 변경 창이 `git diff` 출력을 자르는 길이와 같습니다.
MAX_STORED_DIFF_CHARS = 200_000

# 비교하지 못한 까닭 (`file_change["note"]`). 화면은 이 값으로 문구를 고릅니다.
NOTE_BINARY = "binary"
NOTE_TOO_LARGE = "too_large"
NOTE_UNREADABLE = "unreadable"
NOTE_UNCHANGED = "unchanged"

# 파일이 없던 상태(새 파일)를 나타내는 쓰기 전 내용.
_ABSENT = None


def _read_text(absolute: str) -> Dict[str, Any]:
    """파일을 글로 읽습니다. {"text": str | None(없음)} 또는 {"note": 까닭}.

    경로는 모델이 준 값입니다. 장치 파일이나 파이프를 열면 멈출 수 있어 일반 파일만 읽습니다.
    """
    try:
        info = os.stat(absolute)
    except (FileNotFoundError, NotADirectoryError):
        return {"text": _ABSENT}
    except OSError:
        return {"note": NOTE_UNREADABLE}
    if not stat.S_ISREG(info.st_mode):
        return {"note": NOTE_UNREADABLE}
    # UTF-8 은 한 글자가 최대 4바이트입니다. 바이트로 먼저 거르면 큰 파일을 읽지 않고 넘깁니다.
    if info.st_size > MAX_COMPARE_CHARS * 4:
        return {"note": NOTE_TOO_LARGE}
    try:
        with open(absolute, "rb") as handle:
            data = handle.read()
    except OSError:
        return {"note": NOTE_UNREADABLE}
    if b"\0" in data:
        return {"note": NOTE_BINARY}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {"note": NOTE_BINARY}
    if len(text) > MAX_COMPARE_CHARS:
        return {"note": NOTE_TOO_LARGE}
    return {"text": text}


def read_before(meta: ToolMeta, arguments: Mapping[str, Any], workspace: Path) -> Optional[Dict[str, Any]]:
    """쓰기 도구를 실행하기 직전의 파일 상태. 비교할 수 없는 호출이면 None.

    `edit_file` 의 `dryRun` 은 파일을 바꾸지 않으므로 대상이 아닙니다.
    """
    if WRITE_MODES.get(meta.tool) is None or not meta.trusted:
        return None
    if meta.remote_host and not is_loopback_host(meta.remote_host):
        return None
    if arguments.get("dryRun") is True:
        return None
    raw = arguments.get(KNOWN_TOOLS[meta.tool].paths[0][0])
    if not isinstance(raw, str) or not raw.strip():
        return None
    shown, absolute, inside = resolve_path(raw, workspace)
    if not inside:
        return None
    return {"path": shown, "absolute": absolute, **_read_text(absolute)}


def _lines(text: str) -> List[str]:
    """`\\n` 으로만 나눈 줄. 끝의 줄바꿈은 빈 줄로 세지 않습니다 (`code_diff` 와 같은 규칙)."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
    return parts


def _new_file_diff(lines: List[str]) -> str:
    """새 파일의 diff. 헤더는 전체 줄 수를 적고 본문은 앞부분만 둡니다 (`parse_unified` 가 나머지를 셉니다)."""
    if not lines:
        return ""
    shown = lines[:NEW_FILE_PREVIEW_LINES]
    return "\n".join([f"@@ -0,0 +1,{len(lines)} @@"] + ["+" + line for line in shown])


def _clip(text: str) -> str:
    """저장 상한을 넘으면 줄 경계에서 자르고 표시를 붙입니다 (`parse_unified` 가 잘린 diff 로 읽습니다)."""
    if len(text) <= MAX_STORED_DIFF_CHARS:
        return text
    cut = text.rfind("\n", 0, MAX_STORED_DIFF_CHARS)
    text = text[: cut if cut > 0 else MAX_STORED_DIFF_CHARS]
    return text + f"\n{TRUNCATION_MARK} (내용이 길어 최대 {MAX_STORED_DIFF_CHARS:,}자까지만 저장했습니다)"


def describe_change(before: Mapping[str, Any]) -> Dict[str, Any]:
    """성공한 쓰기 호출이 파일에 남긴 변경. 화면과 DB 에 그대로 갑니다.

    {"path", "new_file", "added", "removed", "diff"} — 비교하지 못했으면 "diff" 대신 "note".
    """
    change: Dict[str, Any] = {"path": before["path"], "new_file": False, "added": 0, "removed": 0}
    if "note" in before:
        return {**change, "note": before["note"]}
    after = _read_text(before["absolute"])
    if "note" in after:
        return {**change, "note": after["note"]}
    old_text, new_text = before["text"], after["text"]
    if new_text is _ABSENT:
        # 성공했다는데 파일이 없습니다. 그 사이 누가 지웠거나 경로 해석이 다릅니다.
        return {**change, "note": NOTE_UNREADABLE}
    if old_text is _ABSENT:
        lines = _lines(new_text)
        return {**change, "new_file": True, "added": len(lines), "diff": _clip(_new_file_diff(lines))}
    if old_text == new_text:
        return {**change, "note": NOTE_UNCHANGED}
    if len(old_text) + len(new_text) > MAX_COMPARE_CHARS:
        return {**change, "note": NOTE_TOO_LARGE}
    # 파일 머리(`---`·`+++`)는 저장하지 않습니다. 헝크만 있으면 `parse_unified` 가 읽습니다.
    body = list(difflib.unified_diff(_lines(old_text), _lines(new_text), lineterm="", n=CONTEXT_LINES))[2:]
    if not body:
        # 줄 내용은 같고 끝 줄바꿈만 바뀌었습니다.
        return {**change, "note": NOTE_UNCHANGED}
    # 줄 수는 자르기 전의 diff 에서 셉니다. 헝크 머리는 `@@` 로 시작하므로 섞이지 않습니다.
    added = sum(1 for line in body if line.startswith("+"))
    removed = sum(1 for line in body if line.startswith("-"))
    return {**change, "added": added, "removed": removed, "diff": _clip("\n".join(body))}
