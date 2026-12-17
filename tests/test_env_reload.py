""".env 다시 읽기 (app/config/env.py `reload_dotenv`, RosterApply.reload_env, 선택기의 `.env 다시 읽기`).

1. 다시 읽으면 새 줄은 넣고, 바뀐 값은 고치고, 지운 줄은 환경 변수에서도 지운다.
   앱을 켜기 전부터 있던 변수(운영체제·실행 스크립트)는 시작할 때처럼 덮지 않는다.
2. 결과와 알림에는 변수 이름만 있고 값은 없다.
3. 서비스는 .env 다음에 conf.json 도 다시 읽어, `${VAR}` 이 새 값으로 풀린 에이전트가 된다.
4. 선택기는 새로 넣은 키를 후보에 올리고, 이미 고른 것은 후보에서 빠져도 그대로 둔다.
"""

import asyncio
import json

import pytest

from app.agents.models import catalog as mc
from app.config import LLMConfig
from app.config import env as env_module
from app.config.env import DotenvReload, DotenvState, load_dotenv_into, reload_dotenv

OLD_SECRET = "old-secret-value-0001"
NEW_SECRET = "new-secret-value-0002"
OS_SECRET = "os-owned-value-0003"


def _write(path, **values):
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


# ---------------------------------------------------------------- 1. 다시 읽기


def test_reload_adds_changes_and_removes_only_what_came_from_dotenv(tmp_path):
    dotenv = tmp_path / ".env"
    _write(dotenv, A_API_KEY=OLD_SECRET, B_API_KEY="b", SHARED=".env-value")
    environ = {"SHARED": OS_SECRET, "PATH": "/bin"}
    state = load_dotenv_into(environ, str(dotenv))
    assert environ["A_API_KEY"] == OLD_SECRET and environ["SHARED"] == OS_SECRET, \
        "시작할 때도 이미 있던 값은 덮지 않습니다 (load_dotenv 와 같은 규칙)"

    _write(dotenv, A_API_KEY=NEW_SECRET, C_API_KEY="c", SHARED="changed-in-dotenv")
    change = reload_dotenv(environ, state)

    assert change.found and change.added == ("C_API_KEY",)
    assert change.changed == ("A_API_KEY",) and change.removed == ("B_API_KEY",)
    assert environ["A_API_KEY"] == NEW_SECRET and environ["C_API_KEY"] == "c"
    assert "B_API_KEY" not in environ, ".env 에서 지운 줄은 환경 변수에서도 지웁니다"
    assert environ["SHARED"] == OS_SECRET and environ["PATH"] == "/bin", "운영체제가 준 변수는 그대로입니다"
    for secret in (OLD_SECRET, NEW_SECRET, OS_SECRET):
        assert secret not in repr(change), "결과에는 이름만 담습니다"

    again = reload_dotenv(environ, state)
    assert not again.any_change


def test_a_missing_file_removes_what_dotenv_had_given(tmp_path):
    dotenv = tmp_path / ".env"
    _write(dotenv, A_API_KEY=OLD_SECRET)
    environ = {}
    state = load_dotenv_into(environ, str(dotenv))
    dotenv.unlink()

    change = reload_dotenv(environ, state)

    assert change.found is False and change.removed == ("A_API_KEY",)
    assert "A_API_KEY" not in environ
    assert environ.get("PYTHON_BIN"), "PYTHON_BIN 기본값(앱의 인터프리터)은 다시 채웁니다"


def test_the_workspace_stays_absolute_across_reloads(tmp_path):
    from app.common.paths import PROJECT_ROOT

    dotenv = tmp_path / ".env"
    _write(dotenv, WORKSPACE_DIR="./ws-a")
    environ = {}
    state = load_dotenv_into(environ, str(dotenv))
    first = reload_dotenv(environ, state)
    assert environ["WORKSPACE_DIR"] == str((PROJECT_ROOT / "ws-a").resolve()), \
        "상대 경로는 cwd 가 아니라 프로젝트 루트 기준 절대 경로로 고정합니다"
    assert not reload_dotenv(environ, state).any_change, "같은 값을 다시 읽어도 '변경됨'으로 나오지 않습니다"
    assert first.changed == ()

    _write(dotenv, A_API_KEY="a")
    change = reload_dotenv(environ, state)
    assert change.removed == ("WORKSPACE_DIR",)
    assert environ["WORKSPACE_DIR"] == str(PROJECT_ROOT / "workspace"), "지우면 기본 작업 공간으로 돌아갑니다"


