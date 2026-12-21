"""밖에서 MADO 를 쓰는 코드가 기대는 이름과 모양.

MADOWarGame(D:\\MADOWarGame) 의 구동기는 MADO 를 수정하지 않고 아래 이름을 가져다 씁니다
(`wargame/driver/mado_bridge.py`·`fake_brain.py`·`mado_host.py`·`whatif.py`, 그리고 그쪽 시험
`tests/test_mado_profile.py`·`tests/test_precheck.py`). 리팩터링으로 모듈을 나눌 때 이 경로와
시그니처가 조용히 바뀌면 그쪽이 실행 중에야 깨집니다. 여기서 먼저 깨지게 합니다.

이것은 하위호환 장치가 아니라 공개 표면입니다. 바꿔야 할 이유가 생기면 이 파일과 함께
바꾸고, 그쪽 구동기도 같이 고칩니다.

모듈 경로와 시그니처만이 아닙니다. 구동기는 MADO 의 DB 에 대화를 직접 만들고, 그래프 파일을 직접
쓰고, 프롬프트의 글자와 사이드바 카드의 모양으로 상황을 알아봅니다. 그런 기대도 여기서 고정합니다
(아래 "글자와 화면 모양" 절).

MADOWarGame 커밋 9e4ecf5 (2026-12-03) 의 구동기를 기준으로 맞췄습니다. 2026-12-17 모듈 재배치
(`app.agents.llm` 패키지, `app.common`·`app.services` 등) 때 경로를 옮기고 구동기도 같은 날 고쳤습니다
(MADOWarGame 커밋 497aa6f).
"""

import inspect
import sys
import uuid
from types import SimpleNamespace

import pytest


def _params(fn) -> list:
    return [p for p in inspect.signature(fn).parameters if p != "self"]


def test_config_surface():
    from app.config import AgentConfig, get_config

    assert {"reload", "config_path"} <= set(_params(get_config))
    assert "name" in AgentConfig.model_fields


def test_agent_pool_surface():
    from app.agents.pool import AgentPool, get_agent_pool

    assert callable(get_agent_pool)
    for name in ("list_all", "get", "get_orchestrator"):
        assert callable(getattr(AgentPool, name)), name


def test_personas_surface():
    from app.agents.personas import config_snapshot_of

    assert callable(config_snapshot_of)


def test_llm_caller_is_subclassable_at_the_completion_seam():
    """FakeBrain 은 `LLMCaller` 를 상속해 모델을 부르는 한 군데만 갈아 끼웁니다."""
    from app.agents.llm.caller import LLMCaller

    assert _params(LLMCaller.__init__) == ["mcp_manager"]
    assert inspect.signature(LLMCaller.__init__).parameters["mcp_manager"].default is None
    assert _params(LLMCaller.complete_request) == ["agent", "messages", "tools", "on_chunk", "tool_choice"]
    assert inspect.iscoroutinefunction(LLMCaller.complete_request)
    assert _params(LLMCaller.emit_chunk) == ["on_chunk", "text"]
    assert inspect.iscoroutinefunction(LLMCaller.emit_chunk)


def test_context_memory_markers():
    from app.orchestration.memory.context_memory import LEDGER_PROMPT_MARKER, SUMMARY_PROMPT_MARKER

    assert LEDGER_PROMPT_MARKER and SUMMARY_PROMPT_MARKER


def test_engine_surface():
    from app.orchestration.engine import OrchestratorEngine, get_orchestrator_engine

    assert callable(get_orchestrator_engine)
    assert {"agent_pool", "llm_caller"} <= set(_params(OrchestratorEngine.__init__))
    run_turn = OrchestratorEngine.run_turn
    assert inspect.iscoroutinefunction(run_turn)
    assert {"session_id", "user_prompt", "on_event"} <= set(_params(run_turn))


