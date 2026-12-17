"""모델 고르기 (app/agents/models/catalog.py, app/ui/components/model_picker.py).

1. `.env` 의 Provider 키와 이미 적힌 OpenAI 호환 서버가 연결 후보가 되고, 키는 값이 아니라 `${VAR}` 참조로만 다룬다.
2. 에이전트에 적힌 값을 어느 연결·모델로 볼지 정한다 (비어 있게 풀리는 참조는 상속으로 본다).
3. 모델 목록은 서버 실시간 목록 → 내장 목록 순이고, 실패는 상태로 돌려준다. 키를 주소에 싣지 않는다.
4. 선택기는 바꾼 것만 돌려주고, '모델 직접 입력' 이 늘 있으며, 키 값을 화면에 싣지 않는다.
"""

import json

import httpx
import pytest
from nicegui import ui

from app.agents.models import catalog as mc
from app.agents.models.status import ModelStatus
from app.config import LLMConfig
from app.common.errors import UserInputError
from app.ui.components import model_picker as mp

GEMINI_SECRET = "AIza-gemini-secret-value-0001"
ANTHROPIC_SECRET = "sk-ant-secret-value-0002"
GATEWAY_SECRET = "sk-gateway-secret-0003"


def _env(**extra):
    base = {"GEMINI_API_KEY": GEMINI_SECRET, "LLM_API_KEY": GEMINI_SECRET}
    base.update(extra)
    return base


def _gemini_llm():
    return LLMConfig(model="gemini/gemini-3.8-flash", api_key=GEMINI_SECRET)


@pytest.fixture(autouse=True)
def _fresh_cache():
    mc.clear_cache()
    yield
    mc.clear_cache()


# ---------------------------------------------------------------- 1. 연결 찾기


def test_the_global_connection_comes_first_and_env_keys_become_provider_connections():
    env = _env(ANTHROPIC_API_KEY=ANTHROPIC_SECRET, OPENAI_API_KEY="")
    conns = mc.find_connections(_gemini_llm(), {}, env)

    assert conns[0].id == mc.INHERIT_ID and conns[0].inherited_model == "gemini/gemini-3.8-flash"
    by_id = {c.id: c for c in conns}
    openai = by_id["provider:openai"]
    assert not openai.has_key and "키 없음" in openai.label and "OPENAI_API_KEY" in openai.label,         "키가 비어도 널리 쓰이는 Provider 는 후보에 나오고, 키가 없다고 표시합니다"
    assert openai.key_ref == "${OPENAI_API_KEY}" and "OPENAI_API_KEY" in openai.note
    ids = [c.id for c in conns]
    assert ids.index("provider:anthropic") < ids.index("provider:openai"), "키가 있는 Provider 가 앞입니다"
    assert {"provider:openai", "provider:anthropic", "provider:gemini", "provider:xai"} <= set(by_id)
    gemini = by_id["provider:gemini"]
    anthropic = by_id["provider:anthropic"]
    assert gemini.key_ref == "${GEMINI_API_KEY}" and gemini.model_prefix == "gemini"
    assert anthropic.fields("anthropic/claude-x") == {
        "model": "anthropic/claude-x", "api_base": "", "api_key": "${ANTHROPIC_API_KEY}", "provider": "",
    }
    for conn in conns:
        assert GEMINI_SECRET not in conn.label and ANTHROPIC_SECRET not in conn.label
        assert GEMINI_SECRET not in repr(conn), "키 값은 repr 에도 나오지 않습니다"


