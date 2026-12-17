"""토론이 돌고 있는 동안 MCP 서버 구성을 잠그는 화면 쪽 규칙.

서버 프로세스는 작업 공간마다 나뉘지만, **무엇을 어떻게 띄울지는 conf.json 하나가
정합니다.** 여기서 서버를 고치면 살아 있는 런타임 전부를 다시 띄우게 되고
(`MCPRuntimePool.reload_all`), 진행 중인 토론은 그 도중에 도구를 잃거나 다른
구성으로 응답하는 서버를 만납니다. 이 대화든 다른 대화든 마찬가지라, 하나라도
돌고 있으면 잠급니다.

여기서는 화면 컨트롤이 실제로 잠기는지와, 잠긴 상태에서 누른 조작이 conf.json 에
닿지 않는지를 봅니다.
"""

from pathlib import Path
from typing import List

import pytest

from nicegui import ui

from app.common.errors import ConfigError
from app.services import roster_apply, roster_reads, roster_writes
from app.ui.components.roster.control import AgentRosterControl


class _FakeRunner:
    """돌고 있는 대화 목록만 흉내 내는 러너."""

    def __init__(self, running: List[str]):
        self.running = list(running)

    def running_sessions(self) -> List[str]:
        return list(self.running)

    def is_running(self, session_id: str) -> bool:
        return session_id in self.running

    def running_elsewhere(self, session_id: str):
        return []


class _StubAgent:
    """로스터가 필요로 하는 것만 흉내 냅니다.

    `debate_priority` 는 로스터가 카드를 발언 순서대로 놓을 때 읽습니다
    (`order_by_priority`). 전부 같은 값이라 여기서는 넘긴 순서가 그대로 나옵니다.
    """

    def __init__(self, key: str, debate_priority: int = 100):
        self.key = key
        self.debate_priority = debate_priority


class _StubPool:
    """`list_all()` 만 흉내 내는 에이전트 풀."""

    def __init__(self, keys: List[str]):
        self.keys = list(keys)

    def list_all(self):
        return [_StubAgent(k) for k in self.keys]


class _StubConfig:
    """MCP 서버가 없는 설정."""

    agents: dict = {}
    mcp_servers: dict = {}
    enabled_mcp_servers: dict = {}


class _FakeManager:
    """서버를 실제로 띄우지 않는 MCP 매니저."""

    def __init__(self):
        self.reloads = 0
        self.workspace = Path(".").resolve()

    async def reload_from_config(self):
        self.reloads += 1
        return {}

    def connection_status(self):
        return {}


class _FakePool:
    """런타임을 실제로 띄우지 않는 풀.

    `reload_all()` 이 살아 있는 런타임 전부에 걸린다는 것이 요점이므로, 매니저
    하나를 대표로 두고 그것이 몇 번 다시 떴는지만 셉니다.
    """

    def __init__(self, manager: "_FakeManager"):
        self.manager = manager

    def get(self, workspace=None):
        return self.manager

    async def reload_all(self):
        await self.manager.reload_from_config()
        return {}


@pytest.fixture()
def roster(monkeypatch):
    runner = _FakeRunner([])
    manager = _FakeManager()
    monkeypatch.setattr(roster_reads, "get_debate_runner", lambda: runner)
    monkeypatch.setattr(roster_reads, "get_runtime_pool", lambda: _FakePool(manager))
    monkeypatch.setattr(roster_apply, "get_runtime_pool", lambda: _FakePool(manager))
    monkeypatch.setattr(ui, "notify", lambda *a, **k: None)

    control = AgentRosterControl()
    control.build_ui()
    return control, runner, manager


def test_add_agent_sits_right_before_add_from_library(roster):
    """'에이전트 추가' 는 같은 줄에서 '라이브러리에서 추가' 바로 왼쪽입니다."""
    control, _, _ = roster
    row = control.library.button.parent_slot.parent
    buttons = [child for child in row.default_slot.children if child.__class__.__name__ == "Button"]
    at = buttons.index(control.library.button)
    assert buttons[at - 1] is control.admin.add_agent_btn


def test_persona_editor_sits_right_after_add_from_library(roster):
    """'페르소나 편집' 은 같은 줄에서 '라이브러리에서 추가' 바로 오른쪽입니다."""
    control, _, _ = roster
    row = control.library.button.parent_slot.parent
    buttons = [child for child in row.default_slot.children if child.__class__.__name__ == "Button"]
    at = buttons.index(control.library.button)
    assert buttons[at + 1] is control.persona_button


