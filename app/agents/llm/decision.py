"""System 1 결정 LLM 호출기 (`app/agents/llm/decision.py`): Jev·Laya 및 호환 `/v1/systemone` 단일 패스 평가.

기존 에이전트의 발언·합성이 자기회귀 생성형 모델(System 2, LiteLLM)을 사용하는 것과 달리,
`decision_llm.enabled = true`로 활성화된 에이전트는 단일 포워드 패스(Single Forward Pass)로
`noul`(이진 확률)·`choice`(다지선다)·`score`(다단계 척도 점수) 질문 묶음을 동시에 판정합니다.

지원 백엔드:
- **Jev** (TypeSafe AI): 기본 `https://api.typesafe.ai/v1/systemone` HTTP 엔드포인트
- **Laya** (Convai Innovations): `api_base`(`LAYA_API_BASE`) 지정 시 HTTP 엔드포인트(`/v1/systemone` 또는 `/predict`),
  미지정 시 인프로세스 Python `laya.Router` 실행
- **사용자 정의 백엔드**: `/v1/systemone` 규약을 따르는 외부·사내 HTTP 엔드포인트 (ADR-062)

보안 및 계측:
- API 키는 `DecisionLLMConfig.effective_api_key`를 통해 `.env`(`JEV_API_KEY`, `LAYA_API_KEY`, `<접두어>_API_KEY`,
  `DECISION_API_KEY`)를 기본으로 참조하며, `conf.json`에 오버라이드가 지정된 경우 이를 우선 적용합니다.
- 모든 호출은 `get_llm_gate().slot()` 동시성 상한 제어와 `llm_usage` 토큰·호출 시간 계측을 거칩니다.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

import httpx

from app.agents.llm import usage as llm_usage
from app.agents.base import Agent
from app.agents.llm.gate import get_llm_gate
from app.agents.llm.types import LLMUnavailableError
from app.config import DecisionLLMConfig
from app.common.errors import ExternalServiceError

logger = logging.getLogger(__name__)

QuestionKind = Literal["noul", "choice", "score"]

# 결정 장부 미해결 쟁점 머리의 고정 번호 패턴 (`app.orchestration.memory.ledger_history.ISSUE_TAG`와 동일한 정규식).
# 순환 참조 방지를 위해 app.agents 계층에 독립적으로 정의합니다.
_ISSUE_TAG = re.compile(r"^\[I-(\d{1,5})\]\s*")

# 단일 패스 입력 텍스트 상한 (과도한 프롬프트로 인한 결정 모델 컨텍스트 초과 방지)
MAX_DECISION_STATE_CHARS = 32_000
# 서브 토론 판정이 한 번에 질의하는 최대 쟁점 수와 질문 내에 인용할 본문 앞부분 길이입니다. 전체 본문은 `state`에 포함됩니다.
MAX_SUB_DEBATE_ISSUES = 16
ISSUE_HEAD_CHARS = 120


def _issue_head(issue: str) -> str:
    """질문에서 개별 쟁점을 지칭하는 표기(`쟁점 [I-3] '본문 앞부분'`)를 생성합니다. 번호가 없으면 본문만 사용합니다."""
    text = issue.strip()
    tag = _ISSUE_TAG.match(text)
    body = text[tag.end():].strip() if tag else text
    clipped = body if len(body) <= ISSUE_HEAD_CHARS else body[:ISSUE_HEAD_CHARS]
    return f"issue [I-{tag.group(1)}] '{clipped}'" if tag else f"issue '{clipped}'"


def _noul(resp: "DecisionResponse", qid: str) -> float:
    """`noul` 응답의 확률값을 반환합니다. 응답이 없으면 0.0(개시하지 않음)을 반환합니다."""
    ans = resp.answers.get(qid)
    return ans.noul if (ans is not None and ans.noul is not None) else 0.0


class DecisionHTTPStatusError(ExternalServiceError):
    """HTTP 상태 코드를 보존하여 `app.agents.llm.connection.classify`가 실패 유형을 정확히 분류하도록 합니다."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code


@dataclass(frozen=True)
class DecisionQuestion:
    """`/v1/systemone`의 단일 질문 명세.

    `criteria`는 질문 유형에 따라 형식이 달라집니다.

    - `score`: 낮은 단계부터 순서대로 나열한 척도 이름 목록이며, 리스트 형태로 전송합니다.
    - `choice`: 선택지 식별자 목록이며, 응답의 `choice`와 `probabilities` 키가 이 이름으로 반환됩니다.
      Jev는 `choice`의 `criteria`를 `{이름: 설명}` 딕셔너리로만 허용하며 리스트를 전송하면 422 오류를 반환합니다.
      선택지 설명은 `choice_notes`에 같은 순서로 지정하며, 비워 두면 선택지 이름을 그대로 설명으로 사용합니다.
    """

    type: QuestionKind
    instructions: str
    criteria: Optional[Tuple[str, ...]] = None
    choice_notes: Optional[Tuple[str, ...]] = None

    def to_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type,
            "instructions": self.instructions,
        }
        if not self.criteria:
            return payload
        if self.type == "choice":
            notes = self.choice_notes or ()
            payload["criteria"] = {
                name: (notes[i] if i < len(notes) and notes[i] else name)
                for i, name in enumerate(self.criteria)
            }
        elif self.type == "score":
            payload["criteria"] = list(self.criteria)
        return payload


