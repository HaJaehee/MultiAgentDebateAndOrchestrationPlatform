"""모델 적합성 점검(ADR-054)의 결과 모양: 등급, 권장 설정 키, 결과·프로필 데이터, 요약과 콘솔 출력."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Tuple


# 점검 결과 등급
OK = "ok"          # 기대한 대로 동작합니다
INFO = "info"      # 참고 사항 — 수정할 내용은 없습니다
WARN = "warn"      # 일부 기능이 다르게 동작합니다. 설정을 살펴보세요
FAIL = "fail"      # 이 연결로는 해당 기능이 동작하지 않습니다
SKIP = "skip"      # 확인하지 못했습니다

OUTCOME_LABELS: Dict[str, str] = {OK: "통과", INFO: "참고", WARN: "주의", FAIL: "실패", SKIP: "건너뜀"}
# 연결 상태 화면과 동일한 톤 이름 (`app/ui/components/model_status.py`).
OUTCOME_TONES: Dict[str, str] = {OK: "good", INFO: "idle", WARN: "warn", FAIL: "bad", SKIP: "idle"}

SYSTEM2 = "system2"
SYSTEM1 = "system1"

# 권장 설정 키(`Suggestion.setting`). 화면의 '적용' 버튼이 이 키로 conf.json의 해당 항목을 찾습니다.
SET_MAX_CONTEXT_WINDOW = "max_context_window"
SET_MAX_TOKENS = "max_tokens"
SET_TOOL_LOADING = "tool_loading.enabled"
SET_DROP_IMAGE = "allowed_modalities.image"

RECOMMENDED_REASONING_MAX_TOKENS = 8192


@dataclass(frozen=True)
class Suggestion:
    """권장 설정 항목. `setting`이 비어 있으면 conf.json으로 바꿀 수 없는 항목(서버 측 설정)입니다."""

    text: str
    setting: str = ""
    value: Any = None


@dataclass(frozen=True)
class CheckResult:
    key: str
    title: str
    outcome: str
    summary: str
    suggestions: Tuple[Suggestion, ...] = ()
    # 소유자(서버 측 관리자)에게만 표시하는 오류 원문 요약(키는 마스킹됨).
    detail: str = ""


@dataclass(frozen=True)
class AgentUse:
    """이 연결을 사용하는 에이전트 정보와 판정에 필요한 해당 에이전트 설정."""

    key: str
    name: str
    max_context_window: int
    max_tokens: int
    takes_images: bool


@dataclass(frozen=True)
class ModelProfile:
    """단일 연결의 적합성 점검 결과."""

    target_id: str
    model: str
    kind: str
    users: Tuple[str, ...]
    results: Tuple[CheckResult, ...]
    checked_at: float = 0.0
    endpoint: str = ""

    def count(self, outcome: str) -> int:
        return sum(1 for result in self.results if result.outcome == outcome)

    @property
    def worst(self) -> str:
        for outcome in (FAIL, WARN, INFO, OK):
            if self.count(outcome):
                return outcome
        return SKIP

    def suggestions(self) -> List[Suggestion]:
        return [s for result in self.results for s in result.suggestions]

    def to_dict(self, *, detail: bool = True) -> Dict[str, Any]:
        """저장 및 화면 표시용 딕셔너리입니다. `detail`이 False면 엔드포인트 주소와 오류 원문을 포함하지 않습니다."""
        data: Dict[str, Any] = {
            "target_id": self.target_id, "model": self.model, "kind": self.kind, "users": list(self.users),
            "checked_at": self.checked_at, "worst": self.worst, "summary": summarize(self),
            "results": [
                {
                    "key": r.key, "title": r.title, "outcome": r.outcome, "label": OUTCOME_LABELS[r.outcome],
                    "tone": OUTCOME_TONES[r.outcome], "summary": r.summary,
                    "suggestions": [
                        {"text": s.text, "setting": s.setting, "value": s.value} for s in r.suggestions
                    ],
                    **({"detail": r.detail} if detail and r.detail else {}),
                }
                for r in self.results
            ],
        }
        if detail:
            data["endpoint"] = self.endpoint
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ModelProfile":
        return cls(
            target_id=str(data["target_id"]), model=str(data.get("model") or ""),
            kind=str(data.get("kind") or SYSTEM2), users=tuple(data.get("users") or ()),
            checked_at=float(data.get("checked_at") or 0.0), endpoint=str(data.get("endpoint") or ""),
            results=tuple(
                CheckResult(
                    key=str(r["key"]), title=str(r.get("title") or r["key"]), outcome=str(r.get("outcome") or SKIP),
                    summary=str(r.get("summary") or ""), detail=str(r.get("detail") or ""),
                    suggestions=tuple(
                        Suggestion(text=str(s.get("text") or ""), setting=str(s.get("setting") or ""), value=s.get("value"))
                        for s in r.get("suggestions") or ()
                    ),
                )
                for r in data.get("results") or ()
            ),
        )


def summarize(profile: ModelProfile) -> str:
    parts = [f"{OUTCOME_LABELS[o]} {profile.count(o)}" for o in (OK, INFO, WARN, FAIL, SKIP) if profile.count(o)]
    return " · ".join(parts) or "결과 없음"


# ---------------------------------------------------------------- 텍스트 내보내기

_MARKS: Dict[str, str] = {OK: "[통과]", INFO: "[참고]", WARN: "[주의]", FAIL: "[실패]", SKIP: "[건너뜀]"}


def format_profile(profile: ModelProfile, *, detail: bool = True) -> str:
    """콘솔 출력용 문자열을 생성합니다."""
    lines = [
        f"■ {profile.model}  ({'결정 LLM' if profile.kind == SYSTEM1 else '생성형'})",
        f"  쓰는 곳: {' · '.join(profile.users) or '-'}",
    ]
    if detail and profile.endpoint:
        lines.append(f"  주소: {profile.endpoint}")
    lines.append(f"  결과: {summarize(profile)}")
    for result in profile.results:
        lines.append(f"  {_MARKS[result.outcome]} {result.title} — {result.summary}")
        if detail and result.detail:
            lines.append(f"      원문: {result.detail}")
        for suggestion in result.suggestions:
            lines.append(f"      → {suggestion.text}")
    return "\n".join(lines)
