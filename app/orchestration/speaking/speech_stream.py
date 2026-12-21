"""발언 스트리밍: 흘러나오는 조각을 짧은 간격으로 묶어 화면에 보냅니다 (`speech.SpeechRunner`)."""

import asyncio
from typing import List, Optional

from app.common.events import EventCallback, EventType


# 스트리밍 조각 이벤트를 모아 보내는 간격(초).
STREAM_EVENT_INTERVAL = 0.1


class ChunkStream:
    """흘러나오는 조각을 모았다가 `STREAM_EVENT_INTERVAL` 마다 한 통으로 보냅니다.

    "다음 조각이 올 때 간격이 지났으면 보낸다" 로 하면 안 됩니다. 모델이 한 줄
    쓰고 30초 걸리는 도구를 부르면, 그 한 줄은 다음 조각이 올 때까지 30초 동안
    화면에 나오지 않습니다. 그래서 첫 조각이 쌓이는 순간 짧은 예약을 걸어, 뒤에
    무엇이 오든 오지 않든 그 간격 안에 내보냅니다.
    """

    def __init__(self, msg_id: str, on_event: Optional[EventCallback], prior_text: str) -> None:
        self.msg_id = msg_id
        self.on_event = on_event
        # 화면에 흘러간 글 전부 (끊기기 전에 흘렀던 글 포함). 확정본이 비었거나 발언이 실패하면 이것을 남깁니다.
        self.streamed: List[str] = [f"{prior_text}\n\n"] if prior_text else []
        self._pending: List[str] = []
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    @property
    def text(self) -> str:
        return "".join(self.streamed)

    async def on_chunk(self, delta: str) -> None:
        self.streamed.append(delta)
        if not self.on_event:
            return
        self._pending.append(delta)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._flush_later())

    async def _flush(self) -> None:
        # 순서를 지키려고 한 번에 하나만 내보냅니다. 모은 것을 꺼내는 데에는
        # await 가 없어, 꺼낸 뒤에 들어온 조각은 다음 통에 실립니다.
        async with self._lock:
            if not self._pending or not self.on_event:
                return
            delta = "".join(self._pending)
            self._pending.clear()
            await self.on_event({
                "type": EventType.MESSAGE_STREAM_CHUNK,
                "message_id": self.msg_id,
                "delta": delta,
            })

    async def _flush_later(self) -> None:
        await asyncio.sleep(STREAM_EVENT_INTERVAL)
        await self._flush()

    def cancel(self) -> None:
        # 기다리지 않고 취소만 합니다. 예약은 sleep 에서 멈춰 있거나 아직 시작하지
        # 않았으므로, 취소하면 내보내기 전에 끝납니다.
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def drain(self) -> None:
        """남은 조각을 지금 내보냅니다. 발언을 확정하기 전에 반드시 부릅니다.

        예약을 남겨 두면 `message_added` 로 발언이 확정된 **뒤에** 조각이 한 통 더
        도착하고, 러너의 스냅샷은 그것을 확정본 끝에 한 번 더 붙입니다.
        """
        self.cancel()
        await self._flush()