def test_servers_come_from_agent_entries_and_api_base_variables_without_copying_plain_keys():
    raw_agents = {
        "// coder": "주석",
        "coder": {"api_base": "${CODER_API_BASE}", "api_key": "${GATEWAY_KEY}", "model": "openai/qwen"},
        "local": {"api_base": "http://10.0.0.5:8000/v1", "api_key": "plain-secret", "provider": "openai"},
        "empty": {"api_base": "${UNSET_API_BASE}"},
    }
    env = _env(CODER_API_BASE="http://gpu-box:8000/v1", GATEWAY_KEY=GATEWAY_SECRET,
               VLLM_API_BASE="http://vllm:9000/v1", VLLM_API_KEY="vk",
               JEV_API_BASE="https://api.typesafe.ai/v1/systemone", JEV_API_KEY="jk")
    conns = mc.find_connections(_gemini_llm(), raw_agents, env)
    servers = [c for c in conns if c.kind == mc.SERVER]

    assert [c.api_base for c in servers] == ["http://gpu-box:8000/v1", "http://10.0.0.5:8000/v1", "http://vllm:9000/v1"],         "System 1 결정 LLM 주소(JEV_API_BASE)는 대화 모델 서버가 아니므로 후보가 아닙니다"
    gpu, local, vllm = servers
    assert gpu.base_ref == "${CODER_API_BASE}" and gpu.key_ref == "${GATEWAY_KEY}" and gpu.has_key
    assert local.key_ref == "", "평문 키는 참조가 아니라 다른 에이전트로 옮기지 않습니다"
    assert vllm.base_ref == "${VLLM_API_BASE}" and vllm.key_ref == "${VLLM_API_KEY}"
    assert all(c.model_prefix == "openai" for c in servers)

    # 직접 적은 System 1 백엔드의 주소 변수도 대화 서버 후보가 아닙니다 (ADR-062).
    judged = dict(raw_agents, judge={"decision_llm": {"enabled": True, "backend": "My-Judge"}})
    env_judge = dict(env, MY_JUDGE_API_BASE="http://judge:9000/v1")
    bases = [c.api_base for c in mc.find_connections(_gemini_llm(), judged, env_judge) if c.kind == mc.SERVER]
    assert "http://judge:9000/v1" not in bases
    assert "http://judge:9000/v1" in [
        c.api_base for c in mc.find_connections(_gemini_llm(), raw_agents, env_judge) if c.kind == mc.SERVER
    ], "그 백엔드를 쓰는 곳이 없으면 그냥 OpenAI 호환 서버 주소로 봅니다"


def test_several_local_servers_in_env_each_become_a_named_backend():
    env = _env(
        OLLAMA_API_BASE="http://localhost:11434/v1",
        LMSTUDIO_API_BASE="http://localhost:1234/v1",
        VLLM_GPU2_API_BASE="http://10.0.0.7:8000/v1", VLLM_GPU2_API_KEY="vk-secret",
        OLLAMA_NATIVE_API_BASE="http://localhost:11434", OLLAMA_NATIVE_PROVIDER="ollama_chat",
        SAME_AS_OLLAMA_API_BASE="http://localhost:11434/v1",
        MADO_API_BASE="http://localhost:9999/v1",
        EMPTY_KEY_API_BASE="http://localhost:7000/v1", EMPTY_KEY_API_KEY="", EMPTY_KEY_PROVIDER="",
    )
    servers = {c.base_ref: c for c in mc.find_connections(_gemini_llm(), {}, env) if c.kind == mc.SERVER}

    assert set(servers) == {
        "${EMPTY_KEY_API_BASE}", "${LMSTUDIO_API_BASE}", "${OLLAMA_API_BASE}", "${OLLAMA_NATIVE_API_BASE}",
        "${VLLM_GPU2_API_BASE}",
    }, "같은 주소는 하나로 합치고(이름순 앞의 것), MADO_ 이름은 백엔드로 쓰지 않습니다"
    ollama = servers["${OLLAMA_API_BASE}"]
    assert ollama.label == "OLLAMA · OpenAI 호환 서버 · localhost:11434", "localhost 서버끼리 이름으로 구별합니다"
    assert ollama.key_ref == "" and ollama.provider_ref == "" and ollama.model_prefix == "openai"
    gpu2 = servers["${VLLM_GPU2_API_BASE}"]
    assert gpu2.label == "VLLM_GPU2 · OpenAI 호환 서버 · 10.0.0.7:8000 · VLLM_GPU2_API_KEY"
    assert gpu2.fields("openai/qwen3") == {
        "model": "openai/qwen3", "api_base": "${VLLM_GPU2_API_BASE}", "api_key": "${VLLM_GPU2_API_KEY}",
        "provider": "",
    }
    assert "vk-secret" not in gpu2.label and "vk-secret" not in repr(gpu2)
    native = servers["${OLLAMA_NATIVE_API_BASE}"]
    assert native.label == "OLLAMA_NATIVE · ollama_chat 서버 · localhost:11434"
    assert native.provider_ref == "${OLLAMA_NATIVE_PROVIDER}" and native.model_prefix == "ollama_chat"
    empty = servers["${EMPTY_KEY_API_BASE}"]
    assert empty.key_ref == "" and empty.provider_ref == "", "빈 값은 참조로 적지 않습니다"

    # 저장한 뒤 다시 열면 같은 백엔드로 엽니다.
    conns = mc.find_connections(_gemini_llm(), {}, env)
    entry = gpu2.fields("openai/qwen3")
    assert mc.current_choice(entry, conns, env).connection_id == gpu2.id
    assert mc.current_choice(native.fields("ollama_chat/qwen3:8b"), conns, env).connection_id == native.id


