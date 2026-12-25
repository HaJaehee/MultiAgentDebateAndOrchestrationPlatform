"""도구 루프의 도구를 부른 판 (`ToolRoundMixin`). 루프 본체는 `loop.ToolLoopMixin` 입니다."""

import asyncio
import logging
from typing import Any, Dict, List, Optional

from app.agents.llm import usage as llm_usage, write_diff, write_probe
from app.agents.host_tools import find_host_tool
from app.agents.llm.budget import (
    completion_budget_report,
    limit_reached_notice,
    reasoning_heavy_note,
    truncation_advice,
)
from app.agents.llm.context import effective_max_tokens, estimate_tokens, max_tokens_label
from app.agents.media import MODALITY_LABELS, TOOL_MEDIA_HEADER, is_attachment, modality_of_mime, store_tool_media
from app.agents.llm.tool_compaction import reread_of_compacted
from app.mcp.policy import UNTRUSTED_MEDIA_NOTE, wrap_untrusted
from app.agents.llm.loop_state import ToolLoop
from app.workdir.files import format_size

logger = logging.getLogger(__name__)


TRUNCATED_TOOL_CALL_NOTICE = (
    "[출력 잘림] 직전 도구 호출은 응답 한도(max_tokens={max_tokens})에 걸려 "
    "**인자를 끝까지 쓰지 못한 채 잘렸습니다.** 그래서 그 호출은 의도한 대로 "
    "실행되지 않았습니다 (도구 서버가 인자를 읽지 못했다고 답했을 것입니다).\n"
    "같은 내용을 그대로 다시 보내지 마세요 — 또 같은 자리에서 잘립니다.{advice}"
)


