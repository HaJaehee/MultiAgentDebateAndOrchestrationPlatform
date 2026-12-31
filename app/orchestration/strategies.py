"""토론 전략 — 한 라운드에서 누가, 어떤 순서로, 어떤 지침을 받고 발언하는가.

예전에는 순서가 `{"architect": 0, "coder": 1, "critic": 2}` 처럼 에이전트 키를
문자열로 박아 정해졌습니다. 화면에서 에이전트를 만들 수 있게 되면서 그 방식은
무너졌습니다 — 표에 없는 키는 전부 우선순위 10 으로 묶여 언제나 맨 뒤로 밀렸고,
디베이트에서는 제안자도 비판자도 아닌 `others` 로 빠졌습니다.

이제 순서와 진영은 에이전트 자신이 들고 다닙니다 (`debate_priority`,
`debate_stance`). 전략은 그 값을 읽어 배치만 합니다. 여기에 에이전트 키가
나타나는 곳은 오케스트레이터를 라운드에서 빼는 한 줄뿐입니다 — 그것은 역할이
아니라 이 시스템의 구조입니다 (계획과 합성을 맡고 라운드 밖에 섭니다).

전략은 순서만 정하지 않습니다. `turn_instruction()` 이 발언 차례마다 붙는 지침을
돌려주고, 그것이 전략들의 실제 차이입니다.

한때 '자유 토론' 과 '순차 검증' 이 따로 있었습니다. 순서가 키 하드코딩으로 정해지던
시절에는 둘의 발언 순서가 달랐지만, 순서가 `debate_priority` 하나로 정리되면서 두
전략은 같은 순서로 같은 사람들을 부르게 되었습니다. 이름과 달리 '자유 토론' 도 결국
정해진 순서대로 도는 것이었습니다. 그래서 하나로 합치고, 하는 일 그대로 '순차 토론'
이라 부릅니다. 예전 이름으로 저장된 대화는 `LEGACY_STRATEGY_ALIASES` 가 받습니다.

새 전략은 이 파일을 고치지 않고 `strategies/` 폴더나 entry point 로 더합니다 (`app/services/plugins.py`, ADR-042).
앱 밖에서 온 코드이므로 엔진은 전략을 직접 부르지 않고 `speakers_for_round` · `instruction_for_turn` 으로
부릅니다. 전략 실행 중 예외가 발생하거나 비정상 응답이 반환되어도 토론은 우선순위 순서로 안전하게 진행됩니다.
"""

import logging
from abc import ABC, abstractmethod
from typing import List, Optional, Set, Tuple

from app.agents.base import Agent
from app.config import BARE_KEY_PATTERN
from app.common.names import ORCHESTRATOR_KEY
from app.orchestration.state import DebateState

logger = logging.getLogger(__name__)

# 오케스트레이터는 라운드 밖에 섭니다. 계획(round 0)과 최종 합성이 그 자리입니다.


def order_by_priority(agents: List[Agent]) -> List[Agent]:
    """`debate_priority` 오름차순. 같은 값이면 원래 순서(= conf.json 순서)를 지킵니다.

    파이썬 `sorted` 는 안정 정렬이라, 아무도 순서를 지정하지 않은 설정에서는
    (전원이 기본값이므로) 파일에 적힌 순서가 그대로 나옵니다.
    """
    return sorted(agents, key=lambda a: a.debate_priority)


def specialists_of(active_agents: List[Agent]) -> List[Agent]:
    """오케스트레이터를 뺀 발언자 후보."""
    return [a for a in active_agents if a.key != ORCHESTRATOR_KEY]


