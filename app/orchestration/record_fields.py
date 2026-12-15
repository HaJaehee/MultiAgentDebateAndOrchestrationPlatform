"""기록 한 줄에서 값 읽기 — DB 행(`MessageModel`)과 스냅샷 dict 를 같은 코드로 다룹니다.

턴 기록(`turns`), 그래프 실행 표시(`graph_run`), 진단 루프(`diagnostic_loop`) 등이 함께 씁니다.
`turns` 가 `graph_run` 을 불러오므로 둘보다 아래에 따로 둡니다.
"""

from __future__ import annotations

from typing import Any, Mapping


def field_of(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, Mapping):
        return record.get(name, default)
    return getattr(record, name, default)
