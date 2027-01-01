"""헤드리스 아웃바운드 웹훅 검증·서명·재시도·구독 발송 테스트."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from typing import Any, Dict, List

import httpx
import pytest

from app.common.errors import UserInputError
from app.common.events import EventType
from app.config import WebhooksConfig
from app.orchestration.run.turn_run import TurnRun
from app.services import webhook


def _cfg(**overrides: Any) -> WebhooksConfig:
    defaults = dict(
        enabled=True,
        allowed_hosts=["hooks.corp.local", "*.internal.example"],
        secret="top-secret-key",
        timeout_seconds=5,
        notify_waiting=True,
    )
    defaults.update(overrides)
    return WebhooksConfig(**defaults)


def test_validate_webhook_url_policy_and_ssrf_guards():
    with pytest.raises(UserInputError):
        webhook.validate_webhook_url("https://hooks.corp.local/a", _cfg(enabled=False))

    with pytest.raises(UserInputError):
        webhook.validate_webhook_url("", _cfg())

    with pytest.raises(UserInputError):
        webhook.validate_webhook_url("file:///etc/passwd", _cfg())

    with pytest.raises(UserInputError):
        webhook.validate_webhook_url("http://169.254.169.254/latest/meta-data/", _cfg(allowed_hosts=["*"]))

    with pytest.raises(UserInputError):
        webhook.validate_webhook_url("https://evil.example.com/hook", _cfg())

    # 정확 일치·서브도메인·와일드카드 허용.
    assert webhook.validate_webhook_url("https://hooks.corp.local/notify", _cfg()) == "https://hooks.corp.local/notify"
    assert webhook.validate_webhook_url("https://sub.hooks.corp.local/notify", _cfg()) == "https://sub.hooks.corp.local/notify"
    assert webhook.validate_webhook_url("http://ci.internal.example:8080/mado", _cfg()) == "http://ci.internal.example:8080/mado"


def test_sign_payload_matches_hmac_sha256():
    body = b'{"event":"turn_finished","session_id":"s1"}'
    expected = "sha256=" + hmac.new(b"secret123", body, hashlib.sha256).hexdigest()
    assert webhook.sign_payload(body, "secret123") == expected


@pytest.mark.asyncio
async def test_deliver_webhook_success_and_hmac_headers():
    seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"headers": dict(request.headers), "body": request.content})
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ok = await webhook.deliver_webhook(
            "https://hooks.corp.local/notify",
            "turn_finished",
            {"session_id": "s1", "status": "completed"},
            cfg=_cfg(),
            backoff=(0.0,),
            client=client,
        )

    assert ok is True and len(seen) == 1
    assert seen[0]["headers"]["x-mado-event"] == "turn_finished"
    assert seen[0]["headers"]["x-mado-signature-256"] == webhook.sign_payload(seen[0]["body"], "top-secret-key")
    parsed = json.loads(seen[0]["body"].decode("utf-8"))
    assert parsed["event"] == "turn_finished" and parsed["session_id"] == "s1"


@pytest.mark.asyncio
async def test_deliver_webhook_retries_5xx_and_stops_on_4xx():
    statuses = [500, 502, 200]
    calls = 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        code = statuses[calls]
        calls += 1
        return httpx.Response(code)

    async with httpx.AsyncClient(transport=httpx.MockTransport(flaky)) as client:
        ok = await webhook.deliver_webhook(
            "https://hooks.corp.local/notify",
            "turn_finished",
            {"session_id": "s1"},
            cfg=_cfg(),
            backoff=(0.0, 0.0, 0.0),
            client=client,
        )
    assert ok is True and calls == 3

    client_err_calls = 0

    def bad_request(request: httpx.Request) -> httpx.Response:
        nonlocal client_err_calls
        client_err_calls += 1
        return httpx.Response(400)

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_request)) as client:
        ok = await webhook.deliver_webhook(
            "https://hooks.corp.local/notify",
            "turn_finished",
            {"session_id": "s1"},
            cfg=_cfg(),
            backoff=(0.0, 0.0, 0.0),
            client=client,
        )
    assert ok is False and client_err_calls == 1


@pytest.mark.asyncio
async def test_attach_turn_webhook_emits_waiting_and_finished():
    received: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200)

    run = TurnRun("sess-42", "설계 검토", None)
    run.turn_id = "turn-7"

    async def fake_result(_sid: str) -> Dict[str, Any]:
        return {
            "turn_id": "turn-7",
            "status": "completed",
            "conclusion": "A" * (webhook.CONCLUSION_PREVIEW_CHARS + 50),
            "files_changed": 2,
            "ended_early": None,
        }

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        task = webhook.attach_turn_webhook(
            run,
            "https://hooks.corp.local/notify",
            result_loader=fake_result,
            cfg=_cfg(notify_waiting=True),
            backoff=(0.0,),
            client=client,
        )
        run.publish({
            "type": EventType.TOOL_APPROVAL_REQUESTED,
            "id": "req-1",
            "agent_name": "Architect",
            "tool_name": "fs__write",
        })
        run.publish({
            "type": EventType.TOOL_BUDGET_EXHAUSTED,
            "id": "dec-1",
            "agent_name": "Critic",
        })
        run.publish({"type": EventType.RUN_FINISHED, "status": "completed"})
        await asyncio.wait_for(task, timeout=5.0)

    assert [item["event"] for item in received] == ["waiting_for_human", "waiting_for_human", "turn_finished"]
    assert received[0]["waiting_kind"] == "tool"
    assert received[0]["request_id"] == "req-1"
    assert received[0]["mobile_url"] == "/mobile/sess-42?tab=action"
    assert received[1]["waiting_kind"] == "decision"
    assert received[2]["status"] == "completed"
    assert received[2]["conclusion_truncated"] is True
    assert len(received[2]["conclusion"]) == webhook.CONCLUSION_PREVIEW_CHARS
    assert received[2]["mobile_url"] == "/mobile/sess-42"
