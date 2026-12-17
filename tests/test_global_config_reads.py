"""엔진 측(`orchestration`·`agents`·`mcp`·`database`)이 전역 설정 `get_config()` 를 직접 부르는 개수 상한.

`get_config()` 는 프로세스에 하나뿐인 설정 객체를 돌려줍니다. 부르는 쪽의 생성자나 인자에 드러나지 않는 의존이라,
시험은 전역을 바꿔 끼워야 하고 읽는 사람은 그 함수가 설정 어디에 기대는지 본문을 읽어야 압니다.

지금 있는 호출은 모두 이유가 있습니다 (wiki/architecture/module-boundaries.md §6.20):

- **지금의 conf.json 을 일부러 읽는 앱 전체 설정**: 도구 보안, 계획 승인, 프로젝트 지침, 도구 불러오기·출력 접기,
  외부 출처, LLM 동시 요청 수, MCP 서버 목록. 대화가 시작된 뒤에 바꾼 것도 다음 판단부터 걸려야 합니다.
- **앱 전체에 하나인 것을 만들거나 고치는 곳**: 에이전트 풀, MCP 런타임, 로스터 서비스(conf.json 쓰기·다시 읽기),
  DB 엔진.
- **설정을 인자로 받고, 없을 때만 전역으로 물러서는 함수** (`config or get_config()`).

대화에 고정되어야 하는 값(에이전트 페르소나·연결)은 세션 스냅샷(`agents/personas.py`)에서 읽고, 전역에서 읽지
않습니다. 그래서 파일마다 지금 개수를 `GLOBAL_READS` 에 적고 늘지 못하게만 합니다 (`test_broad_except.BROAD` 와 같은
줄이기만 하는 목록).

- 새 코드는 필요한 설정 값을 인자나 생성자로 받습니다. 지금의 conf.json 을 읽어야 하는 이유가 있으면 같은 커밋에서
  이 목록에 올리고 커밋 메시지에 이유를 적습니다.
- 개수가 줄었다면 숫자를 낮추고, 0 이 되었거나 파일이 없어졌다면 목록에서 지웁니다.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[1]
ENGINE_SIDE = ("orchestration", "agents", "mcp", "database")

# 전역 설정을 직접 읽는 엔진 측 파일과 지금의 호출 수.
GLOBAL_READS: Dict[str, int] = {
    "app/agents/draft.py": 1,
    "app/agents/host_tools.py": 1,
    "app/agents/llm/fallback.py": 2,
    "app/agents/llm/gate.py": 1,
    "app/agents/llm/tool_calls.py": 1,
    "app/agents/llm/tool_compaction.py": 2,
    "app/agents/llm/tool_loading.py": 1,
    "app/agents/models/check.py": 3,
    "app/agents/models/status.py": 1,
    "app/agents/pool.py": 2,
    "app/agents/skills.py": 2,
    "app/database/session.py": 1,
    "app/mcp/manager.py": 3,
    "app/mcp/pool.py": 1,
    "app/mcp/protected.py": 2,
    "app/orchestration/gates/plan_gate.py": 1,
    "app/orchestration/gates/tool_gate.py": 3,
    "app/orchestration/graphs/workflow_builder.py": 1,
    "app/orchestration/phases/graph.py": 1,
    "app/orchestration/phases/retry.py": 1,
    "app/orchestration/project_instructions.py": 1,
    "app/orchestration/roster_service.py": 7,
}


def _is_get_config(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == "get_config") or (
        isinstance(func, ast.Attribute) and func.attr == "get_config"
    )


def global_reads() -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for package in ENGINE_SIDE:
        for path in sorted((ROOT / "app" / package).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            n = sum(1 for node in ast.walk(tree) if _is_get_config(node))
            if n:
                counts[path.relative_to(ROOT).as_posix()] = n
    return counts


def test_no_new_engine_file_reads_the_global_config():
    found = [f"{path}: {n}번" for path, n in sorted(global_reads().items()) if path not in GLOBAL_READS]
    assert not found, (
        "전역 설정을 직접 읽는 새 엔진 측 파일입니다. 필요한 값을 인자나 생성자로 받으십시오 "
        "(tests/test_global_config_reads.py 머리말):\n" + "\n".join(found)
    )


def test_global_reads_do_not_grow():
    counts = global_reads()
    grown = [
        f"{path}: {GLOBAL_READS[path]} → {counts[path]}"
        for path in sorted(GLOBAL_READS)
        if counts.get(path, 0) > GLOBAL_READS[path]
    ]
    assert not grown, (
        "전역 설정 직접 읽기가 늘었습니다. 값을 인자로 받거나, 지금의 conf.json 을 읽어야 하는 이유를 커밋에 적고 "
        "GLOBAL_READS 의 숫자를 올리십시오:\n" + "\n".join(grown)
    )


def test_the_global_reads_list_is_still_true():
    """줄어든 파일은 숫자를 낮추고, 0 이 되었거나 없어진 파일은 목록에서 지웁니다."""
    counts = global_reads()
    stale = [
        f"{path}: 목록 {ceiling}, 실제 {counts.get(path, '없음')}"
        for path, ceiling in sorted(GLOBAL_READS.items())
        if counts.get(path, 0) < ceiling
    ]
    assert not stale, "GLOBAL_READS 를 실제에 맞춰 고치십시오:\n" + "\n".join(stale)