def test_a_global_gateway_warns_that_provider_connections_still_go_through_it():
    llm = LLMConfig(model="openai/qwen", api_base="https://gw.corp/v1", api_key=GATEWAY_SECRET)
    conns = mc.find_connections(llm, {}, _env())
    assert "gw.corp" in conns[0].label
    gemini = next(c for c in conns if c.id == "provider:gemini")
    assert "gw.corp" in gemini.note


# ---------------------------------------------------------------- 2. 지금 적힌 값 읽기


def test_current_choice_reads_inherit_provider_server_and_custom():
    env = _env(CODER_API_BASE="http://gpu-box:8000/v1", GATEWAY_KEY=GATEWAY_SECRET)
    raw_agents = {"coder": {"api_base": "${CODER_API_BASE}", "api_key": "${GATEWAY_KEY}"}}
    conns = mc.find_connections(_gemini_llm(), raw_agents, env)

    unset_refs = {"model": "${ARCHITECT_MODEL:-${LLM_MODEL}}", "api_base": "${ARCHITECT_API_BASE}",
                  "api_key": "${ANTHROPIC_API_KEY}"}
    assert mc.current_choice(unset_refs, conns, env) == mc.CurrentChoice(mc.INHERIT_ID, unset_refs["model"]), \
        "비어 있게 풀리는 참조는 실제로 상속되므로 전역 연결로 봅니다"
    assert mc.current_choice({"model": "gemini/x", "api_key": "${GEMINI_API_KEY}"}, conns, env).connection_id \
        == "provider:gemini"
    server = next(c for c in conns if c.kind == mc.SERVER)
    assert mc.current_choice(raw_agents["coder"], conns, env).connection_id == server.id

    plain = mc.current_choice({"model": "m", "api_base": "http://x/v1", "api_key": "plain-secret"}, conns, env)
    assert plain.connection_id == mc.CUSTOM_ID and plain.plain_key
    assert plain.custom_key_var == "", "평문 키는 화면 칸에 싣지 않습니다"


def test_custom_connection_accepts_a_variable_name_or_a_reference():
    env = {"MY_KEY": "v"}
    assert mc.custom_connection("http://x/v1", "MY_KEY", environ=env).key_ref == "${MY_KEY}"
    assert mc.custom_connection("http://x/v1", "${MY_KEY:-${OTHER}}", environ=env).key_ref == "${MY_KEY:-${OTHER}}"
    conn = mc.custom_connection("http://x/v1", "MY_KEY", "ollama", environ=env)
    assert conn.model_prefix == "ollama" and conn.api_key == "v"


# ---------------------------------------------------------------- 3. 모델 목록