class BaseDebateStrategy(ABC):
    # 오케스트레이터가 매 라운드 발언자를 고르는 전략인지. True 면 엔진이 LLM 에게
    # 물어보고, 실패하면 이 전략의 `get_speakers_for_round()` 로 물러섭니다.
    orchestrator_selects_speakers: bool = False

    # 한 라운드의 발언자들이 **동시에** 도는 전략인지. True 면 엔진이 라운드마다
    # 태스크를 나눠 주고(dispatch), 지목된 에이전트를 함께 띄운 뒤(gather),
    # 오케스트레이터가 결과를 취합합니다. False 면 한 명씩 순서대로 돕니다.
    orchestrator_dispatches_parallel: bool = False

    # 순서 대신 사람이 그린 그래프를 따라 도는 전략인지. True 면 엔진이 라운드 루프 대신
    # 그래프 스케줄러로 돕니다 (`GraphRunner.run_graph`, `app/orchestration/graphs/graph.py`).
    runs_graph: bool = False

    # 그 그래프를 사람 대신 오케스트레이터가 턴마다 그리는 전략인지 (ADR-034). True 면 그래프 파일이
    # 없어도 돌고, 참여자는 그래프가 아니라 로스터 체크박스가 정합니다 (`GraphDrafter`).
    draws_graph: bool = False

    # 오케스트레이터가 이 턴을 맡는지 (계획·승인, 결정 장부, 최종 합성과 산출물). False 면 엔진이 셋 다
    # 건너뛰고 전문가 발언으로 턴을 마칩니다 — 단일 에이전트 채팅(ADR-067). 장부는 고치지도 싣지도 않습니다.
    uses_orchestrator: bool = True

    # 대화 설정의 '최대 라운드' 대신 늘 쓰는 라운드 수. None 이면 대화 설정을 따릅니다.
    fixed_rounds: Optional[int] = None

    @property
    def uses_graph_file(self) -> bool:
        """사람이 그린 그래프 파일이 있어야 도는 전략인지."""
        return self.runs_graph and not self.draws_graph

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    @abstractmethod
    def display_name(self) -> str:
        pass

    @abstractmethod
    def get_speakers_for_round(
        self, active_agents: List[Agent], round_num: int, state: DebateState
    ) -> List[Agent]:
        """Returns the list of specialist agents who should speak in the given round."""
        pass

    def turn_instruction(
        self,
        agent: Agent,
        speakers: List[Agent],
        index: int,
        state: DebateState,
    ) -> str:
        """이 발언 차례에 덧붙일 지침. 빈 문자열이면 아무것도 붙이지 않습니다.

        `index` 는 이번 라운드에서 이 에이전트가 몇 번째 발언자인지입니다.
        """
        return ""


class SingleAgentChatStrategy(BaseDebateStrategy):
    """단일 에이전트 채팅: 고른 전문가 한 명과 한 턴에 한 번씩 말을 주고받습니다 (ADR-067).

    오케스트레이터는 쓰지 않습니다 — 계획·승인도, 결정 장부도, 최종 합성과 산출물도 없고, 전문가의 답이
    곧 그 턴의 답입니다. 라운드는 늘 1입니다. 나머지(도구, 승인 카드, 질문, 개입, 정지, 발언 다시 실행,
    대화 기억)는 다른 전략과 같습니다.

    참여로 체크한 전문가가 여럿이면 카드 순서(`debate_priority`)의 맨 앞 한 명이 답합니다. 화면은 체크를
    한 명으로 묶지만, 이미 시작해 참여자가 고정된 대화를 이 전략으로 바꿀 수도 있어 엔진도 한 명만 고릅니다.
    """

    name = "single_agent_chat"
    display_name = "단일 에이전트 채팅 (Single-Agent Chat)"
    uses_orchestrator = False
    fixed_rounds = 1

    def get_speakers_for_round(
        self, active_agents: List[Agent], round_num: int, state: DebateState
    ) -> List[Agent]:
        return order_by_priority(specialists_of(active_agents))[:1]

    def turn_instruction(
        self, agent: Agent, speakers: List[Agent], index: int, state: DebateState
    ) -> str:
        return (
            "[단일 에이전트 채팅] 지금은 사용자와 당신 둘만의 1:1 대화입니다. 다른 전문가의 발언이나 "
            "오케스트레이터의 합성이 뒤따르지 않으므로, 당신의 이번 답이 곧 사용자가 받는 답입니다. "
            "사용자의 이번 메시지에 직접, 완결된 형태로 답하세요."
        )


def chat_partner(active_agents: List[Agent]) -> Optional[Agent]:
    """단일 에이전트 채팅에서 답할 전문가 (카드 순서의 맨 앞). 체크한 전문가가 없으면 None."""
    specialists = order_by_priority(specialists_of(active_agents))
    return specialists[0] if specialists else None


