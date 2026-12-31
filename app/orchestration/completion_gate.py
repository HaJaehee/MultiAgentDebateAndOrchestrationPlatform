"""진단 완료 모드(`until_verified`) 순수 판정·완료 기준·회로 차단 계층.

고정 라운드 수 대신 진단 에이전트(`diagnostician`)가 유저 요청의 완료 기준(Acceptance Criteria) 충족을
검증할 때까지 토론·수정·재설계 루프를 지속하기 위한 순수 함수 모음입니다. LLM이나 DB를 직접 호출하지 않습니다.

확정 정책:
- **1-A (실행/비실행 이중 정책)**: 진단자에게 실행 도구가 있으면 실행 증거 통과를 필수 강제하고,
  실행 도구가 아예 없는 세션(순수 문서·설계 검토)에서는 구조화 판정(`VERDICT: COMPLETE` 또는 System 1 AC 통과)으로
  완료를 인정합니다.
- **2-A (정체 회로 차단)**: 재설계 에스컬레이션이 `max_redesigns`(기본 2회)에 도달한 뒤에도 정체가 해소되지 않으면
  자동 중단하고 미해결 원인을 담아 최종 합성으로 진행합니다.
- **3-A (진단자 필수)**: 로스터에 `diagnostician` 스탠스 에이전트가 1명 이상 있어야 활성화할 수 있습니다.
- **S2 + S1 AND 결합**: System 2(도구 실행) 진단자와 System 1(Jev/Laya, 도구 없음) 진단자가 함께 참여하면
  **양쪽 모두 통과(AND)**해야 완료로 인정합니다.
- **폐쇄망 토큰 중심 가드**: 화폐 비용 조회 없이 토큰 예산(`token_budget`)과 안전 상한 라운드(`safety_max_rounds`)만 사용합니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.agents.llm.decision import is_system1_report
from app.agents.llm.reasoning import strip_reasoning_trace
from app.orchestration import diagnostic_loop, turns
from app.orchestration.record_fields import field_of

ROUND_MODE_FIXED = "fixed"
ROUND_MODE_UNTIL_VERIFIED = "until_verified"
ROUND_MODES = (ROUND_MODE_FIXED, ROUND_MODE_UNTIL_VERIFIED)

DEFAULT_SAFETY_MAX_ROUNDS = 10
MIN_SAFETY_MAX_ROUNDS = 3
MAX_SAFETY_MAX_ROUNDS = 30
DEFAULT_MAX_REDESIGNS = 2

AC_HEADING = "## 완료 기준 (Acceptance Criteria)"
VERDICT_HEADING = "## 완료 판정"
AC_LEDGER_SECTION = "완료 기준 상태"
AC_PIN_HEADING = "[고정 완료 기준 (Acceptance Criteria)]"

# `- [AC-1] ...`, `1. **[AC-1]**: ...`, `* AC-1 - ...` 등 생성형 모델의 변형 표기를 모두 수용합니다.
_AC_ITEM_RE = re.compile(
    r"^\s*(?:[-*•]|\d+[.)])\s*(?:\*\*)?\[?(AC-\d+)\]?(?:\*\*)?\s*[:\-—.]?\s*(.+)$",
    re.MULTILINE | re.IGNORECASE,
)
_VERDICT_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*\*)?VERDICT(?:\*\*)?\s*[:=]\s*(?:\*\*)?(COMPLETE|CONTINUE)(?:\*\*)?\b",
    re.MULTILINE | re.IGNORECASE,
)
_CRIT_RE = re.compile(
    r"^\s*(?:[-*•]|\d+[.)])\s*(?:\*\*)?\[?(AC-\d+)\]?(?:\*\*)?\s*[:\-—]?\s*(?:\*\*)?(PASS|FAIL)(?:\*\*)?\b(?:\s*[-—:]\s*(.+))?$",
    re.MULTILINE | re.IGNORECASE,
)
_NEXT_FOCUS_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*\*)?NEXT_FOCUS(?:\*\*)?\s*[:=]\s*(.+)$",
    re.MULTILINE | re.IGNORECASE,
)

# `system_one_judge` 등이 남기는 완료 판정 메타데이터 키
S1_COMPLETION_META_KEY = "s1_completion"


def resolve_round_mode(value: Any) -> str:
    """저장값·요청값을 유효한 `round_mode`로 정규화합니다. 알 수 없는 값은 `fixed`."""
    raw = str(value or "").strip().lower()
    return raw if raw in ROUND_MODES else ROUND_MODE_FIXED


def clamp_safety_max_rounds(value: Any) -> int:
    """`until_verified` 모드의 안전 상한 라운드를 허용 범위(`3..30`) 안으로 맞춥니다."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SAFETY_MAX_ROUNDS
    return max(MIN_SAFETY_MAX_ROUNDS, min(MAX_SAFETY_MAX_ROUNDS, parsed))


