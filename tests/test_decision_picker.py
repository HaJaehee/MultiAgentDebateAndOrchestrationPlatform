"""System 1 결정 LLM 선택기 (app/agents/models/catalog.py 의 결정 LLM 부분, app/ui/components/decision_picker.py).

1. 결정 서버의 `/v1/models` 를 읽는다 (Jev `{"models": [{"name"}]}`, OpenAI 호환 `{"data": [{"id"}]}`).
   호스팅 Jev 에 키가 없으면 묻지 않고, 로컬 laya 패키지는 목록이 없다.
2. 키 후보는 값이 있는 환경변수의 이름만이고, 이 백엔드의 기본 변수가 앞에 온다.
3. 선택기는 바꾼 것만 돌려주고, 키는 `${VAR}` 참조로만 적으며, 키 값(평문 포함)을 화면에 싣지 않는다.
4. 모델 설정 창에서 저장까지.
"""

import asyncio
import json

import httpx
import pytest
from nicegui import ui

from app.agents.models import catalog as mc
from app.agents.models.status import ModelStatus
from app.config import DecisionLLMConfig
from app.common.errors import UserInputError
from app.ui.components import decision_picker as dp

JEV_SECRET = "jev-secret-value-0001"
OTHER_SECRET = "other-secret-value-0002"
PLAIN_SECRET = "plain-conf-secret-0003"