def _order_diagnosticians_last(speakers: List[Agent], state: Optional[DebateState]) -> List[Agent]:
    """`until_verified` 모드에서는 비진단자가 먼저 작업하고 진단자(S2 → S1)가 라운드 끝에서 검증하도록 배치합니다."""
    if getattr(state, "round_mode", "fixed") != "until_verified":
        return speakers
    others = [a for a in speakers if a.debate_stance != "diagnostician"]
    s2_diags = [a for a in speakers if a.debate_stance == "diagnostician" and not a.speaks_with_system1]
    s1_diags = [a for a in speakers if a.debate_stance == "diagnostician" and a.speaks_with_system1]
    return others + s2_diags + s1_diags


class SequentialDebateStrategy(BaseDebateStrategy):
    """순차 토론: `debate_priority` 순으로 앞사람의 결론을 이어받아 진행합니다.

    한 라운드에 활성 전문가 전원이 한 번씩, 정해진 순서로 발언합니다. 각자는 직전
    발언을 **입력으로** 받아 그 위에 쌓거나 그것을 검증합니다. 이 인수인계 지침이
    없으면 라운드가 그냥 독백 세 개가 됩니다 — 같은 맥락을 보고 각자 따로 말하고,
    아무도 앞사람의 결론을 책임지지 않습니다.
    """

    name = "sequential_debate"
    display_name = "순차 토론 (Sequential Debate)"

    def get_speakers_for_round(
        self, active_agents: List[Agent], round_num: int, state: DebateState
    ) -> List[Agent]:
        specialists = order_by_priority(specialists_of(active_agents))
        if not specialists:
            return active_agents
        return _order_diagnosticians_last(specialists, state)

    def turn_instruction(
        self, agent: Agent, speakers: List[Agent], index: int, state: DebateState
    ) -> str:
        round_num = int(getattr(state, "current_round", 1) or 1)
        if index == 0:
            prior_speaker = _last_round_closing_speaker(state, round_num - 1) if round_num >= 2 else None
            if prior_speaker:
                instruction = (
                    f"[순차 토론] 당신이 이번 라운드의 첫 순서입니다. 직전 라운드 마지막 발언자인 "
                    f"{prior_speaker}의 결론·진단 증거와 [시도·검증 이력]을 이어받아, 증상 덧대기 대신 "
                    f"근본 원인을 반영한 해결 방향·근거·가정을 명확히 제시하세요."
                )
            else:
                instruction = (
                    "[순차 토론] 당신이 이번 라운드의 첫 순서입니다. 뒤 순서가 이어받아 검증할 수 "
                    "있도록, 결론과 그 근거·가정을 명확히 구분해 제시하세요."
                )
        else:
            previous = speakers[index - 1]
            instruction = (
                f"[순차 토론] 바로 앞 순서인 {previous.name}({previous.role})의 발언을 **입력으로** "
                f"받아 이어가세요. 새 주제를 여는 대신, 그 결론이 옳은지 당신의 전문 영역에서 "
                f"검증하고 필요한 부분을 보강하거나 반증하세요."
            )
            if index == len(speakers) - 1:
                instruction += " 당신이 이번 라운드의 마지막 순서이므로, 라운드의 결론을 정리해 남기세요."

        if agent.debate_stance == "diagnostician":
            instruction += (
                " [진단·재현 지침] 의견 수준의 추측이나 평가를 보태지 말고, 앞서 제기된 지적을 "
                "**실행 가능한 증거**(최소 재현 코드·테스트 실행 결과, 실제 에러 로그·트레이스백, "
                "정확한 근본 원인 `파일:줄`·심볼 위치)로 변환해 구현 담당자에게 넘기세요. "
                "프로덕션 소스 파일은 직접 수정하지 마세요."
            )
        elif round_num >= 2 and agent.debate_stance == "proponent":
            instruction += (
                " 직전 라운드의 진단 증거와 [시도·검증 이력]이 있다면 증상만 우회하지 말고 "
                "지목된 근본 원인을 수정한 뒤 실행으로 검증하세요."
            )
        return instruction