def test_the_notice_names_variables_and_never_values():
    from app.services.roster_apply import env_reload_notice

    notice = env_reload_notice(DotenvReload(
        path="x/.env", found=True, added=("NEW_API_KEY",), changed=("OPENAI_API_KEY",), removed=("OLD_API_KEY",),
    ))
    assert notice.level == "positive"
    assert "새 변수: NEW_API_KEY" in notice.message and "바뀐 값: OPENAI_API_KEY" in notice.message
    assert "지운 변수: OLD_API_KEY" in notice.message
    assert env_reload_notice(DotenvReload(path="x/.env", found=True)).message.endswith("변경된 변수 없음")
    assert env_reload_notice(DotenvReload(path="x/.env", found=False)).level == "warning"
    token = env_reload_notice(DotenvReload(path="x/.env", found=True, changed=("MADO_ACCESS_TOKEN",)))
    assert "접속 관리 창" in token.message, "원격 접속 토큰은 다시 읽기로 바뀌지 않는다고 알립니다"


# ---------------------------------------------------------------- 3. 서비스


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


@pytest.fixture
def conf_with_reference(tmp_path, monkeypatch):
    from app.agents import pool as pool_module
    from app.config import get_config, loader
    from app.services import roster_apply, roster_reads

    monkeypatch.delenv("ENVTEST_CRITIC_API_KEY", raising=False)
    conf_path = tmp_path / "conf.json"
    conf_path.write_text(json.dumps({
        "llm": {"model": "openai/gpt-4o"},
        "agents": {
            "orchestrator": {"name": "Master", "role": "Moderator"},
            "critic": {"name": "Critic", "role": "Reviewer", "api_key": "${ENVTEST_CRITIC_API_KEY}"},
        },
    }), encoding="utf-8")
    monkeypatch.setattr(loader, "_config", None)
    monkeypatch.setattr(loader, "_config_path", None)
    monkeypatch.setattr(pool_module, "_agent_pool", None)
    get_config(reload=True, config_path=conf_path)
    monkeypatch.setattr(roster_reads, "get_debate_runner", lambda: _IdleRunner())
    monkeypatch.setattr(roster_reads, "get_runtime_pool", lambda: _NoopRuntimes())
    monkeypatch.setattr(roster_apply, "get_runtime_pool", lambda: _NoopRuntimes())

    dotenv = tmp_path / ".env"
    _write(dotenv)
    state = DotenvState(path=str(dotenv))
    monkeypatch.setattr(roster_apply, "reload_dotenv", lambda: reload_dotenv(state=state))
    return conf_path, dotenv


@pytest.mark.asyncio
async def test_reload_env_resolves_conf_references_with_the_new_value(conf_with_reference):
    from app.config import get_config
    from app.services.roster_apply import RosterApply
    from app.services.roster_reads import RosterReads

    _conf_path, dotenv = conf_with_reference
    pool = RosterReads().agent_pool()
    assert not get_config().agents["critic"].api_key

    _write(dotenv, ENVTEST_CRITIC_API_KEY=NEW_SECRET)
    result = await RosterApply().reload_env(pool)

    assert result.pool is pool, "풀은 제자리에서 다시 채웁니다 (엔진과 화면이 같은 풀을 붙잡고 있음)"
    assert get_config().agents["critic"].api_key == NEW_SECRET
    assert result.notices[0].message == ".env를 다시 불러왔습니다 — 새 변수: ENVTEST_CRITIC_API_KEY"
    assert result.notices[-1].message.startswith("conf.json을 다시 불러왔습니다")
    assert all(NEW_SECRET not in n.message for n in result.notices)


@pytest.mark.asyncio
async def test_an_unreadable_dotenv_changes_nothing_and_shows_no_detail(conf_with_reference, monkeypatch):
    from app.services import roster_apply, roster_reads
    from app.services.roster_apply import RosterApply
    from app.services.roster_reads import RosterReads

    def broken():
        raise UnicodeDecodeError("utf-8", NEW_SECRET.encode(), 0, 1, "bad")

    monkeypatch.setattr(roster_apply, "reload_dotenv", broken)
    result = await RosterApply().reload_env(RosterReads().agent_pool())

    assert result.pool is None and result.notices[0].level == "negative"
    assert NEW_SECRET not in result.notices[0].message, "예외 문장에 값 조각이 섞일 수 있어 종류만 적습니다"


# ---------------------------------------------------------------- 4. 선택기


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def _decision_listing(cfg, force=False):
    async def run():
        return mc.ModelListing(mc.LIVE, ("jev-latest",), fetched_at=1.0)

    return run()


