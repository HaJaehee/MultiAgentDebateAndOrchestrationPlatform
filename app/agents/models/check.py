"""모델 적합성 점검 (ADR-054) — 단일 연결에 가벼운 요청 몇 건을 보내 해당 모델이 MADO에서 어느 기능까지 지원하는지 확인합니다.

`model_status`는 "현재 응답하는가"만 확인합니다. 폐쇄망에 새 모델을 반입한 뒤에는 그다음 동작이 관건입니다.
도구 호출이 `tool_calls`로 오는지 본문 텍스트로 새는지, 추론이 본문과 분리되어 오는지, 출력 한도에서 잘렸을 때
잘림 여부를 알려 주는지, 서버의 컨텍스트 창이 설정보다 작은지 등은 지금까지 실제 토론이 실패한 뒤에야
알 수 있었습니다(`wiki/agents/llm-integration.md` §2.1 · §2.6 · §2.7 · §5.2). 이 모듈에서는 모델 반입 당일 이를 사전에 점검합니다.

## 원칙

- **결정적 검사만 수행합니다.** 판정에 LLM을 쓰지 않으며, 응답 구조(필드·마커·종료 사유)와 정해 둔 키워드만 확인합니다.
  모델 품질은 여기서 평가하지 않습니다(품질 평가는 Bench의 역할입니다).
- **MADO가 실제로 보내는 형식 그대로 테스트합니다.** 마무리 호출의 `tool_choice="none"`, 지연 로딩 목록(`catalog_tool`) 등의
  요청은 실제 런타임 코드가 생성하는 형식을 그대로 사용합니다. 점검을 통과한 항목은 실제 토론에서도 동작해야 의미가 있기 때문입니다.
- **제안만 제공합니다.** 점검 결과에 따라 런타임 동작이 자동으로 바뀌지 않습니다. 권장 설정은 안내 문구와 `Suggestion`으로 제시하며,
  conf.json 수정은 사용자가 직접 결정합니다. 설정 키가 연결된 권고는 화면의 `적용` 버튼으로 한 번에 반영할 수 있으나
  (`apply_suggestion`, ADR-056), 이 역시 사용자가 눌러야 실행되며 서버 PC에서만 허용됩니다.
- **부하.** 생성형 연결 하나당 짧은 응답 요청 8건과 `/models` 조회 1건, 결정 LLM은 요청 1건만 보냅니다.
  서버 전체의 동시 요청 상한(`app.llm_concurrency`)을 준수하며 순차적으로 전송하고, 재시도는 하지 않습니다.
- **기록에는 크기와 상태만 남깁니다.** 오류 원문은 API 키를 마스킹한 한두 줄(`safe_detail`)만 기록하고, 모델이 생성한 본문은 저장하지 않습니다.

결과는 `data/modelcheck/<연결 id>.json`에 저장되며, 모델 연결 상태 화면과 `python -m app.services.modelcheck`가 함께 읽습니다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

import httpx

from app.agents.llm.connection import connection_id
from app.agents.models import check_probes, check_wire
# 바깥(MADOWarGame 사전 점검, `services/modelcheck`)이 이 모듈로 쓰는 표면입니다 (`tests/test_public_surface.py`).
from app.agents.models.check_profile import (  # noqa: F401 - 공개 표면
    FAIL,
    INFO,
    OK,
    SKIP,
    WARN,
    SYSTEM1,
    SYSTEM2,
    AgentUse,
    CheckResult,
    ModelProfile,
    format_profile,
    summarize,
)
from app.agents.models.check_wire import CHECK_TIMEOUT_SECONDS  # noqa: F401 - 공개 표면
from app.agents.models.status import ModelTarget, collect_targets, safe_detail
from app.config import RootConfig, get_config
from app.common.names import ORCHESTRATOR_KEY

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- 연결 하나 점검


def uses_of(target: ModelTarget, config: Optional[RootConfig] = None) -> List[AgentUse]:
    """이 연결을 사용하는 활성화된 에이전트 목록을 반환합니다. 결정 LLM을 별도로 쓰는 전문가는 생성형 연결의 사용자에 포함하지 않습니다."""
    config = config or get_config()
    uses: List[AgentUse] = []
    for key, cfg in config.agents.items():
        if not cfg.enabled:
            continue
        on_system1 = cfg.decision_llm.enabled and key != ORCHESTRATOR_KEY
        if target.decision_cfg is not None:
            if not cfg.decision_llm.enabled or connection_id(cfg.decision_llm) != target.id:
                continue
        else:
            if on_system1:
                continue
            system2 = cfg.model_copy(update={"decision_llm": type(cfg.decision_llm)()}) if cfg.decision_llm.enabled else cfg
            if connection_id(system2) != target.id:
                continue
        uses.append(AgentUse(
            key=key, name=cfg.name or key, max_context_window=cfg.max_context_window,
            max_tokens=cfg.max_tokens, takes_images="image" in cfg.allowed_modalities,
        ))
    return uses


async def check_target(
    target: ModelTarget,
    config: Optional[RootConfig] = None,
    *,
    timeout_seconds: float = CHECK_TIMEOUT_SECONDS,
    http_transport: Optional[httpx.AsyncBaseTransport] = None,
    wall: Callable[[], float] = time.time,
) -> ModelProfile:
    """단일 연결을 점검합니다. 예외를 전파하지 않고 결과 객체로 반환합니다."""
    kind = SYSTEM1 if target.decision_cfg is not None else SYSTEM2

    def profile(results: Sequence[CheckResult]) -> ModelProfile:
        return ModelProfile(
            target_id=target.id, model=target.model, kind=kind, users=target.users,
            results=tuple(results), checked_at=wall(), endpoint=target.endpoint,
        )

    if not target.is_live:
        return profile([CheckResult("answer", "기본 응답", SKIP, "연결 정보가 없어 점검하지 않았습니다.")])
    if kind == SYSTEM1:
        return profile(await check_probes.check_system1(target, timeout_seconds, http_transport))

    uses = uses_of(target, config)
    asker = check_wire.Asker(target, timeout_seconds)
    try:
        first = await asker.ask([{"role": "user", "content": "17 + 25는 얼마입니까? 숫자만 답하세요."}])
    except Exception as exc:  # noqa: BLE001 - 첫 요청이 실패하면 후속 점검을 진행할 수 없습니다
        logger.info("Model check could not reach %s: %s", target.model, type(exc).__name__)
        return profile([CheckResult(
            "answer", "기본 응답", FAIL,
            f"요청이 실패했습니다({check_wire.state_label(exc)}). 먼저 연결 설정을 확인하세요 — 나머지 점검은 건너뛰었습니다.",
            detail=safe_detail(exc, target),
        )])

    results: List[CheckResult] = list(check_probes.judge_answer(first))
    steps: List[Callable[[], Awaitable[CheckResult]]] = [
        lambda: check_probes.check_stream(asker),
        lambda: check_probes.check_length(asker),
        lambda: check_probes.check_roles(asker),
    ]
    for step in steps:
        results.append(await _guarded(step, target))

    assistant_turn: Optional[Dict[str, Any]] = None
    try:
        tools_result, assistant_turn = await check_probes.check_tools(asker)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        tools_result = _crashed(exc, target)
    results.append(tools_result)
    if assistant_turn is not None:
        turn = assistant_turn
        results.append(await _guarded(lambda: check_probes.check_tool_result(asker, turn), target))
    else:
        results.append(CheckResult("tool_result", "도구 결과 뒤 마무리", SKIP,
                                   "모델이 유효한 도구 호출을 생성하지 않아 확인하지 않았습니다."))
    if tools_result.outcome != FAIL:
        results.append(await _guarded(lambda: check_probes.check_catalog(asker), target))
    else:
        results.append(CheckResult("catalog", "도구 목록에서 불러오기", SKIP, "도구 호출이 실패해 확인하지 않았습니다."))
    results.append(await _guarded(lambda: check_probes.check_image(asker, uses), target))
    results.append(await _guarded(lambda: check_probes.check_window(target, uses, http_transport), target))
    logger.info("Model check for %s: %d requests, worst=%s", target.model, asker.requests, profile(results).worst)
    return profile(results)


async def _guarded(step: Callable[[], Awaitable[CheckResult]], target: ModelTarget) -> CheckResult:
    """개별 점검 항목에서 오류가 나더라도 나머지 점검은 계속 진행합니다."""
    try:
        return await step()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return _crashed(exc, target)


def _crashed(exc: BaseException, target: ModelTarget) -> CheckResult:
    logger.warning("Model check step crashed for %s: %r", target.model, exc)
    return CheckResult("error", "점검 오류", SKIP, f"점검 중 오류가 발생했습니다({type(exc).__name__}).",
                       detail=safe_detail(exc, target))


def targets_for_agents(keys: Sequence[str], config: Optional[RootConfig] = None) -> List[ModelTarget]:
    """지정한 에이전트 키들이 사용하는 연결 목록을 반환합니다. 알 수 없는 키는 `KeyError`를 발생시킵니다."""
    config = config or get_config()
    targets = collect_targets(config)
    picked: List[ModelTarget] = []
    for key in keys:
        cfg = config.agents.get(key)
        if cfg is None:
            raise KeyError(key)
        for target in targets:
            if any(use.key == key for use in uses_of(target, config)) and target not in picked:
                picked.append(target)
    return picked


# ---------------------------------------------------------------- 저장


def modelcheck_dir() -> Path:
    from app.common.paths import DATA_DIR

    return DATA_DIR / "modelcheck"


def save_profile(profile: ModelProfile) -> Optional[Path]:
    """점검 결과를 파일로 저장합니다. 저장에 실패하더라도 점검 결과는 그대로 반환합니다."""
    try:
        folder = modelcheck_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{profile.target_id}.json"
        path.write_text(json.dumps(profile.to_dict(detail=True), ensure_ascii=False, indent=2), encoding="utf-8")
        return path
    except OSError as exc:
        logger.warning("Could not save the model check of %s: %s", profile.model, exc)
        return None


def load_profile(target_id: str) -> Optional[ModelProfile]:
    try:
        data = json.loads((modelcheck_dir() / f"{target_id}.json").read_text(encoding="utf-8"))
        return ModelProfile.from_dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ---------------------------------------------------------------- 결과 보드 (화면)


class ModelCheckBoard:
    """프로세스 전체가 공유하는 점검 결과 보드입니다. 한 번에 하나의 연결만 점검합니다."""

    def __init__(self, *, checker: Callable[..., Awaitable[ModelProfile]] = check_target) -> None:
        self._checker = checker
        self._profiles: Dict[str, ModelProfile] = {}
        self._task: Optional["asyncio.Task[None]"] = None
        self._running_id: Optional[str] = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def running_id(self) -> Optional[str]:
        return self._running_id if self.running else None

    def start(self, target_id: str, config: Optional[RootConfig] = None) -> bool:
        """해당 연결의 점검을 시작합니다. 다른 점검이 실행 중이거나 알 수 없는 연결이면 False를 반환합니다."""
        if self.running:
            return False
        target = next((t for t in collect_targets(config) if t.id == target_id), None)
        if target is None or not target.is_live:
            return False
        self._running_id = target_id
        self._task = asyncio.create_task(self._run(target, config))
        return True

    async def wait(self) -> None:
        if self._task is not None:
            await asyncio.shield(self._task)

    async def _run(self, target: ModelTarget, config: Optional[RootConfig]) -> None:
        try:
            profile = await self._checker(target, config)
            self._profiles[target.id] = profile
            save_profile(profile)
        except Exception as exc:  # noqa: BLE001 - 점검 중 예외가 발생해도 화면은 정상 유지되어야 합니다
            logger.warning("Model check crashed for %s: %r", target.model, exc)
        finally:
            self._running_id = None

    def profile(self, target_id: str) -> Optional[ModelProfile]:
        """마지막 점검 결과를 반환합니다. 현재 프로세스에서 실행한 이력이 없으면 파일에서 불러옵니다."""
        if target_id not in self._profiles:
            loaded = load_profile(target_id)
            if loaded is None:
                return None
            self._profiles[target_id] = loaded
        return self._profiles[target_id]


_board: Optional[ModelCheckBoard] = None


def get_model_check_board() -> ModelCheckBoard:
    global _board
    if _board is None:
        _board = ModelCheckBoard()
    return _board