def test_controls_are_open_when_nothing_is_running(roster):
    control, _, _ = roster
    assert control.state.mcp_locked is False
    assert control.mcp.add_btn._props.get("disable") is None
    assert control.mcp.lock_hint.visible is False


def test_a_running_debate_locks_the_controls(roster):
    control, runner, _ = roster

    runner.running = ["session-a", "session-b"]
    control.refresh_mcp_lock()

    assert control.state.mcp_locked is True
    assert "2개" in control.state.mcp_lock_reason
    assert control.mcp.add_btn._props.get("disable") is True
    assert control.mcp.lock_hint.visible is True
    assert control.mcp.lock_badge.visible is True


@pytest.mark.asyncio
async def test_locked_toggle_never_reaches_the_conf_file(roster, monkeypatch):
    control, runner, manager = roster
    writes: List[tuple] = []
    monkeypatch.setattr(roster_writes, "set_mcp_server_enabled_in_conf_file",
        lambda *args, **kwargs: writes.append(args),
    )

    runner.running = ["session-a"]
    await control.mcp.on_toggle("filesystem", False)

    assert writes == [], "토론 중에는 설정 파일을 건드리면 안 됩니다"
    assert manager.reloads == 0, "토론 중에는 서버를 다시 띄우면 안 됩니다"


@pytest.mark.asyncio
async def test_toggle_writes_and_reloads_once_the_debate_is_over(roster, monkeypatch):
    control, runner, manager = roster
    writes: List[tuple] = []
    monkeypatch.setattr(roster_writes, "set_mcp_server_enabled_in_conf_file",
        lambda *args, **kwargs: writes.append(args),
    )

    runner.running = ["session-a"]
    control.refresh_mcp_lock()
    runner.running = []            # 마지막 라운드까지 끝나 아티팩트가 나왔습니다
    control.refresh_mcp_lock()
    assert control.state.mcp_locked is False

    await control.mcp.on_toggle("filesystem", False)

    assert [args[:2] for args in writes] == [("filesystem", False)]
    assert manager.reloads == 1


@pytest.mark.asyncio
async def test_dialogs_refuse_to_open_while_a_debate_runs(roster, monkeypatch):
    """추가·삭제·도구 할당 창은 잠긴 동안 아예 열리지 않습니다."""
    control, runner, _ = roster
    opened: List[str] = []
    monkeypatch.setattr(ui, "dialog", lambda *a, **k: opened.append("dialog"))

    runner.running = ["session-a"]
    control.mcp.open_add_dialog()
    control.mcp.open_delete_dialog("filesystem")
    control.dialogs.open_tools("orchestrator")

    assert opened == []


@pytest.mark.asyncio
async def test_agent_tool_change_does_not_restart_the_servers(roster):
    """도구 할당은 서버 구성을 바꾸지 않습니다. 다시 띄우면 몇 초만 버립니다."""
    control, _, manager = roster
    written: List[str] = []

    await control.changes.apply_conf_change(
        lambda: written.append("conf"), "저장했습니다.", restart_servers=False
    )

    assert written == ["conf"]
    assert manager.reloads == 0


@pytest.mark.asyncio
async def test_server_change_still_restarts_the_servers(roster):
    control, _, manager = roster

    await control.changes.apply_conf_change(lambda: None, "저장했습니다.", restart_servers=True)

    assert manager.reloads == 1


# --------------------------------------------------------------- conf.json 다시 읽기


def test_sync_keeps_choices_prunes_removed_and_turns_new_ones_on(roster):
    """설정을 다시 읽은 뒤 선택 상태를 지금 있는 에이전트에 맞춥니다."""
    control, _, _ = roster
    control.state.selected_agents = {"orchestrator": True, "architect": False, "gone": True}
    control.state.agent_pool = _StubPool(["orchestrator", "architect", "researcher"])

    control.state.sync_with_pool()

    assert control.state.selected_agents == {
        "orchestrator": True,      # 켜 둔 것은 그대로
        "architect": False,        # 끈 것도 그대로
        "researcher": True,        # 새로 생긴 것은 켠 채로
    }
    assert "gone" not in control.state.selected_agents, "사라진 에이전트는 목록에서도 빠져야 합니다"


