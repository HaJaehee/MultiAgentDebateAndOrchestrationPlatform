"""모듈 간 의존 방향 검증.

`app/`의 패키지는 아래 방향으로만 의존합니다. 역방향 import 하나가 순환 참조를 만들고, 그
순환을 함수 내부 import로 가리면 어디가 무엇에 의존하는지 파악하기 어려워집니다. 그래서
함수 내부 import도 동일하게 검사합니다(`TYPE_CHECKING` 블록만 제외합니다).

    화면 (ui · trial · easy)  ──▶  orchestration  ──▶  agents  ──▶  mcp  ──▶  config
                                     │                   │
                                     └──────────▶  database  ◀────┘

- 토론 엔진 측(orchestration · agents · mcp · database · config)은 화면도, NiceGUI도 모릅니다.
  그래야 브라우저 연결이 끊겨도 토론이 백그라운드에서 완료됩니다.
- 화면 패키지끼리는 서로 참조하지 않습니다. 함께 쓰는 것은 `app.ui.shared`와
  `app.ui.components`에, 화면이 아닌 것은 아래 계층(`app.agents.draft`·`app.agents.catalog`)에 둡니다.
- `app/` 바로 아래에는 모두를 조립하는 `app.main` 만 둡니다. 엔진 바깥의 모듈은 세 층의 패키지에 있습니다:
  잎(`app.common`·`app.mermaid`), 엔진 보조(`app.workdir`), 엔진 위 서비스(`app.services`).
  엔진 측이 부르는 것은 앞의 둘뿐이고, 엔진 위의 서비스는 화면을 모릅니다.
- `app.agents.llm`(LLM 호출)은 `app.agents.models`(모델 목록·연결 점검·상태 판)를 모릅니다. 반대 방향만 있습니다.
- 그리는 모듈(`VIEWS`)은 DB 를 모릅니다. SQLAlchemy 도, DB 세션도, ORM 모듈도 import 하지 않고 기록은 컨트롤러로만
  읽고 씁니다 — 대화 `SessionRecords`, 턴 `TurnRecords`, 사용량 `UsageRecords`(`app.services`), 체험
  `TrialRecords`(`app.trial.records`), 쉬운 화면 `EasyRecords`(`app.easy.records`). 컨트롤러는 동작 하나마다 DB 세션을
  열고 닫으며 일반 값만 돌려줍니다. 타입 표기에만 쓰는 ORM 클래스는 `TYPE_CHECKING` 블록에서 가져옵니다.

`KNOWN_VIOLATIONS`는 인지한 상태로 남겨 둔 예외 목록입니다 (현재는 없습니다). 줄이기만 하고 늘리지 않습니다.
해결되어 사라진 항목이 목록에 남아 있으면 그것도 실패로 알립니다.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterator, Set, Tuple

APP = Path(__file__).resolve().parents[1] / "app"

SCREENS = ("app.ui", "app.trial", "app.easy")

# `app.ui`의 두 갈래. 새 모듈은 반드시 어느 한쪽에 분류해야 합니다 (`test_every_ui_module_is_classified`).
EXPERT_UI = (
    "app.ui.expert", "app.ui.personas_page", "app.ui.graph_page",
    "app.ui.components.roster", "app.ui.components.sidebar", "app.ui.components.artifact_viewer",
    "app.ui.components.workspace_download", "app.ui.components.access_token", "app.ui.components.graph_canvas",
    "app.ui.components.turn_changes", "app.ui.compare_page", "app.ui.components.skill_draft_dialog",
    "app.ui.components.code_compare", "app.ui.components.usage_chart",
    "app.ui.components.graph_builder_dialog", "app.ui.focus", "app.ui.mobile", "app.ui.changes",
    "app.ui.components.agent_library", "app.ui.library_page", "app.ui.packs_page",
    # 발언 모아 보기·파일 변경 내역·휴대폰 대화 화면·3D 토론장의 공통 골격.
    "app.ui.side_window", "app.ui.stage",
)
SHARED_UI = (
    "app.ui.shared", "app.ui.run_binding", "app.ui.attention", "app.ui.components.chat_feed",
    "app.ui.components.model_status",
    "app.ui.components.agent_appearance", "app.ui.components.decision_picker", "app.ui.components.model_picker",
    "app.ui.components.model_choice", "app.ui.components.quiet_splitter",
    "app.ui.math_markdown",
    "app.ui.clipboard", "app.ui.theme", "app.ui.mermaid_export", "app.ui.mention_input",
    "app.ui.diagnostics_script", "app.ui.components.agent_builder_chat", "app.ui.feed_messages",
    # 피드의 쓰기 도구 카드에서 파일 변경 diff를 렌더링합니다 (ADR-066).
    "app.ui.components.diff_viewer",
)
# 그리는 모듈. 전문가 화면 전체, 체험·쉬운 화면의 페이지, 체험 로그인 폼.
VIEWS = ("app.ui", "app.trial.pages", "app.trial.web", "app.easy.pages")
# 그리는 모듈이 모르는 것: SQLAlchemy, DB 세션·ORM, 체험·쉬운 화면의 ORM 모듈.
DB_ACCESS = ("sqlalchemy", "app.database", "app.trial.models", "app.easy.models")
ENGINE_SIDE = ("app.orchestration", "app.agents", "app.mcp", "app.database", "app.config")

# 엔진 바깥 모듈의 세 층. `app/` 에 새 패키지를 만들면 화면·엔진 측·이 세 층 중 하나에 넣습니다
# (`test_every_top_level_package_is_classified`).
# 잎: 다른 `app` 패키지를 모르는 작은 도구 (이벤트 이름, 예외 분류, 경로, 예약 이름, 시각, 도구 규칙 문법, 접속 토큰,
# Mermaid 검사·내보내기). 설정(`app.config`)도 잎에 기대므로 잎은 설정을 부르지 않습니다. 누구나 부릅니다.
LEAVES = ("app.common", "app.mermaid")
# 엔진 보조: 엔진 측(토론·에이전트)이 부르는 작업 공간 도구 (파일 색인·@언급, 턴 체크포인트). 설정과 MCP 까지만 압니다.
ENGINE_SUPPORT = ("app.workdir",)
# 엔진 위 서비스: 토론 엔진을 조립해 쓰는 API·헤드리스 실행·분기·내보내기 등. 화면과 `app.main` 은 모릅니다.
SERVICES = ("app.services",)

# (호출하는 쪽 접두어, 참조가 금지된 접두어 목록)
RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("app.orchestration", SCREENS + ("app.main",)),
    ("app.agents", SCREENS + ("app.main", "app.orchestration")),
    ("app.mcp", SCREENS + ("app.main", "app.orchestration", "app.agents")),
    ("app.database", SCREENS + ("app.main", "app.orchestration", "app.agents", "app.mcp")),
    ("app.config", SCREENS + ("app.main", "app.orchestration", "app.agents", "app.mcp", "app.database")),
    # 엔진은 조립만 담당합니다. 단계 실행기와 서비스는 엔진을 역참조하지 않습니다.
    ("app.orchestration.phases", ("app.orchestration.engine", "app.orchestration.run.runner")),
    ("app.orchestration.context", ("app.orchestration.engine", "app.orchestration.phases")),
    ("app.orchestration.recording", ("app.orchestration.engine", "app.orchestration.phases",
                                     "app.orchestration.speaking", "app.orchestration.memory.conversation")),
    ("app.orchestration.speaking.speech", ("app.orchestration.engine", "app.orchestration.phases")),
    ("app.orchestration.memory.conversation", ("app.orchestration.engine", "app.orchestration.phases")),
    ("app.orchestration.turn_setup", ("app.orchestration.engine", "app.orchestration.phases")),
    # 토론의 부품 패키지(그래프·대화 기억·사람의 개입·발언)는 엔진·단계 실행기·백그라운드 실행기 아래에 있습니다.
    *((part, ("app.orchestration.engine", "app.orchestration.phases", "app.orchestration.run"))
      for part in ("app.orchestration.graphs", "app.orchestration.memory", "app.orchestration.gates",
                   "app.orchestration.speaking")),
    # 쉬운 화면은 체험 사이트(방문자 로그인·경로·표) 위에서 동작합니다. 체험 쪽은 쉬운 화면을 모르고,
    # 쉬운 화면은 체험 화면(`app.trial.pages`)을 참조하지 않습니다. 둘 다 전문가 화면을 모릅니다.
    ("app.trial", ("app.easy",) + EXPERT_UI),
    ("app.easy", ("app.trial.pages",) + EXPERT_UI),
    # 화면 공용 컴포넌트는 어느 화면에도 의존하지 않습니다.
    *((shared, ("app.trial", "app.easy") + EXPERT_UI) for shared in SHARED_UI),
    # 전문가 화면은 쉬운 화면도 체험 화면도 모릅니다. 대화로 에이전트 만들기의 기반 모듈은 하위 계층에 있습니다
    # (`app.agents.draft`·`app.agents.catalog`·`app.ui.components.agent_builder_chat`).
    *((expert, ("app.trial", "app.easy")) for expert in EXPERT_UI),
    # 플러그인 로더는 전략과 호스트 도구 위에 있습니다. 토론 엔진 측은 등록된 결과만 참조합니다.
    # 엔진 측은 엔진 위 서비스(플러그인 로더 포함)를 부르지 않습니다.
    *((engine, SERVICES) for engine in ENGINE_SIDE),
    # 엔진 바깥 모듈의 세 층.
    *((leaf, SCREENS + ("app.main", "app.orchestration", "app.agents", "app.mcp", "app.database", "app.config")
       + ENGINE_SUPPORT + SERVICES) for leaf in LEAVES),
    *((support, SCREENS + ("app.main", "app.orchestration", "app.agents") + SERVICES)
      for support in ENGINE_SUPPORT),
    *((service, SCREENS + ("app.main",)) for service in SERVICES),
    # 그리는 모듈은 DB 를 모릅니다. 기록은 컨트롤러로만 읽고 씁니다.
    *((view, DB_ACCESS) for view in VIEWS),
    # LLM 호출은 모델 관리(목록·점검·상태 판)를 모릅니다. 모델 관리가 LLM 호출을 씁니다.
    ("app.agents.llm", ("app.agents.models",)),
)

# 토론 엔진 측은 NiceGUI를 import하지 않습니다. 로스터의 상태 객체와 세 서비스(조회·쓰기·반영)도 UI 없이 동작합니다.
NO_NICEGUI = ENGINE_SIDE + (
    "app.ui.components.roster.state",
    "app.services.roster_reads", "app.services.roster_writes", "app.services.roster_apply",
)

# 큰 화면 컴포넌트의 하위 모듈이 참조할 수 있는 범위. 하위 모듈끼리는 서로를 직접 참조하지 않으며,
# 조립 파일(`control.py`, `feed.py`)이 연결하고 나머지는 생성자로 전달받는 상태·서비스·콜백만 사용합니다.
COMPONENT_SIBLINGS = {
    "app.ui.components.roster": (
        "control", {"common", "state", "changes", "widgets", "builder_dialog", "add_agent_dialog"},
    ),
    "app.ui.components.chat_feed": (
        "feed", {"common", "rounds", "scroll", "comments", "card_updates", "card_folding", "speech_card", "tool_cards"},
    ),
}

# 아직 남은 위반: (호출하는 모듈, 금지된 대상 모듈). 줄이기만 합니다.
KNOWN_VIOLATIONS: Set[Tuple[str, str]] = set()


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(APP.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_type_checking(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _imports(tree: ast.AST, module: str, is_package: bool) -> Iterator[str]:
    """모듈이 import하는 대상 이름(절대 경로)을 순회합니다. `TYPE_CHECKING` 블록은 건너뜁니다."""
    stack = [tree]
    while stack:
        node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.If) and _is_type_checking(child):
                stack.extend(child.orelse)
                continue
            if isinstance(child, ast.Import):
                for alias in child.names:
                    yield alias.name
            elif isinstance(child, ast.ImportFrom):
                if child.level:
                    base = module.split(".")
                    if not is_package:
                        base = base[:-1]
                    base = base[: len(base) - (child.level - 1)]
                    target = ".".join(base + ([child.module] if child.module else []))
                else:
                    target = child.module or ""
                yield target
                # `from app.x import y`의 `y`가 서브모듈일 수 있습니다.
                for alias in child.names:
                    yield f"{target}.{alias.name}"
            stack.append(child)


def _under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def collect() -> Dict[str, Set[str]]:
    graph: Dict[str, Set[str]] = {}
    for path in APP.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        graph[module] = set(_imports(tree, module, path.name == "__init__.py"))
    return graph


def violations() -> Set[Tuple[str, str]]:
    found: Set[Tuple[str, str]] = set()
    for module, targets in collect().items():
        for source, banned in RULES:
            if not _under(module, source):
                continue
            for target in targets:
                hit = next((b for b in banned if _under(target, b)), None)
                if hit:
                    found.add((module, hit))
        if any(_under(module, p) for p in NO_NICEGUI):
            if any(_under(t, "nicegui") for t in targets):
                found.add((module, "nicegui"))
    return found


def test_no_new_layer_violations():
    new = sorted(violations() - KNOWN_VIOLATIONS)
    assert not new, "의존 방향에 어긋나는 import가 새로 생겼습니다:\n" + "\n".join(
        f"  {a} → {b}" for a, b in new
    )


def test_every_ui_module_is_classified():
    """`app.ui`의 모듈은 전문가 화면이거나 화면 공용 컴포넌트입니다. 어느 쪽인지 분류해야 규칙이 적용됩니다."""
    loose = sorted(
        m for m in collect()
        if _under(m, "app.ui") and m not in ("app.ui", "app.ui.components")
        and not any(_under(m, p) for p in EXPERT_UI + SHARED_UI)
    )
    assert not loose, f"EXPERT_UI나 SHARED_UI에 분류해 주세요: {loose}"


def test_every_top_level_package_is_classified():
    """`app/` 바로 아래에는 `app.main` 만 모듈로 두고, 패키지는 화면·엔진 측·세 층 중 하나에 속합니다."""
    graph = collect()
    packages = {"app." + p.name for p in APP.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    roots = {m for m in graph if m.count(".") == 1 and m not in packages}
    assert roots == {"app.main"}, f"app/ 바로 아래의 모듈은 app.main 하나입니다. 층에 맞는 패키지로 옮겨 주세요: {sorted(roots - {'app.main'})}"
    known = set(SCREENS + ENGINE_SIDE + LEAVES + ENGINE_SUPPORT + SERVICES)
    loose = sorted(packages - known)
    assert not loose, f"SCREENS·ENGINE_SIDE·LEAVES·ENGINE_SUPPORT·SERVICES 중 하나에 분류해 주세요: {loose}"


def test_components_do_not_import_each_other():
    """하위 컴포넌트는 공용 모듈만 참조합니다. 다른 컴포넌트가 필요하면 생성자로 콜백을 받습니다."""
    found = []
    graph = collect()
    for package, (assembler, allowed) in COMPONENT_SIBLINGS.items():
        siblings = {m.rsplit(".", 1)[1] for m in graph if m.startswith(package + ".")}
        for module, targets in graph.items():
            if not module.startswith(package + ".") or module.endswith("." + assembler):
                continue
            own = module.rsplit(".", 1)[1]
            for target in targets:
                if target.startswith(package + "."):
                    name = target[len(package) + 1:].split(".")[0]
                    if name in siblings and name not in allowed and name != own:
                        found.append(f"{module} → {name}")
    assert not found, "컴포넌트끼리 직접 의존하고 있습니다:\n" + "\n".join(sorted(set(found)))


def test_ui_components_are_composed_not_mixed():
    """로스터와 피드의 클래스는 mixin으로 한 객체를 구성하지 않습니다.

    한 객체를 여러 파일로 나누면 파일 하나를 독립적으로 읽을 수도, 테스트할 수도 없습니다 — 다른 파일에서 정의한
    속성에 의존하기 때문입니다. 상속은 단일 상속만 허용합니다 (`FormBuilderChat(BuilderChat)`).
    """
    found = []
    for directory in (APP / "ui" / "components",):
        for path in directory.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ClassDef) and (node.name.endswith("Mixin") or len(node.bases) > 1):
                    found.append(f"{path.relative_to(APP)}: {node.name}")
    assert not found, "\n".join(found)


def test_known_violations_are_still_real():
    """해결되어 사라진 위반은 목록에서도 제거합니다 — 그래야 목록이 줄어든 것을 확인할 수 있습니다."""
    stale = sorted(KNOWN_VIOLATIONS - violations())
    assert not stale, "이미 사라진 위반이 KNOWN_VIOLATIONS에 남아 있습니다:\n" + "\n".join(
        f"  {a} → {b}" for a, b in stale
    )