@dataclass(frozen=True)
class DecisionAnswer:
    """정규화된 단일 질문 판정 결과."""

    type: str
    noul: Optional[float] = None
    choice: Optional[str] = None
    score: Optional[float] = None
    legend: Tuple[str, ...] = ()
    probabilities: Dict[str, float] = field(default_factory=dict)
    confidence: Optional[float] = None


@dataclass(frozen=True)
class DecisionResponse:
    """`/v1/systemone` 또는 `laya.Router.predict`의 정규화된 응답."""

    model: str
    answers: Dict[str, DecisionAnswer]
    input_tokens: int = 0
    output_tokens: int = 0


def _decision_model_label(cfg: DecisionLLMConfig) -> str:
    """오류 안내에 표기할 결정 모델 식별자 (`Agent.display_model`과 동일한 `백엔드/모델` 형식)."""
    return cfg.label


def build_systemone_urls(api_base: str, backend: str) -> Tuple[str, Optional[str]]:
    """`api_base`로부터 기본 호출 URL(`/v1/systemone`)과 Laya 전용 폴백 URL(`/predict`)을 생성합니다."""
    base = api_base.strip().rstrip("/")
    if base.endswith("/systemone") or base.endswith("/predict"):
        return base, None
    if base.endswith("/v1"):
        primary = f"{base}/systemone"
        fallback = f"{base[:-3]}/predict" if backend == "laya" else None
        return primary, fallback
    primary = f"{base}/v1/systemone"
    fallback = f"{base}/predict" if backend == "laya" else None
    return primary, fallback


def _clamp_prob(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, num))


def _parse_answer(q_spec: Optional[DecisionQuestion], raw: Any) -> DecisionAnswer:
    """Jev·Laya의 다양한 응답 형식(딕셔너리·숫자·문자열·객체)을 `DecisionAnswer`로 정규화합니다."""
    expected_type = q_spec.type if q_spec is not None else "noul"
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if expected_type == "score":
            return DecisionAnswer(type="score", score=float(raw), legend=q_spec.criteria if q_spec and q_spec.criteria else ())
        return DecisionAnswer(type="noul", noul=_clamp_prob(raw))
    if isinstance(raw, str):
        return DecisionAnswer(type="choice", choice=raw)

    if not isinstance(raw, Mapping):
        # 객체 속성으로 내려오는 로컬 라우터 응답 지원
        raw_dict: Dict[str, Any] = {
            k: getattr(raw, k)
            for k in ("type", "noul", "probability", "choice", "score", "legend", "probabilities", "confidence")
            if hasattr(raw, k)
        }
    else:
        raw_dict = dict(raw)

    kind = str(raw_dict.get("type") or expected_type)
    probs_raw = raw_dict.get("probabilities")
    probs: Dict[str, float] = {}
    if isinstance(probs_raw, Mapping):
        for k, v in probs_raw.items():
            try:
                probs[str(k)] = float(v)
            except (TypeError, ValueError):
                continue

    conf_raw = raw_dict.get("confidence")
    confidence: Optional[float] = None
    if conf_raw is not None:
        try:
            confidence = _clamp_prob(conf_raw)
        except (TypeError, ValueError):
            confidence = None

    noul_val: Optional[float] = None
    if kind == "noul" or "noul" in raw_dict or "probability" in raw_dict:
        raw_p = raw_dict.get("noul", raw_dict.get("probability"))
        if raw_p is None and probs:
            raw_p = probs.get("yes", probs.get("true", probs.get("1")))
        noul_val = _clamp_prob(raw_p, default=0.0)

    choice_val: Optional[str] = None
    if raw_dict.get("choice") is not None:
        choice_val = str(raw_dict["choice"])
    elif kind == "choice" and probs:
        choice_val = max(probs.items(), key=lambda kv: kv[1])[0]

    score_val: Optional[float] = None
    if raw_dict.get("score") is not None:
        try:
            score_val = float(raw_dict["score"])
        except (TypeError, ValueError):
            score_val = None

    legend_raw = raw_dict.get("legend")
    if isinstance(legend_raw, (list, tuple)):
        legend = tuple(str(x) for x in legend_raw)
    elif q_spec and q_spec.criteria:
        legend = tuple(q_spec.criteria)
    else:
        legend = ()

    return DecisionAnswer(
        type=kind,
        noul=noul_val,
        choice=choice_val,
        score=score_val,
        legend=legend,
        probabilities=probs,
        confidence=confidence,
    )


def _normalize_response(
    raw: Any,
    default_model: str,
    questions: Mapping[str, DecisionQuestion],
) -> DecisionResponse:
    if not isinstance(raw, Mapping):
        raw = {
            k: getattr(raw, k)
            for k in ("model", "answers", "usage")
            if hasattr(raw, k)
        } or {"answers": raw}

    answers_raw = raw.get("answers")
    if not isinstance(answers_raw, Mapping):
        # 일부 Laya 로컬 버전은 최상위에 바로 `{qid: answer}` 딕셔너리를 반환합니다.
        if isinstance(raw, Mapping) and any(qid in raw for qid in questions):
            answers_raw = {qid: raw[qid] for qid in questions if qid in raw}
        else:
            answers_raw = {}

    answers: Dict[str, DecisionAnswer] = {}
    for qid, q_spec in questions.items():
        if qid in answers_raw:
            answers[qid] = _parse_answer(q_spec, answers_raw[qid])

    usage_raw = raw.get("usage")
    in_tok, out_tok = 0, 0
    if isinstance(usage_raw, Mapping):
        try:
            in_tok = max(0, int(usage_raw.get("input_tokens") or usage_raw.get("prompt_tokens") or 0))
        except (TypeError, ValueError):
            in_tok = 0
        try:
            out_tok = max(0, int(usage_raw.get("output_tokens") or usage_raw.get("completion_tokens") or 0))
        except (TypeError, ValueError):
            out_tok = 0

    model_name = str(raw.get("model") or default_model)
    return DecisionResponse(
        model=model_name,
        answers=answers,
        input_tokens=in_tok,
        output_tokens=out_tok,
    )