@pytest.mark.asyncio
async def test_reload_is_refused_while_a_debate_runs(roster, monkeypatch):
    control, runner, manager = roster
    rereads: List[str] = []
    reloaded: List[int] = []

    def get_config(*args, **kwargs):
        # 화면을 다시 그리며 설정을 **읽는** 것은 정상입니다. 막아야 하는 것은
        # 파일을 다시 읽어 전역 설정을 갈아 끼우는 쪽(reload=True)입니다.
        if kwargs.get("reload"):
            rereads.append("reload")
        return _StubConfig()

    monkeypatch.setattr(roster_reads, "get_config", get_config)
    monkeypatch.setattr(roster_apply, "get_config", get_config)
    monkeypatch.setattr(roster_apply, "reload_agent_pool", lambda: reloaded.append(1))

    runner.running = ["session-a"]
    await control.admin.on_reload_conf()

    assert rereads == [], "토론 중에는 설정 파일을 다시 읽지 않습니다"
    assert reloaded == []
    assert manager.reloads == 0


@pytest.mark.asyncio
async def test_broken_conf_leaves_the_running_setup_untouched(roster, monkeypatch):
    """설정 파일이 깨져 있으면 아무것도 바꾸지 않고 돌아옵니다."""
    control, _, manager = roster
    original_pool = control.state.agent_pool

    def get_config(*args, **kwargs):
        if kwargs.get("reload"):
            raise ConfigError("JSON 문법 오류")
        return _StubConfig()

    reloaded: List[int] = []
    monkeypatch.setattr(roster_reads, "get_config", get_config)
    monkeypatch.setattr(roster_apply, "get_config", get_config)
    monkeypatch.setattr(roster_apply, "reload_agent_pool", lambda: reloaded.append(1))

    await control.admin.on_reload_conf()

    assert reloaded == [], "읽지도 못한 설정으로 풀을 다시 만들면 안 됩니다"
    assert control.state.agent_pool is original_pool
    assert manager.reloads == 0


@pytest.mark.asyncio
async def test_servers_restart_only_when_their_config_changed(roster, monkeypatch):
    """에이전트만 바뀌었으면 MCP 서버를 다시 띄우지 않습니다 (몇 초를 버립니다)."""
    control, _, manager = roster
    monkeypatch.setattr(roster_reads, "get_config", lambda *a, **k: _StubConfig())
    monkeypatch.setattr(roster_apply, "get_config", lambda *a, **k: _StubConfig())
    monkeypatch.setattr(roster_apply, "reload_agent_pool",
                        lambda: _StubPool(["orchestrator", "researcher"]))

    monkeypatch.setattr(control.apply, "mcp_fingerprint", lambda: {"git": ("python", (), ())})
    await control.admin.on_reload_conf()
    assert manager.reloads == 0

    fingerprints = iter([{"git": ("python", (), ())}, {"git": ("node", (), ())}])
    monkeypatch.setattr(control.apply, "mcp_fingerprint", lambda: next(fingerprints))
    await control.admin.on_reload_conf()
    assert manager.reloads == 1, "MCP 구성이 바뀌었으면 서버도 맞춰야 합니다"


@pytest.mark.asyncio
async def test_reload_picks_up_a_newly_added_agent(roster, monkeypatch):
    control, _, _ = roster
    monkeypatch.setattr(roster_reads, "get_config", lambda *a, **k: _StubConfig())
    monkeypatch.setattr(roster_apply, "get_config", lambda *a, **k: _StubConfig())
    monkeypatch.setattr(roster_apply, "reload_agent_pool",
                        lambda: _StubPool(["orchestrator", "architect", "researcher"]))
    monkeypatch.setattr(control.apply, "mcp_fingerprint", lambda: {})
    control.state.selected_agents = {"orchestrator": True, "architect": True}

    await control.admin.on_reload_conf()

    # 새 에이전트가 선택 목록에 들어오고, 켜진 채로 나옵니다.
    assert control.state.selected_agents["researcher"] is True
    assert set(control.state.selected_agents) == {"orchestrator", "architect", "researcher"}


# ---------------------------------------------------------------- 런타임 상태 칩
#
# 서버는 이제 앱 기동 때가 아니라 **첫 토론 때** 그 폴더에서 뜹니다. 그래서 화면이
# 열려 있는 동안 상태가 실제로 바뀌고, 화면이 그 순간을 보고 있어야 합니다.