@pytest.mark.asyncio
async def test_engine_instance_attributes():
    """구동기는 `session_factory` 로 DB 를 열고, `llm_caller` 를 바꿔 끼웁니다."""
    from app.orchestration.engine import OrchestratorEngine

    engine = OrchestratorEngine()
    assert callable(engine.session_factory)
    engine.llm_caller = object()  # 교체할 수 있어야 합니다
    from app.orchestration.state import DebateState

    # `tool_records` 는 MADOWarGame 의 배포 번들(dist/) 구동기가 아직 읽습니다.
    state = DebateState(session_id="s", user_prompt="p")
    for field in ("messages", "turn_message_start", "failed_agent_keys", "tool_records", "usage"):
        assert hasattr(state, field), field
    assert isinstance(state.usage.as_meta(), dict)


def test_turn_messages_surface():
    """`run_turn` 의 요약은 발언마다 이 네 필드를 읽습니다."""
    from app.orchestration.state import DebateMessage

    for field in ("sender_key", "content", "msg_type", "tool_calls"):
        assert field in DebateMessage.model_fields, field


def test_runner_surface():
    from app.orchestration.run.runner import DebateRunner, get_debate_runner
    from app.orchestration.run.turn_run import TurnRun

    assert callable(get_debate_runner)
    assert _params(DebateRunner.start)[:3] == ["session_id", "user_prompt", "workspace"]
    # `user_prompt` 로 자기가 넣은 턴인지 보고, 끝나면 `messages`(dict 목록)로 요약합니다.
    for name in ("task", "status", "error", "user_prompt", "messages"):
        assert name in TurnRun.__init__.__code__.co_names or hasattr(TurnRun, name), name


def test_remaining_module_surface():
    from app.database.models import SessionAgentModel, SessionModel
    from app.database.session import init_db
    from app.common.graph_store import graphs_dir
    from app.mcp.pool import MCPRuntimePool, get_runtime_pool
    from app.orchestration.turns import failed_agents

    assert SessionModel.__tablename__ and SessionAgentModel.__tablename__
    assert inspect.iscoroutinefunction(init_db)
    assert callable(graphs_dir) and callable(failed_agents) and callable(get_runtime_pool)
    assert inspect.iscoroutinefunction(MCPRuntimePool.shutdown_all)


def test_main_exposes_the_asgi_server():
    import app.main as mado

    assert mado.server is not None
    # `mado_host.attach` 는 MADO 의 수명 주기를 감싸 진행기를 끼웁니다.
    assert mado.server.router.lifespan_context is not None


def test_main_start_reads_the_flags_the_wargame_launcher_passes(monkeypatch):
    """진행기를 붙이지 못하면 `mado_host` 는 `sys.argv` 를 이 모양으로 맞추고 `app.main.start()` 를 부릅니다."""
    import app.main as mado

    asked = {}
    served = {}

    def fake_config(config_path=None, **_):
        asked["config_path"] = config_path
        return SimpleNamespace(app=SimpleNamespace(host="0.0.0.0", port=8000, debug=True))

    monkeypatch.setattr(mado, "get_config", fake_config)
    monkeypatch.setattr(mado.uvicorn, "run", lambda target, **kwargs: served.update(kwargs, target=target))
    monkeypatch.setattr(sys, "argv", ["wargame", "--config", "conf.wargame.json", "--host", "10.0.0.5",
                                      "--port", "8810", "--no-reload"])
    mado.start()

    assert asked["config_path"] == "conf.wargame.json"
    assert (served["host"], served["port"], served["reload"]) == ("10.0.0.5", 8810, False)


# ------------------------------------------------------------------ 설정


def test_config_fields_the_driver_reads():
    """연결 점검·병렬 작전실 판정·원격 경고·기동이 읽는 설정 필드."""
    from app.config import AgentConfig, DecisionLLMConfig, RootConfig

    for field in ("app", "agents", "tool_security", "tool_loading"):
        assert field in RootConfig.model_fields, field
    minimal = {"agents": {"orchestrator": {"name": "참모", "role": "R", "model": "openai/m"}}}
    root = RootConfig.model_validate(minimal)
    assert {root.app.host, root.app.port, root.app.db_url} and root.tool_loading.enabled in (True, False)
    for mode in ("default", "auto", "review"):
        config = RootConfig.model_validate({**minimal, "tool_security": {"mode": mode}})
        assert config.tool_security.mode == mode
    for field in ("enabled", "decision_llm"):
        assert field in AgentConfig.model_fields, field
    decision = DecisionLLMConfig()
    assert decision.enabled in (True, False) and decision.is_live in (True, False) and decision.backend


