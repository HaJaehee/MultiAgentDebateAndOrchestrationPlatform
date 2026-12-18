"""내장 DuckDuckGo 실행기(mcp_servers/ddg_search/server.py)가 흉내 브라우저를 바꾸는지 봅니다 (네트워크 없음)."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1] / "mcp_servers" / "ddg_search" / "server.py"


def _load_launcher():
    spec = importlib.util.spec_from_file_location("ddg_search_launcher", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _RecordingSession:
    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs


@pytest.fixture
def fake_curl(monkeypatch):
    curl = types.ModuleType("curl_cffi")
    requests = types.ModuleType("curl_cffi.requests")
    requests.AsyncSession = _RecordingSession
    curl.requests = requests
    monkeypatch.setitem(sys.modules, "curl_cffi", curl)
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", requests)
    return requests


@pytest.fixture
def fake_ddg(monkeypatch):
    seen = {}
    pkg = types.ModuleType("duckduckgo_mcp_server")
    server = types.ModuleType("duckduckgo_mcp_server.server")

    def main():
        import os

        seen["backend"] = os.environ.get("DDG_SEARCH_BACKEND")

    server.main = main
    pkg.server = server
    monkeypatch.setitem(sys.modules, "duckduckgo_mcp_server", pkg)
    monkeypatch.setitem(sys.modules, "duckduckgo_mcp_server.server", server)
    return seen


def test_session_is_forced_to_safari_even_when_package_asks_for_chrome(fake_curl, fake_ddg, monkeypatch):
    monkeypatch.delenv("DDG_IMPERSONATE", raising=False)
    monkeypatch.delenv("DDG_SEARCH_BACKEND", raising=False)
    _load_launcher().main()

    session = fake_curl.AsyncSession(impersonate="chrome131", verify=True)
    assert session.kwargs == {"impersonate": "safari", "verify": True}
    assert fake_ddg["backend"] == "curl"


def test_env_overrides_impersonation_and_backend(fake_curl, fake_ddg, monkeypatch):
    monkeypatch.setenv("DDG_IMPERSONATE", "firefox")
    monkeypatch.setenv("DDG_SEARCH_BACKEND", "auto")
    _load_launcher().main()

    assert fake_curl.AsyncSession(impersonate="chrome131").kwargs["impersonate"] == "firefox"
    assert fake_ddg["backend"] == "auto"


def test_without_curl_cffi_falls_back_to_httpx_and_warns(fake_ddg, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "curl_cffi", None)
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", None)
    monkeypatch.delenv("DDG_SEARCH_BACKEND", raising=False)
    _load_launcher().main()

    assert fake_ddg["backend"] == "httpx"
    assert "curl_cffi is not installed" in capsys.readouterr().err