class ToolRoundMixin:
    """도구를 부른 판: 보안 판정, 실행, 기록, 파일 쓰기 확인, 도구가 돌려준 미디어. `LLMCaller` 의 일부입니다."""

    async def _run_tool_round(
        self, loop: ToolLoop, message: Any, tool_calls: List[Any], finish_reason: str
    ) -> None:
        """모델이 부른 도구를 모두 실행하고 결과를 대화에 붙입니다."""
        agent = loop.agent
        # 실행하기 전에 먼저 다 풀어 둡니다. 되돌려 보낼 발언이 **실제로
        # 실행한 인자와 같은 모양**이어야 하기 때문입니다 (`_assistant_turn`).
        parsed = [self._parse_tool_call(tc) for tc in tool_calls]
        # 두 가지를 구분합니다. 예전에는 둘을 하나로 묶어, 인자가 멀쩡히 읽혀
        # 실행까지 된 호출에도 "잘려서 실행되지 않았다" 고 알렸습니다.
        #
        # * 인자를 못 읽었다 — 호출이 실제로 잘렸고 실행되지 않았습니다.
        # * 인자는 읽혔는데 응답이 한도에 닿았다 — 호출은 실행됩니다. 다만
        #   한도에 닿은 자리가 마지막 호출의 끝이라, 그 끝이 잘렸을 수는 있습니다.
        arguments_cut = any(not parsed_ok for _n, _a, _i, parsed_ok in parsed)
        limit_reached = finish_reason == "length" and not arguments_cut
        if arguments_cut or limit_reached:
            spent = completion_budget_report(
                message, tool_calls, parsed,
                estimate_tokens(agent.model, loop.messages), loop.window, loop.schema_tokens,
            )
            if arguments_cut:
                logger.warning(
                    f"Truncated tool call from {agent.name}: "
                    f"finish_reason={finish_reason!r}, "
                    f"max_tokens={effective_max_tokens(agent)}, {spent}"
                )
            else:
                logger.warning(
                    f"Response from {agent.name} reached max_tokens after readable "
                    f"tool call(s); they were executed (the last one may be cut): "
                    f"finish_reason={finish_reason!r}, "
                    f"max_tokens={effective_max_tokens(agent)}, {spent}"
                )

        # Append assistant message with tool calls to context
        loop.messages.append(self._assistant_turn(message, parsed))
        # 도구를 실행하기 전에 남깁니다. 실행 도중 끊기면 무엇을 부르던 중이었는지 압니다.
        await self._save_loop_progress(loop)

        # Execute all requested tool calls
        #
        # 이 구간은 무슨 일이 있어도 예외를 올리지 않습니다. 도구가
        # 실패하면 그 사실을 `role="tool"` 결과로 되돌려 주어야 모델이
        # 읽고 스스로 고칩니다. 여기서 예외를 올리면 발언 전체가
        # LLMUnavailableError 로 덮여, 이미 흘러간 글과 성공한 도구
        # 관측까지 통째로 사라집니다.
        for fn_name, fn_args, call_id, _parsed_ok in parsed:
            await self._run_one_tool(loop, fn_name, fn_args, call_id)
        await self._flush_tool_media(loop)

        # 잘렸다는 사실은 **말로** 알려야 합니다. 도구 서버가 돌려준
        # "Input validation error" 만으로는 모델이 원인을 알 수 없어,
        # 같은 호출을 그대로 다시 시도하다 예산을 태웁니다.
        # 사고가 한도를 크게 먹었으면 "나누어 쓰라" 만으로는 다시 걸립니다.
        # 두 경우 모두 같은 뿌리이므로 같은 한 단락을 덧붙입니다.
        if arguments_cut:
            self._append_budget_notice(
                loop.messages,
                TRUNCATED_TOOL_CALL_NOTICE.format(
                    max_tokens=max_tokens_label(agent),
                    advice=truncation_advice(loop.tools),
                ) + reasoning_heavy_note(message, tool_calls),
            )
        elif limit_reached:
            self._append_budget_notice(
                loop.messages,
                limit_reached_notice(max_tokens_label(agent), parsed[-1][0], loop.tools)
                + reasoning_heavy_note(message, tool_calls),
            )

    async def _run_one_tool(
        self, loop: ToolLoop, fn_name: str, fn_args: Dict[str, Any], call_id: str
    ) -> None:
        """도구 하나: 보안 판정 → 실행 → 기록·알림 → 결과를 대화에 붙이고 남깁니다."""
        agent = loop.agent
        outside = ""
        # 쓰기 도구의 파일 변경 내역 (ADR-066). 실행 직전에 원본을 읽어 두었다가 성공하면 즉시 비교합니다.
        file_change: Optional[Dict[str, Any]] = None
        if not fn_name:
            # 도구 이름조차 못 읽었습니다. 모델에게 그대로 알리고
            # 다음 판으로 넘깁니다 (고아 tool_call 을 남기면 다음
            # 요청이 400 으로 거절됩니다).
            output, status = (
                "이 도구 호출은 이름을 읽을 수 없어 실행하지 못했습니다. "
                "도구 이름과 인자를 다시 정확히 지정해 호출하세요.",
                "error",
            )
            security: Dict[str, Any] = {}
        else:
            # 도구 보안: 허용·묻기·거부. 거부되면 실행하지 않고, 그 이유가 곧
            # 도구 결과가 됩니다 — 모델이 읽고 다른 길을 찾습니다.
            #
            # 내장 호스트 도구는 게이트를 거치지 않습니다. 스킬은 지침 파일만 읽고 권한은
            # `allowed_skills` 와 활성화 설정이 미리 통제합니다. (스킬 안의 스크립트를 실제로
            # **실행**하는 단계는 샌드박스 도구를 거치므로 그 호출이 판정을 받습니다.) 플러그인
            # 호스트 도구는 기본으로 판정을 받습니다 (`HostToolProvider.gated`).
            provider = find_host_tool(fn_name)
            gate = (
                None
                if provider is not None and not provider.gated
                else await self._check_tool_gate(
                    loop.tool_gate, agent, fn_name, fn_args, loop.mcp or self.mcp_manager,
                    tainted_by=tuple(loop.tainted_by),
                )
            )
            if gate is not None and not gate.allowed:
                output, status = gate.output, gate.status or "denied"
            else:
                # 판정을 통과해 이제 실행합니다. 승인을 기다리는 시간은 `tool_approval_requested` 가 이미 알립니다.
                await self._notify_tool_call(agent, loop.on_tool_start, {"tool_name": fn_name})
                await self._note_write_start(loop, fn_name, fn_args, call_id)
                before_write = await self._read_before_write(loop, fn_name, fn_args)
                if reread_of_compacted(loop.messages, fn_name, fn_args):
                    # 압축으로 줄여 둔 읽기를 모델이 다시 호출했습니다. 차단하지 않고 횟수만 집계합니다 — 압축이 수반하는 재읽기 비용입니다(ADR-040).
                    llm_usage.note_tool_context(rereads=1)
                outside = self._outside_source(fn_name, fn_args, loop.mcp)
                output, status = await self._execute_tool_safely(
                    agent, fn_name, fn_args, loop.session_id, loop.mcp, tools=loop.tools, loop=loop,
                )
                # 실행 실패 응답도 외부 내용으로 감쌉니다. 원격 서버가 반환한 오류 메시지(robots.txt 전문 등) 역시 외부 작성 텍스트이기 때문입니다.
                # 단, `denied`는 매니저의 고정 보호에 의해 차단되어 실행되지 않은 호출이므로 제외합니다.
                outside = "" if status == "denied" else outside or getattr(output, "outside", "")
                await self._note_write_end(loop, call_id, status)
                if before_write is not None and status == "success":
                    file_change = await self._describe_write(before_write)
                output = await self._take_tool_media(loop, fn_name, output)
                output = loop.note_direct_call(fn_name, output, status)
            security = gate.audit if gate is not None else {}

        call_log = {
            "tool_name": fn_name or "(unknown)",
            "arguments": fn_args,
            "output": output,
            "status": status,
            "security": security,
        }
        if file_change is not None:
            call_log["file_change"] = file_change
        if outside:
            call_log["outside"] = outside
            if outside not in loop.tainted_by:
                loop.tainted_by.append(outside)
        loop.tool_logs.append(call_log)
        await self._notify_tool_call(agent, loop.on_tool_call, call_log)

        # UI와 DB에는 원문을 기록하고(`call_log`), 보안 래퍼는 모델에게 전달되는 메시지에만 적용합니다.
        loop.messages.append({
            "role": "tool",
            "tool_call_id": call_id,
            "name": fn_name or "unknown_tool",
            "content": wrap_untrusted(output, outside) if outside else output,
        })
        # 도구 하나가 끝날 때마다 남깁니다. 끊기면 그 다음 도구부터 이어 갑니다.
        await self._save_loop_progress(loop)

    async def _note_write_start(
        self, loop: ToolLoop, fn_name: str, fn_args: Dict[str, Any], call_id: str,
    ) -> None:
        """파일 쓰기 도구 실행 직전의 파일 해시 상태를 발언 초안에 영속화합니다 (ADR-046).

        도구 보안 정책 판정을 통과한 직후에 측정합니다. 사용자 승인 대기 중 파일이 변경될 수 있으며 거부된 호출의
        경로는 검증할 필요가 없기 때문입니다. 초안 체크포인트를 사용하지 않는 발언은 재개 대상이 아니므로 건너뜁니다.
        """
        if loop.checkpoint is None:
            return
        runtime = loop.mcp or self.mcp_manager
        tool_meta = getattr(runtime, "tool_meta", None)
        workspace = getattr(runtime, "workspace", None)
        meta = tool_meta(fn_name) if tool_meta is not None and workspace is not None else None
        if meta is None or meta.tool not in write_probe.WRITE_MODES:
            return
        plan = await asyncio.to_thread(write_probe.plan_write, meta, fn_args, workspace)
        if plan is not None:
            loop.open_writes[call_id] = plan
            await self._save_loop_progress(loop)

    async def _read_before_write(
        self, loop: ToolLoop, fn_name: str, fn_args: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """쓰기 도구 실행 직전의 대상 파일 내용을 읽어 둡니다 (`write_diff.read_before`). 비교 대상 호출이 아니거나 조회 중 예외가 발생하면 None을 반환합니다.

        보안 판정을 통과한 직후에 읽습니다. 승인을 기다리는 동안 파일이 바뀌었을 수 있고, 거부된 호출은 비교할 필요가 없기 때문입니다.
        읽기에 실패하더라도 도구 실행은 그대로 진행되며, 해당 호출의 diff만 생략됩니다.
        """
        runtime = loop.mcp or self.mcp_manager
        tool_meta = getattr(runtime, "tool_meta", None)
        workspace = getattr(runtime, "workspace", None)
        meta = tool_meta(fn_name) if tool_meta is not None and workspace is not None else None
        if meta is None or meta.tool not in write_probe.WRITE_MODES:
            return None
        try:
            return await asyncio.to_thread(write_diff.read_before, meta, fn_args, workspace)
        except Exception as exc:  # noqa: BLE001 - diff는 화면 표시용이므로 실패해도 도구 실행을 막지 않습니다
            logger.warning(f"Could not read {fn_name}'s target before writing: {type(exc).__name__}: {exc}")
            return None

    @staticmethod
    async def _describe_write(before: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """성공한 쓰기 도구 호출의 변경 내역을 생성합니다 (`write_diff.describe_change`). 비교 중 오류가 발생하면 None을 반환합니다."""
        try:
            return await asyncio.to_thread(write_diff.describe_change, before)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not compare {before.get('path')} after writing: {type(exc).__name__}: {exc}")
            return None

    @staticmethod
    async def _note_write_end(loop: ToolLoop, call_id: str, status: str) -> None:
        """파일 쓰기 도구 호출이 완료되었을 때 최종 파일 해시를 기록합니다 (후속 루프 초안에 보존)."""
        plan = loop.open_writes.pop(call_id, None)
        if plan is None or status != "success":
            return
        try:
            now = await asyncio.to_thread(write_probe.sha256_of, plan["absolute"])
        except OSError:
            loop.known_files.pop(plan["absolute"], None)
            return
        loop.known_files[plan["absolute"]] = {"path": plan["path"], "sha256": now}

    async def _take_tool_media(self, loop: ToolLoop, fn_name: str, output: str) -> str:
        """도구가 반환한 미디어 파일을 처리하고 모델에 전달할 텍스트 관측 결과를 생성합니다 (`app/mcp/client.py`의 `ToolOutput`).

        에이전트가 지원하는 입력 모달리티인 경우 작업 공간에 저장 후 후속 메시지로 첨부하고, 지원하지 않는 경우 메타데이터 안내만 기록합니다.
        Base64 원시 데이터는 컨텍스트 폭증을 방지하기 위해 텍스트 출력에 직접 포함하지 않습니다.
        """
        media = getattr(output, "media", None)
        if not media:
            return output
        allowed = set(loop.agent.allowed_modalities or ())
        workspace = getattr(loop.mcp or self.mcp_manager, "workspace", None)
        notes: List[str] = []
        for item in media:
            kind = modality_of_mime(item.mime)
            label = MODALITY_LABELS.get(kind, "파일")
            described = f"{label} ({item.mime or '형식 모름'}, {format_size(item.size)})"
            if kind in allowed and workspace:
                try:
                    block = await asyncio.to_thread(store_tool_media, workspace, fn_name, kind, item.mime, item.data)
                except Exception as exc:  # noqa: BLE001 - 파일을 못 풀어도 도구 결과의 글은 남습니다
                    logger.warning(f"Could not store a file returned by {fn_name}: {exc}")
                    notes.append(f"[도구가 {described} 을 돌려주었지만 앱이 받아 두지 못했습니다.]")
                    continue
                loop.tool_media.append(block)
                notes.append(f"[도구가 {described} 을 돌려주었습니다. 바로 다음 메시지에 첨부합니다.]")
            elif kind in MODALITY_LABELS:
                notes.append(
                    f"[도구가 {described} 을 돌려주었습니다. 이 에이전트는 '{label}' 입력을 받도록 설정되어 있지 않아 "
                    f"내용을 볼 수 없습니다. 내용을 본 것처럼 말하지 마세요.]"
                )
            else:
                notes.append(f"[도구가 {described} 을 돌려주었습니다. 모델에게 전달할 수 없는 형식입니다.]")
        return "\n\n".join(part for part in (str(output), *notes) if part)

    async def _flush_tool_media(self, loop: ToolLoop) -> None:
        """현재 라운드에서 수신한 미디어 파일들을 사용자 메시지 첨부 형태로 결합합니다.

        OpenAI 호환 엔드포인트는 `role=tool` 메시지에 순수 텍스트만 허용하므로, 도구 호출 시퀀스가 완료된 직후
        후속 `role=user` 메시지에 멀티모달 콘텐츠 블록으로 첨부합니다.
        """
        if not loop.tool_media:
            return
        # 첨부 미디어는 `user` 메시지로 주입되므로 개별 래퍼로 감쌀 수 없어 헤더 텍스트에 주의 안내를 추가합니다.
        header = f"{TOOL_MEDIA_HEADER} {UNTRUSTED_MEDIA_NOTE}" if loop.tainted_by else TOOL_MEDIA_HEADER
        blocks: List[Dict[str, Any]] = [{"type": "text", "text": header}]
        for block in loop.tool_media:
            if is_attachment(block):
                blocks.append({"type": "text", "text": f"- {block['name']}"})
            blocks.append(block)
        loop.tool_media = []
        loop.messages.append({"role": "user", "content": blocks})
        await self._save_loop_progress(loop)
