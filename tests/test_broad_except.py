"""`app/` 의 넓은 `except` 개수 상한.

`except Exception`·`except BaseException`·맨 `except:` 은 버그(`int("x")`, 잘못된 속성 이름)까지 함께 삼킵니다.
화면이나 API 가 답할 실패는 분류(`app/common/errors.py`, wiki/architecture/module-boundaries.md §5.4)로 잡습니다.

이미 있는 넓은 `except` 중에는 일부러 둔 것도 있습니다 — 실행 중인 MCP 런타임이나 백그라운드 작업이 하나의
실패로 멈추지 않게 막는 자리입니다. 그래서 파일마다 지금 개수를 `BROAD` 에 적고, 늘지 못하게만 합니다.
`test_module_size.OVERSIZED` 처럼 줄이기만 하는 목록입니다.

- 새 파일은 넓은 `except` 를 쓰지 못합니다. 꼭 필요하면(프로세스를 지키는 마지막 방어선) 같은 커밋에서 이
  목록에 올리고 커밋 메시지에 이유를 적습니다.
- 개수가 줄었다면 숫자를 낮추고, 0 이 되었거나 파일이 없어졌다면 목록에서 지웁니다.
- `except (OSError, Exception)` 처럼 튜플에 섞여 있어도 셉니다.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"

_BROAD_NAMES = {"Exception", "BaseException"}

# 넓은 except 를 남겨 둔 파일과 지금의 개수.
BROAD: Dict[str, int] = {
    "app/agents/catalog.py": 2,
    "app/agents/consultation.py": 2,
    "app/agents/llm/decision.py": 2,
    "app/agents/host_tools.py": 4,
    "app/agents/library.py": 5,
    "app/agents/llm/caller.py": 7,
    "app/agents/llm/context.py": 4,
    "app/agents/llm/fingerprint.py": 1,
    "app/agents/llm/gate.py": 1,
    "app/agents/llm/loop.py": 3,
    "app/agents/llm/loop_tools.py": 3,
    "app/agents/llm/prompt_cache.py": 1,
    "app/agents/llm/recovery.py": 5,
    "app/agents/llm/tool_calls.py": 5,
    "app/agents/models/catalog.py": 2,
    "app/agents/models/check.py": 4,
    "app/agents/models/check_probes.py": 11,
    "app/agents/models/status.py": 2,
    "app/agents/personas.py": 1,
    "app/agents/skills.py": 2,
    "app/agents/llm/tool_compaction.py": 1,
    "app/agents/llm/tool_loading.py": 1,
    "app/services/bench.py": 3,
    "app/config/editors/model_settings.py": 1,
    "app/database/search.py": 1,
    "app/database/session.py": 2,
    "app/services/diagnostics.py": 1,
    "app/easy/pages/build.py": 1,
    "app/easy/pages/run.py": 1,
    "app/services/headless.py": 1,
    "app/main.py": 4,
    "app/mcp/client.py": 8,
    "app/mcp/manager.py": 10,
    "app/mcp/pool.py": 5,
    "app/mcp/protected.py": 2,
    "app/services/modelcheck.py": 1,
    "app/orchestration/context.py": 1,
    "app/orchestration/memory/conversation.py": 4,
    "app/orchestration/engine.py": 5,
    "app/orchestration/graphs/graph_files.py": 1,
    "app/orchestration/memory/ledger_history.py": 4,
    "app/orchestration/phases/graph.py": 2,
    "app/orchestration/phases/planning.py": 1,
    "app/orchestration/gates/plan_gate.py": 1,
    "app/orchestration/project_instructions.py": 1,
    "app/orchestration/recording.py": 12,
    "app/orchestration/run/runner.py": 2,
    "app/orchestration/speaking/speech.py": 6,
    "app/orchestration/speaking/speech_evidence.py": 1,
    "app/orchestration/speaking/speech_live.py": 2,
    "app/orchestration/strategies.py": 2,
    "app/orchestration/gates/tool_gate.py": 4,
    "app/orchestration/turns.py": 1,
    "app/orchestration/run/worker.py": 1,
    "app/services/plugins.py": 4,
    "app/services/roster_apply.py": 4,
    "app/services/roster_reads.py": 3,
    "app/common/security.py": 4,
    "app/services/session_ops.py": 2,
    "app/trial/gate.py": 1,
    "app/trial/pages/start.py": 1,
    "app/ui/attention.py": 2,
    "app/ui/components/access_token.py": 4,
    "app/ui/components/agent_appearance.py": 1,
    "app/ui/components/agent_builder_chat.py": 1,
    "app/ui/components/agent_library.py": 2,
    "app/ui/components/artifact_viewer.py": 2,
    "app/ui/components/chat_feed/mentions.py": 2,
    "app/ui/components/code_compare.py": 1,
    "app/ui/components/decision_picker.py": 3,
    "app/ui/components/graph_builder_dialog.py": 2,
    "app/ui/components/model_choice.py": 1,
    "app/ui/components/model_status.py": 1,
    "app/ui/components/roster/agent_admin.py": 2,
    "app/ui/components/roster/agent_dialogs.py": 1,
    "app/ui/components/roster/changes.py": 3,
    "app/ui/components/roster/mcp_panel.py": 1,
    "app/ui/components/roster/skills_panel.py": 1,
    "app/ui/components/roster/tool_security_panel.py": 2,
    "app/ui/components/roster/workspace_row.py": 2,
    "app/ui/components/sidebar.py": 4,
    "app/ui/components/skill_draft_dialog.py": 1,
    "app/ui/components/workspace_download.py": 1,
    "app/ui/expert/turn_control.py": 1,
    "app/ui/graph_page.py": 1,
    "app/ui/library_page.py": 3,
    "app/ui/math_markdown.py": 3,
    "app/ui/mobile/page.py": 1,
    "app/ui/mobile/view.py": 1,
    "app/ui/run_binding.py": 1,
    "app/ui/shared/turn_controls.py": 3,
    "app/workdir/checkpoint.py": 1,
    "app/workdir/files.py": 1,
}


def _is_broad(handler: ast.ExceptHandler) -> bool:
    kind = handler.type
    if kind is None:
        return True
    names = kind.elts if isinstance(kind, ast.Tuple) else [kind]
    return any(isinstance(n, ast.Name) and n.id in _BROAD_NAMES for n in names)


def broad_counts() -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for path in sorted(APP.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        n = sum(1 for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler) and _is_broad(node))
        if n:
            counts[path.relative_to(ROOT).as_posix()] = n
    return counts


def test_no_new_file_catches_broadly():
    found = [f"{path}: {n}개" for path, n in sorted(broad_counts().items()) if path not in BROAD]
    assert not found, (
        "넓은 except 를 쓰는 새 파일입니다. app/common/errors.py 의 분류나 구체적인 예외를 잡으십시오 "
        "(tests/test_broad_except.py 머리말):\n" + "\n".join(found)
    )


def test_broad_excepts_do_not_grow():
    counts = broad_counts()
    grown = [
        f"{path}: {BROAD[path]} → {counts[path]}"
        for path in sorted(BROAD)
        if counts.get(path, 0) > BROAD[path]
    ]
    assert not grown, (
        "넓은 except 가 늘었습니다. 구체적인 예외를 잡거나, 꼭 필요한 이유를 커밋에 적고 BROAD 의 숫자를 올리십시오:\n"
        + "\n".join(grown)
    )


def test_the_broad_list_is_still_true():
    """줄어든 파일은 숫자를 낮추고, 0 이 되었거나 없어진 파일은 목록에서 지웁니다."""
    counts = broad_counts()
    stale = [
        f"{path}: 목록 {ceiling}, 실제 {counts.get(path, '없음')}"
        for path, ceiling in sorted(BROAD.items())
        if counts.get(path, 0) < ceiling
    ]
    assert not stale, "BROAD 를 실제에 맞춰 고치십시오:\n" + "\n".join(stale)
