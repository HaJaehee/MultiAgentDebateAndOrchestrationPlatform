"""단계 실행기들이 함께 쓰는 서비스 묶음."""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

from app.orchestration import turns
from app.orchestration.artifacts import format_roster

if TYPE_CHECKING:
    from app.agents.base import Agent
    from app.orchestration.context import EngineContext
    from app.orchestration.state import DebateState
    from app.orchestration.memory.conversation import ConversationMemory
    from app.orchestration.recording import TurnRecorder
    from app.orchestration.speaking.speech import SpeechRunner


class PhaseExecutor:
    """계획·토론·합성 단계 실행기의 바탕. 엔진을 되부르지 않고 이 서비스들만 씁니다."""

    def __init__(
        self,
        ctx: "EngineContext",
        recorder: "TurnRecorder",
        speech: "SpeechRunner",
        conversation: "ConversationMemory",
    ) -> None:
        self.ctx = ctx
        self.recorder = recorder
        self.speech = speech
        self.conversation = conversation

    def roster(self, agents: Sequence["Agent"], state: "DebateState", *, with_keys: bool = False) -> str:
        """오케스트레이터에게 제공할 전문가 목록입니다. 각 MCP 서버별로 해당 대화 세션에서 호출 가능한 도구 이름을 함께 표기합니다."""
        return format_roster(
            list(agents), with_keys=with_keys,
            tools_of=lambda agent: self.ctx.reachable_tool_names(agent, state),
        )

    def recent_record(self, state: "DebateState", *, numbered: bool = False) -> str:
        """다음 차례를 정하는 오케스트레이터에게 보일 최근 발언 여덟 개 (한 발언 300자까지).

        오류와 본 기록 밖(서브 토론 안쪽)의 발언은 뺍니다. 하나도 없으면 "(아직 없음)" 입니다.
        `numbered` 면 발언 번호가 붙은 머리줄(`speaker_label`, ADR-052)을, 아니면 이름만 씁니다.
        """
        lines = [
            f"{m.speaker_label if numbered else m.speaker}: {self.conversation.snippet(m, 300)}"
            for m in state.messages if m.msg_type != "error" and turns.in_main_record(m)
        ][-8:]
        return "\n".join(lines) or "(아직 없음)"

    async def ask_tool_less(
        self, selector: "Agent", content: str, state: "DebateState", custom_instructions: str,
    ) -> str:
        """도구 없는 오케스트레이터(`ConversationMemory.tool_less`)에게 사용자 차례 하나로 묻고 답 글만 돌려줍니다.

        발언자 지명, 태스크 분배, 서브 토론 여부처럼 토론 기록에 남지 않는 짧은 질문에 씁니다.
        """
        answer, _ = await self.ctx.llm_caller.call_agent(
            selector,
            [{"role": "user", "content": content}],
            custom_instructions,
            session_id=state.session_id,
            mcp=self.ctx.mcp_for(state),
            tool_gate=self.ctx.gate_for(state),
            ledger=state.decision_ledger,
        )
        return answer