def supports_until_verified(strategy: Any) -> bool:
    """라운드 기반 오케스트레이터 전략만 `until_verified` 모드를 지원합니다."""
    if strategy is None:
        return False
    return bool(
        getattr(strategy, "uses_orchestrator", False)
        and not getattr(strategy, "fixed_rounds", None)
        and not getattr(strategy, "uses_graph_file", False)
        and not getattr(strategy, "draws_graph", False)
    )


def has_diagnostician(agents: Sequence[Any]) -> bool:
    """활성 참여자 중 `diagnostician` 스탠스 전문가(오케스트레이터 제외)가 1명 이상 있는지."""
    return any(
        getattr(a, "key", "") != "orchestrator"
        and getattr(a, "debate_stance", "") == diagnostic_loop.DIAGNOSTICIAN_STANCE
        for a in agents or ()
    )


# ---------------------------------------------------------------------------
# 1. 고정 완료 기준 (Acceptance Criteria) 추출 및 프롬프트 지침
# ---------------------------------------------------------------------------


def extract_acceptance_criteria(text: str) -> List[Tuple[str, str]]:
    """최초 계획 본문에서 `[AC-1] .. [AC-N]` 완료 기준을 결정적으로 추출합니다 (ID 중복 제거)."""
    cleaned = strip_reasoning_trace(text or "")
    seen: set[str] = set()
    out: List[Tuple[str, str]] = []
    for match in _AC_ITEM_RE.finditer(cleaned):
        cid = match.group(1).upper()
        desc = match.group(2).strip()
        if cid in seen or not desc:
            continue
        seen.add(cid)
        out.append((cid, desc))
    return out


def first_plan_criteria(messages: Sequence[Any], start: int = 0) -> List[Tuple[str, str]]:
    """이번 턴의 **최초 성공 계획**에서 고정 완료 기준을 복원합니다.

    정체 재설계(`_redesign_plan`)로 후속 계획이 `plan_index`를 대체하더라도, 원래 유저 요청에서
    도출된 완료 기준은 유실되지 않고 그대로 승계됩니다. 계획 수정 요청(ADR-028)으로 승인 전에
    다시 쓴 계획이 있다면 승인 직전(토론 개시 전)의 마지막 유효 계획을 우선합니다.
    """
    pre_debate: Optional[List[Tuple[str, str]]] = None
    first_any: Optional[List[Tuple[str, str]]] = None
    for msg in messages[start:]:
        if turns.kind_of(msg) != turns.KIND_PLAN or field_of(msg, "msg_type") == "error":
            continue
        found = extract_acceptance_criteria(str(field_of(msg, "content") or ""))
        if not found:
            continue
        if first_any is None:
            first_any = found
        if int(field_of(msg, "round_number") or 0) == 0:
            pre_debate = found
    return pre_debate or first_any or []


def format_ac_list(criteria: Sequence[Tuple[str, str]]) -> str:
    if not criteria:
        return "(명시된 AC 항목 없음 — 원래 사용자 요청을 기준으로 판정)"
    return "\n".join(f"- [{cid}] {desc}" for cid, desc in criteria)


def build_ac_pin(criteria: Sequence[Tuple[str, str]]) -> str:
    """컨텍스트 요약·재설계와 무관하게 목표 메시지에 고정되는 완료 기준 블록."""
    if not criteria:
        return ""
    return (
        f"{AC_PIN_HEADING} 이 턴은 아래 완료 기준이 모두 검증될 때까지 진행됩니다. "
        f"새로운 요구사항을 임의로 추가하지 말고 이 기준을 기준으로 구현·검증하세요.\n"
        f"{format_ac_list(criteria)}"
    )