_DECISION_VARS = (
    "DECISION_BACKEND", "DECISION_MODEL", "DECISION_API_BASE", "DECISION_API_KEY",
    "JEV_API_KEY", "JEV_API_BASE", "JEV_MODEL",
    "LAYA_API_KEY", "LAYA_API_BASE", "LAYA_MODEL", "LAYA_MODEL_PATH",
    "MY_JUDGE_API_KEY", "MY_JUDGE_API_BASE", "MY_JUDGE_MODEL",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in _DECISION_VARS:
        monkeypatch.delenv(var, raising=False)
    mc.clear_cache()
    yield
    mc.clear_cache()


def _transport(handler, seen):
    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return httpx.MockTransport(wrapped)


# ---------------------------------------------------------------- 1. 모델 목록


def test_the_model_list_address_sits_next_to_systemone():
    url = mc.decision_models_url
    assert url(DecisionLLMConfig(backend="jev")) == "https://api.typesafe.ai/v1/models"
    assert url(DecisionLLMConfig(backend="jev", api_base="https://api.typesafe.ai/v1/systemone")) \
        == "https://api.typesafe.ai/v1/models"
    assert url(DecisionLLMConfig(backend="laya", api_base="http://gpu:9000/predict")) == "http://gpu:9000/v1/models"
    assert url(DecisionLLMConfig(backend="laya", api_base="http://gpu:9000")) == "http://gpu:9000/v1/models"
    assert url(DecisionLLMConfig(backend="laya")) is None, "로컬 laya 패키지는 물을 서버가 없습니다"


@pytest.mark.asyncio
async def test_jev_models_are_read_with_the_key_in_a_bearer_header():
    seen = []
    payload = {"models": [{"name": "jev-latest", "description": "…"}, {"name": "jev-preview"}]}
    cfg = DecisionLLMConfig(backend="jev", api_key=JEV_SECRET)
    listing = await mc.list_decision_models(cfg, transport=_transport(lambda r: httpx.Response(200, json=payload), seen))

    assert listing.state == mc.LIVE and listing.models == ("jev-latest", "jev-preview")
    assert str(seen[0].url) == "https://api.typesafe.ai/v1/models"
    assert seen[0].headers["authorization"] == f"Bearer {JEV_SECRET}"
    assert JEV_SECRET not in str(seen[0].url)


@pytest.mark.asyncio
async def test_no_key_for_hosted_jev_sends_nothing_and_local_laya_has_no_list():
    seen = []
    transport = _transport(lambda r: httpx.Response(200, json={"models": []}), seen)
    no_key = await mc.list_decision_models(DecisionLLMConfig(backend="jev"), transport=transport)
    assert no_key.state == mc.NO_KEY and not seen

    local = await mc.list_decision_models(DecisionLLMConfig(backend="laya"), transport=transport)
    assert local.state == mc.LOCAL and not seen

    own = await mc.list_decision_models(
        DecisionLLMConfig(backend="laya", api_base="http://gpu:9000"),
        transport=_transport(lambda r: httpx.Response(200, json={"data": [{"id": "laya-7b"}]}), seen),
    )
    assert own.models == ("laya-7b",) and "authorization" not in seen[0].headers, \
        "자체 Laya 서버에는 키 없이도 물어봅니다"


@pytest.mark.asyncio
async def test_a_rejected_key_is_reported_and_nothing_is_substituted():
    cfg = DecisionLLMConfig(backend="jev", api_key="wrong")
    listing = await mc.list_decision_models(cfg, transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    assert listing.state == mc.AUTH and listing.models == ()


# ---------------------------------------------------------------- 2. 키 후보


def test_key_candidates_are_names_of_set_variables_with_the_backend_defaults_first():
    env = {"JEV_API_KEY": JEV_SECRET, "DECISION_API_KEY": "", "ZED_API_KEY": OTHER_SECRET,
           "LAYA_API_KEY": "l", "HF_TOKEN": "t", "PATH": "/bin", "MADO_ACCESS_TOKEN": "m", "MADO_API_KEY": "m"}
    assert mc.decision_key_vars(env, "jev") == ["JEV_API_KEY", "LAYA_API_KEY", "ZED_API_KEY"],         "MADO 자체의 비밀(원격 접속 토큰 등)은 결정 서버로 보낼 후보가 아닙니다"
    assert mc.decision_key_vars(env, "laya")[0] == "LAYA_API_KEY"


# ---------------------------------------------------------------- 3. 선택기


def _listing(models):
    async def lister(cfg, force=False):
        return mc.ModelListing(mc.LIVE, tuple(models.get(cfg.backend, ())), fetched_at=1.0)

    return lister


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def _texts(page):
    found = []
    for el in page.layout.descendants():
        found.append(json.dumps(el._props, ensure_ascii=False, default=str))  # noqa: SLF001
        found.append(str(getattr(el, "text", "") or ""))
        found.append(str(getattr(el, "value", "") or ""))
    return "\n".join(found)


def _picker(raw_dl=None, *, backend="jev", global_dl=None, models=None, prober=None):
    return dp.DecisionPicker(
        raw_dl=raw_dl or {}, global_dl=global_dl or DecisionLLMConfig(), backend=backend,
        lister=_listing(models or {"jev": ["jev-latest", "jev-preview"]}), prober=prober,
    )


@pytest.mark.asyncio
async def test_untouched_picker_writes_nothing_and_shows_no_key(ui_page, monkeypatch):
    monkeypatch.setenv("JEV_API_KEY", JEV_SECRET)
    monkeypatch.setenv("DECISION_MODEL", "jev-1.13.0")
    raw = {"backend": "jev", "model": "${DECISION_MODEL}", "api_key": "${JEV_API_KEY}"}
    with ui_page:
        picker = _picker(raw)
        await _settle()
        assert picker.key_select.value == "${JEV_API_KEY}"
        assert picker.model_input.visible and picker.model_input.value == "${DECISION_MODEL}", \
            "참조로 적힌 모델은 직접 입력 칸에 그대로 보입니다"
        choice = picker.result()
        assert choice.fields == {} and choice.clear_api_key is False and choice.backend == "jev"
        assert picker.effective_config().effective_api_key == JEV_SECRET
        assert JEV_SECRET not in _texts(ui_page)
        assert "jev-1.13.0" in picker.hint_label.text, "참조가 지금 어떤 모델로 풀리는지 보여 줍니다"


@pytest.mark.asyncio
async def test_picking_a_key_variable_and_a_listed_model_writes_references(ui_page, monkeypatch):
    monkeypatch.setenv("JEV_API_KEY", JEV_SECRET)
    monkeypatch.setenv("TEAM_JEV_API_KEY", OTHER_SECRET)
    with ui_page:
        picker = _picker()
        await _settle()
        assert picker.key_select.value == dp.KEY_DEFAULT
        assert list(picker.model_select.options)[0] == dp.CUSTOM_MODEL, "'모델 직접 입력' 은 늘 맨 위입니다"
        assert picker.model_select.value == dp.DEFAULT_MODEL

        picker.key_select.value = "${TEAM_JEV_API_KEY}"
        picker.model_select.value = "jev-preview"
        choice = picker.result()
        assert choice.fields == {"model": "jev-preview", "api_key": "${TEAM_JEV_API_KEY}"}
        assert picker.effective_config().effective_api_key == OTHER_SECRET
        texts = _texts(ui_page)
        assert JEV_SECRET not in texts and OTHER_SECRET not in texts


@pytest.mark.asyncio
async def test_back_to_the_default_key_clears_and_a_typed_value_is_refused(ui_page, monkeypatch):
    monkeypatch.setenv("JEV_API_KEY", JEV_SECRET)
    with ui_page:
        picker = _picker({"api_key": "${TEAM_JEV_API_KEY}"})
        await _settle()
        assert "(값 없음)" in picker.key_select.options["${TEAM_JEV_API_KEY}"]
        picker.key_select.value = dp.KEY_DEFAULT
        assert picker.result().clear_api_key is True

        picker.key_select.value = dp.KEY_CUSTOM
        picker.key_input.value = "sk-live-0123"
        with pytest.raises(UserInputError):
            picker.result()
        picker.key_input.value = "MY_JEV_KEY"
        assert picker.result().fields["api_key"] == "${MY_JEV_KEY}"


@pytest.mark.asyncio
async def test_a_plain_key_stays_hidden_and_kept_until_replaced(ui_page):
    with ui_page:
        picker = _picker({"api_key": PLAIN_SECRET})
        await _settle()
        assert picker.key_select.value == dp.KEY_PLAIN
        assert PLAIN_SECRET not in _texts(ui_page)
        choice = picker.result()
        assert "api_key" not in choice.fields and not choice.clear_api_key
        assert picker.effective_config().effective_api_key == PLAIN_SECRET, "연결 확인·목록에는 서버 쪽에서 씁니다"


@pytest.mark.asyncio
async def test_direct_model_input_and_switching_to_laya(ui_page):
    with ui_page:
        picker = _picker({"model": "jev-latest"}, models={"jev": ["jev-latest"], "laya": []})
        await _settle()
        assert picker.model_select.value == "jev-latest" and not picker.path_input.visible

        picker.model_select.value = dp.CUSTOM_MODEL
        picker.model_input.value = " jev-1.13.0 "
        assert picker.result().fields == {"model": "jev-1.13.0"}, "목록에 없어도 적은 그대로 저장합니다"
        picker._leave_custom_model()  # noqa: SLF001 - '목록에서 고르기' 버튼
        assert picker.model_select.value is None, "목록에 없는 값이면 아무 모델이나 고르지 않습니다"

        picker.model_select.value = dp.DEFAULT_MODEL
        assert picker.result().fields == {"model": ""}, "기본값을 고르면 적힌 모델을 지웁니다"

        picker.backend_select.value = "laya"
        await _settle()
        assert picker.path_input.visible
        assert picker.model_select.options[dp.DEFAULT_MODEL] == "기본값 (현재: laya-latest)"
        assert picker.result().backend == "laya"


# ---------------------------------------------------------------- 4. 직접 적은 백엔드 (ADR-062)


def test_a_typed_backend_reads_its_own_env_prefix_and_needs_an_address(monkeypatch):
    monkeypatch.setenv("MY_JUDGE_API_KEY", OTHER_SECRET)
    monkeypatch.setenv("MY_JUDGE_MODEL", "judge-2")
    cfg = DecisionLLMConfig(backend=" My-Judge ")
    assert cfg.backend == "my-judge" and cfg.env_prefix == "MY_JUDGE" and not cfg.is_builtin_backend
    assert cfg.effective_api_key == OTHER_SECRET and cfg.effective_model == "judge-2"
    assert cfg.effective_api_base is None and not cfg.is_live, "기본 주소가 없으니 키만으로는 부를 수 없습니다"

    monkeypatch.setenv("MY_JUDGE_API_BASE", "http://judge:9000/v1/")
    assert cfg.effective_api_base == "http://judge:9000/v1" and cfg.is_live
    monkeypatch.delenv("MY_JUDGE_MODEL")
    assert cfg.effective_model == "", "모델을 정하지 않으면 서버가 정합니다"
    assert mc.decision_key_vars({"MY_JUDGE_API_KEY": "x", "JEV_API_KEY": "y"}, "my-judge")[0] == "MY_JUDGE_API_KEY"

    for bad in ("1judge", "my judge", "mado", "mado-x", "x" * 33):
        with pytest.raises(ValueError):
            DecisionLLMConfig(backend=bad)


def test_the_conf_editor_accepts_a_typed_backend_and_refuses_a_bad_name():
    from app.config.editors.model_settings import _normalize_decision_llm_dict

    assert _normalize_decision_llm_dict({"backend": "My-Judge"}) == {"backend": "my-judge"}
    with pytest.raises(UserInputError, match="mado"):
        _normalize_decision_llm_dict({"backend": "mado"})


def test_every_bad_model_setting_is_refused_as_user_input(tmp_path):
    """숫자 아닌 수치, 검증에 걸리는 기존 블록도 `ValueError` 가 아니라 사람이 고칠 입력 오류입니다 (§6.10)."""
    import json

    from app.config import set_agent_limits_in_conf_file, set_agent_model_settings_in_conf_file

    conf = tmp_path / "conf.json"
    conf.write_text(json.dumps({"agents": {
        "orchestrator": {"name": "O", "role": "R"},
        "coder": {"name": "C", "role": "R", "decision_llm": "jev"},
    }}), encoding="utf-8")
    before = conf.read_text(encoding="utf-8")
    with pytest.raises(UserInputError, match="숫자"):
        set_agent_model_settings_in_conf_file("coder", decision_llm={"threshold": "abc"}, config_path=conf)
    with pytest.raises(UserInputError, match="decision_llm"):
        set_agent_model_settings_in_conf_file("coder", system2_overrides={"model": "x/y"}, config_path=conf)
    with pytest.raises(UserInputError, match="숫자"):
        set_agent_limits_in_conf_file("coder", max_tokens="many", config_path=conf)
    assert conf.read_text(encoding="utf-8") == before


@pytest.mark.asyncio
async def test_a_typed_backend_is_called_over_the_systemone_http_api(monkeypatch):
    from app.agents.llm.decision import DecisionCaller, DecisionQuestion

    monkeypatch.setenv("MY_JUDGE_API_KEY", OTHER_SECRET)
    seen = []

    def handler(request):
        return httpx.Response(200, json={"model": "judge-2", "answers": {"g": {"type": "noul", "noul": 0.7}}})

    caller = DecisionCaller(http_transport=_transport(handler, seen))
    cfg = DecisionLLMConfig(enabled=True, backend="my-judge", api_base="http://judge:9000")
    resp = await caller.evaluate(cfg, "상태", {"g": DecisionQuestion(type="noul", instructions="?")})
    assert str(seen[0].url) == "http://judge:9000/v1/systemone"
    assert seen[0].headers["authorization"] == f"Bearer {OTHER_SECRET}"
    assert resp.answers["g"].noul == pytest.approx(0.7)


@pytest.mark.asyncio
async def test_backend_direct_input_is_on_top_and_saves_the_typed_name(ui_page, monkeypatch):
    monkeypatch.setenv("MY_JUDGE_API_KEY", OTHER_SECRET)
    with ui_page:
        picker = _picker(models={"jev": ["jev-latest"], "my-judge": ["judge-1", "judge-2"]})
        await _settle()
        assert list(picker.backend_select.options)[0] == dp.CUSTOM_BACKEND, "'백엔드 직접 입력' 은 늘 맨 위입니다"
        assert not picker.backend_input.visible

        picker.backend_select.value = dp.CUSTOM_BACKEND
        assert picker.backend_input.visible
        with pytest.raises(UserInputError):
            picker.result()
        picker.backend_input.value = "my judge"
        with pytest.raises(UserInputError):
            picker.result()

        picker.backend_input.value = "My-Judge"
        picker._on_backend_change()  # noqa: SLF001 - 칸을 벗어날 때
        await _settle()
        assert picker.backend == "my-judge"
        assert "MY_JUDGE_API_KEY" in picker.key_select.options[dp.KEY_DEFAULT], "기본 키는 이 백엔드의 변수입니다"
        assert "judge-2" in picker.model_select.options and picker.model_select.options[dp.DEFAULT_MODEL] \
            == "기본값 (현재: 서버 지정)"
        assert "/v1/systemone" in picker.hint_label.text and "MY_JUDGE_API_BASE" in picker.hint_label.text
        picker.model_select.value = "judge-2"
        choice = picker.result()
        assert choice.backend == "my-judge" and choice.fields == {"model": "judge-2"}
        assert OTHER_SECRET not in _texts(ui_page)


@pytest.mark.asyncio
async def test_a_saved_typed_backend_comes_back_as_its_own_choice(ui_page):
    with ui_page:
        picker = _picker({"backend": "my-judge", "api_base": "http://judge:9000"}, backend="my-judge")
        await _settle()
        assert picker.backend_select.value == "my-judge" and not picker.backend_input.visible
        assert "직접 입력한 백엔드" in picker.backend_select.options["my-judge"]
        choice = picker.result()
        assert choice.backend == "my-judge" and choice.fields == {}


@pytest.mark.asyncio
async def test_connection_check_sends_the_decision_config_with_the_resolved_key(ui_page, monkeypatch):
    monkeypatch.setenv("TEAM_JEV_API_KEY", OTHER_SECRET)
    sent = []

    async def prober(target):
        sent.append(target)
        return ModelStatus(target.id, "ok", latency_ms=7)

    with ui_page:
        picker = _picker(prober=prober)
        await _settle()
        picker.key_select.value = "${TEAM_JEV_API_KEY}"
        picker.model_select.value = "jev-latest"
        await picker._probe()  # noqa: SLF001 - '연결 확인' 버튼
        assert sent[0].decision_cfg.effective_api_key == OTHER_SECRET
        assert sent[0].model == "jev/jev-latest" and sent[0].is_live
        assert "연결됨" in picker.probe_label.text and OTHER_SECRET not in _texts(ui_page)


# ---------------------------------------------------------------- 4. 모델 설정 창에서 저장까지


class _IdleRunner:
    def running_sessions(self):
        return []

    def is_running(self, session_id):
        return False


class _NoopRuntimes:
    def get(self, workspace=None):
        return None

    async def reload_all(self):
        return {}


@pytest.mark.asyncio
async def test_the_model_dialog_saves_system1_with_a_key_reference(tmp_path, monkeypatch, ui_page):
    from app.agents import pool as pool_module
    from app.config import get_config, loader, read_conf_file
    from app.services import roster_apply, roster_reads
    from app.services.roster_apply import RosterApply
    from app.services.roster_reads import RosterReads
    from app.services.roster_writes import RosterWrites
    from app.ui.components import model_picker as mp
    from app.ui.components.roster.agent_dialogs import AgentDialogs
    from app.ui.components.roster.changes import RosterChanges
    from app.ui.components.roster.state import RosterState

    monkeypatch.setenv("JEV_API_KEY", JEV_SECRET)
    monkeypatch.setenv("TEAM_JEV_API_KEY", OTHER_SECRET)
    conf_path = tmp_path / "conf.json"
    conf_path.write_text(json.dumps({
        "llm": {"model": "openai/gpt-4o", "api_key": "${OPENAI_API_KEY}"},
        "agents": {
            "orchestrator": {"name": "Master", "role": "Moderator"},
            "critic": {"name": "Critic", "role": "Reviewer"},
        },
    }), encoding="utf-8")
    monkeypatch.setattr(loader, "_config", None)
    monkeypatch.setattr(loader, "_config_path", None)
    monkeypatch.setattr(pool_module, "_agent_pool", None)
    get_config(reload=True, config_path=conf_path)
    monkeypatch.setattr(roster_reads, "get_debate_runner", lambda: _IdleRunner())
    monkeypatch.setattr(roster_reads, "get_runtime_pool", lambda: _NoopRuntimes())
    monkeypatch.setattr(roster_apply, "get_runtime_pool", lambda: _NoopRuntimes())
    monkeypatch.setattr(dp, "list_decision_models", _listing({"jev": ["jev-latest", "jev-preview"]}))

    async def no_models(conn, force=False):
        return mc.ModelListing(mc.NO_KEY, ())

    monkeypatch.setattr(mp, "list_models", no_models)
    monkeypatch.setattr(ui, "notify", lambda *a, **k: None)

    reads, writes, apply = RosterReads(), RosterWrites(), RosterApply()
    state = RosterState(agent_pool=reads.agent_pool())
    changes = RosterChanges(
        state, reads, apply, alive=lambda: True, toast_host=lambda: None, on_lock_changed=lambda: None,
        on_applied=lambda: None, on_write_failed=lambda: None,
    )
    dialogs = AgentDialogs(state, reads, writes, changes)

    handlers = {}
    real_button = ui.button

    def spying_button(text="", *args, on_click=None, **kwargs):
        if text:
            handlers[text] = on_click
        return real_button(text, *args, on_click=on_click, **kwargs)

    monkeypatch.setattr(ui, "button", spying_button)

    try:
        with ui_page:
            dialogs.open_model_settings("critic")
            await _settle()
            assert JEV_SECRET not in _texts(ui_page) and OTHER_SECRET not in _texts(ui_page)
            radio = next(el for el in ui_page.layout.descendants() if isinstance(el, ui.radio))
            radio.value = "system1"
            selects = [el for el in ui_page.layout.descendants() if isinstance(el, ui.select)]
            key_select = next(el for el in selects if "${TEAM_JEV_API_KEY}" in el.options)
            key_select.value = "${TEAM_JEV_API_KEY}"
            model_select = next(el for el in selects if "jev-preview" in el.options)
            model_select.value = "jev-preview"
            await handlers["저장"]()

        raw_text = conf_path.read_text(encoding="utf-8")
        assert JEV_SECRET not in raw_text and OTHER_SECRET not in raw_text
        dl = read_conf_file(conf_path)["agents"]["critic"]["decision_llm"]
        assert dl["enabled"] is True and dl["backend"] == "jev"
        assert dl["model"] == "jev-preview" and dl["api_key"] == "${TEAM_JEV_API_KEY}"
        assert "api_base" not in dl and "model_path" not in dl
        assert "model" not in read_conf_file(conf_path)["agents"]["critic"], "System 2 칸은 건드리지 않았습니다"
    finally:
        loader._config = None  # noqa: SLF001
        loader._config_path = None  # noqa: SLF001
        pool_module._agent_pool = None  # noqa: SLF001
