"""셸 문법 없는 명령 실행 도구(`run_command`, ADR-065)의 순수 보안 판정 보조 계층.

`app/mcp/policy.py`가 비대해지지 않도록 `cmd(...)` 규칙 매칭, 셸 우회 호출 탐지,
승인 카드용 명령 페이로드 구성 로직을 순수 함수로 분리해 둡니다.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from app.common.tool_rules import WIN_EXEC_EXTS, Rule, normalize_program_stem

CMD = "cmd"
SHELL_BYPASS_RULE = "fixed:shell_bypass"

# 셸 문법 없는 도구로 셸 자체를 호출해 우회하는 프로그램 목록 (ADR-065).
SHELL_PROGRAMS: FrozenSet[str] = frozenset({
    "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "dash", "ash",
    "csh", "tcsh", "fish", "ksh", "wsl",
    "mshta", "wscript", "cscript", "rundll32", "regsvr32",
})

# 인터프리터로 임의 인라인 코드를 실행하는 플래그 (단, `python -m pytest` 등은 허용 가능).
INLINE_EVAL_FLAGS: Dict[str, FrozenSet[str]] = {
    "python": frozenset({"-c"}),
    "python3": frozenset({"-c"}),
    "pythonw": frozenset({"-c"}),
    "py": frozenset({"-c"}),
    "node": frozenset({"-e", "--eval", "-p", "--print"}),
    "nodejs": frozenset({"-e", "--eval", "-p", "--print"}),
    "deno": frozenset({"eval"}),
    "bun": frozenset({"-e", "--eval", "-p", "--print"}),
    "ruby": frozenset({"-e"}),
    "perl": frozenset({"-e", "-E"}),
    "php": frozenset({"-r"}),
}

_SHORT_FLAG_PREFIX_RE = re.compile(r"^-[ceprE][='\"\s]")


@dataclass(frozen=True)
class CommandCall:
    """`run_command` 호출 하나에서 뽑은 정규화 명령 정보."""

    raw_program: str
    program_stem: str
    args: Tuple[str, ...]
    cwd: str = "."
    shell_bypass_reason: str = ""

    @property
    def cmdline(self) -> str:
        parts = [self.program_stem] + list(self.args) if self.program_stem else list(self.args)
        return " ".join(p for p in parts if p)


def _matches_inline_flag(arg: str, flags: FrozenSet[str]) -> bool:
    if arg in flags:
        return True
    for flag in flags:
        if flag.startswith("--") and arg.startswith(flag + "="):
            return True
        if len(flag) == 2 and flag.startswith("-") and arg.startswith(flag) and _SHORT_FLAG_PREFIX_RE.match(arg):
            return True
    return False


def detect_shell_bypass(stem: str, args: Sequence[str]) -> str:
    """셸 프로그램 직접 호출 또는 인터프리터 인라인 코드 실행이면 사유를 반환합니다."""
    if not stem:
        return ""
    if stem in SHELL_PROGRAMS:
        return f"셸 프로그램 `{stem}` 직접 호출은 허용 규칙으로 풀리지 않고 늘 확인합니다."
    flags = INLINE_EVAL_FLAGS.get(stem)
    if not flags:
        return ""
    for arg in args:
        if arg == "--":
            break
        if _matches_inline_flag(arg, flags):
            return f"인라인 코드 실행(`{stem} {arg}`)은 허용 규칙으로 풀리지 않고 늘 확인합니다."
    return ""


def parse_command_args(raw: Any) -> Tuple[str, ...]:
    if isinstance(raw, (list, tuple)):
        return tuple(str(v) for v in raw)
    if isinstance(raw, str) and raw.strip():
        return (raw,)
    return ()


def build_command_call(
    arguments: Mapping[str, Any],
    workspace: Path,
    resolve_path_fn: Callable[[str, Path], Tuple[str, str, bool]],
) -> Tuple[CommandCall, Optional[str]]:
    """`run_command` 인자를 `CommandCall`과 (비어 있지 않을 때의) `raw_cwd`로 정리합니다."""
    raw_program = str(arguments.get("program") or "").strip()
    stem = normalize_program_stem(raw_program)
    args = parse_command_args(arguments.get("args"))
    raw_cwd = str(arguments.get("cwd") or "").strip()
    cwd_display = "."
    if raw_cwd:
        shown, _abs, _inside = resolve_path_fn(raw_cwd, workspace)
        cwd_display = shown or "."
    bypass = detect_shell_bypass(stem, args)
    return CommandCall(
        raw_program=raw_program,
        program_stem=stem,
        args=args,
        cwd=cwd_display,
        shell_bypass_reason=bypass,
    ), (raw_cwd or None)


def _split_fallback(target: str) -> Tuple[str, Tuple[str, ...]]:
    text = (target or "").strip()
    if not text:
        return "", ()
    try:
        tokens = shlex.split(text, posix=True)
    except ValueError:
        tokens = text.split()
    if not tokens:
        return "", ()
    return normalize_program_stem(tokens[0]), tuple(tokens[1:])


def cmd_matches(rule: Rule, target: str, cmd: Optional[CommandCall] = None) -> bool:
    """`cmd(...)` 규칙이 해당 명령 호출에 일치하는지 판정합니다 (토큰 경계 기준)."""
    if rule.matches_all and rule.regex is None:
        return True
    if rule.regex is not None:
        return bool(target) and bool(rule.regex.search(target))
    stem, args = (cmd.program_stem, cmd.args) if cmd is not None else _split_fallback(target)
    if not stem or stem != rule.cmd_program:
        return False
    if not rule.cmd_args:
        return True
    if len(args) < len(rule.cmd_args):
        return False
    return tuple(args[: len(rule.cmd_args)]) == rule.cmd_args


def suggest_cmd_rule(cmd: Optional[CommandCall], fallback_identity: str) -> str:
    """이 명령을 가리키는 가장 좁은 `cmd(...)` 규칙 제안."""
    if cmd is None or not cmd.program_stem:
        return f"mcp({fallback_identity})"
    if cmd.args:
        first = cmd.args[0]
        if (
            first
            and not first.startswith("-")
            and not any(ch in first for ch in ("/", "\\", ":", " ", "\t", "\n"))
            and len(first) <= 32
        ):
            return f"cmd({cmd.program_stem} {first})"
    return f"cmd({cmd.program_stem})"


def resolve_display_program(raw_program: str, workspace: Path) -> str:
    """승인 카드 표시용 실행 파일 절대 경로 (호스트 기준 최선 추정)."""
    raw = (raw_program or "").strip()
    if not raw:
        return "(지정되지 않음)"
    if "/" in raw or "\\" in raw or (len(raw) >= 2 and raw[1] == ":"):
        p = Path(raw)
        candidate = p if p.is_absolute() else (workspace / raw)
        resolved = Path(os.path.normpath(str(candidate)))
        if resolved.is_file():
            return str(resolved)
        if os.name == "nt" and not resolved.suffix:
            for ext in WIN_EXEC_EXTS:
                alt = resolved.with_suffix(ext)
                if alt.is_file():
                    return str(alt)
        return str(resolved)
    found = shutil.which(raw)
    return str(Path(found).resolve()) if found else "(실행 시 PATH에서 탐색)"


def approval_command_payload(cmd: CommandCall, workspace: Path) -> Dict[str, Any]:
    """승인 카드에 전달할 구조화 명령 표시 정보 (ADR-065)."""
    return {
        "program": cmd.raw_program,
        "resolved_path": resolve_display_program(cmd.raw_program, workspace),
        "args": list(cmd.args),
        "cwd": cmd.cwd or ".",
        "shell_bypass": bool(cmd.shell_bypass_reason),
        "shell_bypass_reason": cmd.shell_bypass_reason,
    }