def test_agent_snapshot_has_the_connection_fields_the_staff_copies():
    """`create_cell(staff_follows=…)` 는 이 필드들을 지휘관의 스냅샷에서 참모의 스냅샷으로 옮겨 적습니다."""
    from app.agents.base import Agent
    from app.agents.personas import config_snapshot_of

    llm_fields = ("model", "api_base", "api_key", "api_version", "provider", "max_concurrency",
                  "max_context_window", "timeout", "drop_params", "extra_headers", "extra_body")
    snapshot = config_snapshot_of(Agent(key="red_commander", name="지휘관", role="R", model="openai/m"))
    assert set(llm_fields) <= set(snapshot), set(llm_fields) - set(snapshot)
    for field in ("name", "role", "system_prompt", "card_color", "icon"):
        assert field in snapshot, field


# ------------------------------------------------------------------ DB 행


def _columns(model) -> set:
    return set(model.__table__.columns.keys())


def test_tables_the_driver_writes_and_reads():
    """구동기는 작전실 대화를 화면을 거치지 않고 DB 에 바로 만들고, 갈래를 낼 때 턴과 첫 메시지를 읽습니다."""
    from app.database.models import TURN_COMPLETED, MessageModel, SessionAgentModel, SessionModel, TurnModel

    expected = {
        SessionModel: {"id", "title", "strategy", "max_rounds", "parallel_limit", "active_agents", "known_agents",
                       "custom_instructions", "workspace_dir", "graph_id", "tool_mode", "personas_locked",
                       "created_at"},
        SessionAgentModel: {"session_id", "agent_key", "name", "role", "system_prompt", "card_color", "icon_path",
                            "config_snapshot"},
        MessageModel: {"turn_id", "sender_key", "content", "created_at"},
        TurnModel: {"id", "session_id", "started_at", "status"},
    }
    for model, columns in expected.items():
        assert columns <= _columns(model), (model.__name__, columns - _columns(model))
    assert TURN_COMPLETED == "completed"


def test_strategy_names_the_driver_stores():
    from app.orchestration.strategies import STRATEGY_MAP

    assert {"sequential_debate", "graph_debate"} <= set(STRATEGY_MAP)


def test_message_added_event_name():
    """`match.py` 는 엔진 이벤트를 문자열 `"message_added"` 로 거릅니다."""
    from app.common.events import EventType

    assert EventType.MESSAGE_ADDED == "message_added"


# ------------------------------------------------------------------ 연결 점검 (ADR-054)


@pytest.mark.asyncio
async def test_model_check_surface():
    """`check_connections` 와 MADOWarGame 의 `test_precheck.py` 가 쓰는 점검기 표면."""
    from app.agents.models import check as mc

    assert _params(mc.targets_for_agents)[:2] == ["keys", "config"]
    assert inspect.iscoroutinefunction(mc.check_target)
    assert _params(mc.check_target)[:2] == ["target", "config"]
    assert inspect.signature(mc.check_target).parameters["timeout_seconds"].kind is inspect.Parameter.KEYWORD_ONLY
    assert _params(mc.save_profile) == ["profile"]
    # 사전 점검은 다섯 등급을 모두 씁니다 (MADOWarGame `tests/test_precheck.py` 가 WARN 으로 결과를 꾸밉니다).
    assert len({mc.OK, mc.INFO, mc.WARN, mc.FAIL, mc.SKIP}) == 5 and mc.SYSTEM2

    # 그쪽 시험이 만드는 모양 그대로: 결과는 네 개 위치 인자, 프로필은 엔드포인트 없이.
    result = mc.CheckResult("answer", "answer", mc.OK, "answer ok")
    profile = mc.ModelProfile(target_id="t1", model="fake/model", kind=mc.SYSTEM2, users=("red_commander",),
                              results=(result,))
    data = profile.to_dict(detail=True)
    assert data["model"] == "fake/model" and data["results"][0]["outcome"] == mc.OK
    assert "fake/model" in mc.format_profile(profile)


# ------------------------------------------------------------------ 결정 LLM (System 1)