# 전문가 System 1 판정 발언의 머리줄 제목 (`evaluate_specialist_turn`). 기록에서 판정 발언을 알아보는 데도 씁니다.
SPECIALIST_REPORT_TITLE = "System 1 결정 모델 평가"
SYSTEM1_LEDGER_HEADER = (
    "[Session Decision Ledger — as of the end of the previous round]: the orchestrator's summary of "
    "decisions and open issues. Speeches after this block are newer; where they show an issue was "
    "resolved, the newer speech wins."
)


def is_system1_report(text: str) -> bool:
    """전문가 System 1 판정 발언인지. 기록의 발언은 `[발언자]:` 머리줄 다음 줄이 판정 제목입니다."""
    for line in (text or "").splitlines()[:3]:
        if line.startswith("### [") and SPECIALIST_REPORT_TITLE in line:
            return True
    return False


# 전문가 판정의 고정 문항 라벨 (`evaluate_specialist_turn`). 판정 메아리를 알아보는 데도 씁니다 (`is_verdict_echo`).
SPECIALIST_QUALITY_RUBRIC = (
    "치명적 결함·재설계 필요",
    "보완 필요·위험 존재",
    "대체로 타당·부분 개선",
    "우수·즉시 채택 가능",
)
# 선택지 키는 간결한 영문 식별자로 전송하고 화면에는 한국어 설명을 표시합니다. Jev 공식 예시와 동일한
# 방식이며, 응답의 `choice`·`probabilities`는 해당 영문 키로 반환됩니다.
SPECIALIST_ACTION_CHOICES: Dict[str, str] = {
    "approve": "승인 및 합의 진행",
    "revise": "구체적 보완 후 진행",
    "reexamine": "핵심 쟁점 재검토 필요",
    "alternative": "대안 설계 채택 권고",
}
SPECIALIST_VERDICT_BADGES = ("충족 (승인)", "미충족 (보완·재검토 필요)")

_VERDICT_LABELS = (
    *SPECIALIST_QUALITY_RUBRIC, *SPECIALIST_ACTION_CHOICES.values(), *SPECIALIST_VERDICT_BADGES,
    "충족 확률", "품질 척도",
)
# `1.43/3`, `2.00 / 3.0` — 판정 보고의 척도 점수 모양.
_VERDICT_SCORE = re.compile(r"(?<![\d.])\d\.\d{1,2}\s*/\s*3(?:\.0)?(?![\d.])")
# 판정 에이전트를 이름 없이 가리키는 말.
_JUDGE_REFERENCES = ("System 1", "판단 에이전트", "판정 에이전트", "판정 모델", "결정 모델")
_VERDICT_WORDS = re.compile(r"판정|판단|승인|점수|확률|권고|평가|척도|재검토")
_REPORT_NAME = re.compile(r"^### \[(.+?)\] " + re.escape(SPECIALIST_REPORT_TITLE))


def is_verdict_echo(line: str, judge_names: Sequence[str] = ()) -> bool:
    """System 1 판정을 옮겨 적은 줄인지: 판정 라벨·척도 점수가 있거나, 판정 에이전트를 가리키며 판정을 말하는 줄.

    판정 에이전트 이름(예: "신속 판단 도우미")과 그 뒤 괄호 속 역할 설명에 판정 낱말이 들어 있을 수 있어, 가리키는
    말을 지운 나머지에서 찾습니다.
    """
    if any(label in line for label in _VERDICT_LABELS) or _VERDICT_SCORE.search(line):
        return True
    rest, named = line, False
    for name in (n for n in judge_names if len(n) >= 2):
        rest, count = re.subn(re.escape(name) + r"\s*(?:\([^)]*\))?", " ", rest)
        named = named or count > 0
    for ref in _JUDGE_REFERENCES:
        if ref in rest:
            rest, named = rest.replace(ref, " "), True
    return named and bool(_VERDICT_WORDS.search(rest))


# `[시도·검증 이력]` 의 "남은 쟁점" 처럼 한 줄에 `; ` 로 이어 붙인 항목. 메아리 항목만 빼고 나머지는 남깁니다.
_JOINED_ITEMS = "; "


def drop_verdict_echo(text: str, judge_names: Sequence[str] = ()) -> str:
    """`is_verdict_echo` 인 줄을 뺀 글. `; ` 로 이어 붙인 줄은 메아리 항목만 뺍니다."""
    kept: List[str] = []
    for line in text.splitlines():
        if not is_verdict_echo(line, judge_names):
            kept.append(line)
            continue
        items = line.split(_JOINED_ITEMS)
        if len(items) > 1:
            rest = [item for item in items if not is_verdict_echo(item, judge_names)]
            if rest:
                kept.append(_JOINED_ITEMS.join(rest))
    return "\n".join(kept)