def _transport(handler, seen):
    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return httpx.MockTransport(wrapped)


@pytest.mark.asyncio
async def test_an_openai_compatible_server_lists_chat_models_with_the_provider_prefix():
    seen = []
    payload = {"data": [{"id": "qwen3-32b"}, {"id": "text-embedding-3-small"}, {"id": "bge-embed-v2"},
                        {"id": "my-tts-1"}]}
    conn = mc.custom_connection("http://gpu-box:8000/v1", "GATEWAY_KEY", environ={"GATEWAY_KEY": GATEWAY_SECRET})
    listing = await mc.list_models(conn, transport=_transport(lambda r: httpx.Response(200, json=payload), seen))

    assert listing.state == mc.LIVE and listing.models == ("openai/qwen3-32b",)
    assert str(seen[0].url) == "http://gpu-box:8000/v1/models"
    assert seen[0].headers["authorization"] == f"Bearer {GATEWAY_SECRET}"


@pytest.mark.asyncio
async def test_an_ollama_provider_lists_models_from_its_own_api():
    seen = []
    payload = {"models": [{"name": "qwen3:8b", "model": "qwen3:8b"}, {"name": "nomic-embed-text:latest"}]}
    conn = mc.custom_connection("http://localhost:11434", "", "ollama_chat", environ={})
    listing = await mc.list_models(conn, transport=_transport(lambda r: httpx.Response(200, json=payload), seen))

    assert str(seen[0].url) == "http://localhost:11434/api/tags", "Ollama 자체 API 는 /v1/models 가 없습니다"
    assert "authorization" not in seen[0].headers
    assert listing.state == mc.LIVE and listing.models == ("ollama_chat/qwen3:8b",), "임베딩 모델은 뺍니다"