def _last_round_closing_speaker(state: Optional[DebateState], prev_round: int) -> Optional[str]:
    """직전 라운드를 마무리한 전문가의 표시 이름을 반환합니다 (없으면 None)."""
    if state is None or prev_round <= 0:
        return None
    start = max(0, int(getattr(state, "turn_message_start", 0) or 0))
    messages = getattr(state, "messages", None) or []
    for msg in reversed(messages[start:]):
        if getattr(msg, "round_number", 0) != prev_round or getattr(msg, "msg_type", "") == "error":
            continue
        sender = getattr(msg, "sender_key", "")
        if sender in ("user", ORCHESTRATOR_KEY):
            continue
        name = getattr(msg, "sender_name", "") or sender
        role = getattr(msg, "sender_role", "")
        return f"{name}({role})" if role else name
    return None


class AdversarialDebateStrategy(BaseDebateStrategy):
    """디베이트: 제안자와 비판자가 번갈아 발언합니다.

    진영은 `debate_stance` 가 정합니다 (`proponent` / `critic` / `diagnostician` / `neutral`).
    각 진영 안에서는 `debate_priority` 순입니다. 진단자는 양측 공방 직후에 실행 증거로 검증하고,
    중립 에이전트는 맨 뒤에 발언합니다.

    양쪽 중 한쪽이 비어 있으면 대립 구도가 성립하지 않으므로, 그냥 우선순위 순의
    한 줄로 돌려줍니다. 진영을 지정하지 않은 설정에서 아무도 발언하지 못하는 일이
    없어야 합니다.
    """

    name = "adversarial_debate"
    display_name = "디베이트 (Debate & Critique)"

    def get_speakers_for_round(
        self, active_agents: List[Agent], round_num: int, state: DebateState
    ) -> List[Agent]:
        specialists = order_by_priority(specialists_of(active_agents))
        if not specialists:
            return active_agents

        proponents = [a for a in specialists if a.debate_stance == "proponent"]
        critics = [a for a in specialists if a.debate_stance == "critic"]
        diagnosticians = [a for a in specialists if a.debate_stance == "diagnostician"]
        others = [a for a in specialists if a.debate_stance == "neutral"]

        if not proponents or not critics:
            # 진영이 한쪽뿐이면 번갈아 세울 것이 없습니다.
            return _order_diagnosticians_last(specialists, state)

        speakers: List[Agent] = []
        for i in range(max(len(proponents), len(critics))):
            if i < len(proponents):
                speakers.append(proponents[i])
            if i < len(critics):
                speakers.append(critics[i])
        if getattr(state, "round_mode", "fixed") == "until_verified":
            speakers.extend(others)
            speakers.extend(a for a in diagnosticians if not a.speaks_with_system1)
            speakers.extend(a for a in diagnosticians if a.speaks_with_system1)
        else:
            speakers.extend(diagnosticians)
            speakers.extend(others)
        return speakers

    def turn_instruction(
        self, agent: Agent, speakers: List[Agent], index: int, state: DebateState
    ) -> str:
        if agent.debate_stance == "proponent":
            return (
                "[디베이트·제안] 당신은 제안하고 방어하는 쪽입니다. 구체적인 안을 내고, "
                "앞서 제기된 비판이 있다면 회피하지 말고 정면으로 답하세요."
            )
        if agent.debate_stance == "critic":
            return (
                "[디베이트·비판] 당신은 검증하는 쪽입니다. 직전 제안의 가정·빈틈·실패 조건을 "
                "구체적으로 짚고, 막연한 우려 대신 재현 가능한 반례나 근거를 제시하세요."
            )
        if agent.debate_stance == "diagnostician":
            return (
                "[디베이트·진단] 당신은 양측 주장을 실행 가능한 증거로 판별하는 진단자입니다. "
                "의견 대신 샌드박스·테스트·컴파일러를 직접 실행해 재현 결과, 에러 로그, 정확한 원인 "
                "`파일:줄` 위치를 제시하되, 프로덕션 소스 파일은 직접 수정하지 마세요."
            )
        return ""