def planning_ac_instruction() -> str:
    """`until_verified` 모드 계획 수립 시 오케스트레이터에게 덧붙이는 지침."""
    return (
        f"Because this turn runs in diagnostic completion mode, include a dedicated `{AC_HEADING}` section "
        "with 3 to 6 concrete, verifiable criteria formatted as `- [AC-1] ...`, `- [AC-2] ...`. "
        "Keep every item strictly scoped to the user's request so the diagnostician can judge completion "
        "without moving the goalposts."
    )


def ledger_ac_instruction(criteria: Sequence[Tuple[str, str]]) -> str:
    """장부 갱신 시 `## 완료 기준 상태` 누적 추적을 지시하는 보강 문구 (장기 라운드 Jev 감쇠 방지)."""
    if not criteria:
        return ""
    return (
        f"\n\n[완료 기준 누적 추적] 이 턴은 진단 완료 모드로 동작합니다. 기존 5개 섹션에 더해 "
        f"`## {AC_LEDGER_SECTION}` 섹션을 유지하고, 아래 고정 완료 기준 각각에 대해 현재까지 확인된 "
        f"누적 상태(`PASS (Round N 근거)` 또는 `FAIL (남은 결함)`)를 한 줄씩 유지하세요. "
        f"앞선 라운드에서 이미 검증 통과한 기준은 회귀가 없는 한 통과 근거와 함께 보존하세요:\n"
        f"{format_ac_list(criteria)}"
    )


def diagnostician_verdict_instruction(
    criteria: Sequence[Tuple[str, str]],
    *,
    has_exec_tools: bool,
) -> str:
    """`until_verified` 모드에서 System 2 진단자 발언 지침 말미에 붙이는 완료 판정 지침."""
    if has_exec_tools:
        exec_note = (
            "반드시 실행 도구(샌드박스·테스트 등)로 전체 검증을 직접 실행한 결과를 근거로 판정하세요. "
            "부분 코드 조각 주입이나 정적 읽기만으로 완료를 선언하지 말고, "
            "모든 기준이 충족되었다고 볼 때는 마지막에 전체 테스트/검증을 한 번 더 실행해 회귀가 없음을 확인하세요."
        )
    else:
        exec_note = (
            "이 세션에는 실행 도구가 없으므로, 제출된 산출물·설계 내용을 아래 고정 완료 기준과 1:1로 대조해 판정하세요."
        )
    ac_template = (
        "\n".join(f"- [{cid}] PASS 또는 FAIL — 근거" for cid, _ in criteria)
        if criteria
        else "- [AC-1] PASS 또는 FAIL — 근거"
    )
    return (
        f"[진단 완료 판정 필수] {exec_note}\n"
        f"새로운 개선 아이디어로 골대를 옮기지 말고, 오직 아래 고정 완료 기준 충족 여부만 판정하세요:\n"
        f"{format_ac_list(criteria)}\n\n"
        f"발언 맨 끝에 반드시 아래 형식을 정확히 포함하세요:\n"
        f"{VERDICT_HEADING}\n"
        f"VERDICT: COMPLETE 또는 CONTINUE\n"
        f"CRITERIA:\n"
        f"{ac_template}\n"
        f"NEXT_FOCUS: (CONTINUE일 때만 다음 라운드에 해결할 핵심 1~2줄)"
    )


# ---------------------------------------------------------------------------
# 2. 구조화 판정 파싱 및 이중 검증 게이트 (S2 · S1 · AND 결합)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompletionVerdict:
    """System 2 진단자 발언에서 추출한 구조화 완료 판정."""

    verdict: str  # "COMPLETE" | "CONTINUE" | "MISSING"
    passed: Tuple[str, ...] = ()
    failed: Tuple[str, ...] = ()
    next_focus: str = ""


def parse_completion_verdict(content: str) -> CompletionVerdict:
    """진단자 발언에서 `## 완료 판정` 섹션의 `VERDICT`·`CRITERIA`·`NEXT_FOCUS`를 파싱합니다."""
    cleaned = strip_reasoning_trace(content or "")
    # 본문 앞쪽 요약과 중복 집계되지 않도록 `## 완료 판정` 헤더가 있으면 그 이후만 파싱합니다.
    tail = cleaned[cleaned.rfind(VERDICT_HEADING):] if VERDICT_HEADING in cleaned else cleaned
    vm = _VERDICT_RE.search(tail)
    passed: List[str] = []
    failed: List[str] = []
    for match in _CRIT_RE.finditer(tail):
        cid, status = match.group(1).upper(), match.group(2).upper()
        if status == "PASS":
            if cid not in passed and cid not in failed:
                passed.append(cid)
        else:
            if cid in passed:
                passed.remove(cid)
            if cid not in failed:
                failed.append(cid)
    nf = _NEXT_FOCUS_RE.search(tail)
    next_focus = nf.group(1).strip() if nf else ""
    verdict = vm.group(1).upper() if vm else "MISSING"
    return CompletionVerdict(
        verdict=verdict,
        passed=tuple(passed),
        failed=tuple(failed),
        next_focus=next_focus,
    )