@pytest.mark.asyncio
async def test_gemini_sends_the_key_in_a_header_not_in_the_address():
    seen = []
    payload = {"models": [
        {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
    ]}
    conn = next(c for c in mc.find_connections(_gemini_llm(), {}, _env()) if c.id == "provider:gemini")
    listing = await mc.list_models(conn, transport=_transport(lambda r: httpx.Response(200, json=payload), seen))

    assert listing.models == ("gemini/gemini-3.8-flash",)
    assert GEMINI_SECRET not in str(seen[0].url)
    assert seen[0].headers["x-goog-api-key"] == GEMINI_SECRET


@pytest.mark.asyncio
async def test_anthropic_uses_its_own_headers():
    seen = []
    conn = next(c for c in mc.find_connections(_gemini_llm(), {}, _env(ANTHROPIC_API_KEY=ANTHROPIC_SECRET))
                if c.id == "provider:anthropic")
    listing = await mc.list_models(
        conn, transport=_transport(lambda r: httpx.Response(200, json={"data": [{"id": "claude-x"}]}), seen),
    )
    assert listing.models == ("anthropic/claude-x",)
    assert seen[0].headers["x-api-key"] == ANTHROPIC_SECRET and "anthropic-version" in seen[0].headers


@pytest.mark.asyncio
async def test_failures_fall_back_to_the_builtin_list_and_say_why(monkeypatch):
    monkeypatch.setattr(mc, "_cost_map", lambda: {
        "gemini/gemini-2.5-flash": {"litellm_provider": "gemini", "mode": "chat"},
        "gemini/text-embedding-004": {"litellm_provider": "gemini", "mode": "embedding"},
    })
    conn = next(c for c in mc.find_connections(_gemini_llm(), {}, _env()) if c.id == "provider:gemini")

    rejected = await mc.list_models(conn, transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    assert rejected.state == mc.AUTH and rejected.models == ("gemini/gemini-2.5-flash",)

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    unreachable = await mc.list_models(conn, force=True, transport=httpx.MockTransport(refuse))
    assert unreachable.state == mc.UNREACHABLE and unreachable.models == ("gemini/gemini-2.5-flash",)

    server = mc.custom_connection("http://gpu-box:8000/v1", environ={})
    own = await mc.list_models(server, transport=httpx.MockTransport(refuse))
    assert own.state == mc.UNREACHABLE and own.models == (),         "자체 서버에 닿지 못하면 다른 Provider 의 내장 목록으로 대신하지 않습니다"


@pytest.mark.asyncio
async def test_results_are_cached_until_forced_and_a_missing_key_sends_nothing():
    seen = []
    conn = mc.custom_connection("http://gpu-box:8000/v1", environ={})
    transport = _transport(lambda r: httpx.Response(200, json={"data": [{"id": "m1"}]}), seen)
    await mc.list_models(conn, transport=transport)
    await mc.list_models(conn, transport=transport)
    assert len(seen) == 1
    await mc.list_models(conn, transport=transport, force=True)
    assert len(seen) == 2

    no_key = next(c for c in mc.find_connections(LLMConfig(model="anthropic/claude-x"), {}, {})
                  if c.id == mc.INHERIT_ID)
    listing = await mc.list_models(no_key, transport=_transport(lambda r: httpx.Response(200), seen))
    assert listing.state == mc.NO_KEY and len(seen) == 2


# ---------------------------------------------------------------- 4. 선택기


def _listing(models):
    async def lister(conn, force=False):
        return mc.ModelListing(mc.LIVE, tuple(models.get(conn.model_prefix, ())), fetched_at=1.0)

    return lister


async def _settle():
    import asyncio

    for _ in range(5):
        await asyncio.sleep(0)


def _texts(page):
    found = []
    for el in page.layout.descendants():
        found.append(json.dumps(el._props, ensure_ascii=False, default=str))  # noqa: SLF001
        found.append(str(getattr(el, "text", "") or ""))
        found.append(str(getattr(el, "value", "") or ""))
    return "\n".join(found)


@pytest.mark.asyncio
async def test_the_picker_returns_nothing_when_untouched_and_never_puts_a_key_on_screen(ui_page, monkeypatch):
    monkeypatch.setattr(mp.os, "environ", _env(LLM_MODEL="gemini/gemini-3.8-flash"))
    raw = {"model": "${CODER_MODEL:-${LLM_MODEL}}", "api_key": "${GEMINI_API_KEY}"}
    with ui_page:
        picker = mp.ModelPicker(
            llm=_gemini_llm(), raw_agents={"coder": raw}, raw_entry=raw,
            lister=_listing({"gemini": ["gemini/gemini-3.8-flash"]}),
        )
        await _settle()
        assert picker.connection_select.value == mp.INHERIT_ID, \
            "키 값·모델이 풀고 나면 전역과 같으므로 전역 기본 연결로 엽니다"
        assert list(picker.connection_select.options)[0] == mp.CUSTOM_ID, "'백엔드 직접 입력' 은 늘 맨 위입니다"
        assert picker.model_input.visible and picker.model_input.value == raw["model"], \
            "참조로 적힌 모델은 직접 입력 칸에 그대로 보입니다"
        assert picker.result() is None, "아무것도 바꾸지 않으면 적을 것이 없습니다"
        assert GEMINI_SECRET not in _texts(ui_page)

        picker._leave_custom_model()  # noqa: SLF001 - '목록에서 고르기' 버튼
        assert picker.model_select.value == "gemini/gemini-3.8-flash", "참조가 풀린 값이 목록에 있으면 그것을 고릅니다"
        assert picker.result() == {"model": "gemini/gemini-3.8-flash"}


@pytest.mark.asyncio
async def test_choosing_a_connection_and_a_listed_model_writes_a_key_reference(ui_page, monkeypatch):
    env = _env(ANTHROPIC_API_KEY=ANTHROPIC_SECRET)
    monkeypatch.setattr(mp.os, "environ", env)
    with ui_page:
        picker = mp.ModelPicker(
            llm=_gemini_llm(), raw_agents={}, raw_entry={},
            lister=_listing({"anthropic": ["anthropic/claude-x", "anthropic/claude-y"]}),
        )
        await _settle()
        assert picker.model_select.value == mp.INHERIT_MODEL and picker.result() is None

        picker.connection_select.value = "provider:anthropic"
        await _settle()
        assert mp.INHERIT_MODEL not in picker.model_select.options, "전역 모델 상속은 전역 연결에만 있습니다"
        assert list(picker.model_select.options)[0] == mp.CUSTOM_MODEL, "'모델 직접 입력' 은 늘 맨 위입니다"
        with pytest.raises(UserInputError):
            picker.result()

        picker.model_select.value = "anthropic/claude-y"
        assert picker.result() == {
            "model": "anthropic/claude-y", "api_base": "", "api_key": "${ANTHROPIC_API_KEY}", "provider": "",
        }
        assert ANTHROPIC_SECRET not in _texts(ui_page)


@pytest.mark.asyncio
async def test_a_well_known_provider_without_a_key_can_be_picked_and_reopens_as_itself(ui_page, monkeypatch):
    env = _env()  # ANTHROPIC_API_KEY 없음
    monkeypatch.setattr(mp.os, "environ", env)
    with ui_page:
        picker = mp.ModelPicker(llm=_gemini_llm(), raw_agents={}, raw_entry={}, lister=mc.list_models)
        await _settle()
        picker.connection_select.value = "provider:anthropic"
        await _settle()
        assert picker.note_label.visible and "ANTHROPIC_API_KEY" in picker.note_label.text, \
            "키가 없다는 것과 넣는 곳을 알려 줍니다"
        assert "키 없음" in picker.listing_label.text and len(picker.model_select.options) > 2, \
            "키가 없으면 서버에 묻지 않고 내장 목록을 보여 줍니다"
        model = next(m for m in picker.model_select.options if str(m).startswith("anthropic/"))
        picker.model_select.value = model
        saved = picker.result()
        assert saved == {"model": model, "api_base": "", "api_key": "${ANTHROPIC_API_KEY}", "provider": ""}

    choice = mc.current_choice(saved, mc.find_connections(_gemini_llm(), {"a": saved}, env), env)
    assert choice.connection_id == "provider:anthropic" and choice.model == model, \
        "키가 아직 비어 있어도 전역 연결이 아니라 고른 Provider 로 다시 엽니다"
    other = {"model": "openai/x", "api_key": "${ARCHITECT_API_KEY}"}
    assert mc.current_choice(other, mc.find_connections(_gemini_llm(), {}, env), env).connection_id == mc.INHERIT_ID


def test_an_entry_that_resolves_to_the_global_connection_opens_as_global():
    template = {"model": "${CRITIC_MODEL:-${LLM_MODEL}}", "api_key": "${GEMINI_API_KEY}",
                "api_base": "${CRITIC_API_BASE}"}
    same = _env(LLM_MODEL="gemini/gemini-3.8-flash")
    assert mc.current_choice(template, mc.find_connections(_gemini_llm(), {}, same), same).connection_id \
        == mc.INHERIT_ID, "conf.example 식 항목은 실제로 전역과 같은 곳을 부르므로 전역 기본 연결입니다"

    other_key = _env(LLM_MODEL="gemini/gemini-3.8-flash", GEMINI_API_KEY="another-gemini-key")
    assert mc.current_choice(template, mc.find_connections(_gemini_llm(), {}, other_key), other_key).connection_id \
        == "provider:gemini", "키 값이 다르면 따로 고른 연결입니다"
    other_model = _env(CRITIC_MODEL="gemini/gemini-3.5-pro")
    assert mc.current_choice(template, mc.find_connections(_gemini_llm(), {}, other_model), other_model) \
        .connection_id == "provider:gemini", "모델이 다르면 따로 고른 연결입니다"

    unset = {"model": "${ORCHESTRATOR_MODEL:-${LLM_MODEL:-openai/gpt-4o}}", "api_key": "${OPENAI_API_KEY}"}
    env = _env()
    assert mc.current_choice(unset, mc.find_connections(_gemini_llm(), {}, env), env).connection_id \
        == mc.INHERIT_ID, "빈 키 참조는 실행할 때 전역 키를 물려받으므로 '키 없음' Provider 로 열지 않습니다"


def test_cohere_reads_its_chat_models_from_the_builtin_list():
    assert mc.catalog_models("cohere"), "LiteLLM 은 Cohere 대화 모델을 cohere_chat 으로 적습니다"
    assert all(m.startswith("cohere/") for m in mc.catalog_models("cohere"))
    for provider in ("openai", "anthropic", "gemini", "xai", "moonshot", "dashscope", "zai"):
        assert mc.catalog_models(provider), f"{provider} 내장 목록이 비었습니다"


@pytest.mark.asyncio
async def test_direct_model_input_is_saved_as_typed(ui_page, monkeypatch):
    monkeypatch.setattr(mp.os, "environ", _env())
    with ui_page:
        picker = mp.ModelPicker(
            llm=_gemini_llm(), raw_agents={}, raw_entry={"model": "gemini/gemini-3.8-flash"},
            lister=_listing({"gemini": ["gemini/gemini-3.8-flash"]}),
        )
        await _settle()
        assert picker.model_select.value == "gemini/gemini-3.8-flash" and not picker.model_input.visible

        picker.model_select.value = mp.CUSTOM_MODEL
        assert picker.model_input.visible and not picker.model_select.visible
        picker.model_input.value = "  gemini/gemini-9-unreleased  "
        assert picker.result() == {"model": "gemini/gemini-9-unreleased"}, \
            "목록에 없어도 적은 그대로 (앞뒤 공백만 덜고) 저장합니다"

        picker._leave_custom_model()  # noqa: SLF001 - '목록에서 고르기' 버튼
        assert picker.model_select.visible and not picker.model_input.visible
        assert picker.model_select.value is None, "목록에 없는 값이면 아무 모델이나 고르지 않습니다"


@pytest.mark.asyncio
async def test_back_to_the_global_connection_clears_the_connection_fields(ui_page, monkeypatch):
    monkeypatch.setattr(mp.os, "environ", _env())
    raw = {"model": "gemini/gemini-3.5-flash", "api_key": "${GEMINI_API_KEY}"}
    with ui_page:
        picker = mp.ModelPicker(
            llm=_gemini_llm(), raw_agents={"a": raw}, raw_entry=raw,
            lister=_listing({"gemini": ["gemini/gemini-3.5-flash", "gemini/gemini-3.8-flash"]}),
        )
        await _settle()
        picker.connection_select.value = mc.INHERIT_ID
        await _settle()
        picker.model_select.value = mp.INHERIT_MODEL
        assert picker.result() == {"model": "", "api_base": "", "api_key": "", "provider": ""}


@pytest.mark.asyncio
async def test_a_plain_key_is_kept_unless_a_variable_is_given(ui_page, monkeypatch):
    monkeypatch.setattr(mp.os, "environ", _env(NEW_KEY="x"))
    raw = {"model": "openai/m", "api_base": "http://10.0.0.5:8000/v1", "api_key": "plain-secret"}
    with ui_page:
        picker = mp.ModelPicker(llm=_gemini_llm(), raw_agents={}, raw_entry=raw, lister=_listing({}))
        await _settle()
        assert picker.connection_select.value == mc.CUSTOM_ID
        assert "plain-secret" not in _texts(ui_page)

        picker.provider_input.value = "openai"
        assert "api_key" not in picker.result(), "변수를 적지 않으면 적혀 있던 평문 키를 그대로 둡니다"
        picker.key_input.value = "NEW_KEY"
        assert picker.result()["api_key"] == "${NEW_KEY}"


@pytest.mark.asyncio
async def test_connection_check_probes_the_chosen_model_with_the_resolved_key(ui_page, monkeypatch):
    monkeypatch.setattr(mp.os, "environ", _env())
    sent = []

    async def prober(target):
        sent.append(target)
        return ModelStatus(target.id, "ok", latency_ms=12)

    with ui_page:
        picker = mp.ModelPicker(
            llm=_gemini_llm(), raw_agents={}, raw_entry={}, prober=prober,
            lister=_listing({"gemini": ["gemini/gemini-3.8-flash"]}),
        )
        await _settle()
        picker.connection_select.value = "provider:gemini"
        await _settle()
        picker.model_select.value = "gemini/gemini-3.8-flash"
        await picker._probe()  # noqa: SLF001 - '연결 확인' 버튼
        assert sent[0].model == "gemini/gemini-3.8-flash" and sent[0].api_key == GEMINI_SECRET
        assert "연결됨" in picker.probe_label.text and GEMINI_SECRET not in _texts(ui_page)


# ---------------------------------------------------------------- 5. 모델 설정 창에서 저장까지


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
async def test_the_model_dialog_saves_the_picked_connection_as_references(tmp_path, monkeypatch, ui_page):
    from app.agents import pool as pool_module
    from app.config import get_config, loader, read_conf_file
    from app.services import roster_apply, roster_reads
    from app.services.roster_apply import RosterApply
    from app.services.roster_reads import RosterReads
    from app.services.roster_writes import RosterWrites
    from app.ui.components.roster.agent_dialogs import AgentDialogs
    from app.ui.components.roster.changes import RosterChanges
    from app.ui.components.roster.state import RosterState

    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_SECRET)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_SECRET)
    conf_path = tmp_path / "conf.json"
    conf_path.write_text(json.dumps({
        "llm": {"model": "gemini/gemini-3.8-flash", "api_key": "${GEMINI_API_KEY}"},
        "agents": {
            "orchestrator": {"name": "Master", "role": "Moderator"},
            "critic": {"name": "Critic", "role": "Reviewer", "model": "gemini/gemini-3.5-flash",
                       "api_key": "${GEMINI_API_KEY}"},
        },
    }), encoding="utf-8")
    monkeypatch.setattr(loader, "_config", None)
    monkeypatch.setattr(loader, "_config_path", None)
    monkeypatch.setattr(pool_module, "_agent_pool", None)
    get_config(reload=True, config_path=conf_path)
    monkeypatch.setattr(roster_reads, "get_debate_runner", lambda: _IdleRunner())
    monkeypatch.setattr(roster_reads, "get_runtime_pool", lambda: _NoopRuntimes())
    monkeypatch.setattr(roster_apply, "get_runtime_pool", lambda: _NoopRuntimes())
    monkeypatch.setattr(mp, "list_models", _listing({
        "gemini": ["gemini/gemini-3.5-flash"], "anthropic": ["anthropic/claude-x"],
    }))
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
    monkeypatch.setattr(mp.ui, "button", spying_button)

    try:
        with ui_page:
            dialogs.open_model_settings("critic")
            await _settle()
            selects = [el for el in ui_page.layout.descendants() if isinstance(el, ui.select)]
            conn_select = next(el for el in selects if "provider:anthropic" in el.options)
            assert conn_select.value == "provider:gemini"
            assert GEMINI_SECRET not in _texts(ui_page)

            conn_select.value = "provider:anthropic"
            await _settle()
            model_select = next(el for el in selects if "anthropic/claude-x" in el.options)
            model_select.value = "anthropic/claude-x"
            await handlers["저장"]()

        raw_text = conf_path.read_text(encoding="utf-8")
        assert GEMINI_SECRET not in raw_text and ANTHROPIC_SECRET not in raw_text
        critic = read_conf_file(conf_path)["agents"]["critic"]
        assert critic["model"] == "anthropic/claude-x" and critic["api_key"] == "${ANTHROPIC_API_KEY}"
        assert "api_base" not in critic and "provider" not in critic
    finally:
        loader._config = None  # noqa: SLF001
        loader._config_path = None  # noqa: SLF001
        pool_module._agent_pool = None  # noqa: SLF001