class OrchestratorLedStrategy(BaseDebateStrategy):
    """오케스트레이터 지명: 매 라운드 오케스트레이터가 발언자와 순서를 정합니다.

    지금까지의 토론을 보고 **지금 필요한 에이전트만** 부릅니다. 전원이 매 라운드
    한 번씩 말하는 다른 전략과 달리, 한 라운드에 한 명만 부를 수도 있습니다.

    실제 선택은 엔진이 합니다 (`orchestrator_selects_speakers`). LLM 을 부르는
    일이라 순수 함수인 전략 객체가 할 수 없고, 실패하면 여기 있는 우선순위 순서로
    물러섭니다 — 엔드포인트가 없거나 응답이 이상해도 토론은 돌아야 합니다.
    """

    name = "orchestrator_led"
    display_name = "오케스트레이터 지명 (Orchestrator-Led)"
    orchestrator_selects_speakers = True

    def get_speakers_for_round(
        self, active_agents: List[Agent], round_num: int, state: DebateState
    ) -> List[Agent]:
        specialists = order_by_priority(specialists_of(active_agents))
        if not specialists:
            return active_agents
        return _order_diagnosticians_last(specialists, state)

    def turn_instruction(
        self, agent: Agent, speakers: List[Agent], index: int, state: DebateState
    ) -> str:
        return (
            "[지명 발언] 오케스트레이터가 이번 순서에 당신을 지목했습니다. 지목 사유에 해당하는 "
            "부분을 먼저 처리한 뒤 의견을 이어가세요."
        )


class ParallelDispatchStrategy(BaseDebateStrategy):
    """병렬 지시: 오케스트레이터가 태스크를 나눠 주고 여러 에이전트가 동시에 답합니다.

    다른 세 전략은 한 명이 끝나야 다음 사람이 시작합니다. 그래서 라운드 시간은
    발언 시간의 합이고, 뒷사람은 앞사람의 결론을 읽고 이어갑니다. 여기서는
    반대입니다 — 오케스트레이터가 **서로 겹치지 않는 태스크**을 나눠 주고, 지목된
    에이전트들이 같은 시각에 각자의 일을 합니다. 라운드 시간은 가장 느린 한 명의
    시간이고, 서로의 이번 라운드 결과는 볼 수 없습니다.

    그래서 두 가지가 반드시 따라붙습니다.

    * **지시** — 같은 질문을 여럿에게 동시에 던지면 답이 겹칩니다. 무엇을 맡았는지
      개별로 적어 주고, 다른 사람이 무엇을 맡았는지도 알려 줘야 중복이 줄어듭니다.
    * **취합** — 아무도 서로를 못 봤으므로 라운드 끝에 오케스트레이터가 결과를
      합치고 충돌을 정리합니다. 이 접합부가 없으면 라운드는 그냥 독백 묶음이 되고,
      모순이 최종 합성까지 그대로 실려 갑니다.

    실제 분배와 취합은 엔진이 합니다 (`orchestrator_dispatches_parallel`). LLM 을
    부르는 일이라 순수 함수인 전략 객체가 할 수 없습니다. 분배에 실패하면 우선순위
    순의 전원을 태스크 없이 동시에 돌리는 것으로 물러섭니다 — 지시를 못 받았을 뿐,
    병렬이라는 성질은 남깁니다.
    """

    name = "parallel_dispatch"
    display_name = "병렬 지시 (Orchestrator Parallel Dispatch)"
    orchestrator_dispatches_parallel = True

    def get_speakers_for_round(
        self, active_agents: List[Agent], round_num: int, state: DebateState
    ) -> List[Agent]:
        specialists = order_by_priority(specialists_of(active_agents))
        if not specialists:
            return active_agents
        return _order_diagnosticians_last(specialists, state)

    def turn_instruction(
        self, agent: Agent, speakers: List[Agent], index: int, state: DebateState
    ) -> str:
        """분배가 실패했을 때 붙는 지침. 정상 경로에서는 엔진이 개별 태스크를 씁니다."""
        return (
            "[병렬 라운드] 오케스트레이터의 태스크 분배를 받지 못했습니다. 다른 에이전트가 "
            "지금 동시에 발언 중이라 그들의 이번 라운드 결과는 볼 수 없습니다. 당신의 전문 "
            "영역에 한정해 기여하고, 남의 결론이 필요하면 가정으로 명시하세요."
        )