@dataclass(frozen=True)
class System1CompletionResult:
    """System 1(Jev/Laya, 도구 없음) 진단자의 AC별 완료 평가 결과."""

    agent_key: str
    agent_name: str
    passed: bool
    threshold: float
    overall_prob: float
    min_ac_prob: Optional[float]
    per_ac: Dict[str, float] = field(default_factory=dict)
    passed_ac: Tuple[str, ...] = ()
    failed_ac: Tuple[str, ...] = ()
    model: str = ""

    def as_meta(self) -> Dict[str, Any]:
        return {
            "agent_key": self.agent_key,
            "agent_name": self.agent_name,
            "passed": self.passed,
            "threshold": self.threshold,
            "overall_prob": self.overall_prob,
            "min_ac_prob": self.min_ac_prob,
            "per_ac": dict(self.per_ac),
            "passed_ac": list(self.passed_ac),
            "failed_ac": list(self.failed_ac),
            "model": self.model,
        }

    @classmethod
    def from_meta(cls, meta: Mapping[str, Any]) -> Optional["System1CompletionResult"]:
        if not isinstance(meta, Mapping) or "passed" not in meta:
            return None
        return cls(
            agent_key=str(meta.get("agent_key") or ""),
            agent_name=str(meta.get("agent_name") or ""),
            passed=bool(meta.get("passed")),
            threshold=float(meta.get("threshold") or 0.5),
            overall_prob=float(meta.get("overall_prob") or 0.0),
            min_ac_prob=(float(meta["min_ac_prob"]) if meta.get("min_ac_prob") is not None else None),
            per_ac={str(k): float(v) for k, v in (meta.get("per_ac") or {}).items()},
            passed_ac=tuple(str(x) for x in meta.get("passed_ac") or ()),
            failed_ac=tuple(str(x) for x in meta.get("failed_ac") or ()),
            model=str(meta.get("model") or ""),
        )


@dataclass(frozen=True)
class RoundCompletionEvaluation:
    """한 라운드 종료 시점의 최종 완료 판정 (S2 · S1 · 실행 증거 통합)."""

    round_number: int
    completed: bool
    verdict: str  # "COMPLETE" | "CONTINUE" | "MISSING"
    overridden: bool = False
    override_reason: str = ""
    passed_ac: Tuple[str, ...] = ()
    failed_ac: Tuple[str, ...] = ()
    next_focus: str = ""
    s2_count: int = 0
    s1_count: int = 0
    ac_failure_signature: str = ""
    detail: str = ""

    def as_event_fields(self) -> Dict[str, Any]:
        return {
            "round": self.round_number,
            "completed": self.completed,
            "verdict": self.verdict,
            "overridden": self.overridden,
            "override_reason": self.override_reason,
            "passed": len(self.passed_ac),
            "failed": len(self.failed_ac),
            "passed_ac": list(self.passed_ac),
            "failed_ac": list(self.failed_ac),
            "next_focus": self.next_focus,
            "s2_count": self.s2_count,
            "s1_count": self.s1_count,
            "detail": self.detail,
        }


def _dedupe(items: Iterable[str]) -> Tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _is_round_speech(msg: Any, round_num: int) -> bool:
    return (
        int(field_of(msg, "round_number") or 0) == round_num
        and field_of(msg, "msg_type") != "error"
        and turns.in_main_record(msg)
        and turns.kind_of(msg) == turns.KIND_SPEECH
    )


def _is_diag_speech(msg: Any, stances_by_key: Mapping[str, str]) -> bool:
    key = str(field_of(msg, "sender_key") or "")
    meta = field_of(msg, "turn_meta")
    if isinstance(meta, Mapping) and meta.get("stance") == diagnostic_loop.DIAGNOSTICIAN_STANCE:
        return True
    return stances_by_key.get(key) == diagnostic_loop.DIAGNOSTICIAN_STANCE