@pytest.mark.asyncio
async def test_one_button_refreshes_both_pickers_and_keeps_what_was_chosen(ui_page, monkeypatch):
    from app.config import DecisionLLMConfig
    from app.ui.components import decision_picker as dp
    from app.ui.components import model_picker as mp
    from app.ui.components.roster.changes import RosterChanges

    for var in ("JEV_API_KEY", "DECISION_API_KEY", "JEV_API_BASE", "DECISION_API_BASE"):
        monkeypatch.delenv(var, raising=False)
    environ = {"LLM_API_KEY": OLD_SECRET, "TEAM_A_API_KEY": OLD_SECRET}
    llm = LLMConfig(model="openai/gpt-4o", api_key=OLD_SECRET)
    calls = []

    async def reload_env_for_dialog():
        calls.append(1)
        environ.pop("TEAM_A_API_KEY", None)
        environ["TEAM_B_API_KEY"] = NEW_SECRET
        environ["ANTHROPIC_API_KEY"] = NEW_SECRET
        return llm

    async def lister(conn, force=False):
        return mc.ModelListing(mc.LIVE, ("anthropic/claude-x",), fetched_at=1.0)

    changes = RosterChanges(
        None, None, None, alive=lambda: True, toast_host=lambda: None, on_lock_changed=lambda: None,
        on_applied=lambda: None, on_write_failed=lambda: None,
    )
    monkeypatch.setattr(changes, "reload_env_for_dialog", reload_env_for_dialog)

    with ui_page:
        system2 = mp.ModelPicker(llm=llm, raw_agents={}, raw_entry={}, environ=environ, lister=lister)
        system1 = dp.DecisionPicker(raw_dl={}, global_dl=DecisionLLMConfig(), backend="jev",
                                    environ=environ, lister=_decision_listing)
        assert not system2.env_button.visible and not system1.env_button.visible,             "다시 읽을 곳을 주지 않으면 버튼을 보이지 않습니다"
        changes.link_env_reload(system2, system1)
        await _settle()
        assert system2.env_button.visible and system1.env_button.visible
        assert "키 없음" in system2.connection_select.options["provider:anthropic"]
        assert "${TEAM_B_API_KEY}" not in system1.key_select.options
        before = system2.connection_select.value
        system1.key_select.value = "${TEAM_A_API_KEY}"

        await system1._reload_env()  # noqa: SLF001 - 버튼이 부르는 것
        await _settle()

        assert calls == [1]
        assert system2.connection_select.options["provider:anthropic"] == "Anthropic (Claude) · ANTHROPIC_API_KEY",             "같은 창의 다른 선택기도 새로 채웁니다"
        assert system2.connection_select.value == before and system2.result() is None,             "다시 읽기만으로는 아무것도 바뀌지 않습니다"
        assert list(system2.connection_select.options)[0] == mp.CUSTOM_ID, "'백엔드 직접 입력' 은 늘 맨 위입니다"
        assert system1.key_select.options["${TEAM_B_API_KEY}"] == "TEAM_B_API_KEY"
        assert system1.key_select.value == "${TEAM_A_API_KEY}", "고른 변수는 값이 사라져도 그대로 둡니다"
        assert "(값 없음)" in system1.key_select.options["${TEAM_A_API_KEY}"]
        assert system1.result().fields == {"api_key": "${TEAM_A_API_KEY}"}


@pytest.mark.asyncio
async def test_a_kept_connection_survives_when_its_key_leaves_dotenv(ui_page):
    from app.ui.components import model_picker as mp

    environ = {"GEMINI_API_KEY": OLD_SECRET}
    raw = {"model": "gemini/gemini-3.8-flash", "api_key": "${GEMINI_API_KEY}"}
    llm = LLMConfig(model="openai/gpt-4o")

    async def lister(conn, force=False):
        return mc.ModelListing(mc.LIVE, ("gemini/gemini-3.8-flash",), fetched_at=1.0)

    with ui_page:
        picker = mp.ModelPicker(llm=llm, raw_agents={"a": raw}, raw_entry=raw, environ=environ, lister=lister)
        await _settle()
        assert picker.connection_select.value == "provider:gemini"
        environ.pop("GEMINI_API_KEY")
        picker.rescan_env(llm)
        assert picker.connection_select.value == "provider:gemini" and picker.result() is None
        assert "키 없음" in picker.connection_select.options["provider:gemini"],             "널리 쓰이는 Provider 는 키가 빠져도 후보에 남고, 키가 없다고 표시합니다"


def test_startup_state_remembers_the_dotenv_path():
    assert isinstance(env_module._STATE, DotenvState)  # noqa: SLF001


# ------------------------------------------------------------------ 운영 손잡이 (env_number)


@pytest.mark.parametrize("raw, kwargs, expected", [
    (None, {}, 5.0),                          # 없으면 기본값
    ("2.5", {}, 2.5),
    ("abc", {}, 5.0),                         # 수가 아니면 기본값
    ("0", {}, 5.0),                           # 양수만
    ("0", {"allow_zero": True}, 0.0),         # 0 을 허용하는 손잡이 (대기 0초 = 기다리지 않음)
    ("-1", {"allow_zero": True}, 5.0),
    ("3", {"parse": int}, 3),
    ("3.5", {"parse": int}, 5.0),             # 정수 손잡이에 소수는 기본값
])
def test_env_number_falls_back_instead_of_failing(monkeypatch, raw, kwargs, expected):
    from app.config import env_number

    if raw is None:
        monkeypatch.delenv("MADO_TEST_KNOB", raising=False)
    else:
        monkeypatch.setenv("MADO_TEST_KNOB", raw)
    value = env_number("MADO_TEST_KNOB", 5.0, **kwargs)
    assert value == expected and type(value) is type(expected)