class GraphDebateStrategy(BaseDebateStrategy):
    """그래프 토론: 에이전트를 선으로 이어 누구의 출력이 누구의 입력이 되는지 사람이 그립니다.

    순서·진영·지명·분배 대신 그래프가 정합니다 — 병렬(한 노드에서 여러 노드로 갈라짐), 합류
    (취합 노드), 반복(판정 노드의 "아니오" 선). 참여자도 그래프에 놓인 에이전트입니다.

    실제 실행은 엔진이 합니다 (`runs_graph`). 여기 있는 순서는 로스터 미리보기에서 그래프를
    읽지 못했을 때 보여 줄 기본값일 뿐, 토론에 쓰이지 않습니다.
    """

    name = "graph_debate"
    display_name = "그래프 토론 (Graph)"
    runs_graph = True

    def get_speakers_for_round(
        self, active_agents: List[Agent], round_num: int, state: DebateState
    ) -> List[Agent]:
        specialists = order_by_priority(specialists_of(active_agents))
        if not specialists:
            return active_agents
        return _order_diagnosticians_last(specialists, state)


class AdaptiveGraphStrategy(GraphDebateStrategy):
    """적응형 그래프 토론 (Adaptive Graph Debate): 오케스트레이터가 계획을 수립한 뒤 이번 턴의 실행 그래프를 동적으로 생성합니다 (ADR-034).

    그래프 생성 이후의 실행 파이프라인은 정적 그래프 토론 엔진과 동일하게 동작하며(동일 스케줄러 및 복원 지원),
    정적 파일 대신 턴별 요구사항에 맞춰 최적화된 토폴로지를 동적으로 구축합니다. 그래프 생성 실패 시 폴백 순서로 실행됩니다.
    """

    name = "adaptive_graph"
    display_name = "적응형 그래프 토론 (Adaptive Graph)"
    draws_graph = True


# 화면의 선택 상자는 이 순서대로 보여 줍니다.
STRATEGY_MAP = {
    "single_agent_chat": SingleAgentChatStrategy(),
    "sequential_debate": SequentialDebateStrategy(),
    "adversarial_debate": AdversarialDebateStrategy(),
    "orchestrator_led": OrchestratorLedStrategy(),
    "parallel_dispatch": ParallelDispatchStrategy(),
    "graph_debate": GraphDebateStrategy(),
    "adaptive_graph": AdaptiveGraphStrategy(),
}

DEFAULT_STRATEGY = "sequential_debate"

# 이미 저장된 대화가 들고 있는 예전 이름. `sessions.strategy` 는 문자열이라, 이
# 표가 없으면 옛 대화가 전략을 잃고 기본값으로 떨어집니다 (그리고 화면의 선택
# 상자는 아는 값이 아니어서 빈칸이 됩니다).
LEGACY_STRATEGY_ALIASES = {
    "free_debate": "sequential_debate",
    "sequential_review": "sequential_debate",
}


# 기본값으로 물러선 이름. 화면이 자주 부르는 함수라 이름마다 한 번만 알립니다.
_reported_unknown: Set[str] = set()


def resolve_strategy_name(strategy_name: Optional[str]) -> str:
    """저장된 전략 이름을 지금 쓰는 이름으로 옮깁니다. 모르는 이름은 기본값."""
    name = (strategy_name or "").strip()
    if name in STRATEGY_MAP:
        return name
    if name in LEGACY_STRATEGY_ALIASES:
        return LEGACY_STRATEGY_ALIASES[name]
    if name and name not in _reported_unknown:
        _reported_unknown.add(name)
        logger.warning(f"Unknown debate strategy '{name}' (was its plugin removed?); using {DEFAULT_STRATEGY}.")
    return DEFAULT_STRATEGY


def get_strategy(strategy_name: Optional[str]) -> BaseDebateStrategy:
    return STRATEGY_MAP[resolve_strategy_name(strategy_name)]