def test_decision_caller_surface():
    """참모의 척도 질문 (`MadoBridge.score`)."""
    from app.agents.llm.decision import DecisionAnswer, DecisionCaller, DecisionQuestion, DecisionResponse

    DecisionCaller()  # 인자 없이 만듭니다
    assert inspect.iscoroutinefunction(DecisionCaller.evaluate)
    assert _params(DecisionCaller.evaluate)[:3] == ["cfg", "state_text", "questions"]
    question = DecisionQuestion(type="score", instructions="확정했는가", criteria=("아니오", "예"))
    assert question.criteria == ("아니오", "예")
    answer = DecisionAnswer(type="score", score=0.8, legend=("아니오", "예"), confidence=0.9)
    response = DecisionResponse(model="m", answers={"q": answer})
    assert (response.model, response.answers["q"].score, response.answers["q"].legend,
            response.answers["q"].confidence) == ("m", 0.8, ("아니오", "예"), 0.9)


# ------------------------------------------------------------------ 갈래 게임 (`whatif.py`)


def test_fork_and_compare_surface():
    from app.common.routes import compare_url
    from app.services.session_fork import ForkResult, fork_session

    assert inspect.iscoroutinefunction(fork_session)
    assert len(_params(fork_session)) == 3  # (db, 원본 대화 id, 턴 id) 를 위치 인자로
    assert "session_id" in ForkResult.__dataclass_fields__
    url = compare_url("fork-id", "source-id")
    assert url.startswith("/") and "fork-id" in url and "source-id" in url


# ------------------------------------------------------------------ 그래프 파일 (ADR-048)


def _wargame_parallel_graph() -> dict:
    """MADOWarGame `parallel_graph("red", ["uav_isr", "loiter"], gate=True)` 와 같은 모양의 그래프.

    끝 마디마다 시작에서 오는 `refs` 선을 하나 더 두고 `wait: all` 로 두어, 단계 사이의 장부 갱신을
    건너뛰게 합니다. 구동기는 이 JSON 을 `graphs_dir()` 에 직접 씁니다.
    """
    def agent(node_id, key, **extra):
        return {"id": node_id, "type": "agent", "agent": key, "label": node_id, "instruction": "보고하세요",
                "pos": [0, 0], **extra}

    def edge(a, b, port="out", carry="full"):
        return {"id": f"{a}-{b}-{port}", "from": [a, port], "to": [b, "in"], "carry": carry}

    return {
        "version": 1, "id": "wargame-par-red-test", "name": "워게임 작전실 병렬",
        "nodes": [
            {"id": "start", "type": "start", "plan": False, "pos": [0, 0]},
            agent("uav_isr", "red_uav_isr"), agent("loiter", "red_loiter"),
            agent("commander", "red_commander", wait="all"),
            {"id": "end", "type": "end", "wait": "all", "pos": [0, 0]},
            {"id": "gate", "type": "gate", "label": "확정 판정", "question": "확정했는가", "default": "yes",
             "pos": [0, 0]},
            agent("commander_retry", "red_commander"),
            {"id": "end_retry", "type": "end", "label": "최종 합성 (재시도 뒤)", "wait": "all", "pos": [0, 0]},
        ],
        "edges": [
            edge("start", "commander"), edge("start", "uav_isr"), edge("uav_isr", "commander"),
            edge("start", "loiter"), edge("loiter", "commander"), edge("start", "end", carry="refs"),
            edge("commander", "gate"), edge("gate", "end", port="yes"), edge("gate", "commander_retry", port="no"),
            edge("start", "end_retry", carry="refs"), edge("commander_retry", "end_retry"),
        ],
    }


