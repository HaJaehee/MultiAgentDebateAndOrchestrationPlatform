"""헤드리스 턴 완료·승인 대기 비동기 웹훅 발송기.

폐쇄망·사내망 환경에서 CI/CD나 사내 메신저(Mattermost, Teams, Slack 등)로 턴 완료와 승인 대기
알림을 보냅니다. SSRF를 막기 위해 기본적으로 꺼져 있으며(`webhooks.enabled=False`), `allowed_hosts`에
명시된 호스트로만 발송하고 링크로컬·메타데이터 대역을 차단합니다.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import hmac
import ipaddress
import json
import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, Set
from urllib.parse import urlparse

import httpx

from app.common.errors import UserInputError
from app.common.events import EventType
from app.common.routes import mobile_url
from app.config import WebhooksConfig, get_config

logger = logging.getLogger(__name__)

CONCLUSION_PREVIEW_CHARS = 4000
DEFAULT_BACKOFF: Sequence[float] = (1.0, 4.0, 16.0)

_WAITING_EVENT_KINDS: Dict[str, str] = {
    EventType.PLAN_APPROVAL_REQUESTED: "plan",
    EventType.TOOL_APPROVAL_REQUESTED: "tool",
    EventType.USER_QUESTION_REQUESTED: "question",
    EventType.TOOL_BUDGET_EXHAUSTED: "decision",
    EventType.CONTEXT_WINDOW_EXHAUSTED: "decision",
}

# 백그라운드 웹훅 감시 태스크가 가비지 컬렉션되지 않도록 참조를 유지합니다.
_ACTIVE_TASKS: Set["asyncio.Task[Any]"] = set()


def _host_allowed(host: str, patterns: Sequence[str]) -> bool:
    target = (host or "").strip().lower()
    if not target:
        return False
    for raw in patterns:
        pattern = str(raw or "").strip().lower()
        if not pattern:
            continue
        if any(ch in pattern for ch in "*?["):
            if fnmatch.fnmatchcase(target, pattern):
                return True
        elif target == pattern or target.endswith("." + pattern):
            return True
    return False


def _is_blocked_ip(host: str) -> bool:
    raw = (host or "").strip("[]")
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return False
    return bool(addr.is_link_local or addr.is_unspecified or addr.is_multicast)


def validate_webhook_url(url: str, cfg: Optional[WebhooksConfig] = None) -> str:
    """웹훅 URL이 스킴·메타데이터 차단·호스트 허용 목록을 통과하는지 검증합니다."""
    settings = cfg if cfg is not None else get_config().webhooks
    cleaned = (url or "").strip()
    if not cleaned:
        raise UserInputError("webhook_url이 비어 있습니다.")
    if not settings.enabled:
        raise UserInputError("웹훅 발송이 비활성화되어 있습니다 (conf.json `webhooks.enabled: true` 필요).")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UserInputError(f"올바른 http/https 웹훅 URL이 아닙니다: {cleaned}")
    host = parsed.hostname.lower()
    if _is_blocked_ip(host):
        raise UserInputError(f"보안상 허용되지 않는 웹훅 대상 주소입니다: {host}")
    if not _host_allowed(host, settings.allowed_hosts):
        raise UserInputError(
            f"허용 목록(`webhooks.allowed_hosts`)에 없는 웹훅 호스트입니다: {host}"
        )
    return cleaned


def sign_payload(body: bytes, secret: str) -> str:
    """HMAC-SHA256 서명 헤더 값 (`sha256=<hex>`)."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


