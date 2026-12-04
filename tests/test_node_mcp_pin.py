"""Node MCP 서버 버전 범위 고정 — 2.0 계열 진입 방지.

2026-10-19 에 나온 2.0.0 은 SDK 를 v2 로 바꿔 `@modelcontextprotocol/sdk` 를 깔지 않습니다.
memory 포크(mcp_servers/memory_scoped)는 sdk 1.x 를 node_modules 에서 찾으므로, 범위 없이
설치하면 새 설치본에서 memory 서버만 조용히 "연결 안 됨" 이 됩니다.

이 테스트에서 검증하는 핵심 항목:

1. 버전 범위는 날짜 기반 버전의 캐럿(`^2026.8.31`)을 사용한다 (<2.0.0 지정 시 npm이 1.0.0으로 해석함).
2. 개발 환경 설치(`setup_mcp.py`)와 오프라인 번들(`package_offline.py`)이 동일한 패키지 목록을 공유한다.
3. 버전 범위는 명령줄 인자가 아닌 package.json 매니페스트로 전달한다 (cmd.exe의 `^` 기호 유실 방지).
4. 버전 범위 고정 전 설치된 기존 환경(2.0.0 등)은 "기존 설치"로 오인하여 건너뛰지 않고 재설치한다.
"""

import json
import re
import zipfile

import package_offline
import setup_mcp


def test_every_node_server_is_held_on_the_calendar_line():
    """`^YYYY.M.D` (YYYY >= 2025) 만 2.0.0 과 1.0.0 을 함께 뺍니다."""
    assert set(setup_mcp.NODE_MCP_PACKAGES) == {
        "@modelcontextprotocol/server-filesystem",
        "@modelcontextprotocol/server-memory",
        "@modelcontextprotocol/server-sequential-thinking",
    }
    for name, spec in setup_mcp.NODE_MCP_PACKAGES.items():
        match = re.fullmatch(r"\^(\d{4})\.\d+\.\d+", spec)
        assert match and int(match.group(1)) >= 2025, f"{name}: {spec}"


def test_offline_bundle_uses_the_same_list():
    assert package_offline.node_packages_label is setup_mcp.node_packages_label
    assert package_offline.write_node_manifest is setup_mcp.write_node_manifest
    assert package_offline.node_servers_installed is setup_mcp.node_servers_installed


