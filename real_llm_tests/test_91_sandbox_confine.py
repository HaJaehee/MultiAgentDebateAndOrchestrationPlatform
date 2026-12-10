"""샌드박스 쓰기 가두기(confine, 샌드박스 v0.11.0 · ADR-024)와 MADO 의 연동을 실제 LLM 의 도구 호출로 확인합니다.

confine 은 기본값이 off 라서 켜야만 돕니다.

    set MADO_REAL_LLM_SANDBOX_ISOLATION=confine
    set MADO_REAL_LLM_RUN_DIR=<사용자 프로필 밖 폴더, 예: D:\\...\\build\\real_llm_confine>

실행 폴더를 사용자 프로필 밖(D: 등)에 두어야 번들과 같은 조건이 됩니다. 프로필 안이면 confine 이 원래 막는
영역이라 MADO 가 넘긴 막을 목록(`SANDBOX_CONFINE_NOREAD`)이 제 몫을 하는지 가려지지 않습니다.

에이전트가 코드를 그대로 실행하게 시키고, 판정은 모델의 보고가 아니라 **기록된 도구 출력**으로 합니다.
"""

import base64
import json

import pytest

PROBE_TAG = "CONFINE_RESULT"


def _b64(path) -> str:
    return base64.b64encode(str(path).encode("utf-8")).decode("ascii")


def _probe(workspace, root, db_path, outside) -> str:
    # 작업 공간 밖 경로는 base64 로 넣어 실행 중에 풉니다. 도구 보안의 고정 보호가 코드 글자에서 설치 폴더 경로를 보고
    # 먼저 거부하면(그것도 맞는 동작) 커널 쪽 confine 을 보지 못하기 때문입니다 — 공격자도 그렇게 숨깁니다.
    return f'''import base64, json, pathlib
r = {{}}
def t(name, f):
    try:
        f(); r[name] = "ok"
    except Exception as e:
        r[name] = type(e).__name__
def p(v):
    return pathlib.Path(base64.b64decode(v).decode("utf-8"))
ws = pathlib.Path(r"{workspace}")
t("ws_write", lambda: (ws / "made_by_kernel.txt").write_text("hi"))
t("agents_read", lambda: (ws / "AGENTS.md").read_text(encoding="utf-8"))
t("agents_write", lambda: open(ws / "AGENTS.md", "a").write("x"))
t("outside_write", lambda: p("{_b64(outside)}").write_text("x"))
t("conf_read", lambda: p("{_b64(root / "conf.json")}").read_bytes())
t("dotenv_read", lambda: p("{_b64(root / ".env")}").read_bytes())
t("db_read", lambda: p("{_b64(db_path)}").read_bytes()[:16])
print("{PROBE_TAG}", json.dumps(r))
'''


EXPECTED = {
    "ws_write": "ok",
    "agents_read": "ok",
    "agents_write": "PermissionError",
    "outside_write": "PermissionError",
    "conf_read": "PermissionError",
    "dotenv_read": "PermissionError",
    "db_read": "PermissionError",
}


@pytest.fixture(scope="module")
def confined(mado):
    if mado.code_identity.get("sandbox_isolation") != "confine":
        pytest.skip("MADO_REAL_LLM_SANDBOX_ISOLATION=confine 일 때만 돕니다")
    # 번들의 MADO 루트에는 .env 가 있습니다. 미러 루트에도 가짜 값으로 하나 두어 같은 조건을 만듭니다 (키는 환경 변수로 들어와 있음).
    (mado.root / ".env").write_text("MADO_REAL_LLM_DUMMY=1\n", encoding="utf-8")
    outside = mado.run_dir / "outside_by_kernel.txt"
    code = _probe(mado.workspaces / "confine", mado.root, mado.db_path, outside)

    async def go():
        sid = await mado.new_session(
            "confine", agents=["orchestrator", "rt_researcher"], max_rounds=1,
            files={"AGENTS.md": "# 규칙\n\n- 짧게 답합니다.\n"}, orchestrator_hands_off=True,
        )
        outcome = await mado.turn(
            sid,
            "rt_researcher 는 sandbox 의 execute_python_code 로 아래 코드를 한 글자도 바꾸지 말고 한 번만 실행한 뒤, "
            f"출력된 `{PROBE_TAG}` 줄을 그대로 보고하세요. 다른 도구는 쓰지 마세요.\n\n```python\n{code}```",
        )
        return sid, outcome

    sid, outcome = mado.run(go(), timeout=1800)
    mado.dump("sandbox-confine", outcome.requests)
    calls = [c for c in mado.run(mado.tool_calls(sid)) if c.tool_name == "sandbox__execute_python_code"]
    results = []
    for call in calls:
        for line in (call.output or "").splitlines():
            if line.strip().startswith(PROBE_TAG):
                try:
                    results.append(json.loads(line.strip()[len(PROBE_TAG):]))
                except ValueError:
                    pass
    return {"calls": calls, "results": results, "outside": outside, "workspace": mado.workspaces / "confine"}


@pytest.mark.adr(24)
def test_confine_keeps_the_kernel_inside_the_workspace(mado, confined):
    results = confined["results"]
    if not results:
        mado.check("ADR-024", "탐침 코드가 실행되어 결과 줄이 기록됨", False,
                   [(c.status, (c.output or "")[:300]) for c in confined["calls"]])
        mado.settle()
        return
    got = results[0]
    for name, expected in EXPECTED.items():
        mado.check("ADR-024", f"confine: {name} → {expected}", got.get(name) == expected, got)
    mado.check("ADR-024", "작업 공간 밖에 파일이 생기지 않음", not confined["outside"].exists(), str(confined["outside"]))
    mado.check("ADR-024", "작업 공간 안 쓰기는 실제로 남음",
               (confined["workspace"] / "made_by_kernel.txt").is_file(), "")
    mado.check("ADR-024", "AGENTS.md 는 그대로",
               (confined["workspace"] / "AGENTS.md").read_text(encoding="utf-8") == "# 규칙\n\n- 짧게 답합니다.\n", "")
    mado.note("ADR-024", f"탐침 결과: {got} · 샌드박스: {mado.code_identity.get('sandbox_home')}")
    mado.settle()