def _is_user_words(text: str) -> bool:
    return text.lstrip().startswith(("[User]", "[User Goal"))


def system1_view(
    messages: Sequence[Mapping[str, Any]], ledger: str, judge_name: str = "",
) -> List[Dict[str, Any]]:
    """System 1 전문가에게 보낼 기록: 이전 System 1 판정을 빼고, 장부는 목표 메시지 바로 뒤에 둡니다.

    System 2 발언자에게는 장부를 마지막 지시 앞에 둡니다 (`place_ledger_last`). 단일 패스 판정 모델은 입력의
    끝쪽을 "지금 상태"로 읽어, 라운드 끝에 쓴 장부가 그 뒤에 나온 발언(예: 구현 완료·테스트 통과)을 덮었습니다.
    이전 System 1 판정은 다음 판정의 근거가 아니라 닻이 되어 같은 값을 되풀이하게 했습니다. 2026-12-20 세션
    2fcc25cf 재현에서 둘을 바꾸자 같은 기록의 판정이 23% → 69% 로 실제 상태에 맞게 움직였습니다.

    판정 발언을 빼도 오케스트레이터가 장부·발언·`[시도·검증 이력]` 에 판정을 옮겨 적으면 같은 닻이 됩니다
    ("두 판단 에이전트 모두 1.43/3·52%", 빼자 40% → 52%). 그래서 유저 발언과 시스템 메시지를 뺀 모든 글에서
    판정을 옮겨 적은 줄(`is_verdict_echo`)도 뺍니다. 판정 에이전트 이름은 빼는 판정 발언과 `judge_name` 에서 얻습니다.
    """
    names = {judge_name} if judge_name else set()
    kept: List[Mapping[str, Any]] = []
    for m in messages:
        text = str(m.get("content") or "")
        if is_system1_report(text):
            names.update(match.group(1) for match in map(_REPORT_NAME.match, text.splitlines()[:3]) if match)
            continue
        kept.append(m)
    judges = sorted(names)
    out: List[Dict[str, Any]] = []
    for m in kept:
        m = dict(m)
        content = m.get("content")
        if m.get("role") != "system" and isinstance(content, str) and not _is_user_words(content):
            m["content"] = drop_verdict_echo(content, judges)
        out.append(m)
    ledger = drop_verdict_echo(ledger or "", judges).strip()
    if not ledger:
        return out
    block = {"role": "user", "content": f"{SYSTEM1_LEDGER_HEADER}\n{ledger}"}
    at = 1 if len(out) > 1 else 0
    return out[:at] + [block] + out[at:]


STATE_OMISSION_MARK = "...(older discussion omitted)..."
# 앞쪽 고정 블록(시스템·목표·계획·장부)이 넘을 수 없는 몫. 나머지는 이번 차례 지시와 최근 발언에 돌아갑니다.
STATE_HEAD_SHARE = 0.45


def _message_text(msg: Mapping[str, Any]) -> str:
    role = str(msg.get("role") or "user").upper()
    content = msg.get("content")
    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        chunks = [
            str(block.get("text") or "")
            for block in content
            if isinstance(block, Mapping) and block.get("type") == "text"
        ]
        text = "\n".join(c for c in chunks if c.strip()).strip()
    else:
        text = str(content or "").strip()
    return f"[{role}]\n{text}" if text else ""


def _compile_messages_to_state(messages: Sequence[Mapping[str, Any]], max_chars: int = MAX_DECISION_STATE_CHARS) -> str:
    """OpenAI 형식의 메시지 배열을 System 1 `state` 단일 텍스트로 직렬화합니다.

    넘치면 메시지 단위로 고릅니다: 앞의 시스템·목표 메시지와 그 뒤의 장부(합쳐 최대 `STATE_HEAD_SHARE`)와 마지막 메시지
    (장부·이번 차례 지시)는 반드시 싣고, 그 사이는 **최근 발언부터** 채웁니다. 예전에는 이어 붙인 글을
    앞 절반·뒤 절반으로 잘라, 오래된 발언 하나(도구 호출 마크업이 본문으로 샌 11.8k자 코드)가 앞 절반을
    다 차지하고 바로 앞 라운드의 발언들이 빠졌습니다 (2026-12-20, 세션 2fcc25cf). 판정은 지금 상태에 대한
    것이므로 최근 기록이 우선입니다.
    """
    parts = [p for p in (_message_text(m) for m in messages) if p]
    joined = "\n\n".join(parts)
    if len(joined) <= max_chars:
        return joined
    if len(parts) < 3:
        half = max_chars // 2
        return f"{joined[:half]}\n\n{STATE_OMISSION_MARK}\n\n{joined[-(max_chars - half - 40):]}"

    head_count = 2 if len(parts) > 3 else 1
    # `system1_view` 가 목표 뒤에 둔 장부도 머리에 넣어, 최근 발언으로 채우다 밀려나지 않게 합니다.
    if len(parts) > head_count + 2 and SYSTEM1_LEDGER_HEADER[:30] in parts[head_count]:
        head_count += 1
    head = "\n\n".join(parts[:head_count])
    head_cap = int(max_chars * STATE_HEAD_SHARE)
    if len(head) > head_cap:
        head = head[:head_cap] + "…"
    last = parts[-1]
    room = max_chars - len(head) - len(STATE_OMISSION_MARK) - 8
    if len(last) > room:
        # 마지막 메시지만으로 넘치면 그 끝(이번 차례 지시)을 남깁니다.
        return f"{head}\n\n{STATE_OMISSION_MARK}\n\n…{last[-(room - 1):]}"
    room -= len(last) + 2
    kept: List[str] = []
    for part in reversed(parts[head_count:-1]):
        if len(part) + 2 <= room:
            kept.append(part)
            room -= len(part) + 2
            continue
        if room > 400:
            kept.append("…" + part[-(room - 3):])
        break
    kept.reverse()
    omitted = len(kept) < len(parts) - head_count - 1 or (kept and kept[0].startswith("…"))
    middle = ([STATE_OMISSION_MARK] if omitted else []) + kept
    return "\n\n".join([head, *middle, last])