def test_manifest_carries_the_ranges_and_keeps_other_dependencies(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({
        "name": "mcp-node",
        "dependencies": {"@modelcontextprotocol/server-memory": "^2.0.0", "left-pad": "^1.3.0"},
    }), encoding="utf-8")

    setup_mcp.write_node_manifest(tmp_path)

    manifest = json.loads((tmp_path / "package.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "mcp-node"
    assert manifest["dependencies"]["left-pad"] == "^1.3.0"
    for name, spec in setup_mcp.NODE_MCP_PACKAGES.items():
        assert manifest["dependencies"][name] == spec


def test_an_install_made_before_the_pin_is_not_kept(tmp_path):
    (tmp_path / "node_modules" / "@modelcontextprotocol").mkdir(parents=True)
    (tmp_path / "package.json").write_text(json.dumps({
        "dependencies": {name: "^2.0.0" for name in setup_mcp.NODE_MCP_PACKAGES},
    }), encoding="utf-8")
    assert setup_mcp.node_servers_installed(tmp_path) is False

    setup_mcp.write_node_manifest(tmp_path)
    assert setup_mcp.node_servers_installed(tmp_path) is True


def test_a_manifest_without_node_modules_is_not_an_install(tmp_path):
    setup_mcp.write_node_manifest(tmp_path)
    assert setup_mcp.node_servers_installed(tmp_path) is False


def test_ranges_never_ride_on_the_npm_command_line(tmp_path, monkeypatch):
    """npm.cmd 는 cmd.exe 를 거쳐 `^` 가 지워집니다. 범위는 package.json 으로만 건넵니다."""
    commands = []
    monkeypatch.setattr(setup_mcp, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(setup_mcp.shutil, "which", lambda name: "npm" if name == "npm" else None)
    monkeypatch.setattr(setup_mcp.subprocess, "run", lambda cmd, **kwargs: commands.append((cmd, kwargs)))

    assert setup_mcp.setup_node_servers() is True

    ((command, kwargs),) = commands
    assert command[:2] == ["npm", "install"]
    assert not any(arg.startswith("@modelcontextprotocol/") for arg in command)
    # 윈도우에서 `--prefix` 는 전역 prefix 와 겹쳐 `npm install .` 이 되고, 작업 디렉터리의
    # package.json 을 찾다가 실패합니다. 설치 폴더를 작업 디렉터리로 삼아야 합니다.
    assert "--prefix" not in command
    assert kwargs["cwd"] == str(tmp_path / "mcp_node")
    manifest = json.loads((tmp_path / "mcp_node" / "package.json").read_text(encoding="utf-8"))
    assert manifest["dependencies"] == setup_mcp.NODE_MCP_PACKAGES


# --- 패키징 PC 에 npm 이 없을 때 (새 PC) ---------------------------------------
#
# 예전에는 PATH 에 npm 이 없으면 경고만 남기고 넘어가, node_modules 가 빈 번들이 "[완료]" 로
# 만들어졌습니다. 대상 PC 에서 filesystem / memory 서버가 MODULE_NOT_FOUND 로 죽어서야 드러났습니다.


def _fake_node_archive(path, version):
    root = f"node-v{version}-win-x64/"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(root + "node.exe", b"MZ")
        zf.writestr(root + "node_modules/npm/package.json", '{"name": "npm"}')
        zf.writestr(root + "node_modules/npm/bin/npm-cli.js", "// npm")
        zf.writestr(root + "node_modules/npm/lib/cli.js", "// cli")


def _stage_bundle(tmp_path, monkeypatch, version="22.0.0"):
    dist = tmp_path / "dist"
    staging = dist / "bundle"
    (staging / "node_runtime").mkdir(parents=True)
    (staging / "node_runtime" / "node.exe").write_bytes(b"MZ")
    _fake_node_archive(dist / f"node-v{version}-win-x64.zip", version)
    monkeypatch.setattr(package_offline, "DIST_DIR", dist)
    monkeypatch.setattr(package_offline, "STAGING_DIR", staging)
    monkeypatch.setattr(package_offline, "NPM_TOOL_DIR", dist / "_npm_tool")
    return staging


def _fake_npm_install(prefix):
    for rel in package_offline.NODE_REQUIRED_FILES:
        (prefix / rel).parent.mkdir(parents=True, exist_ok=True)
        (prefix / rel).write_text("", encoding="utf-8")


def test_without_npm_on_path_the_npm_inside_the_node_archive_is_used(tmp_path, monkeypatch):
    staging = _stage_bundle(tmp_path, monkeypatch)
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        _fake_npm_install(staging / "mcp_node")

    monkeypatch.setattr(package_offline.shutil, "which", lambda name: None)
    monkeypatch.setattr(package_offline.subprocess, "run", run)

    assert package_offline.stage_node_mcp_servers("22.0.0") is True

    ((cmd, kwargs),) = calls
    node_exe = staging / "node_runtime" / "node.exe"
    npm_cli = tmp_path / "dist" / "_npm_tool" / "v22.0.0" / "npm" / "bin" / "npm-cli.js"
    assert cmd[:3] == [str(node_exe), str(npm_cli), "install"]
    assert "--prefix" not in cmd
    assert kwargs["cwd"] == str(staging / "mcp_node")
    assert npm_cli.is_file()
    # npm 이 부르는 `node` 도 번들 node.exe 여야 합니다.
    assert kwargs["env"]["PATH"].startswith(str(staging / "node_runtime"))
    # 런타임에는 npm 이 필요 없으므로 번들 안에는 풀지 않습니다.
    assert not (staging / "node_runtime" / "node_modules").exists()


def test_an_install_without_the_entrypoints_is_reported_as_failed(tmp_path, monkeypatch):
    _stage_bundle(tmp_path, monkeypatch)
    monkeypatch.setattr(package_offline.shutil, "which", lambda name: None)
    monkeypatch.setattr(package_offline.subprocess, "run", lambda cmd, **kwargs: None)

    assert package_offline.stage_node_mcp_servers("22.0.0") is False


def test_a_second_build_keeps_the_sandbox_it_vendored_before(tmp_path, monkeypatch):
    """번들 안의 mcp_sandbox 가 원본으로 뽑혀도 지우고 자기 자신에서 복사하려 하지 않습니다."""
    root = tmp_path / "repo"
    staging = root / "dist" / "MultiAgentDebateOrchestration_bundle"
    vendored = staging / "mcp_sandbox"
    vendored.mkdir(parents=True)
    (vendored / "server.py").write_text("# sandbox", encoding="utf-8")
    monkeypatch.setattr(package_offline, "ROOT_DIR", root)
    monkeypatch.setattr(package_offline, "DIST_DIR", root / "dist")
    monkeypatch.setattr(package_offline, "STAGING_DIR", staging)
    monkeypatch.delenv("MCP_SANDBOX_SRC", raising=False)

    assert package_offline.stage_sandbox(None) == vendored
    assert (vendored / "server.py").read_text(encoding="utf-8") == "# sandbox"
    assert (vendored / "workspace").is_dir()


def test_a_manifest_with_missing_entrypoints_is_reinstalled(tmp_path, monkeypatch):
    staging = _stage_bundle(tmp_path, monkeypatch)
    prefix = staging / "mcp_node"
    (prefix / "node_modules" / "@modelcontextprotocol").mkdir(parents=True)
    setup_mcp.write_node_manifest(prefix)
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        _fake_npm_install(prefix)

    monkeypatch.setattr(package_offline.shutil, "which", lambda name: None)
    monkeypatch.setattr(package_offline.subprocess, "run", run)

    assert package_offline.stage_node_mcp_servers("22.0.0") is True
    assert len(calls) == 1
