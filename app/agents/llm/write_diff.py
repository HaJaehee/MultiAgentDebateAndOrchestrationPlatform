"""개별 쓰기 도구 호출이 파일에 남긴 변경 내역을 즉시 diff로 생성합니다 (ADR-066).

턴 변경 내역 다이얼로그는 체크포인트(턴·라운드 경계) 단위로 비교하므로 턴이 끝나야 확인할 수 있고,
한 라운드 안에서 같은 파일을 여러 번 수정하면 중간 단계는 남지 않습니다. 에이전트의 작업을 실시간으로
확인하려면 방금 실행된 호출이 파일의 어느 부분을 바꿨는지 바로 볼 수 있어야 합니다. 이를 위해 쓰기 도구를
실행하기 직전에 원본 파일을 읽어 두고(`read_before`), 실행이 성공하면 다시 읽어 비교합니다(`describe_change`).
비교 결과는 도구 호출 기록(`call_log["file_change"]`)에 담겨 화면에 표시되고 DB에 저장됩니다.

추적 대상은 `write_probe.WRITE_MODES`에 정의된 네 가지 쓰기 도구이며, 적용 조건도 `plan_write`와 동일합니다
(인자 규격이 알려진 신뢰 서버, 루프백 호스트, 작업 공간 내부 경로). 샌드박스 코드나 명령 실행으로 변경된
파일은 도구 인자에서 경로를 알 수 없으므로 여기서 추적하지 않으며, 턴 변경 내역 다이얼로그에서만 확인할 수 있습니다.

저장되는 diff에는 변경된 줄과 전후 `CONTEXT_LINES`줄의 문맥만 포함됩니다(`git diff` 기본 형식과 동일).
같은 파일을 반복 수정하더라도 DB 용량이 파일 전체 크기만큼 누적되지 않도록 하기 위한 설계이므로, 저장 후에는
주변 문맥을 추가로 펼쳐 볼 수 없습니다. 새 파일은 처음 `NEW_FILE_PREVIEW_LINES`줄까지만 저장합니다.

디스크를 직접 읽는 동기 함수들이므로, 이벤트 루프가 블로킹되지 않도록 워커 스레드(`asyncio.to_thread`)에서 호출합니다.
"""

from __future__ import annotations

import difflib
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from app.agents.llm.write_probe import WRITE_MODES
from app.common.code_diff import CONTEXT_LINES, MAX_COMPARE_CHARS, NEW_FILE_PREVIEW_LINES, TRUNCATION_MARK
from app.mcp.policy import KNOWN_TOOLS, ToolMeta, is_loopback_host, resolve_path

# 저장할 diff 텍스트의 최대 글자 수. 턴 변경 내역에서 `git diff` 출력을 자르는 상한과 동일합니다.
MAX_STORED_DIFF_CHARS = 200_000

# diff 본문을 생략한 사유 (`file_change["note"]`, 비교 생략 또는 변경 없음). UI에서는 이 값에 맞는 안내 문구를 표시합니다.
NOTE_BINARY = "binary"
NOTE_TOO_LARGE = "too_large"
NOTE_UNREADABLE = "unreadable"
NOTE_UNCHANGED = "unchanged"

# 대상 경로에 파일이 존재하지 않는 상태를 나타내는 값.
_ABSENT = None


def _read_text(absolute: str) -> Dict[str, Any]:
    """파일을 UTF-8 텍스트로 읽습니다. `{"text": str | None(파일 없음)}` 또는 `{"note": 사유}`를 반환합니다.

    경로는 모델이 전달한 인자이므로, 장치 파일이나 파이프를 열어 블로킹되는 일을 막기 위해 일반 파일만 읽습니다.
    """
    try:
        info = os.stat(absolute)
    except (FileNotFoundError, NotADirectoryError):
        return {"text": _ABSENT}
    except OSError:
        return {"note": NOTE_UNREADABLE}
    if not stat.S_ISREG(info.st_mode):
        return {"note": NOTE_UNREADABLE}
    # UTF-8은 한 글자가 최대 4바이트이므로, 파일 크기로 먼저 걸러 대용량 파일을 읽지 않고 건너뜁니다.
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
    """쓰기 도구 실행 직전의 대상 파일 상태를 읽어 반환합니다. 비교 대상이 아닌 호출이면 None을 반환합니다.

    `edit_file`의 `dryRun` 호출은 실제 파일을 수정하지 않으므로 제외합니다.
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
    """텍스트를 `\\n` 기준으로 분할한 줄 목록을 반환합니다. 파일 끝의 줄바꿈은 빈 줄로 세지 않습니다 (`code_diff`와 동일한 규칙)."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
    return parts


