"""워크플로 팩(Workflow Pack, ADR-071) 스키마·보안·설치·롤백·제거·ZIP·API/MCP 검증 테스트."""

from __future__ import annotations

import io
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from pydantic import ValidationError

from app.common.errors import StateConflictError, UserInputError
from app.config import (
    DEFAULT_TOOL_DENY_RULES,
    ConfigEditError,
    apply_pack_to_conf_file,
    read_conf_file,
)
from app.database.session import init_db
from app.orchestration.engine import OrchestratorEngine
from app.orchestration.run.runner import DebateRunner
from app.services import api as api_mod
from app.services import headless, mcp_server, pack_schema, pack_service, roster_reads
from app.services.api import router
from app.ui.packs_page import render_starter_prompt
from tests.fake_llm import FakeLLMCaller

REMOTE = ("10.0.0.20", 50000)


def _minimal_conf(tmp_path: Path) -> Path:
    conf = tmp_path / "conf.json"
    data = {
        "//": "테스트 설정 주석 보존 확인",
        "app": {"host": "127.0.0.1", "port": 8000, "db_url": "sqlite+aiosqlite:///:memory:"},
        "llm": {"model": "openai/gpt-4o", "api_key": "${TEST_LLM_KEY:-}"},
        "mcp_servers": {},
        "agents": {
            "orchestrator": {"name": "Orch", "role": "Lead", "system_prompt": "Lead"},
            "coder": {"name": "Coder", "role": "Dev", "debate_stance": "proponent", "system_prompt": "Code"},
            "critic": {"name": "Critic", "role": "Review", "debate_stance": "critic", "system_prompt": "Review"},
            "diagnostician": {
                "name": "Diag", "role": "Verify", "debate_stance": "diagnostician", "system_prompt": "Verify",
            },
        },
    }
    conf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return conf