async def deliver_webhook(
    url: str,
    event_type: str,
    payload: Dict[str, Any],
    *,
    cfg: WebhooksConfig,
    backoff: Sequence[float] = DEFAULT_BACKOFF,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """웹훅 한 건을 비동기 발송합니다 (최대 `len(backoff)`회 시도, 실패해도 예외를 올리지 않습니다)."""
    body = json.dumps({"event": event_type, **payload}, ensure_ascii=False, default=str).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "X-MADO-Event": event_type,
    }
    if cfg.secret:
        headers["X-MADO-Signature-256"] = sign_payload(body, cfg.secret)

    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=float(cfg.timeout_seconds))
    try:
        attempts = list(backoff) or [0.0]
        for attempt, delay in enumerate(attempts, start=1):
            try:
                resp = await http.post(url, content=body, headers=headers)
                if 200 <= resp.status_code < 300:
                    return True
                retryable = resp.status_code == 429 or resp.status_code >= 500
                logger.warning(
                    "Webhook %s (%s) returned HTTP %s (attempt %d/%d)",
                    url, event_type, resp.status_code, attempt, len(attempts),
                )
                if not retryable:
                    return False
            except httpx.HTTPError as exc:
                logger.warning(
                    "Webhook %s (%s) failed: %s (attempt %d/%d)",
                    url, event_type, exc, attempt, len(attempts),
                )
            if attempt < len(attempts) and delay > 0:
                await asyncio.sleep(delay)
        return False
    finally:
        if owns_client:
            await http.aclose()


def _waiting_payload(session_id: str, turn_id: Optional[str], kind: str, event: Dict[str, Any]) -> Dict[str, Any]:
    who = str(event.get("agent_name") or event.get("agent_key") or "에이전트")
    detail = str(event.get("tool_name") or event.get("question") or event.get("headline") or "").strip()
    summary = f"{who} · {detail[:120]}" if detail else who
    return {
        "session_id": session_id,
        "turn_id": turn_id,
        "waiting_kind": kind,
        "request_id": str(event.get("id") or ""),
        "summary": summary,
        "mobile_url": f"{mobile_url(session_id)}?tab=action",
    }


def _finished_payload(session_id: str, event: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    conclusion = str(result.get("conclusion") or "")
    clipped = len(conclusion) > CONCLUSION_PREVIEW_CHARS
    return {
        "session_id": session_id,
        "turn_id": result.get("turn_id"),
        "status": event.get("status") or result.get("status"),
        "error": event.get("error") or result.get("error"),
        "conclusion": conclusion[:CONCLUSION_PREVIEW_CHARS],
        "conclusion_truncated": clipped,
        "files_changed": result.get("files_changed"),
        "ended_early": result.get("ended_early"),
        "mobile_url": mobile_url(session_id),
    }


def attach_turn_webhook(
    run: Any,
    url: str,
    *,
    result_loader: Callable[[str], Awaitable[Dict[str, Any]]],
    cfg: Optional[WebhooksConfig] = None,
    backoff: Sequence[float] = DEFAULT_BACKOFF,
    client: Optional[httpx.AsyncClient] = None,
) -> "asyncio.Task[None]":
    """`TurnRun` 이벤트를 구독해 승인 대기 및 턴 완료 시 웹훅을 비동기 발송합니다."""
    settings = cfg if cfg is not None else get_config().webhooks
    queue = run.subscribe()

    async def _watch() -> None:
        try:
            while True:
                event = await queue.get()
                etype = str(event.get("type") or "")
                if settings.notify_waiting and etype in _WAITING_EVENT_KINDS:
                    payload = _waiting_payload(run.session_id, run.turn_id, _WAITING_EVENT_KINDS[etype], event)
                    await deliver_webhook(url, "waiting_for_human", payload, cfg=settings, backoff=backoff, client=client)
                elif etype == EventType.RUN_FINISHED:
                    try:
                        result = await result_loader(run.session_id)
                    except (OSError, RuntimeError, ValueError) as exc:
                        logger.warning("Webhook result lookup failed for %s: %s", run.session_id, exc)
                        result = {}
                    payload = _finished_payload(run.session_id, event, result)
                    await deliver_webhook(url, "turn_finished", payload, cfg=settings, backoff=backoff, client=client)
                    return
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
            logger.warning("Webhook watcher stopped for %s: %s", run.session_id, exc)
        finally:
            run.unsubscribe(queue)

    task = asyncio.create_task(_watch())
    _ACTIVE_TASKS.add(task)
    task.add_done_callback(_ACTIVE_TASKS.discard)
    return task
