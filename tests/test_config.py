import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.config import AgentConfig, RootConfig, active_config_path, get_config, load_config, resolve_env_vars
from app.common.errors import ConfigError

# conf.json is gitignored; fall back to the committed template on a fresh clone.
CONFIG_PATH = "conf.json" if Path("conf.json").exists() else "conf.example.json"


def test_resolve_env_vars(monkeypatch):
    monkeypatch.setenv("TEST_KEY", "secret_value_123")
    data = {
        "key1": "${TEST_KEY}",
        "key2": "${NON_EXISTENT_VAR:-default_val}",
        "nested": {"list": ["${TEST_KEY}"]}
    }
    resolved = resolve_env_vars(data)
    assert resolved["key1"] == "secret_value_123"
    assert resolved["key2"] == "default_val"
    assert resolved["nested"]["list"] == ["secret_value_123"]


def test_load_conf_json():
    cfg = load_config(CONFIG_PATH)
    assert cfg.app.host == "127.0.0.1"
    assert cfg.app.port == 8000
    assert "orchestrator" in cfg.agents
    assert "architect" in cfg.agents
    assert "coder" in cfg.agents
    assert "critic" in cfg.agents
    assert cfg.agents["orchestrator"].role == "Moderator & Synthesizer"


def test_orchestrator_required():
    invalid_data = {
        "app": {"host": "127.0.0.1", "port": 8000},
        "agents": {
            "coder": {"name": "Coder", "role": "Dev", "model": "gpt-4o"}
        }
    }
    with pytest.raises(ValueError, match="orchestrator"):
        RootConfig.model_validate(invalid_data)


@pytest.mark.parametrize("model, api_base, api_key, expected", [
    ("openai/gpt-4o", None, None, False),
    ("openai/gpt-4o", "http://127.0.0.1:8080/v1", None, True),
    ("openai/gpt-4o", None, "  ", False),      # 공백뿐인 키는 키가 아닙니다
    ("openai/gpt-4o", None, "sk-x", True),
    ("ollama/qwen3", None, None, True),         # 키도 주소도 없이 도는 로컬 런타임
    ("lm_studio/llama", None, None, True),
])
def test_config_and_running_agent_judge_a_system2_endpoint_the_same_way(model, api_base, api_key, expected):
    from app.agents.base import Agent
    from app.config import AgentConfig, system2_endpoint_known

    assert system2_endpoint_known(model, api_base, api_key) is expected
    cfg = AgentConfig(name="A", role="R", model=model, api_base=api_base, api_key=api_key)
    assert cfg.system2_is_live is expected
    assert Agent.system2_is_live.fget(SimpleNamespace(model=model, api_base=api_base, api_key=api_key)) is expected


@pytest.mark.parametrize("name, ok", [
    ("coder", True), ("data_analyst", True), ("_draft", True), ("web-search", True), ("agent2", True),
    ("9lives", False), ("3d_modeler", False), ("-dash", False), ("a b", False), ("", False),
])
def test_bare_keys_must_not_start_with_a_digit_or_hyphen(name, ok):
    """에이전트 키·MCP 서버 이름·전략 이름에 함께 쓰는 규칙. 화면 안내("숫자나 하이픈으로 시작할 수 없습니다")와 같아야 합니다."""
    from app.config import BARE_KEY_PATTERN

    assert bool(BARE_KEY_PATTERN.fullmatch(name)) is ok


# ---------------------------------------------------------------- 읽기 실패는 ConfigError (wiki module-boundaries §6.10)


@pytest.mark.parametrize("text, cause, words", [
    (None, FileNotFoundError, "설정 파일이 없습니다"),
    ('{"agents": ', ValueError, "JSON 문법"),
    ("[]", None, "최상위는 JSON 객체"),
    ('{"agents": {"coder": {"name": "C", "role": "R"}}}', ValidationError, "설정이 올바르지 않습니다"),
])
def test_a_conf_that_cannot_be_used_is_a_config_error(tmp_path: Path, text, cause, words):
    path = tmp_path / "conf.json"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=words) as caught:
        load_config(path)
    assert not isinstance(caught.value, (ValueError, OSError)), "except ValueError 로 잘못 잡히지 않게"
    if cause is not None:
        assert isinstance(caught.value.__cause__, cause)


def test_a_failed_reload_keeps_the_config_in_use(tmp_path: Path):
    from app.config import loader

    good = tmp_path / "good.json"
    good.write_text('{"agents": {"orchestrator": {"name": "O", "role": "R"}}}', encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    saved = (loader._config, loader._config_path)
    try:
        before = get_config(reload=True, config_path=good)
        with pytest.raises(ConfigError):
            get_config(reload=True, config_path=bad)
        assert get_config() is before
        assert active_config_path() == good.resolve()
    finally:
        loader._config, loader._config_path = saved
