"""`app/` 함수의 복잡도 상한.

분기가 많은 함수는 읽기도, 빠짐없이 시험하기도 어렵습니다. 그래서 새 함수는 `LIMIT` 를 넘지 못하고, 이미 넘은
함수는 `COMPLEX` 에 적힌 값보다 복잡해지지 못합니다. `test_module_size.OVERSIZED` 처럼 줄이기만 하는 목록입니다.

복잡도(CC)는 1 에 다음을 더한 값입니다 (wiki/architecture/module-boundaries.md §6.11 과 같은 셈).

- `if`·조건식(`a if c else b`), `for`·`while`, `except`, `with`, 컴프리헨션의 `for` 하나마다 1
- 불리언 연산(`and`·`or`)은 피연산자 수 − 1

함수 안에 정의한 함수와 클래스는 바깥 함수에 더하지 않고 따로 셉니다 (이름은 `바깥.<locals>.안쪽` 대신
`바깥.안쪽`). `lambda` 는 바깥 함수에 들어갑니다.

- 적힌 함수가 더 복잡해졌다면 먼저 단계로 나눕니다 (§6.11·§6.12). 나누지 않기로 했다면 같은 커밋에서 숫자를 올리고
  커밋 메시지에 이유를 적습니다.
- 단순해졌다면 숫자를 낮춥니다. `LIMIT` 이하로 내려왔거나 함수가 없어졌다면 목록에서 지웁니다.
- 함수 이름을 바꾸거나 옮겼다면 키도 함께 바꿉니다.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterator, Tuple

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"

LIMIT = 20

# 상한을 넘은 채 남겨 둔 함수 ("app/경로.py:클래스.함수") 와 지금의 복잡도.
COMPLEX: Dict[str, int] = {
    "app/agents/llm/connection.py:classify": 22,
    "app/agents/consultation.py:run_consultation_tool": 37,
    "app/agents/llm/decision.py:_parse_answer": 30,
    "app/agents/library.py:validate_block": 26,
    "app/agents/llm/context.py:fit_tool_loop_context": 27,
    "app/agents/llm/request.py:RequestBuilderMixin.build_completion_kwargs": 21,
    "app/agents/models/catalog.py:_ids_from_reply": 23,
    "app/agents/models/catalog.py:current_choice": 29,
    "app/agents/models/catalog.py:find_connections": 33,
    "app/services/bench.py:_parse_checks": 35,
    "app/services/bench.py:_parse_rubric": 25,
    "app/services/bench.py:diff_runs": 24,
    "app/services/bench.py:load_scenario": 31,
    "app/services/bench.py:write_report": 31,
    "app/common/code_diff.py:parse_unified": 28,
    "app/config/editors/sections.py:add_mcp_server_to_conf_file": 27,
    "app/config/schema.py:RootConfig.apply_llm_defaults": 24,
    "app/easy/loop.py:LoopTimeline.apply": 26,
    "app/easy/pages/session.py:EasySessionScreen._steps": 23,
    "app/easy/pages/session.py:EasySessionScreen.apply": 25,
    "app/easy/pages/session.py:EasySessionScreen.build": 30,
    "app/services/headless.py:create_session": 21,
    "app/mcp/exec_scan.py:_Scanner._call": 37,
    "app/mcp/policy.py:describe_verdict": 29,
    "app/mcp/policy.py:evaluate": 36,
    "app/mcp/policy.py:profile_call": 34,
    "app/mermaid/lint.py:lint_mermaid": 30,
    "app/orchestration/memory/conversation.py:ConversationMemory.update_ledger": 22,
    "app/orchestration/diagnostic_loop.py:observe_stagnation": 23,
    "app/orchestration/diagnostic_loop.py:parse_execution_call": 39,
    "app/orchestration/graphs/graph_run.py:GraphRunTracker.view": 38,
    "app/orchestration/observed.py:footer": 24,
    "app/orchestration/observed.py:observed_meta": 24,
    "app/orchestration/phases/debate.py:DebatePhaseExecutor.debate": 28,
    "app/orchestration/phases/graph.py:GraphRunner.run_gate": 24,
    "app/orchestration/phases/graph.py:GraphRunner.run_graph": 31,
    "app/orchestration/phases/parallel.py:ParallelRoundRunner.run_parallel_round": 37,
    "app/orchestration/phases/routing.py:parse_assignments": 22,
    "app/orchestration/phases/routing.py:parse_sub_debate": 22,
    "app/orchestration/phases/synthesis.py:SynthesisPhaseExecutor.extract_artifacts_from_synthesis": 21,
    "app/orchestration/gates/plan_gate.py:parse_tasks": 22,
    "app/orchestration/gates/tool_gate.py:ToolGate._settle": 26,
    "app/orchestration/turn_setup.py:TurnPreparer.setup": 34,
    "app/orchestration/turns.py:replay_graph": 23,
    "app/orchestration/usage_report.py:build_report": 24,
    "app/common/security.py:AccessMiddleware.__call__": 36,
    "app/services/session_ops.py:continue_session": 22,
    "app/trial/pages/session.py:TrialSessionScreen.apply": 39,
    "app/trial/pages/session.py:TrialSessionScreen.build": 26,
    "app/trial/pages/session.py:TrialSessionScreen.result_view": 26,
    "app/ui/components/artifact_viewer.py:ArtifactViewer._render_artifact_item": 22,
    "app/ui/components/chat_feed/approvals.py:ApprovalCards.add_approval": 34,
    "app/ui/components/chat_feed/feed.py:ChatFeed.set_busy": 29,
    "app/ui/components/decision_picker.py:DecisionPicker.result": 21,
    "app/ui/components/roster/agent_cards.py:AgentCardsComponent._build_card": 22,
    "app/ui/components/roster/graph_row.py:GraphRowComponent.sync": 26,
    "app/ui/components/roster/mcp_panel.py:McpPanelComponent.open_add_dialog.do_add": 21,
    "app/ui/components/roster/mcp_panel.py:McpPanelComponent.refresh_status": 26,
    "app/ui/components/roster/skills_panel.py:SkillsPanelComponent.refresh": 24,
    "app/ui/components/sidebar.py:SessionSidebar.refresh_list": 30,
    "app/ui/library_page.py:LibraryEditDialog._build_form": 28,
    "app/ui/personas_page.py:create_personas_page.personas_page": 21,
    "app/workdir/files.py:resolve_mentions": 32,
}

_BRANCHES = (
    ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler,
    ast.With, ast.AsyncWith, ast.comprehension,
)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def complexity(fn: ast.AST) -> int:
    """함수 본문의 CC. 안에 정의한 함수·클래스의 본문은 세지 않습니다."""
    count = 1
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPES):
            continue
        if isinstance(node, _BRANCHES):
            count += 1
        elif isinstance(node, ast.BoolOp):
            count += len(node.values) - 1
        stack.extend(ast.iter_child_nodes(node))
    return count


def _functions(tree: ast.AST, prefix: str = "") -> Iterator[Tuple[str, ast.AST]]:
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + node.name
            yield name, node
            yield from _functions(node, name + ".")
        elif isinstance(node, ast.ClassDef):
            yield from _functions(node, prefix + node.name + ".")
        else:
            yield from _functions(node, prefix)


def all_complexities() -> Dict[str, int]:
    found: Dict[str, int] = {}
    for path in sorted(APP.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, fn in _functions(tree):
            key = f"{rel}:{name}"
            # 같은 이름이 두 번 정의되면(조건부 정의 등) 더 복잡한 쪽으로 셉니다.
            found[key] = max(found.get(key, 0), complexity(fn))
    return found


def test_no_new_function_goes_over_the_limit():
    found = [
        f"{key}: CC {cc}"
        for key, cc in sorted(all_complexities().items())
        if cc > LIMIT and key not in COMPLEX
    ]
    assert not found, (
        f"복잡도 {LIMIT} 를 넘는 새 함수입니다. 이름 붙은 단계로 나누십시오 (tests/test_function_complexity.py 머리말):\n"
        + "\n".join(found)
    )


def test_complex_functions_do_not_grow():
    current = all_complexities()
    grown = [
        f"{key}: {COMPLEX[key]} → {current[key]}"
        for key in sorted(COMPLEX)
        if key in current and current[key] > COMPLEX[key]
    ]
    assert not grown, (
        "상한을 넘은 채 남겨 둔 함수가 더 복잡해졌습니다. 나누거나, 나누지 않는 이유를 커밋에 적고 COMPLEX 의 숫자를 올리십시오:\n"
        + "\n".join(grown)
    )


def test_the_complex_list_is_still_true():
    """단순해진 함수는 숫자를 낮추고, 상한 이하로 내려왔거나 없어진 함수는 목록에서 지웁니다."""
    current = all_complexities()
    stale = [
        f"{key}: 목록 {ceiling}, 실제 {current.get(key, '없음')}"
        for key, ceiling in sorted(COMPLEX.items())
        if key not in current or current[key] <= LIMIT or current[key] < ceiling
    ]
    assert not stale, "COMPLEX 를 실제에 맞춰 고치십시오:\n" + "\n".join(stale)
