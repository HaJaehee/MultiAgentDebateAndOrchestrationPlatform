"""에이전트 추가 대화상자 (`app/ui/components/roster/add_agent_dialog.py`).

기본값과 같은 항목은 conf.json 에 적지 않는다는 규칙(덮어쓰기 계산)과, 양식에서 [추가] 까지의 경로를 봅니다.
설정은 저장소의 conf.json 을 읽기만 하고, 기록은 가짜 서비스가 받아 둡니다.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from nicegui import ui

from app.config import get_config
from app.ui.components.decision_picker import DecisionChoice
from app.ui.components.roster.add_agent_dialog import AddAgentDialog, decision_overrides, thinking_overrides

ST = SimpleNamespace(enabled=False, mode="prompt", max_steps=8, show_steps=False)
DL = SimpleNamespace(enabled=False, backend="jev", threshold=0.5)


def _choice(backend: str = "jev", **fields: Any) -> DecisionChoice:
    return DecisionChoice(backend=backend, fields=fields)


# ------------------------------------------------------------------ 덮어쓰기 계산


def test_thinking_left_at_the_defaults_writes_nothing():
    assert thinking_overrides(ST, enabled=False, mode="prompt", max_steps=8, show_steps=False) == {}


def test_turning_thinking_on_writes_the_three_core_fields():
    assert thinking_overrides(ST, enabled=True, mode="prompt", max_steps=8, show_steps=False) == {
        "enabled": True, "mode": "prompt", "max_steps": 8,
    }
    assert thinking_overrides(ST, enabled=True, mode="native", max_steps=8, show_steps=True) == {
        "enabled": True, "mode": "native", "max_steps": 8, "show_steps": True,
    }


def test_a_change_while_thinking_stays_off_writes_only_that_field():
    assert thinking_overrides(ST, enabled=False, mode="mcp", max_steps=8, show_steps=False) == {"mode": "mcp"}


def test_decision_left_at_the_defaults_writes_nothing():
    assert decision_overrides(DL, enabled=False, choice=_choice(model=""), threshold=0.5) == {}


def test_turning_the_decision_llm_on_names_its_backend_and_typed_fields():
    assert decision_overrides(
        DL, enabled=True, choice=_choice("laya", model="laya-latest", api_key=""), threshold=0.7,
    ) == {"enabled": True, "backend": "laya", "threshold": 0.7, "model": "laya-latest"}
    assert decision_overrides(DL, enabled=True, choice=_choice(), threshold=0.5) == {
        "enabled": True, "backend": "jev",
    }


# ------------------------------------------------------------------ 대화상자


class FakeService:
    def __init__(self) -> None:
        self.added: List[Dict[str, Any]] = []

    def raw_agents(self) -> Dict[str, Any]:
        return {}

    def skills_view(self):
        return [], "skills"

    def add_agent(self, key, name, role, **kwargs) -> None:
        self.added.append({"key": key, "name": name, "role": role, **kwargs})


class FakeChanges:
    def __init__(self) -> None:
        self.messages: List[str] = []

    def link_env_reload(self, *pickers: Any) -> None:
        pass

    def refresh_when_closed(self, dialog: Any) -> None:
        pass

    async def apply_agent_change(self, write, done_message: str) -> None:
        write()
        self.messages.append(done_message)


@pytest.fixture
def notes(monkeypatch) -> List[str]:
    shown: List[str] = []
    monkeypatch.setattr(ui, "notify", lambda message, **kw: shown.append(str(message)))
    return shown


@pytest.fixture
def dialog():
    service, changes = FakeService(), FakeChanges()
    dlg = AddAgentDialog(service, service, changes, get_config())
    dlg.open()
    return dlg, service, changes


def _fill(dlg: AddAgentDialog, key: str = "data_analyst", name: str = "Data Analyst", role: str = "Metrics") -> None:
    dlg.key_in.set_value(key)
    dlg.name_in.set_value(name)
    dlg.role_in.set_value(role)


def test_the_form_starts_from_the_global_llm_defaults(dialog):
    dlg, _, _ = dialog
    assert dlg.number_fields["temperature"].value == dlg.defaults.get("temperature")
    assert dlg.st_enabled.value == bool(dlg.st_default.enabled)
    assert dlg.dl_enabled.value == bool(dlg.dl_default.enabled)
    assert set(dlg.boxes) >= set(get_config().mcp_servers), "conf.json 의 MCP 서버마다 상자 하나"
    assert not any(box.value for box in dlg.boxes.values()), "처음에는 아무 도구도 고르지 않습니다"


@pytest.mark.parametrize("key, name, role, message", [
    ("", "A", "B", "키, 이름, 역할은 필수 입력 항목입니다."),
    ("my key", "A", "B", "키는 영문, 숫자, 밑줄, 하이픈만"),
    ("9lives", "A", "B", "키는 영문, 숫자, 밑줄, 하이픈만"),
    ("-dash", "A", "B", "키는 영문, 숫자, 밑줄, 하이픈만"),
    ("orchestrator", "A", "B", "'orchestrator' 키를 가진 에이전트가 이미 존재합니다."),
])
def test_a_bad_identity_is_refused_before_anything_is_written(dialog, notes, key, name, role, message):
    dlg, service, _ = dialog
    _fill(dlg, key, name, role)
    asyncio.run(dlg.do_add())
    assert service.added == [] and notes and notes[0].startswith(message)


def test_an_untouched_form_writes_only_the_identity_and_choices(dialog, notes):
    dlg, service, changes = dialog
    _fill(dlg)
    dlg.prompt_in.set_value("지표를 요구합니다.")
    first_server = next(iter(get_config().mcp_servers), None)
    if first_server:
        dlg.boxes[first_server].set_value(True)

    asyncio.run(dlg.do_add())

    assert notes == []
    [added] = service.added
    assert (added["key"], added["name"], added["role"]) == ("data_analyst", "Data Analyst", "Metrics")
    assert added["system_prompt"] == "지표를 요구합니다."
    assert added["overrides"] == {}, "기본값 그대로인 LLM 항목은 적지 않고 전역 llm 을 상속합니다"
    assert added["sequential_thinking"] == {}
    assert "decision_llm" not in added
    assert added["allowed_mcp_servers"] == ([first_server] if first_server else [])
    assert added["debate_stance"] == "neutral"
    assert changes.messages[0].startswith("'Data Analyst' 에이전트를 추가하였습니다.")


def test_edited_llm_fields_are_the_only_overrides(dialog, notes):
    dlg, service, _ = dialog
    _fill(dlg)
    dlg.number_fields["max_tool_iterations"].set_value(3)
    dlg.st_enabled.set_value(not dlg.st_default.enabled)

    asyncio.run(dlg.do_add())

    [added] = service.added
    assert added["overrides"].get("max_tool_iterations") == 3
    assert isinstance(added["overrides"]["max_tool_iterations"], int)
    assert added["sequential_thinking"]["enabled"] is (not dlg.st_default.enabled)


def test_the_builder_draft_fills_the_form_without_blanking_it(dialog):
    from app.agents.draft import AgentDraft

    dlg, _, _ = dialog
    dlg.role_in.set_value("이미 적은 역할")
    dlg._chat = SimpleNamespace(servers=[], skills=[])
    dlg.apply_draft(AgentDraft(key="", name="분석가", role="", system_prompt="당신은 분석가입니다."))

    assert dlg.key_in.value, "키가 비어 있으면 설계도의 이름으로 만듭니다"
    assert dlg.name_in.value == "분석가" and dlg.prompt_in.value == "당신은 분석가입니다."
    assert dlg.role_in.value == "이미 적은 역할", "빈 값으로 덮어쓰지 않습니다"