def _restore_s1_meta(msg: Any) -> Optional[System1CompletionResult]:
    meta = field_of(msg, "turn_meta")
    if isinstance(meta, Mapping) and S1_COMPLETION_META_KEY in meta:
        return System1CompletionResult.from_meta(meta[S1_COMPLETION_META_KEY])
    return None


def _collect_round_inputs(
    turn_messages: Sequence[Any],
    round_num: int,
    stances_by_key: Mapping[str, str],
    s1_results: Sequence[System1CompletionResult],
) -> Tuple[List[Any], List[System1CompletionResult], List[diagnostic_loop.ExecutionObservation]]:
    s2_msgs: List[Any] = []
    impl_failures: List[diagnostic_loop.ExecutionObservation] = []
    stored_s1: List[System1CompletionResult] = list(s1_results)

    for msg in turn_messages:
        if not _is_round_speech(msg, round_num):
            continue
        if _is_diag_speech(msg, stances_by_key):
            if not is_system1_report(str(field_of(msg, "content") or "")):
                s2_msgs.append(msg)
            elif not s1_results:
                restored = _restore_s1_meta(msg)
                if restored is not None:
                    stored_s1.append(restored)
        else:
            exec_calls = diagnostic_loop.executed_verification_calls(field_of(msg, "tool_calls") or [])
            obs = [diagnostic_loop.parse_execution_call(c) for c in exec_calls]
            if obs and obs[-1].failed:
                impl_failures.append(obs[-1])
    return s2_msgs, stored_s1, impl_failures


def _evaluate_one_s2(
    msg: Any, exec_keys: set[str],
) -> Tuple[bool, CompletionVerdict, bool, str, str]:
    """`(통과, 파싱 판정, 보류 여부, 보류 사유, 요약)`."""
    key = str(field_of(msg, "sender_key") or "")
    name = str(field_of(msg, "sender_name") or key)
    parsed = parse_completion_verdict(str(field_of(msg, "content") or ""))
    exec_calls = diagnostic_loop.executed_verification_calls(field_of(msg, "tool_calls") or [])
    failed_obs = [o for o in (diagnostic_loop.parse_execution_call(c) for c in exec_calls) if o.failed]
    needs_exec = key in exec_keys

    if parsed.verdict != "COMPLETE":
        return False, parsed, False, "", f"{name}: {parsed.verdict}"
    if parsed.failed:
        reason = f"{name}이 COMPLETE를 선언했으나 FAIL 기준({', '.join(parsed.failed)})이 남아 있습니다."
        return False, parsed, True, reason, f"{name}: 보류(FAIL 잔존)"
    if needs_exec and not exec_calls:
        return False, parsed, True, f"{name}이 실행 검증 없이 COMPLETE를 선언했습니다.", f"{name}: 보류(실행 미수행)"
    if needs_exec and failed_obs:
        reason = f"{name}의 실행 검증에서 실패가 관찰되었습니다: {failed_obs[-1].summary}"
        return False, parsed, True, reason, f"{name}: 보류(실행 실패)"
    suffix = f" (실행 {len(exec_calls)}건 통과)" if needs_exec else " (비실행 검증)"
    return True, parsed, False, "", f"{name}: COMPLETE{suffix}"


def _evaluate_one_s1(
    res: System1CompletionResult,
    *,
    has_s2: bool,
    has_exec_keys: bool,
    impl_failures: Sequence[diagnostic_loop.ExecutionObservation],
) -> Tuple[bool, bool, str, str]:
    """`(통과, 보류 여부, 보류 사유, 요약)`."""
    min_txt = f"{res.min_ac_prob:.2f}" if res.min_ac_prob is not None else "n/a"
    if not res.passed:
        summary = f"{res.agent_name}(S1): 미충족 (overall={res.overall_prob:.2f}, min_ac={min_txt}, 기준={res.threshold:.2f})"
        return False, False, "", summary
    if not has_s2 and has_exec_keys and impl_failures:
        reason = f"{res.agent_name}(S1)가 통과로 판정했으나 구현자 마지막 실행이 실패했습니다: {impl_failures[-1].summary}"
        return False, True, reason, f"{res.agent_name}(S1): 보류(구현 실행 실패)"
    return True, False, "", f"{res.agent_name}(S1): 통과 (overall={res.overall_prob:.2f}, min_ac={min_txt})"


