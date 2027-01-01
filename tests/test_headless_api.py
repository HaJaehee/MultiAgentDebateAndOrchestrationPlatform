"""헤드리스(Headless) 토론 실행: REST `/api/sessions/...`, MCP 서버 `/mcp`, Bearer 토큰 인증 (v1.5).

1. 세션을 생성하고(잘못된 전략·에이전트·라운드는 400), 턴을 시작하며(202, 중복 실행 시 409), 결과를 대기하여 수신한다.
2. API·MCP로 시작한 턴은 비대면(unattended) 턴이므로 계획 승인이 설정되어 있어도 대기하지 않고 자동 진행한다.
3. 이벤트는 SSE(Server-Sent Events) 스트림으로 전송된다 (초기 `snapshot`, 완료 시 `run_finished`).
4. 원격 호출은 마스터 토큰을 `Authorization: Bearer` 헤더로 전달한다. `/api/*` 및 `/mcp`에서만 허용되며, 실패 시 계정 잠금 정책이 동일하게 적용된다.
5. MADO 내장 MCP 서버를 실제 MCP 클라이언트로 호출하여 검증한다 (도구 목록 조회, 토론 시작, 결과 수신).
"""

import json
import uuid

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.services import headless, mcp_server
from app.services.api import router
from app.database.session import init_db
from app.orchestration.gates.control import TurnControl, asks_human
from app.orchestration.engine import OrchestratorEngine
from app.orchestration.run.runner import DebateRunner
from app.common.security import MAX_FAILURES, AccessControl, AccessMiddleware
from tests.fake_llm import FakeLLMCaller

TOKEN = "Abc123Def456Ghi789Jkl012"
REMOTE = ("10.0.0.5", 50000)


@pytest_asyncio.fixture
async def runner(monkeypatch):
    await init_db("sqlite+aiosqlite:///:memory:")
    debate_runner = DebateRunner(engine=OrchestratorEngine(llm_caller=FakeLLMCaller()))
    monkeypatch.setattr(headless, "get_debate_runner", lambda: debate_runner)
    yield debate_runner
    await debate_runner.shutdown()


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    mcp_server.mount(app)
    return app


def _client(app, *, client=("127.0.0.1", 50000), headers=None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=client), base_url="http://localhost:8000", headers=headers,
    )


def test_unattended_controls_do_not_ask_people():
    assert asks_human(TurnControl()) and not asks_human(TurnControl(attended=False)) and not asks_human(None)


@pytest.mark.asyncio
async def test_create_start_and_read_the_result(runner, plan_approval):
    async with _client(_app()) as c:
        bad = await c.post("/api/sessions", json={"strategy": "graph_debate"})
        assert bad.status_code == 400 and "그래프" in bad.json()["error"]
        assert (await c.post("/api/sessions", json={"agents": ["nobody"]})).status_code == 400
        assert (await c.post("/api/sessions", json={"max_rounds": 0})).status_code == 400
        assert (await c.post("/api/sessions", json={"sub_debate_rounds": 0})).status_code == 400
        assert (await c.post("/api/sessions", json={"sub_debate_rounds": 6})).status_code == 400

        created = await c.post("/api/sessions", json={"title": "API 설계", "agents": ["architect", "critic"]})
        assert created.status_code == 201
        sid = created.json()["session_id"]
        assert created.json()["agents"] == ["orchestrator", "architect", "critic"]

        assert (await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "  "})).status_code == 400
        started = await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "결제 서비스 설계를 검토해 줘"})
        assert started.status_code == 202 and started.json()["attended"] is False
        again = await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "또"})
        assert again.status_code == 409

        # 계획 승인이 설정되어 있어도 비대면(unattended) 턴이므로 대기 없이 완료됩니다.
        result = (await c.get(f"/api/sessions/{sid}/result", params={"wait": 20})).json()
        assert result["status"] == "completed", result
        assert "최종 합의 요약" in result["conclusion"]
        assert result["request"] == "결제 서비스 설계를 검토해 줘"
        assert {a["type"] for a in result["artifacts"]} >= {"markdown", "json"}
        assert result["ended_early"] == {"reason": "converged", "round": 2}
        assert result["failed_agents"] == [] and result["decision_ledger"]

        status = (await c.get(f"/api/sessions/{sid}/status")).json()
        assert status["running"] is False and status["status"] == "completed"
        listed = (await c.get("/api/sessions")).json()["sessions"]
        assert any(s["session_id"] == sid and s["title"] == "API 설계" for s in listed)
        assert (await c.get(f"/api/sessions/{uuid.uuid4()}/result")).status_code == 404


