"""토론 프리셋(Debate Preset, ADR-072) 저장·비밀 제거·미리보기·적용·복구·팩 승격·API/MCP 검증 테스트."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.common.errors import NotFoundError, StateConflictError, UserInputError
from app.config import (
    DEFAULT_TOOL_DENY_RULES,
    ConfigEditError,
    apply_preset_to_conf_file,
    read_conf_file,
)
from app.database.session import init_db
from app.orchestration.engine import OrchestratorEngine
from app.orchestration.run.runner import DebateRunner
from app.services import api as api_mod
from app.services import headless, mcp_server, pack_schema, pack_service, preset_schema, preset_service, roster_reads
from app.services.api import router
from app.services.session_records import SessionRecords, SessionSettings
from tests.fake_llm import FakeLLMCaller

REMOTE = ("10.0.0.25", 50000)


def _sample_conf(tmp_path: Path) -> Path:
    conf = tmp_path / "conf.json"
    data = {
        "//": "프리셋 테스트 주석 보존",
        "app": {"host": "127.0.0.1", "port": 8000, "db_url": "sqlite+aiosqlite:///:memory:"},
        "llm": {"model": "openai/gpt-4o", "api_key": "sk-secret-global-do-not-leak"},
        "mcp_servers": {
            "filesystem": {"command": "node", "args": ["fs.js"], "enabled": True},
            "git": {"command": "python", "args": ["-m", "git"], "enabled": False},
        },
        "skills": {"dir": "skills", "disabled": ["mermaid-diagrams"]},
        "tool_security": {
            "mode": "default",
            "agents": {
                "critic": {"mode": "read_only", "deny": ["write(**)"]},
            },
        },
        "agents": {
            "orchestrator": {
                "name": "Orch", "role": "Lead", "system_prompt": "Lead",
                "api_key": "sk-orch-secret", "api_base": "https://internal.llm/v1",
            },
            "architect": {
                "name": "Architect",
                "role": "System Design",
                "debate_priority": 10,
                "debate_stance": "proponent",
                "allowed_mcp_servers": ["filesystem", "git"],
                "allowed_skills": ["mermaid-diagrams"],
                "allowed_modalities": ["image"],
                "temperature": 0.4,
                "model": "anthropic/claude-3-5-sonnet",
                "api_key": "sk-arch-secret",
                "api_base": "https://arch.internal/v1",
                "extra_headers": {"X-Secret": "top-secret-header"},
                "decision_llm": {
                    "enabled": True,
                    "backend": "jev",
                    "model": "jev-latest",
                    "api_key": "jev-secret-key",
                    "api_base": "https://jev.internal/v1",
                },
                "system_prompt": "원본 아키텍트 프롬프트",
            },
            "critic": {
                "name": "Critic",
                "role": "Security Review",
                "debate_priority": 20,
                "debate_stance": "critic",
                "allowed_mcp_servers": ["filesystem"],
                "allowed_skills": [],
                "allowed_modalities": ["image", "document"],
                "temperature": 0.2,
                "system_prompt": "원본 비평가 프롬프트",
            },
            "coder": {
                "name": "Coder",
                "role": "Impl",
                "debate_priority": 30,
                "debate_stance": "neutral",
                "allowed_mcp_servers": ["filesystem"],
                "system_prompt": "원본 코더 프롬프트",
            },
        },
    }
    conf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return conf


# ---------------------------------------------------------------------------
# 1. 비밀 제거 · 보안 불변식 · JSON 검증
# ---------------------------------------------------------------------------


def test_capture_strips_all_secrets_and_schema_blocks_allow_and_keys(tmp_path):
    conf = _sample_conf(tmp_path)
    pdir = tmp_path / "presets"

    settings = SessionSettings(
        active_agents=["orchestrator", "architect", "critic"],
        known_agents=["orchestrator", "architect", "critic", "coder"],
        strategy="adversarial_debate",
        max_rounds=4,
        parallel_limit=2,
        converge_early=True,
        token_budget=0,
        ask_user=True,
        project_instructions=True,
        sub_debates=True,
        sub_debate_rounds=2,
        tool_mode="read_only",
        custom_instructions="트레이드오프 표를 반드시 작성하세요.",
        workspace_dir="D:\\SecretWorkspace",
        graph_id="",
        round_mode="fixed",
        safety_max_rounds=10,
    )

    preset = preset_service.capture_preset(
        name="아키텍처 찬반 검증",
        description="설계 찬반",
        category="아키텍처",
        tags=["설계", "찬반"],
        settings=settings,
        session_tool_grants=["read(docs/**)"],
        session_tool_denials=["write(**)"],
        active_only=True,
        include_prompts=True,
        include_models=True,
        starter_prompt="아키텍처 설계를 검토해 줘",
        conf_path=conf,
        directory=pdir,
    )

    saved_text = (pdir / f"{preset.id}.json").read_text(encoding="utf-8")
    # 비밀키·엔드포인트·헤더·작업 공간 경로는 단 한 글자도 저장되면 안 됩니다.
    for secret in (
        "sk-secret-global", "sk-orch-secret", "sk-arch-secret",
        "arch.internal", "top-secret-header", "jev-secret-key",
        "jev.internal", "SecretWorkspace",
    ):
        assert secret not in saved_text

    assert preset.debate.strategy == "adversarial_debate"
    assert preset.debate.tool_mode == "read_only"
    assert preset.roster.agents["architect"].model == "anthropic/claude-3-5-sonnet"
    assert preset.roster.agents["architect"].decision_llm is not None
    assert preset.roster.agents["architect"].decision_llm.model == "jev-latest"
    assert "critic" in preset.tooling.agent_tool_security
    assert preset.tooling.session_tool_grants == ["read(docs/**)"]
    assert "coder" not in preset.roster.agents  # active_only=True

    # 스키마는 api_key / allow 규칙이 섞인 외부 JSON을 거부합니다.
    with pytest.raises(UserInputError):
        preset_schema.parse_preset_json(json.dumps({
            "schema_version": 1, "id": "bad", "name": "Bad",
            "roster": {"agents": {"architect": {"name": "A", "role": "R", "api_key": "sk-123"}}},
        }).encode("utf-8"))

    with pytest.raises(UserInputError):
        preset_schema.parse_preset_json(json.dumps({
            "schema_version": 1, "id": "bad2", "name": "Bad2",
            "tooling": {"security_tighten": {"allow": ["cmd(*)"]}},
        }).encode("utf-8"))

    with pytest.raises(ConfigEditError):
        apply_preset_to_conf_file(conf, agents={}, security_tighten={"allow": ["read(**)"]})


# ---------------------------------------------------------------------------
# 2. Preview · Apply (overlay / exclusive / prompt toggle) · 1-Click Backup Restore
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preview_apply_exclusive_overlay_and_restore_backup(tmp_path):
    await init_db("sqlite+aiosqlite:///:memory:")
    conf = _sample_conf(tmp_path)
    pdir = tmp_path / "presets"
    bfile = pdir / "_last_before_load.json"
    skills_dir = tmp_path / "skills"
    (skills_dir / "mermaid-diagrams").mkdir(parents=True)
    (skills_dir / "mermaid-diagrams" / "SKILL.md").write_text("---\nname: mermaid-diagrams\ndescription: m\n---\nbody\n", encoding="utf-8")
    graphs_dir = tmp_path / "graphs"

    # 프리셋 정의 (기존 architect 수정 + 신규 reviewer 생성 + git MCP 및 mermaid-diagrams 스킬 켜기)
    preset = preset_schema.DebatePreset.model_validate({
        "schema_version": 1,
        "id": "sec-review",
        "name": "보안 아키텍처 검토",
        "debate": {"strategy": "adversarial_debate", "max_rounds": 4, "tool_mode": "read_only"},
        "tooling": {
            "mcp_enabled": ["filesystem", "git", "nonexistent_mcp"],
            "skills_enabled": ["mermaid-diagrams", "missing-skill"],
            "security_tighten": {"deny": ["net(evil.example)"]},
            "session_tool_grants": ["read(docs/**)"],
            "session_tool_denials": ["write(src/**)"],
        },
        "roster": {
            "active_agents": ["orchestrator", "architect", "sec_reviewer"],
            "pool_mode": "overlay",
            "agents": {
                "architect": {
                    "name": "Architect", "role": "Design",
                    "debate_priority": 5, "debate_stance": "proponent",
                    "allowed_mcp_servers": ["filesystem", "git"],
                    "allowed_skills": ["mermaid-diagrams"],
                    "allowed_modalities": ["image", "document"],
                    "system_prompt": "프리셋의 새 아키텍트 프롬프트",
                },
                "sec_reviewer": {
                    "name": "Security Reviewer", "role": "Audit",
                    "debate_priority": 15, "debate_stance": "critic",
                    "allowed_mcp_servers": ["filesystem"],
                    "system_prompt": "보안 검토자",
                },
            },
        },
    })
    preset_service.save_preset_file(preset, directory=pdir)

    # Preview 확인
    pv = preset_service.preview_preset(
        "sec-review", pool_mode="exclusive",
        conf_path=conf, skills_dir=skills_dir, graphs_dir=graphs_dir, directory=pdir,
    )
    assert pv["agents_to_update"] == ["architect"]
    assert pv["agents_to_create"] == ["sec_reviewer"]
    assert set(pv["agents_to_disable"]) == {"critic", "coder"}
    assert pv["prompt_diffs"] == ["architect"]
    assert pv["mcp_to_enable"] == ["git"]
    assert pv["missing_mcp"] == ["nonexistent_mcp"]
    assert pv["skills_to_enable"] == ["mermaid-diagrams"]
    assert pv["missing_skills"] == ["missing-skill"]

    # 1) overwrite_prompts=False + exclusive + create_session=True 적용
    applied = await preset_service.apply_preset(
        "sec-review",
        create_session=True,
        overwrite_prompts=False,
        pool_mode="exclusive",
        conf_path=conf,
        skills_dir=skills_dir,
        graphs_dir=graphs_dir,
        directory=pdir,
        backup_file=bfile,
    )
    assert applied["created_session"] is True and applied["session_id"]
    assert applied["restart_mcp"] is True

    after = read_conf_file(conf)
    assert after["//"] == "프리셋 테스트 주석 보존"
    # 기존 API 키·엔드포인트·헤더 보존 확인!
    assert after["agents"]["architect"]["api_key"] == "sk-arch-secret"
    assert after["agents"]["architect"]["api_base"] == "https://arch.internal/v1"
    assert after["agents"]["architect"]["extra_headers"] == {"X-Secret": "top-secret-header"}
    # overwrite_prompts=False 이므로 기존 프롬프트 유지, 순서·모달리티·도구만 갱신!
    assert after["agents"]["architect"]["system_prompt"] == "원본 아키텍트 프롬프트"
    assert after["agents"]["architect"]["debate_priority"] == 5
    assert after["agents"]["architect"]["allowed_modalities"] == ["image", "document"]
    # 신규 에이전트 생성 + exclusive 미포함 에이전트는 삭제가 아닌 enabled=False!
    assert "sec_reviewer" in after["agents"]
    assert after["agents"]["coder"]["enabled"] is False
    assert after["agents"]["critic"]["enabled"] is False
    # MCP·스킬 활성화 및 DEFAULT_TOOL_DENY_RULES 보존 확인!
    assert after["mcp_servers"]["git"]["enabled"] is True
    assert "mermaid-diagrams" not in after["skills"]["disabled"]
    assert "net(evil.example)" in after["tool_security"]["deny"]
    assert DEFAULT_TOOL_DENY_RULES[0] in after["tool_security"]["deny"]

    # 2) 직전 구성으로 1-클릭 되돌리기!
    restored = preset_service.restore_last_backup(conf_path=conf, backup_file=bfile)
    assert restored["restored"] is True and restored["restart_mcp"] is True
    assert not bfile.exists()
    reverted = read_conf_file(conf)
    assert "sec_reviewer" not in reverted["agents"]
    assert reverted["agents"]["coder"].get("enabled", True) is True
    assert reverted["mcp_servers"]["git"]["enabled"] is False
    assert "mermaid-diagrams" in reverted["skills"]["disabled"]
    assert reverted["agents"]["architect"]["debate_priority"] == 10


# ---------------------------------------------------------------------------
# 3. 워크플로 팩(.zip) 승격 내보내기 → ADR-071 팩 가져오기 순환 검증
# ---------------------------------------------------------------------------


def test_export_preset_as_pack_zip_roundtrips_into_workflow_pack(tmp_path):
    conf = _sample_conf(tmp_path)
    pdir = tmp_path / "presets"
    skills_dir = tmp_path / "skills"
    (skills_dir / "mermaid-diagrams").mkdir(parents=True)
    (skills_dir / "mermaid-diagrams" / "SKILL.md").write_text(
        "---\nname: mermaid-diagrams\ndescription: 다이어그램\n---\n본문\n", encoding="utf-8",
    )
    graphs_dir = tmp_path / "graphs"
    graphs_dir.mkdir(parents=True)
    graph_obj = {
        "version": 1, "id": "arch-flow", "name": "아키텍처 흐름",
        "nodes": [
            {"id": "s", "type": "start", "label": "시작"},
            {"id": "n1", "type": "agent", "agent": "architect", "label": "설계"},
            {"id": "e", "type": "end", "label": "종료"},
        ],
        "edges": [
            {"id": "e1", "from": ["s", "out"], "to": ["n1", "in"]},
            {"id": "e2", "from": ["n1", "out"], "to": ["e", "in"]},
        ],
    }
    (graphs_dir / "arch-flow.json").write_text(json.dumps(graph_obj), encoding="utf-8")

    settings = SessionSettings(
        active_agents=["orchestrator", "architect"],
        known_agents=["orchestrator", "architect"],
        strategy="graph_debate",
        max_rounds=2,
        parallel_limit=2,
        converge_early=True,
        token_budget=0,
        ask_user=True,
        project_instructions=True,
        sub_debates=False,
        sub_debate_rounds=2,
        tool_mode="read_only",
        custom_instructions="",
        workspace_dir="",
        graph_id="arch-flow",
    )
    preset = preset_service.capture_preset(
        name="그래프 설계 프리셋",
        preset_id="graph-design",
        settings=settings,
        conf_path=conf,
        directory=pdir,
    )
    filename, zip_bytes = preset_service.export_preset_as_pack_zip(
        preset.id, skills_dir=skills_dir, graphs_dir=graphs_dir, directory=pdir,
    )
    assert filename == "graph-design.zip"

    # ADR-071 팩 가져오기 파이프라인을 그대로 통과하는지 검증!
    packs_root = tmp_path / "imported_packs"
    pf = pack_service.import_pack_zip(
        zip_bytes,
        packs_root=packs_root,
        conf_path=conf,
        skills_dir=tmp_path / "dest_skills",
        graphs_dir=tmp_path / "dest_graphs",
        receipts_file=tmp_path / "receipts.json",
    )
    assert pf["id"] == "graph-design"
    assert [s["name"] for s in pf["skills"]] == ["mermaid-diagrams"]
    assert [g["id"] for g in pf["graphs"]] == ["arch-flow"]
    assert "sk-arch-secret" not in json.dumps(pf, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 4. REST API (/api/presets) & MCP (list_presets) + ADR-068 보안 경계
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def preset_env(tmp_path, monkeypatch):
    from app.agents import pool as pool_mod
    from app.config import loader as loader_mod
    from app.common import graph_store

    await init_db("sqlite+aiosqlite:///:memory:")
    debate_runner = DebateRunner(engine=OrchestratorEngine(llm_caller=FakeLLMCaller()))
    conf = _sample_conf(tmp_path)
    pdir = tmp_path / "presets"
    skills_dir = tmp_path / "skills"
    graphs_dir = tmp_path / "graphs"

    prev_cfg = loader_mod._config  # noqa: SLF001
    prev_path = loader_mod._config_path  # noqa: SLF001
    loader_mod.get_config(reload=True, config_path=conf)
    pool_mod.reload_agent_pool()

    monkeypatch.setattr(headless, "get_debate_runner", lambda: debate_runner)
    monkeypatch.setattr(api_mod, "get_debate_runner", lambda: debate_runner)
    monkeypatch.setattr(roster_reads, "conf_path", lambda: str(conf))
    monkeypatch.setattr(preset_schema, "presets_dir", lambda: pdir)
    monkeypatch.setattr(preset_service, "presets_dir", lambda: pdir)
    monkeypatch.setattr(preset_service, "backup_path", lambda: pdir / "_last_before_load.json")
    monkeypatch.setattr(preset_service, "skills_root", lambda: skills_dir)
    monkeypatch.setattr(graph_store, "graphs_dir", lambda: graphs_dir)

    async def _apply_pool_only(msg: str, restart_servers: bool = True):
        from app.services.roster_apply import Notice

        pool_mod.reload_agent_pool()
        return Notice(msg, "positive")

    monkeypatch.setattr(api_mod.RosterApply, "apply_to_running_app", staticmethod(_apply_pool_only))
    yield debate_runner
    await debate_runner.shutdown()
    loader_mod._config = prev_cfg  # noqa: SLF001
    loader_mod._config_path = prev_path  # noqa: SLF001
    pool_mod.reload_agent_pool()


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


def _client(app, *, client=("127.0.0.1", 50000), headers=None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=client), base_url="http://localhost:8000", headers=headers,
    )


@pytest.mark.asyncio
async def test_presets_rest_api_mcp_and_remote_guards(preset_env):
    async with _client(_app()) as c:
        # 로컬 저장
        created = await c.post(
            "/api/presets",
            json={"name": "빠른 코드 리뷰", "preset_id": "quick-review", "category": "품질"},
        )
        assert created.status_code == 201, created.text
        assert created.json()["id"] == "quick-review"

        # 목록 및 미리보기
        listed = (await c.get("/api/presets")).json()
        assert any(p["id"] == "quick-review" for p in listed["presets"])
        preview = (await c.get("/api/presets/quick-review")).json()
        assert preview["preset"]["name"] == "빠른 코드 리뷰"
        assert (await c.get("/api/presets/missing")).status_code == 404

        # 프록시 헤더 루프백은 원격 취급 → 403
        proxied = await c.post(
            "/api/presets/quick-review/apply",
            json={"create_session": True},
            headers={"X-Forwarded-For": "198.51.100.1"},
        )
        assert proxied.status_code == 403

        # 로컬 적용 + 새 세션 생성
        applied = await c.post("/api/presets/quick-review/apply", json={"create_session": True})
        assert applied.status_code == 200 and applied.json()["session_id"]

        # 워크플로 팩 ZIP 내보내기
        exported = await c.post("/api/presets/quick-review/export-pack")
        assert exported.status_code == 200
        assert exported.headers["content-type"] == "application/zip"
        pid, _files = pack_schema.validate_pack_zip(exported.content)
        assert pid == "quick-review"

        # 직전 구성 복구
        restored = await c.post("/api/presets/restore-backup")
        assert restored.status_code == 200 and restored.json()["restored"] is True

        # MCP list_presets 확인
        mcp_res = await mcp_server.list_presets()
        assert any(p["id"] == "quick-review" for p in mcp_res["presets"])

        # 삭제
        deleted = await c.delete("/api/presets/quick-review")
        assert deleted.status_code == 200 and deleted.json()["deleted"] == "quick-review"

    # 원격 IP 차단 확인
    async with _client(_app(), client=REMOTE) as rc:
        assert (await rc.post("/api/presets", json={"name": "원격"})).status_code == 403
        assert (await rc.post("/api/presets/restore-backup")).status_code == 403


@pytest.mark.asyncio
async def test_capture_from_locked_session_and_json_import_conflict(preset_env, tmp_path):
    # 세션을 만들고 1턴을 돌려 잠금(personas_locked=True) 상태로 만듭니다.
    created = await headless.create_session(
        title="성공한 아키텍처 토론", strategy="adversarial_debate", max_rounds=1,
        agents=["architect", "critic"], tool_mode="read_only",
    )
    sid = created["session_id"]
    await headless.start_turn(sid, "MSA 분리 검토")
    assert await headless.wait_for_turn(sid, 20)

    # 잠긴 대화의 스냅샷에서 프리셋 추출!
    saved = await preset_service.capture_preset_from_session(
        sid, name="잠긴 대화에서 추출한 프리셋", preset_id="from-locked",
    )
    assert saved.id == "from-locked"
    assert saved.debate.strategy == "adversarial_debate"
    assert saved.debate.tool_mode == "read_only"
    assert {"orchestrator", "architect", "critic"} <= set(saved.roster.agents.keys())

    # JSON 중복 가져오기: overwrite=False → StateConflictError, overwrite=True → 성공.
    raw = json.dumps(saved.model_dump(), ensure_ascii=False).encode("utf-8")
    with pytest.raises(StateConflictError):
        preset_service.import_preset_json(raw, overwrite=False)
    reimported = preset_service.import_preset_json(raw, overwrite=True)
    assert reimported.id == "from-locked"