class _ServerConfig:
    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.command = "node"


class _ConfigWithServers:
    agents: dict = {}
    mcp_servers = {"filesystem": _ServerConfig()}
    enabled_mcp_servers = mcp_servers


class _LateStartPool:
    """첫 조회에는 아직 안 떠 있고, 그 뒤부터 떠 있는 풀."""

    def __init__(self, manager):
        self.manager = manager
        self.started = False

    def get(self, workspace=None):
        return self.manager if self.started else None


class _ConnectedManager:
    workspace = Path(".").resolve()

    def connection_status(self):
        return {"filesystem": {"connected": True, "available": True, "tool_count": 14,
                               "command": "node", "endpoint": "node", "transport": "stdio",
                               "remote": False, "error": None}}


def test_a_workspace_without_a_runtime_shows_nothing_running(roster, monkeypatch):
    """이 대화의 폴더에 서버가 없으면 "미기동" 이어야 합니다.

    예전에는 기본 런타임으로 물러섰습니다. 그러면 다른 폴더를 쓰는 대화에 **남의
    작업 공간에서 뜬 서버**가 "도구 14" 로 그려집니다 — 이 대화의 서버는 하나도
    안 떠 있는데 말입니다.
    """
    control, _, _ = roster
    monkeypatch.setattr(roster_reads, "get_config", lambda *a, **k: _ConfigWithServers())
    monkeypatch.setattr(roster_apply, "get_config", lambda *a, **k: _ConfigWithServers())
    monkeypatch.setattr(roster_reads, "get_runtime_pool",
                        lambda: _LateStartPool(_ConnectedManager()))
    monkeypatch.setattr(roster_apply, "get_runtime_pool",
                        lambda: _LateStartPool(_ConnectedManager()))

    control.mcp.refresh_status()

    assert control.reads.runtime(control.state.workspace_dir) is None
    assert control.mcp.status_seen == (), "뜨지 않은 런타임의 상태가 그려졌습니다"


def test_the_chip_follows_a_runtime_that_starts_mid_debate(roster, monkeypatch):
    """토론이 도는 **중에** 서버가 떠도 칩이 따라가야 합니다.

    잠금 사유만 보던 시절에는 못 봤습니다 — 토론 시작과 함께 잠기고, 그 뒤로는
    사유가 그대로라 조기 반환했기 때문입니다. 그래서 도구가 다 붙은 뒤에도
    "미기동" 이 토론이 끝날 때까지 남았습니다.
    """
    control, runner, _ = roster
    pool = _LateStartPool(_ConnectedManager())
    monkeypatch.setattr(roster_reads, "get_config", lambda *a, **k: _ConfigWithServers())
    monkeypatch.setattr(roster_apply, "get_config", lambda *a, **k: _ConfigWithServers())
    monkeypatch.setattr(roster_reads, "get_runtime_pool", lambda: pool)
    monkeypatch.setattr(roster_apply, "get_runtime_pool", lambda: pool)

    # 토론이 시작됩니다 — 아직 서버는 뜨기 전.
    runner.running = ["session-a"]
    control.refresh_mcp_lock()
    assert control.state.mcp_locked is True
    assert control.mcp.status_seen == ()

    # 잠금 사유는 그대로인 채로 런타임만 떴습니다.
    pool.started = True
    control.mcp.sync()

    assert control.mcp.status_seen == (("filesystem", True, 14),)

    # 바뀐 것이 없으면 다시 그리지 않습니다 (타이머가 2초마다 부릅니다).
    drawn = []
    monkeypatch.setattr(control.mcp, "refresh_status", lambda: drawn.append(1))
    control.mcp.sync()
    assert drawn == []


def test_opening_the_ledger_unfolds_the_roster_and_the_ledger(roster):
    """요약 띠의 쟁점 칩 클릭 시 호출됩니다. 결정 장부는 로스터 패널 하단에 위치하므로, 로스터와 장부 패널을 모두 전개해야 사용자에게 표시됩니다."""
    control, _, _ = roster
    control.expansion.set_value(False)
    assert control.ledger.expansion.value is False

    target = control.open_ledger()

    assert target is control.ledger.expansion
    assert control.expansion.value is True and control.ledger.expansion.value is True