def _new_file_diff(lines: List[str]) -> str:
    """새 파일의 unified diff를 생성합니다. 헤더에는 전체 줄 수를 기록하고 본문에는 앞부분만 담습니다 (`parse_unified`에서 나머지 생략 줄 수를 계산합니다)."""
    if not lines:
        return ""
    shown = lines[:NEW_FILE_PREVIEW_LINES]
    return "\n".join([f"@@ -0,0 +1,{len(lines)} @@"] + ["+" + line for line in shown])


def _clip(text: str) -> str:
    """저장 상한을 초과하면 줄 경계에서 자르고 생략 표시를 덧붙입니다 (`parse_unified`에서 잘린 diff로 인식합니다)."""
    if len(text) <= MAX_STORED_DIFF_CHARS:
        return text
    cut = text.rfind("\n", 0, MAX_STORED_DIFF_CHARS)
    text = text[: cut if cut > 0 else MAX_STORED_DIFF_CHARS]
    return text + f"\n{TRUNCATION_MARK} (내용이 길어 최대 {MAX_STORED_DIFF_CHARS:,}자까지만 저장했습니다)"


def describe_change(before: Mapping[str, Any]) -> Dict[str, Any]:
    """성공한 쓰기 호출이 파일에 남긴 변경 정보를 생성합니다. 반환값은 화면 표시와 DB 저장에 그대로 사용됩니다.

    `{"path", "new_file", "added", "removed", "diff"}` 형태이며, 비교할 수 없거나 바뀐 줄이 없는 경우 `"diff"` 대신 `"note"`가 담깁니다.
    """
    change: Dict[str, Any] = {"path": before["path"], "new_file": False, "added": 0, "removed": 0}
    if "note" in before:
        return {**change, "note": before["note"]}
    after = _read_text(before["absolute"])
    if "note" in after:
        return {**change, "note": after["note"]}
    old_text, new_text = before["text"], after["text"]
    if new_text is _ABSENT:
        # 도구 실행은 성공했으나 파일이 존재하지 않습니다. 직후에 삭제되었거나 경로 해석이 다른 경우입니다.
        return {**change, "note": NOTE_UNREADABLE}
    if old_text is _ABSENT:
        lines = _lines(new_text)
        return {**change, "new_file": True, "added": len(lines), "diff": _clip(_new_file_diff(lines))}
    if old_text == new_text:
        return {**change, "note": NOTE_UNCHANGED}
    if len(old_text) + len(new_text) > MAX_COMPARE_CHARS:
        return {**change, "note": NOTE_TOO_LARGE}
    # 파일 헤더(`---`·`+++`)는 제외하고 저장합니다. 헝크만 있어도 `parse_unified`에서 파싱할 수 있습니다.
    body = list(difflib.unified_diff(_lines(old_text), _lines(new_text), lineterm="", n=CONTEXT_LINES))[2:]
    if not body:
        # 각 줄의 내용은 동일하고 파일 끝의 줄바꿈 유무만 달라진 경우입니다.
        return {**change, "note": NOTE_UNCHANGED}
    # 추가·삭제 줄 수는 길이 제한으로 자르기 전의 전체 헝크를 기준으로 집계합니다. 파일 헤더(`---`·`+++`)는 위에서 제외했고 헝크 헤더는 `@@`로 시작하므로 변경 줄만 집계됩니다.
    added = sum(1 for line in body if line.startswith("+"))
    removed = sum(1 for line in body if line.startswith("-"))
    return {**change, "added": added, "removed": removed, "diff": _clip("\n".join(body))}