@pytest.mark.asyncio
async def test_events_stream_from_snapshot_to_the_end(runner):
    async with _client(_app()) as c:
        sid = (await c.post("/api/sessions", json={"max_rounds": 1})).json()["session_id"]
        # 진행 중인 턴이 없으면 `idle` 이벤트 후 대기합니다.
        idle = await c.get(f"/api/sessions/{sid}/events")
        assert idle.headers["content-type"].startswith("text/event-stream")
        assert "event: idle" in idle.text

        await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "짧게 검토"})
        stream = await c.get(f"/api/sessions/{sid}/events")
    events = [line.removeprefix("event: ") for line in stream.text.splitlines() if line.startswith("event: ")]
    assert events[0] == "snapshot" and events[-1] == "run_finished"
    assert "turn_completed" in events
    data = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    assert data[0]["session_id"] == sid and isinstance(data[0]["streaming_ids"], list)


async def _remote(control, path, headers):
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    transport = httpx.ASGITransport(app=AccessMiddleware(inner, control), client=REMOTE)
    async with httpx.AsyncClient(transport=transport, base_url="http://mado.lan:8000") as c:
        return (await c.get(path, headers=headers)).status_code


@pytest.mark.asyncio
async def test_remote_callers_use_the_owner_token_as_a_bearer():
    control = AccessControl(TOKEN)
    good = {"Authorization": f"Bearer {TOKEN}"}
    assert await _remote(control, "/api/sessions", good) == 200
    assert await _remote(control, "/mcp", good) == 200
    # 웹 화면 경로는 Bearer 인증을 지원하지 않으며 브라우저 로그인 쿠키를 요구합니다.
    assert await _remote(control, "/", {**good, "Accept": "text/html"}) == 303
    assert await _remote(control, "/api/sessions", {}) == 401
    for _ in range(MAX_FAILURES):
        assert await _remote(control, "/api/sessions", {"Authorization": "Bearer wrong-token"}) == 401
    # 잘못된 토큰을 반복 입력하면 로그인 실패 잠금 정책이 동일하게 적용됩니다.
    assert await _remote(control, "/api/sessions", good) == 429
    # 원격 접속이 비활성화된 경우(토큰 미설정) Bearer 헤더도 거부됩니다.
    assert await _remote(AccessControl(None), "/api/sessions", good) == 403


@pytest.mark.asyncio
async def test_the_mcp_server_runs_a_debate_for_another_agent(runner):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    app = _app()
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000", timeout=30)

    async with mcp_server.running(), http:
        async with streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                assert {"list_agents", "start_debate", "get_debate_result", "get_debate_status",
                        "stop_debate", "list_debates"} <= tools

                listed = await session.call_tool("list_agents", {})
                assert {"orchestrator", "architect"} <= {a["key"] for a in listed.structuredContent["result"]}

                started = await session.call_tool("start_debate", {"prompt": "캐시 전략을 검토해 줘", "max_rounds": 1})
                sid = json.loads(started.content[0].text)["session_id"]
                done = await session.call_tool("get_debate_result", {"session_id": sid, "wait_seconds": 20})
                result = json.loads(done.content[0].text)
    assert result["status"] == "completed" and "최종 합의 요약" in result["conclusion"]

    bad = await mcp_server.start_debate(prompt="x", strategy="nope")
    assert "error" in bad and "sequential_debate" in bad["strategies"]


def _sample_graph_dict(graph_id: str = "g-review", agents=("architect", "critic")):
    nodes = [
        {"id": "s", "type": "start", "label": "시작"},
        {"id": "n1", "type": "agent", "agent": agents[0], "label": "설계"},
        {"id": "n2", "type": "agent", "agent": agents[1], "label": "검토"},
        {"id": "e", "type": "end", "label": "종료"},
    ]
    edges = [
        {"id": "e1", "from": ["s", "out"], "to": ["n1", "in"]},
        {"id": "e2", "from": ["n1", "out"], "to": ["n2", "in"]},
        {"id": "e3", "from": ["n2", "out"], "to": ["e", "in"]},
    ]
    return {"id": graph_id, "name": "코드 검토 그래프", "nodes": nodes, "edges": edges}