def register_strategy(strategy: BaseDebateStrategy) -> None:
    """전략을 더합니다. 쓸 수 없으면 ValueError 이고, 그 글이 화면과 로그에 그대로 나갑니다.

    내장 전략이나 옛 이름을 가로챌 수 없습니다. 저장된 대화가 그 이름을 들고 있으므로, 덮어쓰면 그 대화들이
    모르는 사이에 다른 전략으로 돕니다.
    """
    if not isinstance(strategy, BaseDebateStrategy):
        raise ValueError(f"BaseDebateStrategy 가 아닙니다: {type(strategy).__name__}")
    name = strategy.name
    if not isinstance(name, str) or not BARE_KEY_PATTERN.fullmatch(name):
        raise ValueError(f"전략 이름 {name!r} 을 쓸 수 없습니다. 영문·숫자·`_`·`-` 만 쓰고 숫자나 `-` 로 시작하지 않습니다.")
    if not isinstance(strategy.display_name, str) or not strategy.display_name.strip():
        raise ValueError(f"전략 '{name}' 에 화면에 보일 이름(display_name)이 없습니다.")
    if name in STRATEGY_MAP or name in LEGACY_STRATEGY_ALIASES:
        raise ValueError(f"전략 이름 '{name}' 은 이미 쓰입니다.")
    STRATEGY_MAP[name] = strategy


def speakers_for_round(
    strategy: BaseDebateStrategy, active_agents: List[Agent], round_num: int, state: DebateState,
) -> Tuple[List[Agent], str]:
    """전략에게 이번 라운드의 발언자를 묻습니다: `(발언자, 문제)`. 정상이면 문제는 빈 문자열입니다.

    전략 실행 중 예외가 발생하거나, 발언자를 지정하지 않거나, 미참여 에이전트를 지정하면 우선순위 순서로 폴백하고 사유를
    반환합니다. 호출 측이 이력을 기록하여 사용자가 선택한 전략과의 차이를 인지할 수 있도록 합니다. 전략은 순수 함수여야
    하지만(LLM 호출은 엔진 몫입니다) 플러그인이 지키는지는 앱이 알 수 없습니다.
    """
    if not active_agents:
        return [], ""
    default = order_by_priority(specialists_of(active_agents)) or active_agents
    try:
        answer = list(strategy.get_speakers_for_round(active_agents, round_num, state) or ())
    except Exception as exc:  # noqa: BLE001 - 전략 하나가 토론을 끝내면 안 됩니다
        logger.warning(f"Strategy '{strategy.name}' could not pick speakers: {type(exc).__name__}: {exc}")
        return default, f"전략 '{strategy.name}' 이 발언자를 정하지 못했습니다 ({type(exc).__name__}: {exc})."
    known = {agent.key for agent in active_agents}
    speakers = [agent for agent in answer if getattr(agent, "key", None) in known]
    if not speakers:
        logger.warning(f"Strategy '{strategy.name}' named no active agent in round {round_num}.")
        return default, f"전략 '{strategy.name}' 이 이번 토론의 에이전트를 한 명도 부르지 않았습니다."
    return speakers, ""


def instruction_for_turn(
    strategy: BaseDebateStrategy, agent: Agent, speakers: List[Agent], index: int, state: DebateState,
) -> str:
    """해당 발언 차례의 지침을 생성합니다. 전략 실행 중 예외가 발생하거나 비정상 값이 반환되면 지침 없이 진행합니다.

    System 1 전문가는 입장(`debate_stance`)별 지시를 받지 않습니다. 진단자의 "샌드박스를 직접 실행하라",
    제안자의 "구체적인 안을 내라" 같은 지시는 도구 없이 고정 세 질문에만 답하는 모델이 따를 수 없고,
    판정 맥락에 할 수 없는 요구만 섞습니다. 입장이 없는(neutral) 에이전트로 보고 지침을 만듭니다.
    발언 순서는 입장대로 둡니다 (`get_speakers_for_round` 는 이 함수를 거치지 않습니다).
    """
    if agent.speaks_with_system1 and agent.debate_stance != "neutral":
        agent = agent.model_copy(update={"debate_stance": "neutral"})
    try:
        text = strategy.turn_instruction(agent, speakers, index, state)
    except Exception as exc:  # noqa: BLE001 - 지침 한 줄 때문에 발언을 막지 않습니다
        logger.warning(f"Strategy '{strategy.name}' failed on turn_instruction: {type(exc).__name__}: {exc}")
        return ""
    return text if isinstance(text, str) else ""