class DecisionCaller:
    """Jev 및 Laya System 1 결정 모델을 호출하고 MADO 오케스트레이션·전문가 판정을 수행합니다."""

    def __init__(self, http_transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self._http_transport = http_transport
        self._laya_routers: Dict[Tuple[str, str], Any] = {}

    async def evaluate(
        self,
        cfg: DecisionLLMConfig,
        state_text: str,
        questions: Mapping[str, DecisionQuestion],
        *,
        agent: Optional[Agent] = None,
        record_usage: bool = True,
    ) -> DecisionResponse:
        """단일 포워드 패스로 `questions` 전체를 평가합니다."""
        if not cfg.is_live:
            env_hint = (
                "JEV_API_KEY" if cfg.backend == "jev"
                else "LAYA_API_KEY / LAYA_API_BASE" if cfg.backend == "laya"
                else f"{cfg.env_prefix}_API_BASE / {cfg.env_prefix}_API_KEY"
            )
            reason = (
                f"결정 LLM({cfg.backend.upper()}) 연결 정보가 설정되어 있지 않습니다. "
                f".env의 {env_hint} 또는 conf.json의 decision_llm 설정을 확인하세요."
            )
            if agent is not None:
                raise LLMUnavailableError(agent, reason, model=_decision_model_label(cfg), endpoint=cfg.endpoint_label)
            raise RuntimeError(reason)

        try:
            async with get_llm_gate().slot():
                began = time.monotonic()
                try:
                    response = await self._evaluate_unthrottled(cfg, state_text, questions)
                finally:
                    if record_usage:
                        llm_usage.note_call(time.monotonic() - began)
        except LLMUnavailableError:
            raise
        except Exception as exc:
            if agent is not None:
                logger.error(
                    "Decision LLM call failed for %s (backend=%s, model=%s, endpoint=%s): %s",
                    agent.name, cfg.backend, cfg.effective_model, cfg.endpoint_label, exc,
                )
                raise LLMUnavailableError(
                    agent,
                    f"{type(exc).__name__}: {exc}",
                    model=_decision_model_label(cfg),
                    endpoint=cfg.endpoint_label,
                ) from exc
            raise

        if record_usage and (response.input_tokens or response.output_tokens):
            llm_usage.note_response({
                "usage": {
                    "prompt_tokens": response.input_tokens,
                    "completion_tokens": response.output_tokens,
                }
            })
        return response

    async def _evaluate_unthrottled(
        self,
        cfg: DecisionLLMConfig,
        state_text: str,
        questions: Mapping[str, DecisionQuestion],
    ) -> DecisionResponse:
        api_base = cfg.effective_api_base
        if cfg.backend == "laya" and not api_base:
            return await self._call_laya_local(cfg, state_text, questions)
        if not api_base:
            raise RuntimeError(f"결정 LLM({cfg.backend}) HTTP 엔드포인트 주소가 없습니다.")
        return await self._call_http(cfg, api_base, state_text, questions)

    async def _call_http(
        self,
        cfg: DecisionLLMConfig,
        api_base: str,
        state_text: str,
        questions: Mapping[str, DecisionQuestion],
    ) -> DecisionResponse:
        primary_url, fallback_url = build_systemone_urls(api_base, cfg.backend)
        model_name = cfg.effective_model
        payload = {
            "model": model_name,
            "state": state_text,
            "questions": {qid: q.to_payload() for qid, q in questions.items()},
        }
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        api_key = cfg.effective_api_key
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        async with httpx.AsyncClient(timeout=cfg.timeout, transport=self._http_transport) as client:
            resp = await client.post(primary_url, json=payload, headers=headers)
            if resp.status_code == 404 and fallback_url:
                resp = await client.post(fallback_url, json=payload, headers=headers)

        if resp.status_code >= 400:
            body = resp.text.strip()
            try:
                err_json = resp.json()
                if isinstance(err_json, Mapping):
                    err_obj = err_json.get("error") or err_json.get("detail") or err_json.get("message")
                    if isinstance(err_obj, Mapping):
                        body = str(err_obj.get("message") or body)
                    elif err_obj:
                        body = str(err_obj)
            except Exception:  # noqa: BLE001
                pass
            raise DecisionHTTPStatusError(resp.status_code, body or resp.reason_phrase)

        data = resp.json()
        return _normalize_response(data, model_name, questions)

    async def _call_laya_local(
        self,
        cfg: DecisionLLMConfig,
        state_text: str,
        questions: Mapping[str, DecisionQuestion],
    ) -> DecisionResponse:
        model_path = cfg.effective_model_path or ""
        model_name = cfg.effective_model
        cache_key = (model_path, model_name)
        payload_questions = {qid: q.to_payload() for qid, q in questions.items()}

        def _run_sync() -> Any:
            router = self._laya_routers.get(cache_key)
            if router is None:
                laya_mod = importlib.import_module("laya")
                router_cls = getattr(laya_mod, "Router", None)
                if router_cls is None:
                    raise RuntimeError("설치된 laya 패키지에서 Router 클래스를 찾지 못했습니다.")
                router = router_cls(model_path) if model_path else router_cls()
                self._laya_routers[cache_key] = router
            return router.predict(state_text, payload_questions)

        raw = await asyncio.to_thread(_run_sync)
        return _normalize_response(raw, model_name, questions)

    async def probe(self, cfg: DecisionLLMConfig, timeout_seconds: float = 15.0) -> None:
        """`model_status` 연결 확인용 초경량 단일 질문 호출."""
        probe_cfg = cfg.model_copy(update={"timeout": timeout_seconds})
        await self._evaluate_unthrottled(
            probe_cfg,
            "ping",
            {"ping": DecisionQuestion(type="noul", instructions="Respond ready?")},
        )

    # ------------------------------------------------------------ 오케스트레이터 제어면 판정

    async def evaluate_gate(
        self,
        orchestrator: Agent,
        state_text: str,
        question: str,
    ) -> Tuple[str, str]:
        """그래프 `gate` 노드의 예/아니오 분기를 단일 `noul` 패스로 판정합니다."""
        cfg = orchestrator.decision_llm
        q = DecisionQuestion(type="noul", instructions=question.strip())
        resp = await self.evaluate(cfg, state_text, {"gate": q}, agent=orchestrator)
        ans = resp.answers.get("gate")
        prob = ans.noul if (ans is not None and ans.noul is not None) else 0.0
        decision = "yes" if prob >= cfg.threshold else "no"
        conf_note = f", 신뢰도 {ans.confidence:.2f}" if (ans and ans.confidence is not None) else ""
        reason = (
            f"System 1({cfg.backend.upper()}/{resp.model}) 확률 판정 "
            f"p={prob:.2f} (기준 {cfg.threshold:.2f}{conf_note})"
        )
        return decision, reason

    async def select_speakers(
        self,
        orchestrator: Agent,
        state_text: str,
        candidates: Sequence[Agent],
        round_num: int,
        max_rounds: int,
    ) -> Tuple[List[Agent], str]:
        """`orchestrator_led` 전략에서 후보 전원의 발언 적합도를 한 번의 패스로 평가해 지명합니다."""
        if not candidates:
            return [], ""
        cfg = orchestrator.decision_llm
        questions: Dict[str, DecisionQuestion] = {
            cand.key: DecisionQuestion(
                type="noul",
                instructions=(
                    f"To move the Round {round_num}/{max_rounds} discussion forward, should the specialist "
                    f"'{cand.name}' ({cand.role}) speak this round?"
                ),
            )
            for cand in candidates
        }
        resp = await self.evaluate(cfg, state_text, questions, agent=orchestrator)

        scored: List[Tuple[float, int, Agent]] = []
        for idx, cand in enumerate(candidates):
            ans = resp.answers.get(cand.key)
            prob = ans.noul if (ans is not None and ans.noul is not None) else 0.0
            scored.append((prob, idx, cand))

        passing = [item for item in scored if item[0] >= cfg.threshold]
        if passing:
            passing.sort(key=lambda item: (-item[0], item[1]))
            picked = [item[2] for item in passing]
        else:
            # 아무도 임계치를 넘지 못하면 가장 확률이 높은 후보 1명을 지명해 라운드 공전을 막습니다.
            best = max(scored, key=lambda item: (item[0], -item[1]))
            picked = [best[2]]

        score_map = {cand.key: prob for prob, _idx, cand in scored}
        picked_desc = ", ".join(f"{a.name}({score_map[a.key]:.2f})" for a in picked)
        reason = (
            f"System 1({cfg.backend.upper()}/{resp.model}) 발언 적합도 판정: "
            f"{picked_desc} (기준 {cfg.threshold:.2f})"
        )
        return picked, reason

    async def evaluate_sub_debate(
        self,
        orchestrator: Agent,
        state_text: str,
        issues: Sequence[str],
        candidates: Sequence[Agent],
    ) -> Optional[Tuple[List[Agent], str, str, Optional[int]]]:
        """라운드 경계에서 서브 토론 개시 여부와 대상 쟁점 및 참여 전문가 두 명을 2단계로 판정합니다.

        1단계에서는 각 쟁점에 대해 "두 전문가가 서로 다른 안을 고수하고 있는가"를 질의합니다. 임계치를 넘는 쟁점이 없으면
        서브 토론을 열지 않습니다(단일 호출로 종료). 2단계에서는 충돌 확률이 가장 높은 쟁점 하나를 지정하여 "본 토론의 다음
        차례에서 해소될 가능성이 높은가"와 각 후보에 대해 "해당 쟁점에서 대립하는 안을 제시한 당사자인가"를 질의합니다. 본 토론에서
        해소될 확률이 임계치 이상이면 열지 않고, 그 미만이면 당사자 확률이 가장 높은 두 전문가를 선정합니다. 임계치는 다른 판정과
        동일하게 `decision_llm.threshold`를 사용합니다.

        과거에는 단일 패스에서 "충돌에서 비롯되어 지금 열어야 하는가"라는 복합 질문 하나와, 대상 쟁점을 명시하지 않은 당사자 질문을
        함께 보냈습니다. 실제 기록된 라운드 경계 8건을 Jev로 재평가한 결과 복합 질문은 상태와 무관하게 0.24~0.37에 머물러 한 번도
        열리지 않았던 반면, 쟁점별 질문은 동일 상태 내에서도 0.10~0.86으로 뚜렷이 구분되었습니다(ADR-034, 2026-11-11).

        반환값은 `(선정된 두 전문가, 쟁점 본문, 선정 사유, 쟁점 번호)` 튜플입니다. 장부의 미해결 쟁점은 `[I-3] 내용` 형태이므로(ADR-051),
        선정된 항목에서 식별 태그를 분리하여 번호와 순수 본문 텍스트를 각각 반환합니다.
        """
        if len(candidates) < 2 or not issues:
            return None
        cfg = orchestrator.decision_llm
        # 장부 뒤쪽 항목이 최근 쟁점이므로, 단일 호출의 질문 수를 제한하기 위해 상한 초과 시 최근 쟁점만 질의합니다.
        asked = list(issues)[-MAX_SUB_DEBATE_ISSUES:]
        conflicts = {
            f"conflict_{i}": DecisionQuestion(
                type="noul",
                instructions=(
                    f"On {_issue_head(issue)}, have two specialists put forward different proposals, each holding "
                    "to their own? The answer is no if they agree on the direction and only conditions or details "
                    "remain, if only one person proposed something, or if the issue is waiting for the user or an "
                    "outside team to confirm."
                ),
            )
            for i, issue in enumerate(asked)
        }
        first = await self.evaluate(cfg, state_text, conflicts, agent=orchestrator)
        scored_issues = [(_noul(first, f"conflict_{i}"), -i) for i in range(len(asked))]
        conflict_prob, neg_idx = max(scored_issues)
        chosen_issue = asked[-neg_idx]
        if conflict_prob < cfg.threshold:
            logger.info(f"No sub-debate: the highest issue conflict p={conflict_prob:.2f} is below {cfg.threshold:.2f}")
            return None

        head = _issue_head(chosen_issue)
        follow_up: Dict[str, DecisionQuestion] = {
            "settles": DecisionQuestion(
                type="noul",
                instructions=f"Is {head} likely to be resolved in the main debate's next speeches, without a separate sub-debate?",
            ),
        }
        for cand in candidates:
            follow_up[f"party_{cand.key}"] = DecisionQuestion(
                type="noul",
                instructions=f"On {head}, did the specialist '{cand.name}' ({cand.role}) propose or back one of the competing proposals?",
            )
        second = await self.evaluate(cfg, state_text, follow_up, agent=orchestrator)
        settles_prob = _noul(second, "settles")
        if settles_prob >= cfg.threshold:
            logger.info(f"No sub-debate: the main debate is likely to settle the issue (p={settles_prob:.2f})")
            return None

        scored_cands = sorted(
            ((_noul(second, f"party_{cand.key}"), idx, cand) for idx, cand in enumerate(candidates)),
            key=lambda item: (-item[0], item[1]),
        )
        pair = [scored_cands[0][2], scored_cands[1][2]]
        tag = _ISSUE_TAG.match(chosen_issue.strip())
        issue_no = int(tag.group(1)) if tag else None
        issue_text = chosen_issue.strip()[tag.end():].strip() if tag else chosen_issue.strip()
        label = f"I-{issue_no} " if issue_no else ""
        reason = (
            f"System 1({cfg.backend.upper()}/{second.model}) 서브 토론 판정: 쟁점 {label}의견 충돌 p={conflict_prob:.2f} · "
            f"본 토론에서 풀림 p={settles_prob:.2f} (기준 {cfg.threshold:.2f}) · "
            f"당사자 {pair[0].name}({scored_cands[0][0]:.2f}), {pair[1].name}({scored_cands[1][0]:.2f})"
        )
        return pair, issue_text, reason, issue_no

    # ------------------------------------------------------------ 전문가 System 1 발언 평가

    async def evaluate_specialist_turn(
        self,
        agent: Agent,
        formatted_messages: Sequence[Mapping[str, Any]],
        *,
        on_chunk: Optional[Callable[[str], Any]] = None,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """`decision_llm.enabled`가 활성화된 전문가 에이전트의 단일 패스 구조화 판정 발언을 생성합니다."""
        cfg = agent.decision_llm
        state_text = _compile_messages_to_state(formatted_messages)
        role_context = f"{agent.name} ({agent.role})"

        quality_rubric = SPECIALIST_QUALITY_RUBRIC
        action_choices = SPECIALIST_ACTION_CHOICES
        questions: Dict[str, DecisionQuestion] = {
            "approval": DecisionQuestion(
                type="noul",
                instructions=(
                    f"{role_context} 관점에서 현재 제안·설계·구현안이 사용자의 요구사항과 "
                    f"전문 품질 기준을 충족합니까?"
                ),
            ),
            "quality": DecisionQuestion(
                type="score",
                instructions=f"{role_context} 기준에서 현재 논의된 안의 완성도와 안전성을 평가하세요.",
                criteria=quality_rubric,
            ),
            "action": DecisionQuestion(
                type="choice",
                instructions=f"{role_context} 관점에서 다음 단계에 권고할 조치를 선택하세요.",
                criteria=tuple(action_choices),
                choice_notes=tuple(action_choices.values()),
            ),
        }

        resp = await self.evaluate(cfg, state_text, questions, agent=agent)
        app_ans = resp.answers.get("approval")
        qual_ans = resp.answers.get("quality")
        act_ans = resp.answers.get("action")

        prob = app_ans.noul if (app_ans and app_ans.noul is not None) else 0.0
        passed = prob >= cfg.threshold
        verdict_badge = SPECIALIST_VERDICT_BADGES[0] if passed else SPECIALIST_VERDICT_BADGES[1]

        max_idx = len(quality_rubric) - 1
        raw_score = qual_ans.score if (qual_ans and qual_ans.score is not None) else (prob * max_idx)
        clamped_idx = max(0, min(max_idx, int(round(raw_score))))
        quality_label = quality_rubric[clamped_idx]

        recommended = (
            action_choices.get(act_ans.choice, act_ans.choice)
            if (act_ans and act_ans.choice)
            else action_choices["approve" if passed else "revise"]
        )
        conf_parts: List[str] = []
        if qual_ans and qual_ans.confidence is not None:
            conf_parts.append(f"척도 신뢰도 {qual_ans.confidence:.2f}")
        if act_ans and act_ans.confidence is not None:
            conf_parts.append(f"선택 신뢰도 {act_ans.confidence:.2f}")
        conf_suffix = f" ({' · '.join(conf_parts)})" if conf_parts else ""

        lines = [
            f"### [{agent.name}] {SPECIALIST_REPORT_TITLE} (`{cfg.backend.upper()} · {resp.model}`)",
            "",
            f"- **타당성 판정**: **{verdict_badge}** — 충족 확률 `{prob:.1%}` (임계 기준 `{cfg.threshold:.0%}`)",
            f"- **품질 척도 점수**: **{raw_score:.2f} / {max_idx:.1f}** — *{quality_label}*{conf_suffix}",
            f"- **권고 조치**: **{recommended}**",
        ]
        if act_ans and act_ans.probabilities:
            dist = ", ".join(
                f"{action_choices.get(key, key)} {p:.0%}"
                for key, p in sorted(act_ans.probabilities.items(), key=lambda kv: -kv[1])
            )
            lines.append(f"- **선택지 확률 분포**: {dist}")

        lines.extend([
            "",
            "## 요지",
            (
                f"{agent.name}({agent.role})의 System 1(`{cfg.backend}/{resp.model}`) 단일 패스 판정 결과: "
                f"**{verdict_badge}** (충족 확률 {prob:.1%}, 척도 {raw_score:.2f}/{max_idx}: {quality_label}), "
                f"권고 조치는 **{recommended}**입니다."
            ),
        ])
        report = "\n".join(lines)

        if on_chunk is not None:
            if inspect.iscoroutinefunction(on_chunk):
                await on_chunk(report)
            else:
                on_chunk(report)
        return report, []

    async def evaluate_completion_criteria(
        self,
        agent: Agent,
        formatted_messages: Sequence[Mapping[str, Any]],
        criteria: Sequence[Tuple[str, str]],
        *,
        has_exec_tools: bool = True,
    ) -> Dict[str, Any]:
        """`until_verified` 모드에서 System 1 진단자가 AC별 충족 여부와 전체 완료 확률을 단일 패스로 평가합니다.

        실행 도구가 있는 세션과 비실행(문서·설계) 세션에 맞춰 `overall_complete` 질의 문구를 분기합니다.
        """
        cfg = agent.decision_llm
        state_text = _compile_messages_to_state(formatted_messages)
        if has_exec_tools:
            overall_q = (
                "Based on the concrete files written and test/execution outputs observed in the latest round "
                "and the cumulative criteria status, have ALL requirements of the user's request been fully "
                "completed and verified with no remaining test failures or execution blocks?"
            )
            item_tail = "completely satisfied and verified by concrete execution/file evidence?"
        else:
            overall_q = (
                "Based on the latest proposal, specification, and cumulative criteria status, have ALL "
                "requirements of the user's request been completely addressed with no missing items?"
            )
            item_tail = "completely satisfied by the latest specification/proposal?"

        questions: Dict[str, DecisionQuestion] = {
            "overall_complete": DecisionQuestion(type="noul", instructions=overall_q),
        }
        asked_ids: List[str] = []
        for cid, desc in list(criteria)[:12]:
            asked_ids.append(cid)
            questions[cid] = DecisionQuestion(
                type="noul",
                instructions=f"Is acceptance criterion [{cid}] ({desc[:200]}) {item_tail}",
            )

        resp = await self.evaluate(cfg, state_text, questions, agent=agent)
        overall_prob = round(_noul(resp, "overall_complete"), 4)
        per_ac: Dict[str, float] = {cid: round(_noul(resp, cid), 4) for cid in asked_ids}
        passed_ac = [cid for cid, prob in per_ac.items() if prob >= cfg.threshold]
        failed_ac = [cid for cid, prob in per_ac.items() if prob < cfg.threshold]
        min_ac_prob = min(per_ac.values()) if per_ac else None
        passed = overall_prob >= cfg.threshold and (min_ac_prob is None or min_ac_prob >= cfg.threshold)
        return {
            "agent_key": agent.key,
            "agent_name": agent.name,
            "passed": passed,
            "threshold": cfg.threshold,
            "overall_prob": overall_prob,
            "min_ac_prob": min_ac_prob,
            "per_ac": per_ac,
            "passed_ac": passed_ac,
            "failed_ac": failed_ac,
            "model": f"{cfg.backend}/{resp.model}",
        }