@pytest.mark.asyncio
async def test_graphs_endpoints_and_graph_session_creation(runner, monkeypatch, tmp_path):
    from app.common import graph_store

    monkeypatch.setattr(graph_store, "graphs_dir", lambda: tmp_path)
    (tmp_path / "g-review.json").write_text(json.dumps(_sample_graph_dict()), encoding="utf-8")

    async with _client(_app()) as c:
        listed = (await c.get("/api/graphs")).json()["graphs"]
        assert len(listed) == 1
        assert listed[0]["id"] == "g-review" and listed[0]["valid"] is True
        assert set(listed[0]["agents"]) == {"architect", "critic"}

        detail = (await c.get("/api/graphs/g-review")).json()
        assert detail["id"] == "g-review" and len(detail["nodes"]) == 4
        assert (await c.get("/api/graphs/missing-graph")).status_code == 404

        # graph_debate + graph_id만 주면 그래프 참여 에이전트가 자동 채워집니다.
        created = await c.post(
            "/api/sessions",
            json={
                "strategy": "graph_debate",
                "graph_id": "g-review",
                "tool_mode": "read_only",
                "parallel_limit": 2,
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["graph_id"] == "g-review"
        assert body["tool_mode"] == "read_only"
        assert body["parallel_limit"] == 2
        assert {"orchestrator", "architect", "critic"} <= set(body["agents"])

        # 그래프에 필요한 에이전트가 누락되면 400.
        missing_agent = await c.post(
            "/api/sessions",
            json={"strategy": "graph_debate", "graph_id": "g-review", "agents": ["architect"]},
        )
        assert missing_agent.status_code == 400

        # 그래프 전략이 아닌데 graph_id를 주면 400.
        wrong_strategy = await c.post(
            "/api/sessions",
            json={"strategy": "sequential_debate", "graph_id": "g-review"},
        )
        assert wrong_strategy.status_code == 400

        # 잘못된 tool_mode / parallel_limit 은 400.
        assert (await c.post("/api/sessions", json={"tool_mode": "magic"})).status_code == 400
        assert (await c.post("/api/sessions", json={"parallel_limit": 0})).status_code == 400


@pytest.mark.asyncio
async def test_turn_attachments_and_skills_validation(runner, monkeypatch, tmp_path):
    from types import SimpleNamespace

    sample_file = tmp_path / "notes.md"
    sample_file.write_text("# Spec\n", encoding="utf-8")
    outside_file = tmp_path.parent / "secret_outside.txt"
    outside_file.write_text("secret", encoding="utf-8")

    fake_skill = SimpleNamespace(name="code-review", title="코드 리뷰", description="리뷰 절차", scripts=[], usable=True)
    monkeypatch.setattr(headless, "scan_skills", lambda: [fake_skill])

    async with _client(_app()) as c:
        created = await c.post("/api/sessions", json={"workspace_dir": str(tmp_path), "max_rounds": 1})
        sid = created.json()["session_id"]

        # 경로 탈출 및 절대 경로, 없는 파일은 모두 400.
        assert (await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "검토", "attachments": ["../secret_outside.txt"]})).status_code == 400
        assert (await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "검토", "attachments": [str(sample_file)]})).status_code == 400
        assert (await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "검토", "attachments": ["missing.md"]})).status_code == 400

        # 알 수 없는 에이전트 / 알 수 없는 스킬은 400.
        assert (await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "검토", "skill_designations": {"nobody": ["code-review"]}})).status_code == 400
        assert (await c.post(f"/api/sessions/{sid}/turns", json={"prompt": "검토", "skill_designations": {"architect": ["no-such-skill"]}})).status_code == 400

        # 정상 첨부와 스킬 지정은 202.
        started = await c.post(
            f"/api/sessions/{sid}/turns",
            json={
                "prompt": "notes.md 검토",
                "attachments": ["notes.md"],
                "skill_designations": {"architect": ["code-review"]},
            },
        )
        assert started.status_code == 202, started.text
        res = (await c.get(f"/api/sessions/{sid}/result", params={"wait": 20})).json()
        assert res["status"] == "completed"