def _ac_failure_sig(completed: bool, failed_unique: Tuple[str, ...], s2_verdicts: Sequence[str], has_s1: bool) -> str:
    if completed:
        return ""
    if failed_unique:
        return "ac_fail:" + ",".join(sorted(failed_unique))
    if s2_verdicts and all(v == "MISSING" for v in s2_verdicts) and not has_s1:
        return "ac_fail:missing_verdict"
    return ""


def _overall_verdict_label(completed: bool, s2_verdicts: Sequence[str], has_s1: bool) -> str:
    if completed:
        return "COMPLETE"
    if has_s1 or any(v in ("COMPLETE", "CONTINUE") for v in s2_verdicts):
        return "CONTINUE"
    return "MISSING"


def _s1_blocked_s2(s2_flags: Sequence[bool], s1_flags: Sequence[bool]) -> bool:
    return bool(s2_flags) and all(s2_flags) and bool(s1_flags) and not all(s1_flags)


def evaluate_round_completion(
    turn_messages: Sequence[Any],
    *,
    round_num: int,
    stances_by_key: Mapping[str, str],
    exec_capable_keys: Sequence[str] = (),
    s1_results: Sequence[System1CompletionResult] = (),
    expected_ac_ids: Sequence[str] = (),
) -> RoundCompletionEvaluation:
    """라운드 `round_num`의 모든 진단자(S2·S1) 판정과 실행 증거를 종합해 완료 여부를 결정합니다."""
    exec_keys = set(exec_capable_keys)
    s2_msgs, stored_s1, impl_failures = _collect_round_inputs(
        turn_messages, round_num, stances_by_key, s1_results,
    )
    if not s2_msgs and not stored_s1:
        return RoundCompletionEvaluation(
            round_number=round_num, completed=False, verdict="MISSING",
            detail="이번 라운드에 정상 발언한 진단 에이전트가 없습니다.",
        )

    passed_all: List[str] = []
    failed_all: List[str] = []
    next_focus = ""
    override_reasons: List[str] = []
    detail_parts: List[str] = []
    s2_flags: List[bool] = []
    s2_verdicts: List[str] = []

    for msg in s2_msgs:
        ok, parsed, ov, ov_reason, summary = _evaluate_one_s2(msg, exec_keys)
        s2_flags.append(ok)
        s2_verdicts.append(parsed.verdict)
        passed_all.extend(parsed.passed)
        failed_all.extend(parsed.failed)
        next_focus = next_focus or parsed.next_focus
        if ov and ov_reason:
            override_reasons.append(ov_reason)
        detail_parts.append(summary)

    s1_flags: List[bool] = []
    for res in stored_s1:
        ok, ov, ov_reason, summary = _evaluate_one_s1(
            res, has_s2=bool(s2_msgs), has_exec_keys=bool(exec_keys), impl_failures=impl_failures,
        )
        s1_flags.append(ok)
        passed_all.extend(res.passed_ac)
        failed_all.extend(res.failed_ac)
        if ov and ov_reason:
            override_reasons.append(ov_reason)
        detail_parts.append(summary)

    all_flags = s2_flags + s1_flags
    completed = bool(all_flags) and all(all_flags)
    if _s1_blocked_s2(s2_flags, s1_flags):
        override_reasons.append("System 2 진단자는 완료로 판정했으나 System 1 진단자(AND 결합)가 미충족으로 보류했습니다.")

    failed_unique = _dedupe(failed_all)
    passed_unique = tuple(cid for cid in _dedupe(passed_all) if cid not in failed_unique)
    return RoundCompletionEvaluation(
        round_number=round_num,
        completed=completed,
        verdict=_overall_verdict_label(completed, s2_verdicts, bool(stored_s1)),
        overridden=bool(override_reasons),
        override_reason=" / ".join(override_reasons),
        passed_ac=passed_unique,
        failed_ac=failed_unique,
        next_focus=next_focus,
        s2_count=len(s2_msgs),
        s1_count=len(stored_s1),
        ac_failure_signature=_ac_failure_sig(completed, failed_unique, s2_verdicts, bool(stored_s1)),
        detail=" · ".join(detail_parts),
    )