def test_wargame_graph_file_passes_and_skips_the_ledger_between_steps():
    """구동기가 쓰는 그래프가 검사를 통과하고, 단계마다 "곧 끝난다" 로 보여 장부 갱신을 건너뜁니다.

    MADOWarGame `tests/test_mado_profile.py` 의 두 시험과 같은 표면입니다 (`parse_graph`·`validate_graph`·
    `GraphScheduler`·`GraphRunner.heading_to_end`).
    """
    from app.common.graph_store import graphs_dir
    from app.orchestration.graphs.graph import GraphScheduler, parse_graph, validate_graph
    from app.orchestration.phases.graph import GraphRunner

    assert callable(graphs_dir)
    assert isinstance(inspect.getattr_static(GraphRunner, "heading_to_end"), staticmethod)
    raw = _wargame_parallel_graph()
    spec = parse_graph(raw)
    agents = {key: True for key in ("red_uav_isr", "red_loiter", "red_commander")}
    report = validate_graph(spec, agents)
    assert report.ok, report.errors

    for answer, last in (("yes", "end"), ("no", "end_retry")):
        spec = parse_graph(raw)
        scheduler = GraphScheduler(spec, 3)
        scheduler.deliver(spec.start.id, "out", ["prompt"])
        steps = []
        while True:
            ready = scheduler.ready()
            ends = [node.id for node in ready if node.type == "end"]
            if ends:
                break
            assert ready, steps
            activations = [scheduler.activate(node) for node in ready]
            steps.append(sorted(a.node.id for a in activations))
            for activation in activations:
                port = answer if activation.node.type == "gate" else "out"
                scheduler.deliver(activation.node.id, port, [activation.node.id])
            assert GraphRunner.heading_to_end(spec, scheduler), (answer, steps)
        assert steps[:2] == [["loiter", "uav_isr"], ["commander"]] and ends == [last], (answer, steps, ends)


# ------------------------------------------------------------------ 글자와 화면 모양


def test_synthesis_prompt_carries_the_phrase_the_fake_brain_looks_for():
    """LLM 대역(`fake_brain.py`)은 마지막 사용자 메시지에 이 글자가 있으면 합성 단계로 알아보고 작전 일지를 씁니다.
    문구를 바꾸면 대역 판이 합성 단계에서 엉뚱한 답을 냅니다. MADO 의 `bench.py` 드라이런도 같은 글자에 기댑니다."""
    from app.orchestration.engine import OrchestratorEngine
    from app.orchestration.state import DebateState

    engine = OrchestratorEngine()
    prompt = engine.synthesis_phase.build_synthesis_prompt(DebateState(session_id="s", user_prompt="p"))
    assert "final consensus report" in prompt[-1]["content"]


@pytest.mark.asyncio
async def test_the_selected_sidebar_card_is_found_the_way_the_hosted_driver_looks(ui_page):
    """`HostedMado._follow` 는 자동 진행이 턴을 넣은 대화를 보고 있는 화면을 그 턴에 붙입니다.

    찾는 방법: 대화 제목과 글자가 같은 `ui.label` → 위로 올라가 처음 만나는 `ui.card` → 그 카드의 클래스에
    `border-indigo-400`(선택된 카드)이 있으면 라벨을 클릭합니다. 찾지 못해도 오류 없이 넘어가므로, 사이드바의
    모양이 바뀌면 자동 따라가기만 조용히 멈춥니다. 그래서 여기서 고정합니다.
    """
    from nicegui import ui

    from app.database.models import SessionModel
    from app.database.session import get_session_factory, init_db
    from app.ui.components.sidebar import SessionSidebar

    await init_db("sqlite+aiosqlite:///:memory:")
    tag = uuid.uuid4().hex[:8]
    chosen, other = f"작전실 RED {tag}", f"작전실 BLUE {tag}"
    ids = {chosen: f"s-{tag}-red", other: f"s-{tag}-blue"}
    async with get_session_factory()() as db:
        for title, sid in ids.items():
            db.add(SessionModel(id=sid, title=title))
        await db.commit()

    async def noop(*_args) -> None:
        return None

    with ui_page:
        sidebar = SessionSidebar(on_session_selected=noop, on_new_session=noop)
        sidebar.container = ui.column()
        sidebar.current_session_id = ids[chosen]
        await sidebar.refresh_list()

    def selected_cards_for(title: str) -> list:
        found = []
        for element in list(ui_page.elements.values()):
            if not (isinstance(element, ui.label) and element.text == title):
                continue
            node = element
            while node is not None and not isinstance(node, ui.card):
                node = node.parent_slot.parent if node.parent_slot else None
            found.append(node is not None and "border-indigo-400" in node.classes)
        return found

    assert selected_cards_for(chosen) == [True]
    assert selected_cards_for(other) == [False]