@pytest.mark.asyncio
async def test_interject_and_waiting_resolution_security(runner, monkeypatch):
    from app.orchestration.run.turn_run import TurnRun

    async with _client(_app()) as c:
        sid = (await c.post("/api/sessions", json={"max_rounds": 1})).json()["session_id"]

        # 유휴 상태에서 interject는 409, 빈 텍스트는 400.
        assert (await c.post(f"/api/sessions/{sid}/interject", json={"text": "  "})).status_code == 400
        assert (await c.post(f"/api/sessions/{sid}/interject", json={"text": "추가 조건"})).status_code == 409

        # 유휴 상태에서 waiting 조회.
        idle_wait = (await c.get(f"/api/sessions/{sid}/waiting")).json()
        assert idle_wait["running"] is False and idle_wait["waiting"] is False

        # 가짜 진행 중 TurnRun과 대기 카드 등록.
        run = TurnRun(sid, "원격 승인 테스트", None)
        run.status = "running"
        run.waiting.add_tool({"id": "tool-1", "agent_name": "Architect", "tool_name": "fs__write"})
        run.waiting.show_plan({"id": "plan-1", "agent_name": "Orchestrator", "tasks": []})
        run.waiting.add_question({"id": "q-1", "agent_name": "Critic", "question": "포트 번호?"})
        run.waiting.show_decision({"id": "dec-1", "kind": "tool_budget", "agent_name": "Architect"})
        runner._runs[sid] = run  # noqa: SLF001

        calls = []
        monkeypatch.setattr(runner, "interject", lambda s, t, **kw: calls.append(("interject", s, t)) or True)
        monkeypatch.setattr(
            runner,
            "resolve_tool_approval",
            lambda s, rid, dec, **kw: calls.append(("tool", rid, dec, kw["approver"])) or (rid == "tool-1"),
        )
        monkeypatch.setattr(
            runner,
            "resolve_plan_approval",
            lambda s, rid, dec, **kw: calls.append(("plan", rid, dec, kw["approver"])) or (rid == "plan-1"),
        )
        monkeypatch.setattr(
            runner,
            "resolve_user_question",
            lambda s, rid, ans, **kw: calls.append(("question", rid, ans, kw["approver"])) or (rid == "q-1"),
        )
        monkeypatch.setattr(
            runner,
            "resolve_decision",
            lambda s, extra, rid: calls.append(("decision", rid, extra)) or (rid == "dec-1"),
        )

        # 진행 중 interject 성공.
        ij = await c.post(f"/api/sessions/{sid}/interject", json={"text": "성능도 확인해 줘"})
        assert ij.status_code == 200 and ij.json()["accepted"] is True

        # waiting 스냅샷 확인.
        snap = (await c.get(f"/api/sessions/{sid}/waiting")).json()
        assert snap["running"] is True and snap["waiting"] is True
        assert snap["plan"]["id"] == "plan-1"
        assert snap["tools"][0]["id"] == "tool-1"
        assert snap["questions"][0]["id"] == "q-1"
        assert snap["decision"]["id"] == "dec-1"

        # 로컬 루프백에서 allow_always 허용 + approver="local".
        ok_local = await c.post(f"/api/sessions/{sid}/waiting/tool-1", json={"decision": "allow_always"})
        assert ok_local.status_code == 200 and calls[-1] == ("tool", "tool-1", "allow_always", "local")

        # 프록시 헤더가 붙은 루프백은 원격으로 간주 → allow_always 차단!
        proxied_always = await c.post(
            f"/api/sessions/{sid}/waiting/tool-1",
            json={"decision": "allow_always"},
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        assert proxied_always.status_code == 400

        # 계획 승인·질문·한도 결정 응답.
        assert (await c.post(f"/api/sessions/{sid}/waiting/plan-1", json={"decision": "approve"})).status_code == 200
        assert (await c.post(f"/api/sessions/{sid}/waiting/q-1", json={"answer": "8080"})).status_code == 200
        assert (await c.post(f"/api/sessions/{sid}/waiting/dec-1", json={})).status_code == 400
        assert (await c.post(f"/api/sessions/{sid}/waiting/dec-1", json={"extra": 5})).status_code == 200
        assert (await c.post(f"/api/sessions/{sid}/waiting/unknown-id", json={"decision": "allow_once"})).status_code == 404

    # 실제 원격 IP 호출에서도 allow_always 차단, allow_once 는 approver="remote" 로 허용.
    async with _client(_app(), client=REMOTE) as remote_c:
        blocked = await remote_c.post(f"/api/sessions/{sid}/waiting/tool-1", json={"decision": "allow_always"})
        assert blocked.status_code == 400
        allowed = await remote_c.post(f"/api/sessions/{sid}/waiting/tool-1", json={"decision": "allow_once"})
        assert allowed.status_code == 200 and calls[-1] == ("tool", "tool-1", "allow_once", "remote")


@pytest.mark.asyncio
async def test_mcp_new_tools_list_graphs_skills_and_interject(runner, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.common import graph_store

    monkeypatch.setattr(graph_store, "graphs_dir", lambda: tmp_path)
    (tmp_path / "g-review.json").write_text(json.dumps(_sample_graph_dict()), encoding="utf-8")
    fake_skill = SimpleNamespace(name="sec-audit", title="보안 점검", description="점검", scripts=["run.py"], usable=True)
    monkeypatch.setattr(headless, "scan_skills", lambda: [fake_skill])

    graphs = await mcp_server.list_graphs()
    assert len(graphs) == 1 and graphs[0]["id"] == "g-review"
    skills = await mcp_server.list_skills()
    assert skills == [{"name": "sec-audit", "title": "보안 점검", "description": "점검", "has_scripts": True}]

    started = await mcp_server.start_debate(
        prompt="그래프 검토",
        strategy="graph_debate",
        graph_id="g-review",
        tool_mode="read_only",
        parallel_limit=2,
        max_rounds=1,
    )
    assert "session_id" in started and started["graph_id"] == "g-review"
    done = await mcp_server.get_debate_result(started["session_id"], wait_seconds=20)
    assert done["status"] == "completed"

    # 끝난 뒤 interject_debate는 오류를 반환.
    late = await mcp_server.interject_debate(started["session_id"], "늦은 개입")
    assert "error" in late

