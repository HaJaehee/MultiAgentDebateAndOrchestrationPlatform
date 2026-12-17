"""모델 연결 상태 점검 — 설정된 모델마다 초경량 요청을 보내 현재 응답 가능 여부를 확인합니다.

`is_live`는 연결 정보가 기재되어 있는지만 판별합니다. API 키 유효성, 모델명 일치 여부, 엔드포인트
도달 가능성은 실제 호출을 해 보아야 확인할 수 있습니다. 사전 점검이 없으면 토론 도중 "에이전트가 응답하지
못했다"는 오류로 처음 드러나므로 어느 모델의 어떤 설정이 문제인지 파악하기 어렵습니다.

## 연결 그룹화 기준

전역 기본값(`llm`)과 활성화된 에이전트를 순회하여 모델·주소·키·버전·Provider·추가 헤더 및 본문이
모두 동일한 대상을 **단일 연결**로 묶습니다. 다섯 에이전트가 같은 모델을 공유하면 1회만 요청하고,
개별 모델을 쓰는 에이전트는 별도 행으로 분리합니다. 환경 변수 치환 이후의 값을 기준으로 비교하므로
`.env`와 `conf.json` 설정 방식을 구분하지 않습니다.

## 부하 및 비용 제어

- 요청은 `ping` 단문 입력에 최대 출력 `PROBE_MAX_TOKENS` 토큰으로 제한하며, 도구·스트리밍·재시도를 사용하지 않습니다.
- 서버 전체 동시 요청 상한(`app.llm_concurrency`)을 준수합니다. 제한 시간 내에 슬롯이 비지 않으면
  끼어들지 않고 **확인 보류**로 표시합니다(토론이 진행 중이면 해당 모델이 정상 작동 중임을 의미합니다).
  동시성 상한이 설정된 경우 점검 요청끼리 슬롯을 경합하지 않도록 순차 실행합니다.
- 점검 결과는 `CACHE_SECONDS` 동안 재사용하며, 여러 화면에서 동시에 열어도 점검은 한 번만 실행됩니다.
  `다시 확인`을 눌러도 `MIN_INTERVAL_SECONDS` 이내에는 재요청하지 않습니다(체험 방문자도 호출 가능).

## 폴백과의 연동

`llm.fallback`이 활성화된 환경에서 실제 호출 중 실패한 개별 연결은 일시적으로 전역 기본 모델이 대신 응답합니다
(`app/agents/llm/fallback.py`). 해당 연결 행에는 폴백 상태와 재시도까지 남은 시간을 함께 표시하며,
상태 점검에서 응답이 정상 복구된 것으로 확인되면 즉시 원래 모델로 복귀시킵니다. 연결 식별자(`connection_id`)와
실패 유형 분류(`classify`)는 두 모듈이 공유합니다.

## 권한별 정보 노출 범위

연결 상태, 모델 이름, 사용 에이전트 목록은 모든 사용자에게 동일하게 표시됩니다. 반면 엔드포인트 주소와
오류 원문은 관리자(소유자)에게만 제공합니다(`describe_row(detail=...)`). 사내 게이트웨이 주소와 Provider 오류
메시지가 체험 방문자에게 노출되지 않도록 하기 위함입니다. API 키는 누구에게도 전송하지 않으며, 오류 메시지에
포함된 키 패턴도 마스킹합니다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from app.agents.llm import caller as llm_module
from app.agents.llm import fallback as llm_fallback
from app.agents.llm.connection import (
    BUSY,
    CHECKING,
    ERROR,
    GLOBAL_USER,
    NOT_CONFIGURED,
    OK,
    STATE_INFO,
    UNKNOWN,
    classify,
    connection_id,
    connection_signature,
    decision_connection_signature,
    global_entry,
)
from app.agents.llm.decision import DecisionCaller
from app.agents.llm.gate import get_llm_gate
from app.agents.llm.request import LOCAL_API_KEY_PLACEHOLDER
from app.config import AgentConfig, DecisionLLMConfig, RootConfig, get_config
from app.common.names import ORCHESTRATOR_KEY

logger = logging.getLogger(__name__)

PROBE_MAX_TOKENS = 16
PROBE_TIMEOUT_SECONDS = 30.0
# 동시 요청 상한 도달 시 슬롯 대기 시간(초). 초과하면 확인 보류로 처리합니다.
GATE_WAIT_SECONDS = 3.0
CACHE_SECONDS = 180.0
MIN_INTERVAL_SECONDS = 10.0

GATE_HOLDER = "model-status"
DEFAULT_ENDPOINT = "Provider 기본 주소"



# 오류 원문에 노출될 수 있는 API 키 패턴. 일부 Provider는 잘못된 키의 일부를 오류 메시지에 포함해 반환합니다.
_KEY_LIKE = re.compile(r"\b(?:sk|pk|rk|key|AIza|gsk|xai|hf)[-_][A-Za-z0-9_\-*.]{6,}|\bAIza[A-Za-z0-9_\-*]{6,}")
_DETAIL_LIMIT = 300


@dataclass(frozen=True)
class ModelTarget:
    """점검 대상 연결 단위. `id`는 화면에서 행을 식별하는 단방향 해시이며 키 값을 역추적할 수 없습니다."""

    id: str
    model: str
    api_base: Optional[str]
    api_key: Optional[str] = field(repr=False)
    api_version: Optional[str]
    provider: Optional[str]
    extra_headers: Tuple[Tuple[str, str], ...] = field(repr=False)
    extra_body: str = field(repr=False)
    users: Tuple[str, ...]
    is_live: bool
    decision_cfg: Optional[DecisionLLMConfig] = field(default=None, repr=False)

    @property
    def endpoint(self) -> str:
        if self.decision_cfg is not None:
            return self.decision_cfg.endpoint_label
        return self.api_base or DEFAULT_ENDPOINT


@dataclass(frozen=True)
class ModelStatus:
    target_id: str
    state: str
    latency_ms: Optional[int] = None
    # 관리자에게만 표시하는 오류 원문 요약 (민감 정보 마스킹 완료).
    detail: str = ""
    checked_at: float = 0.0


@dataclass(frozen=True)
class ModelRow:
    """상태 테이블의 단일 행: 대상 연결과 최근 점검 결과."""

    target: ModelTarget
    state: str
    latency_ms: Optional[int] = None
    detail: str = ""
    age_seconds: Optional[float] = None
    # 최근 실제 호출 실패로 전역 기본 모델이 대신 응답 중인 경우 재시도까지 남은 시간(초)
    # (`llm.fallback`, `app/agents/llm/fallback.py`). 해당하지 않으면 None.
    skip_seconds: Optional[float] = None


# ---------------------------------------------------------------- 설정에서 연결 추출


def collect_targets(config: Optional[RootConfig] = None) -> List[ModelTarget]:
    """점검 대상 연결 목록을 수집합니다. 전역 기본값이 맨 앞에 오고, 그 뒤는 설정에 정의된 에이전트 순서입니다."""
    config = config or get_config()
    global_s2 = global_entry(config.llm)
    if global_s2.decision_llm.enabled:
        global_s2 = global_s2.model_copy(update={"decision_llm": DecisionLLMConfig()})
    entries: List[Tuple[str, AgentConfig]] = [(GLOBAL_USER, global_s2)]
    s1_entries: List[Tuple[str, DecisionLLMConfig]] = []
    if config.llm.decision_llm.enabled:
        s1_entries.append((f"{GLOBAL_USER} (결정 LLM)", config.llm.decision_llm))

    for key, cfg in config.agents.items():
        if not cfg.enabled:
            continue
        label = cfg.name or key
        if not cfg.decision_llm.enabled:
            entries.append((label, cfg))
        elif key == ORCHESTRATOR_KEY:
            s2_cfg = cfg.model_copy(update={"decision_llm": DecisionLLMConfig()})
            entries.append((label, s2_cfg))
            s1_entries.append((f"{label} (결정 LLM)", cfg.decision_llm))
        else:
            s1_entries.append((label, cfg.decision_llm))

    grouped: Dict[Tuple[Any, ...], Tuple[AgentConfig, List[str]]] = {}
    for user, cfg in entries:
        grouped.setdefault(connection_signature(cfg), (cfg, []))[1].append(user)

    targets: List[ModelTarget] = []
    for signature, (cfg, users) in grouped.items():
        targets.append(ModelTarget(
            id=connection_id(cfg),
            model=cfg.model, api_base=cfg.api_base, api_key=cfg.api_key, api_version=cfg.api_version,
            provider=cfg.provider, extra_headers=signature[5], extra_body=signature[6],
            users=tuple(users), is_live=cfg.is_live,
        ))

    s1_grouped: Dict[Tuple[Any, ...], Tuple[DecisionLLMConfig, List[str]]] = {}
    for user, dcfg in s1_entries:
        s1_grouped.setdefault(decision_connection_signature(dcfg), (dcfg, []))[1].append(user)

    for _sig, (dcfg, users) in s1_grouped.items():
        targets.append(ModelTarget(
            id=connection_id(dcfg),
            model=dcfg.label,
            api_base=dcfg.effective_api_base,
            api_key=dcfg.effective_api_key,
            api_version=None,
            provider=dcfg.backend,
            extra_headers=(),
            extra_body="{}",
            users=tuple(users),
            is_live=dcfg.is_live,
            decision_cfg=dcfg,
        ))
    return targets


# ---------------------------------------------------------------- 단일 연결 점검


def probe_kwargs(target: ModelTarget, timeout_seconds: float = PROBE_TIMEOUT_SECONDS) -> Dict[str, Any]:
    """점검 요청 파라미터를 구성합니다. 실제 호출(`LLMCaller.build_completion_kwargs`)과 동일한 연결 정보를 사용하되 최소 비용으로 요청합니다.

    온도(temperature)와 추론 옵션은 제외합니다. 모델마다 허용 파라미터가 달라 연결 자체와 무관한 사유로 거부될 수 있기 때문입니다.
    """
    kwargs: Dict[str, Any] = {
        "model": target.model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": PROBE_MAX_TOKENS,
        "timeout": timeout_seconds,
        "num_retries": 0,
        "drop_params": True,
    }
    api_key = (target.api_key or "").strip()
    if not api_key and target.api_base:
        api_key = LOCAL_API_KEY_PLACEHOLDER
    if api_key:
        kwargs["api_key"] = api_key
    if target.api_base:
        kwargs["api_base"] = target.api_base
    if target.api_version:
        kwargs["api_version"] = target.api_version
    if target.provider:
        kwargs["custom_llm_provider"] = target.provider
    if target.extra_headers:
        kwargs["extra_headers"] = dict(target.extra_headers)
    extra_body = json.loads(target.extra_body)
    if extra_body:
        kwargs["extra_body"] = extra_body
    return kwargs


def safe_detail(exc: BaseException, target: ModelTarget) -> str:
    """관리자에게 표시할 오류 원문을 정제합니다. 키와 민감 헤더 값을 마스킹하고 길이를 제한합니다."""
    text = " ".join(str(exc).split()) or type(exc).__name__
    key = (target.api_key or "").strip()
    if key:
        text = text.replace(key, "[키 가림]")
    for _name, value in target.extra_headers:
        if len(value) >= 8:
            text = text.replace(value, "[헤더 가림]")
    text = _KEY_LIKE.sub("[키 가림]", text)
    return text if len(text) <= _DETAIL_LIMIT else text[:_DETAIL_LIMIT].rstrip() + " …"


async def probe(
    target: ModelTarget, *,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
    gate_wait_seconds: float = GATE_WAIT_SECONDS,
    wall: Callable[[], float] = time.time,
) -> ModelStatus:
    """단일 연결의 응답 여부를 점검합니다. 예외를 발생시키지 않고 `ModelStatus`로 반환합니다."""
    if not target.is_live:
        return ModelStatus(target.id, NOT_CONFIGURED, checked_at=wall())

    gate = get_llm_gate()
    try:
        await asyncio.wait_for(gate.acquire(GATE_HOLDER), gate_wait_seconds)
    except asyncio.TimeoutError:
        return ModelStatus(target.id, BUSY, checked_at=wall())

    started = time.monotonic()
    try:
        if target.decision_cfg is not None:
            await asyncio.wait_for(
                DecisionCaller().probe(target.decision_cfg, timeout_seconds),
                timeout_seconds + 2.0,
            )
        else:
            await asyncio.wait_for(
                llm_module.litellm.acompletion(**probe_kwargs(target, timeout_seconds)),
                timeout_seconds + 2.0,
            )
    except Exception as exc:  # noqa: BLE001 - 모든 실패를 행별 상태값으로 변환합니다
        state = classify(exc)
        logger.info("Model status probe failed for %s (%s): %s", target.model, state, type(exc).__name__)
        return ModelStatus(target.id, state, detail=safe_detail(exc, target), checked_at=wall())
    finally:
        gate.release(GATE_HOLDER)
    return ModelStatus(
        target.id, OK, latency_ms=int(round((time.monotonic() - started) * 1000)), checked_at=wall(),
    )


# ---------------------------------------------------------------- 상태 보드


class ModelStatusBoard:
    """프로세스 전체가 공유하는 연결 상태 보드. 점검은 한 번에 하나만 실행됩니다."""

    def __init__(
        self, *,
        prober: Callable[[ModelTarget], Any] = probe,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._prober = prober
        self._clock = clock
        self._results: Dict[str, ModelStatus] = {}
        self._result_times: Dict[str, float] = {}
        self._checking: Set[str] = set()
        self._task: Optional["asyncio.Task[None]"] = None
        self._finished_at: Optional[float] = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, config: Optional[RootConfig] = None, *, force: bool = False) -> bool:
        """상태 점검을 시작하며, 새 점검을 시작한 경우 True를 반환합니다.

        이미 점검이 실행 중이면 진행 중인 작업을 공유하고, 유효 캐시 기간 내 결과가 있으면 재사용합니다.
        `force=True`(`다시 확인`)이더라도 `MIN_INTERVAL_SECONDS` 이내에는 재요청하지 않습니다. 단, 설정 변경으로
        이전에 점검한 적 없는 새 연결이 추가된 경우에는 경과 시간과 관계없이 즉시 점검합니다.
        """
        if self.running:
            return False
        targets = collect_targets(config)
        if self._finished_at is not None and all(t.id in self._results for t in targets):
            age = self._clock() - self._finished_at
            if age < (MIN_INTERVAL_SECONDS if force else CACHE_SECONDS):
                return False
        self._checking = {t.id for t in targets if t.is_live}
        self._task = asyncio.create_task(self._run(targets))
        return True

    async def wait(self) -> None:
        if self._task is not None:
            await asyncio.shield(self._task)

    async def _run(self, targets: Sequence[ModelTarget]) -> None:
        async def one(target: ModelTarget) -> None:
            try:
                result = await self._prober(target)
            except Exception as exc:  # noqa: BLE001 - 개별 연결 오류가 나머지 점검을 중단시키지 않도록 격리
                logger.warning("Model status probe crashed for %s: %r", target.model, exc)
                result = ModelStatus(target.id, ERROR, detail=safe_detail(exc, target))
            finally:
                self._checking.discard(target.id)
            self._results[target.id] = result
            self._result_times[target.id] = self._clock()
            if result.state == OK:
                # 정상 응답이 확인되었으므로 전역 기본 모델로의 폴백 우회 상태를 해제합니다.
                if llm_fallback.get_fallback_breaker().close(target.id):
                    logger.info("Model %s answers again; fallback for it is over", target.model)

        try:
            if get_llm_gate().limit > 0:
                # 동시성 상한이 설정된 경우 점검 요청끼리 슬롯을 경합하지 않도록 순차 실행합니다.
                for target in targets:
                    await one(target)
            else:
                await asyncio.gather(*(one(target) for target in targets))
        finally:
            # 설정에서 제거된 연결의 이전 점검 결과는 정리합니다.
            keep = {t.id for t in targets}
            self._results = {k: v for k, v in self._results.items() if k in keep}
            self._result_times = {k: v for k, v in self._result_times.items() if k in keep}
            self._checking.clear()
            self._finished_at = self._clock()

    def rows(self, config: Optional[RootConfig] = None) -> List[ModelRow]:
        """현재 설정의 각 연결에 대한 상태 행 목록을 반환합니다. 점검 중인 연결은 이전 결과가 있어도 '확인 중'으로 표시합니다."""

        now = self._clock()
        rows: List[ModelRow] = []
        for target in collect_targets(config):
            skip = llm_fallback.skip_remaining(target.id, config)
            if target.id in self._checking:
                rows.append(ModelRow(target, CHECKING, skip_seconds=skip))
                continue
            result = self._results.get(target.id)
            if result is None:
                rows.append(ModelRow(target, UNKNOWN if target.is_live else NOT_CONFIGURED, skip_seconds=skip))
                continue
            rows.append(ModelRow(
                target, result.state, result.latency_ms, result.detail,
                max(0.0, now - self._result_times.get(target.id, now)), skip,
            ))
        return rows


_board: Optional[ModelStatusBoard] = None


def get_model_status_board() -> ModelStatusBoard:
    global _board
    if _board is None:
        _board = ModelStatusBoard()
    return _board


# ---------------------------------------------------------------- 화면 표시용 직렬화


def _latency_text(latency_ms: Optional[int]) -> str:
    if latency_ms is None:
        return ""
    return f"{latency_ms}ms" if latency_ms < 1000 else f"{latency_ms / 1000:.1f}초"


def _age_text(age_seconds: Optional[float]) -> str:
    if age_seconds is None:
        return ""
    if age_seconds < 5:
        return "방금 확인"
    if age_seconds < 60:
        return f"{int(age_seconds)}초 전 확인"
    return f"{int(age_seconds // 60)}분 전 확인"


def describe_row(row: ModelRow, *, detail: bool) -> Dict[str, Any]:
    """상태 행을 UI 렌더링용 딕셔너리로 변환합니다. `detail=False`이면 엔드포인트 주소와 오류 원문을 제외합니다."""
    label, tone, hint = STATE_INFO.get(row.state, STATE_INFO[ERROR])
    view: Dict[str, Any] = {
        "id": row.target.id,
        "state": row.state,
        "label": label,
        "tone": tone,
        "hint": hint,
        "model": row.target.model,
        "users": list(row.target.users),
        "latency": _latency_text(row.latency_ms),
        "age": _age_text(row.age_seconds),
    }
    if row.skip_seconds is not None:
        view["fallback"] = (
            f"실제 호출에서 연결에 실패해 기본 모델이 대신 답하고 있습니다. "
            f"{max(1, int(round(row.skip_seconds)))}초 뒤 이 모델을 다시 확인합니다."
        )
    if detail:
        view["endpoint"] = row.target.endpoint
        view["has_key"] = bool((row.target.api_key or "").strip())
        view["error"] = row.detail
    return view


def summarize(rows: Sequence[ModelRow]) -> str:
    total = len(rows)
    if any(row.state == CHECKING for row in rows):
        done = sum(1 for row in rows if row.state not in (CHECKING, UNKNOWN))
        return f"확인 중 — {total}개 중 {done}개 끝남"
    good = sum(1 for row in rows if row.state == OK)
    return f"연결 {total}개 중 {good}개 응답"
