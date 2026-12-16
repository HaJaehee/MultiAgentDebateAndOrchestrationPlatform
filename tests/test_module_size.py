"""`app/` 모듈의 크기 상한.

한 파일이 1,000줄을 넘으면 한 번에 읽고 고치기 어려워지고, 보통 둘 이상의 관심사가 섞여 있다는 신호입니다.
그래서 새 파일은 `LIMIT` 를 넘지 못하고, 이미 넘은 파일은 `OVERSIZED` 에 적힌 줄 수보다 커지지 못합니다.

`OVERSIZED` 는 `test_layering.KNOWN_VIOLATIONS` 처럼 줄이기만 하는 목록입니다.

- 적힌 파일을 고쳐서 줄 수가 늘었다면, 먼저 그 파일을 나눌 수 있는지 봅니다. 나누지 않기로 했다면 같은 커밋에서
  숫자를 올리고 커밋 메시지에 이유를 적습니다 (wiki/architecture/module-boundaries.md §6.6).
- 줄었다면 숫자를 낮춥니다. `LIMIT` 아래로 내려왔다면 목록에서 지웁니다 — 남겨 두면 이 시험이 실패합니다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"

LIMIT = 1000

# 상한을 넘은 채 남겨 둔 파일과 지금의 줄 수. 왜 통째로 두는지는 module-boundaries.md §6.6.
OVERSIZED: Dict[str, int] = {
    "app/export_mermaid.py": 1645,
    "app/config/schema.py": 1135,
    "app/config/editors.py": 1111,
    "app/mcp/policy.py": 1063,
    "app/orchestration/speech.py": 1024,
}


def _line_counts() -> Dict[str, int]:
    counts = {}
    for path in APP.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        with path.open(encoding="utf-8") as f:
            counts[path.relative_to(ROOT).as_posix()] = sum(1 for _ in f)
    return counts


def test_no_new_module_goes_over_the_limit():
    found = [
        f"{path}: {n}줄"
        for path, n in sorted(_line_counts().items())
        if n > LIMIT and path not in OVERSIZED
    ]
    assert not found, (
        f"{LIMIT}줄을 넘는 새 파일입니다. 관심사별로 나누십시오 (tests/test_module_size.py 머리말):\n" + "\n".join(found)
    )


def test_oversized_modules_do_not_grow():
    counts = _line_counts()
    grown = [
        f"{path}: {OVERSIZED[path]} → {counts[path]}줄"
        for path in sorted(OVERSIZED)
        if path in counts and counts[path] > OVERSIZED[path]
    ]
    assert not grown, (
        "상한을 넘은 채 남겨 둔 파일이 더 커졌습니다. 나누거나, 나누지 않는 이유를 커밋에 적고 OVERSIZED 의 숫자를 올리십시오:\n"
        + "\n".join(grown)
    )


def test_the_oversized_list_is_still_true():
    """줄어든 파일은 숫자를 낮추고, 상한 아래로 내려왔거나 없어진 파일은 목록에서 지웁니다."""
    counts = _line_counts()
    stale = [
        f"{path}: 목록 {ceiling}줄, 실제 {counts.get(path, '없음')}"
        for path, ceiling in sorted(OVERSIZED.items())
        if path not in counts or counts[path] <= LIMIT or counts[path] < ceiling
    ]
    assert not stale, "OVERSIZED 를 실제에 맞춰 고치십시오:\n" + "\n".join(stale)