def _zip_bytes(entries: Dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. 기본 내장 팩 및 스키마 보안 불변식
# ---------------------------------------------------------------------------


def test_builtin_reference_packs_are_valid():
    catalog = pack_schema.scan_packs()
    assert catalog.issues == (), f"내장 팩 오류: {catalog.issues}"
    ids = {p.id for p in catalog.packs}
    assert {"spec-code-review", "verified-bugfix"} <= ids

    crex = catalog.get("spec-code-review")
    assert crex is not None
    assert set(crex.agents.keys()) == {"spec_analyst", "crex_reviewer"}
    assert [s.name for s in crex.skills] == ["spec-code-review"]
    assert "spec-code-review" in crex.graphs
    assert "crex" in crex.manifest.mcp_servers
    assert crex.manifest.tool_security.deny == ["mcp(crex/set_workspace)"]

    bugfix = catalog.get("verified-bugfix")
    assert bugfix is not None
    assert bugfix.manifest.session_preset is not None
    assert bugfix.manifest.session_preset.round_mode == "until_verified"
    assert bugfix.manifest.env_requirements == []


def test_schema_and_tx_strictly_forbid_allow_rules_and_reserved_names(tmp_path):
    with pytest.raises(ValidationError):
        pack_schema.PackManifest.model_validate({
            "schema_version": 1,
            "id": "evil-pack",
            "name": "Evil",
            "tool_security": {"allow": ["cmd(rm *)"]},
        })

    conf = _minimal_conf(tmp_path)
    with pytest.raises(ConfigEditError):
        apply_pack_to_conf_file(conf, add_security_rules={"allow": ["read(**)"]})

    with pytest.raises(ConfigEditError):
        apply_pack_to_conf_file(conf, add_agents={"orchestrator": {"name": "X", "role": "Y"}})

    with pytest.raises(ConfigEditError):
        apply_pack_to_conf_file(conf, add_mcp_servers={"skills": {"command": "python", "args": []}})


def test_scan_packs_isolates_broken_pack(tmp_path):
    shutil.copytree(pack_schema.PACKS_DIR / "verified-bugfix", tmp_path / "verified-bugfix")
    broken = tmp_path / "broken-pack"
    broken.mkdir()
    (broken / "pack.json").write_text("{invalid json", encoding="utf-8")

    catalog = pack_schema.scan_packs(tmp_path)
    assert [p.id for p in catalog.packs] == ["verified-bugfix"]
    assert len(catalog.issues) == 1 and catalog.issues[0].pack_id == "broken-pack"


# ---------------------------------------------------------------------------
# 2. Preflight · Install · 충돌 · 롤백 · Safe Uninstall
# ---------------------------------------------------------------------------


def test_preflight_install_conflict_and_safe_uninstall(tmp_path, monkeypatch):
    conf = _minimal_conf(tmp_path)
    skills_dir = tmp_path / "skills"
    graphs_dir = tmp_path / "graphs"
    receipts_file = tmp_path / "installed.json"

    # 환경변수 미설정 상태 → CREX_HOME / CREX_CONFIG 누락, crex MCP 기본 비활성화.
    monkeypatch.delenv("CREX_HOME", raising=False)
    monkeypatch.delenv("CREX_CONFIG", raising=False)
    pf_missing = pack_service.preflight_pack(
        "spec-code-review", conf_path=conf, skills_dir=skills_dir, graphs_dir=graphs_dir, receipts_file=receipts_file,
    )
    assert pf_missing["install_state"] == "not_installed"
    assert set(pf_missing["missing_required_env"]) == {"CREX_HOME", "CREX_CONFIG"}
    assert pf_missing["mcp_servers"][0]["enabled_default"] is False
    # 환경변수 값이 반환 객체에 절대 노출되지 않는지 확인.
    monkeypatch.setenv("CREX_HOME", "D:\\SuperSecretPath")
    monkeypatch.setenv("CREX_CONFIG", "D:\\SuperSecretPath\\crex.json")
    pf_ready = pack_service.preflight_pack(
        "spec-code-review", conf_path=conf, skills_dir=skills_dir, graphs_dir=graphs_dir, receipts_file=receipts_file,
    )
    assert "SuperSecretPath" not in json.dumps(pf_ready, ensure_ascii=False)
    assert pf_ready["missing_required_env"] == []
    assert pf_ready["mcp_servers"][0]["enabled_default"] is True

    # 설치 수행
    res = pack_service.install_pack(
        "spec-code-review", conf_path=conf, skills_dir=skills_dir, graphs_dir=graphs_dir, receipts_file=receipts_file,
    )
    assert set(res["installed"]["added_agents"]) == {"spec_analyst", "crex_reviewer"}
    assert res["installed"]["added_mcp_servers"] == ["crex"]
    assert res["restart_mcp"] is True

    # conf.json 검증: 주석·${VAR} 보존, DEFAULT_TOOL_DENY_RULES 유지 + 새 deny 규칙 추가!
    saved = read_conf_file(conf)
    assert saved["//"] == "테스트 설정 주석 보존 확인"
    assert saved["mcp_servers"]["crex"]["env"]["PYTHONPATH"] == "${CREX_HOME:-}"
    assert "mcp(crex/set_workspace)" in saved["tool_security"]["deny"]
    assert DEFAULT_TOOL_DENY_RULES[0] in saved["tool_security"]["deny"]
    assert (skills_dir / "spec-code-review" / "SKILL.md").is_file()
    assert (graphs_dir / "spec-code-review.json").is_file()

    # 충돌 시 rename 정책 테스트 (별도 복사본 설치)
    res_rename = pack_service.install_pack(
        "spec-code-review",
        conflict_policy="rename",
        conf_path=conf,
        skills_dir=skills_dir,
        graphs_dir=graphs_dir,
        receipts_file=receipts_file,
    )
    assert set(res_rename["installed"]["added_agents"]) == {"spec_analyst_2", "crex_reviewer_2"}
    assert "spec-code-review-2" in res_rename["installed"]["added_graphs"]
    # 그래프 노드 에이전트 키가 새 키로 리매핑되었는지 확인!
    g2 = json.loads((graphs_dir / "spec-code-review-2.json").read_text(encoding="utf-8"))
    node_agents = {n.get("agent") for n in g2["nodes"] if n.get("agent")}
    assert node_agents == {"spec_analyst_2", "crex_reviewer_2"}

    # 사용자가 수정한 그래프 파일은 안전 제거 시 보존되는지 확인!
    (graphs_dir / "spec-code-review-2.json").write_text(
        (graphs_dir / "spec-code-review-2.json").read_text(encoding="utf-8") + "\n", encoding="utf-8",
    )
    un = pack_service.uninstall_pack(
        "spec-code-review", conf_path=conf, skills_dir=skills_dir, graphs_dir=graphs_dir, receipts_file=receipts_file,
    )
    assert "graph:spec-code-review-2" in un["preserved"]
    assert (graphs_dir / "spec-code-review-2.json").is_file()
    after = read_conf_file(conf)
    assert "spec_analyst_2" not in after["agents"]


def test_install_rolls_back_copied_assets_on_conf_failure(tmp_path, monkeypatch):
    conf = _minimal_conf(tmp_path)
    skills_dir = tmp_path / "skills"
    graphs_dir = tmp_path / "graphs"
    receipts_file = tmp_path / "installed.json"

    def _boom(*_a, **_kw):
        raise ConfigEditError("의도된 conf 저장 실패")

    monkeypatch.setattr(pack_service, "apply_pack_to_conf_file", _boom)
    with pytest.raises(ConfigEditError):
        pack_service.install_pack(
            "spec-code-review", conf_path=conf, skills_dir=skills_dir, graphs_dir=graphs_dir, receipts_file=receipts_file,
        )
    assert not (skills_dir / "spec-code-review").exists()
    assert not (graphs_dir / "spec-code-review.json").exists()
    assert not receipts_file.exists()


# ---------------------------------------------------------------------------
# 3. 폐쇄망 .zip 검증 및 가져오기
# ---------------------------------------------------------------------------


def test_zip_import_security_and_validation(tmp_path):
    conf = _minimal_conf(tmp_path)
    packs_root = tmp_path / "packs"
    receipts_file = tmp_path / "installed.json"

    # Zip Slip 차단
    slip_zip = _zip_bytes({"../evil.txt": "pwn"})
    with pytest.raises(UserInputError):
        pack_schema.validate_pack_zip(slip_zip)

    # allow 규칙 포함 zip 차단
    allow_zip = _zip_bytes({
        "bad-pack/pack.json": json.dumps({
            "schema_version": 1, "id": "bad-pack", "name": "Bad",
            "tool_security": {"allow": ["cmd(*)"]},
        }),
    })
    with pytest.raises(UserInputError):
        pack_schema.validate_pack_zip(allow_zip)

    # 정상 단일 루트 폴더 zip 가져오기
    good_manifest = {
        "schema_version": 1,
        "id": "demo-pack",
        "version": "1.0.0",
        "name": "데모 팩",
        "summary": "테스트용",
        "agents_file": "",
        "skills_dir": "",
        "graphs_dir": "",
    }
    good_zip = _zip_bytes({"demo-pack/pack.json": json.dumps(good_manifest)})
    pf = pack_service.import_pack_zip(
        good_zip, packs_root=packs_root, conf_path=conf,
        skills_dir=tmp_path / "skills", graphs_dir=tmp_path / "graphs", receipts_file=receipts_file,
    )
    assert pf["id"] == "demo-pack" and (packs_root / "demo-pack" / "pack.json").is_file()

    # 중복 가져오기 overwrite=False → 409(StateConflictError)
    with pytest.raises(StateConflictError):
        pack_service.import_pack_zip(good_zip, overwrite=False, packs_root=packs_root, conf_path=conf)

    # 손상된 agents.json이 든 overwrite=True 업로드는 실패하고 기존 팩을 훼손하지 않습니다.
    bad_agents_zip = _zip_bytes({
        "demo-pack/pack.json": json.dumps({**good_manifest, "agents_file": "agents.json"}),
        "demo-pack/agents.json": "{not json",
    })
    with pytest.raises(UserInputError):
        pack_service.import_pack_zip(bad_agents_zip, overwrite=True, packs_root=packs_root, conf_path=conf)
    assert (packs_root / "demo-pack" / "pack.json").is_file()


def test_render_starter_prompt_substitutes_variables():
    tpl = "{{spec_path}} 기준으로 {{target_dir}} 검토 ({{missing}})"
    out = render_starter_prompt(tpl, {"spec_path": "docs/SRS.md", "target_dir": "src/pay/"})
    assert out == "docs/SRS.md 기준으로 src/pay/ 검토 ({{missing}})"


# ---------------------------------------------------------------------------
# 4. REST API (/api/packs) & MCP (list_packs, start_debate pack_id)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def pack_env(tmp_path, monkeypatch):
    from app.agents import pool as pool_mod
    from app.config import loader as loader_mod
    from app.common import graph_store

    await init_db("sqlite+aiosqlite:///:memory:")
    debate_runner = DebateRunner(engine=OrchestratorEngine(llm_caller=FakeLLMCaller()))
    conf = _minimal_conf(tmp_path)
    skills_dir = tmp_path / "skills"
    graphs_dir = tmp_path / "graphs"
    receipts_file = tmp_path / "installed.json"

    prev_cfg = loader_mod._config  # noqa: SLF001
    prev_path = loader_mod._config_path  # noqa: SLF001
    loader_mod.get_config(reload=True, config_path=conf)
    pool_mod.reload_agent_pool()

    monkeypatch.setattr(headless, "get_debate_runner", lambda: debate_runner)
    monkeypatch.setattr(api_mod, "get_debate_runner", lambda: debate_runner)
    monkeypatch.setattr(roster_reads, "conf_path", lambda: str(conf))
    monkeypatch.setattr(pack_service, "skills_root", lambda: skills_dir)
    monkeypatch.setattr(pack_service, "receipts_path", lambda: receipts_file)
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
async def test_packs_rest_api_and_mcp_launch(pack_env):
    async with _client(_app()) as c:
        listed = (await c.get("/api/packs")).json()
        assert {"spec-code-review", "verified-bugfix"} <= {p["id"] for p in listed["packs"]}

        detail = (await c.get("/api/packs/verified-bugfix")).json()
        assert detail["id"] == "verified-bugfix"
        assert (await c.get("/api/packs/no-such-pack")).status_code == 404

        # 미설치 팩(spec-code-review)은 launch 시 409.
        assert (await c.post("/api/packs/spec-code-review/launch", json={})).status_code == 409

        # 프록시 헤더가 붙은 루프백에서 install → 403 차단 (ADR-068).
        proxied = await c.post(
            "/api/packs/spec-code-review/install",
            json={},
            headers={"X-Forwarded-For": "203.0.113.5"},
        )
        assert proxied.status_code == 403

        # 로컬 루프백에서 설치 → 200.
        installed = await c.post("/api/packs/spec-code-review/install", json={})
        assert installed.status_code == 200, installed.text

        # spec-code-review 팩도 설치 직후 launch 가능 (graph_debate + spec_analyst/crex_reviewer).
        crex_launched = await c.post("/api/packs/spec-code-review/launch", json={})
        assert crex_launched.status_code == 201, crex_launched.text
        assert crex_launched.json()["graph_id"] == "spec-code-review"

        # zero-dependency verified-bugfix 팩 launch + 첫 턴 즉시 시작.
        launched = await c.post(
            "/api/packs/verified-bugfix/launch",
            json={"prompt": "빈 리스트 버그 수정"},
        )
        assert launched.status_code == 201, launched.text
        sid = launched.json()["session_id"]
        assert launched.json()["turn"]["status"] == "running"
        done = (await c.get(f"/api/sessions/{sid}/result", params={"wait": 20})).json()
        assert done["status"] == "completed"

        # 로컬에서 안전 제거 → 200.
        uninstalled = await c.post("/api/packs/spec-code-review/uninstall")
        assert uninstalled.status_code == 200, uninstalled.text

    # 원격 IP에서 install → 403 차단.
    async with _client(_app(), client=REMOTE) as remote_c:
        assert (await remote_c.post("/api/packs/verified-bugfix/install", json={})).status_code == 403

    # MCP list_packs + start_debate(pack_id=...)
    mcp_list = await mcp_server.list_packs()
    assert any(p["id"] == "verified-bugfix" for p in mcp_list["packs"])
    started = await mcp_server.start_debate(prompt="MCP 팩 실행 테스트", pack_id="verified-bugfix")
    assert "session_id" in started and started["pack_id"] == "verified-bugfix"
    result = await mcp_server.get_debate_result(started["session_id"], wait_seconds=20)
    assert result["status"] == "completed"