def ac_failure_signatures_by_round(
    turn_messages: Sequence[Any],
    *,
    up_to_round: int,
    stances_by_key: Mapping[str, str],
    exec_capable_keys: Sequence[str] = (),
) -> Dict[int, List[str]]:
    """비실행 라운드(또는 판정 누락)에서 반복되는 AC 미충족 서명을 라운드별로 추출합니다."""
    rounds = sorted({
        int(field_of(m, "round_number") or 0)
        for m in turn_messages
        if 0 < int(field_of(m, "round_number") or 0) <= up_to_round
        and turns.kind_of(m) == turns.KIND_SPEECH
        and field_of(m, "msg_type") != "error"
    })
    out: Dict[int, List[str]] = {}
    for r in rounds:
        ev = evaluate_round_completion(
            turn_messages,
            round_num=r,
            stances_by_key=stances_by_key,
            exec_capable_keys=exec_capable_keys,
        )
        if not ev.completed and ev.ac_failure_signature:
            out[r] = [ev.ac_failure_signature]
    return out


def stagnation_count(turn_messages: Iterable[Any]) -> int:
    """이번 턴에서 지금까지 발생한 정체 재설계 에스컬레이션 횟수."""
    return sum(1 for msg in turn_messages if turns.kind_of(msg) == turns.KIND_STAGNATION)


# ---------------------------------------------------------------------------
# 3. 진행 표시 · 안내 문구 · 합성 프롬프트 보조
# ---------------------------------------------------------------------------


def round_progress_label(round_num: int, max_rounds: int, round_mode: str) -> str:
    """프롬프트용 라운드 진행 표시 (`fixed` 모드는 기존 `Round N of M` 형식을 그대로 유지)."""
    if round_mode == ROUND_MODE_UNTIL_VERIFIED:
        return f"Round {round_num} (진단 완료 모드 · 안전 상한 {max_rounds})"
    return f"Round {round_num} of {max_rounds}"


def format_override_note(ev: RoundCompletionEvaluation) -> str:
    """완료 판정이 게이트(실행 증거 또는 S1 AND 결합)에 의해 보류됐을 때 채팅에 남길 안내."""
    return (
        f"[완료 판정 보류 · Round {ev.round_number}] {ev.override_reason}\n"
        f"- 판정 요약: {ev.detail}\n"
        f"다음 라운드에서 미충족 기준과 검증 증거를 보완한 뒤 다시 판정합니다."
    )


def format_circuit_breaker_note(
    report: diagnostic_loop.StagnationReport,
    redesigns: int,
) -> str:
    """재설계 한도 초과로 정체 회로 차단기가 발동했을 때 채팅에 남길 안내 (정책 2-A)."""
    round_span = ", ".join(f"Round {r}" for r in report.rounds)
    bullets = "\n".join(f"- {item}" for item in report.summaries[:3])
    return (
        f"[정체 회로 차단 · Round {report.round_number}] 구조 재설계를 {redesigns}회 수행했으나 "
        f"{round_span}에서 동일한 실패가 해소되지 않고 반복되었습니다.\n"
        f"{bullets}\n"
        f"무한 반복을 방지하기 위해 토론을 자동 중단하고, 미해결 실패 증거를 포함해 현재 상태로 결론을 합성합니다."
    )


def synthesis_completion_note(state: Any) -> str:
    """합성 프롬프트에 삽입할 완료 모드 전용 결과 안내 (`_early_stop_note` 보강)."""
    if getattr(state, "verified_round", None) is not None:
        return (
            f"\n[Note] In diagnostic completion mode, the diagnostician verified that all acceptance criteria "
            f"were satisfied in Round {state.verified_round} (safety cap: {state.max_rounds}). "
            f"This is a verified completion, not an unfinished stop; write the final conclusion accordingly.\n"
        )
    if getattr(state, "stagnation_stopped", False):
        return (
            f"\n[Caution] Diagnostic completion mode halted by the stagnation circuit breaker at Round "
            f"{state.current_round} (safety cap: {state.max_rounds}) after repeated redesigns failed to resolve "
            f"the same failure. Conclude from the discussion so far and clearly list the unresolved failures, "
            f"unmet acceptance criteria, and what requires human intervention.\n"
        )
    if getattr(state, "cap_reached", False):
        return (
            f"\n[Caution] Diagnostic completion mode reached the safety cap of {state.max_rounds} rounds "
            f"without full completion verification. Do not claim full completion; clearly report which "
            f"acceptance criteria passed and which remain unmet.\n"
        )
    return ""
