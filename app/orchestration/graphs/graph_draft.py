"""오케스트레이터의 동적 실행 그래프 생성 모듈 (프롬프트, 파싱, 정합성 검증) (ADR-034).

적응형 그래프 토론(Adaptive Graph Debate) 전략에서 오케스트레이터는 목표 분석 후 이번 턴에 적합한 실행 그래프를 JSON 형태로 동적 생성합니다.
기준 그래프가 지정되어 있다면 이를 기반으로 변형 및 최적화합니다.

생성된 동적 그래프 역시 정적 그래프와 동일한 스키마 검증(`validate_graph`)을 거치며 안전장치가 적용됩니다:
* 누락되기 쉬운 시작/합성 노드, 엣지 ID, 핀 식별자, 배리어 합류 조건을 자동 보정합니다.
* 비용 폭증을 방지하기 위해 최대 노드 수(`MAX_DRAFT_NODES`) 및 최대 호출 수(`MAX_DRAFT_CALLS`) 상한을 엄격히 적용합니다.

본 모듈은 순수 변환/검증 로직만 담당하며, 실제 LLM 호출은 `phases/graph_drafting.py`에서 수행합니다.
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.agents.llm.reasoning import strip_reasoning_trace
from app.orchestration.prompt_language import REPLY_IN_USER_LANGUAGE
from app.orchestration.graphs.graph import (
    CARRY_LABELS,
    GraphReport,
    GraphSpec,
    graph_from_card_order,
    parse_graph,
    validate_graph,
)

# 응답이 틀렸을 때 틀린 곳을 알려 주고 다시 받는 횟수까지 포함한 시도 수.
DRAFT_ATTEMPTS = 2
# 시작·최종 합성을 뺀 노드 수의 상한. 사람이 읽고 말 수 있는 크기여야 합니다.
MAX_DRAFT_NODES = 12
# 한 턴의 최악 호출 수 상한 (`GraphReport.max_calls`). 그린 그래프가 비용을 정하게 두지 않습니다.
MAX_DRAFT_CALLS = 40
DRAFT_PROMPT_MARKER = "[Draw the execution graph]"

_NODE_FIELDS = ("id", "type", "label", "agent", "instruction", "question", "default", "wait", "max_visits", "sees")

# 응답으로 수신할 그래프의 노드 및 엣지(선) 규격입니다. 적응형 그래프와 대화형 워크플로 빌더(`workflow_builder.py`)가
# 동일한 가이드를 공유합니다. 규격이 변경될 경우 이곳 한 곳만 수정합니다.
GRAPH_FORMAT_GUIDE = (
    "Node types:\n"
    '- agent: one specialist speaks. "agent" is its key, "label" a short name, "instruction" the concrete '
    'instruction for this turn.\n'
    '- merge: the orchestrator merges the incoming speeches into one. Use it to join branches that split.\n'
    '- gate: the orchestrator judges yes or no. "question" is required; "default" is the branch to take when '
    'the verdict cannot be read.\n'
    "- Start and final synthesis already exist as the nodes with ids start and end. Only use those ids in "
    "edges.\n\n"
    "Edge: {\"from\": node id, \"to\": node id, \"port\": \"yes\"|\"no\" (only for edges leaving a gate), "
    "\"carry\": \"full\" (whole text, default)|\"digest\" (gist only)|\"refs\" (long code as references)}"
)


@dataclass
class GraphDraft:
    spec: GraphSpec
    reason: str = ""


def draft_view(spec: GraphSpec) -> Dict[str, Any]:
    """답으로 받는 모양과 같은 모양의 그래프. 기준 그래프를 프롬프트에 실을 때 씁니다."""
    nodes = []
    for node in spec.nodes:
        if node.type in ("start", "end"):
            continue
        item = {k: v for k, v in node.dump().items() if k in _NODE_FIELDS}
        nodes.append(item)
    edges = []
    for edge in spec.edges:
        item = {"from": edge.source[0], "to": edge.target[0]}
        if edge.source[1] != "out":
            item["port"] = edge.source[1]
        if edge.carry != "full":
            item["carry"] = edge.carry
        edges.append(item)
    return {"name": spec.name, "nodes": nodes, "edges": edges}


def draft_prompt(
    *,
    goal: str,
    record: str,
    plan: str,
    roster: str,
    max_rounds: int,
    parallel_limit: int,
    base: Optional[GraphSpec] = None,
    previous: str = "",
    errors: Sequence[str] = (),
) -> List[Dict[str, str]]:
    """그래프를 그려 달라는 프롬프트. `errors` 가 있으면 앞선 답(`previous`)의 틀린 곳을 알려 줍니다."""
    base_block = (
        "[Base graph] The user picked this graph for the conversation. **Adapt it** to this task. Leave "
        "alone any part with no reason to change, and if it is already enough, answer with it as is.\n"
        f"{json.dumps(draft_view(base), ensure_ascii=False)}\n\n"
        if base is not None else ""
    )
    retry_block = (
        "[Problems in your previous answer] Fix the problems below and write the whole graph again.\n"
        + "\n".join(f"- {e}" for e in errors)
        + f"\n\n[Previous answer]\n{previous[:4000]}\n\n"
        if errors else ""
    )
    content = (
        f"{DRAFT_PROMPT_MARKER} Draw, as a graph, the flow this turn of the multi-agent debate will follow.\n\n"
        f"[Goal]\n{goal}\n\n"
        f"{record}"
        f"[This turn's plan]\n{plan or '(no plan)'}\n\n"
        f"[Specialists you can use]\n{roster}\n\n"
        f"{base_block}"
        f"{retry_block}"
        f"{GRAPH_FORMAT_GUIDE}\n\n"
        "Rules:\n"
        "- Fit the nature of the task. Keep simple work short — one or two specialists may be enough. Run in "
        f"parallel only work that needs no one else's result (at most {parallel_limit} at once), and chain work "
        "in sequence when a later step uses an earlier result.\n"
        "- Join split branches with a merge, then send them to the final synthesis.\n"
        "- An edge that goes back must pass through a gate. Make a loop only when review may really find "
        "something to fix.\n"
        f"- A node is called at most {max_rounds} times per turn. Apart from start and final synthesis, use at "
        f"most {MAX_DRAFT_NODES} nodes.\n"
        "- Use only specialists on the list above. If the user approved a task assignment, do not leave any of "
        "its specialists out.\n"
        f"- {REPLY_IN_USER_LANGUAGE}\n\n"
        "Answer only in this JSON format:\n"
        '{"name": "graph name", "reason": "why you chose this flow, in one or two sentences", '
        '"nodes": [{"id": "design", "type": "agent", "agent": "agent_key", "label": "Design", "instruction": "..."}], '
        '"edges": [{"from": "start", "to": "design"}, {"from": "design", "to": "end"}]}'
    )
    return [{"role": "user", "content": content}]


def _endpoint(raw: Any) -> Tuple[str, Optional[str]]:
    """선의 한쪽 끝. `"design"` 도, 파일 형식의 `["design", "out"]` 도 받습니다."""
    if isinstance(raw, (list, tuple)) and raw:
        return str(raw[0]), (str(raw[1]) if len(raw) > 1 else None)
    return str(raw or ""), None


def _clean_nodes(raw_nodes: Iterable[Any], max_visits: int) -> List[Dict[str, Any]]:
    nodes: List[Dict[str, Any]] = []
    for raw in raw_nodes:
        if not isinstance(raw, dict):
            continue
        node = {k: raw[k] for k in _NODE_FIELDS if raw.get(k) not in (None, "")}
        node["id"] = str(node.get("id") or "")
        if node["id"] in ("start", "end"):
            node.setdefault("type", node["id"])
        if "max_visits" in node:
            try:
                node["max_visits"] = max(1, min(int(node["max_visits"]), max_visits))
            except (TypeError, ValueError):
                del node["max_visits"]
        nodes.append(node)
    types = {n.get("type") for n in nodes}
    if "start" not in types:
        nodes.insert(0, {"id": "start", "type": "start", "label": "시작"})
    if "end" not in types:
        nodes.append({"id": "end", "type": "end", "label": "최종 합성"})
    return nodes


def _clean_edges(raw_edges: Iterable[Any], node_types: Dict[str, Any]) -> List[Dict[str, Any]]:
    edges: List[Dict[str, Any]] = []
    for raw in raw_edges:
        if not isinstance(raw, dict):
            continue
        source, source_port = _endpoint(raw.get("from"))
        target, _target_port = _endpoint(raw.get("to"))
        port = "out"
        if node_types.get(source) == "gate":
            # 판정의 갈래를 빠뜨렸으면 그대로 둡니다 — 검사가 "출력 핀 out 이 없습니다" 로 알려 줍니다.
            port = str(raw.get("port") or source_port or "out").strip().lower()
        carry = raw.get("carry")
        edges.append({
            "id": f"e{len(edges) + 1}",
            "from": [source, port],
            "to": [target, "in"],
            "carry": carry if carry in CARRY_LABELS else "full",
        })
    return edges


def parse_draft(content: str, graph_id: str, max_visits: int) -> GraphDraft:
    """응답에서 그래프를 읽습니다. 읽을 수 없으면 사람이 읽을 문장의 ValueError.

    문장은 다시 그려 달라는 프롬프트에도 그대로 들어갑니다.
    """
    text = strip_reasoning_trace(content or "")
    block = re.search(r"\{.*\}", text, re.DOTALL)
    if block is None:
        raise ValueError("응답에 JSON 이 없습니다")
    try:
        data = json.loads(block.group(0))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"JSON 을 읽지 못했습니다 ({exc})") from exc
    spec = spec_from_draft(data, graph_id, max_visits)
    return GraphDraft(spec=spec, reason=str(data.get("reason") or "").strip())


def spec_from_draft(data: Any, graph_id: str, max_visits: int) -> GraphSpec:
    """초안 형태의 딕셔너리(`draft_view`와 동일한 구조)를 `GraphSpec` 객체로 변환합니다. 형식이 올바르지 않으면 직관적인 설명의 ValueError를 발생시킵니다.

    누락되기 쉬운 필수 요소를 자동으로 보완합니다 — 시작·최종 합성 노드, 선 ID, 포트 이름, 분기를 모으는 취합 노드의 '모두 대기(wait: all)'.
    응답 전체 텍스트에서 JSON을 탐색하지는 않습니다. 여러 블록이 포함된 응답(`workflow_builder`)의 경우 사전에 블록을 추출한 뒤
    이 함수를 호출해야 합니다.
    """
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list) or not isinstance(data.get("edges"), list):
        raise ValueError("nodes 와 edges 목록이 없습니다")

    nodes = _clean_nodes(data["nodes"], max_visits)
    edges = _clean_edges(data["edges"], {n["id"]: n.get("type") for n in nodes})
    # 갈라진 갈래를 모으는 취합은 "모두 기다림" 이 기본입니다. 비워 두면 먼저 도착한 갈래만 보고 취합합니다.
    # 판정의 예·아니오 두 갈래가 모이는 자리는 빼야 합니다 — 둘은 함께 오지 않습니다.
    sources = {n["id"]: n.get("type") for n in nodes}
    for node in nodes:
        if node.get("type") == "merge" and "wait" not in node:
            incoming = [e for e in edges if e["to"][0] == node["id"] and sources.get(e["from"][0]) != "gate"]
            if len(incoming) > 1:
                node["wait"] = "all"

    return parse_graph({
        "id": graph_id,
        "name": str(data.get("name") or "오케스트레이터 그래프").strip()[:80],
        "nodes": nodes,
        "edges": edges,
    })


def draft_report(spec: GraphSpec, candidates: Iterable[str], max_rounds: int) -> GraphReport:
    """그린 그래프를 돌려도 되는지. 사람이 그린 그래프의 검사에 비용 상한을 더합니다."""
    report = validate_graph(spec, {key: True for key in candidates}, default_max_visits=max_rounds)
    if not spec.agent_keys():
        report.errors.append("전문가 노드가 하나도 없습니다")
    working = sum(1 for n in spec.nodes if n.type in ("agent", "merge", "gate"))
    if working > MAX_DRAFT_NODES:
        report.errors.append(f"노드가 {working}개입니다 — {MAX_DRAFT_NODES}개까지만 쓰세요")
    if report.max_calls > MAX_DRAFT_CALLS:
        report.errors.append(
            f"최악의 경우 한 턴에 {report.max_calls}번 호출합니다 — {MAX_DRAFT_CALLS}번 이내로 줄이세요"
        )
    return report


def fallback_graph(
    graph_id: str, candidates: Sequence[str], base: Optional[GraphSpec], max_rounds: int,
) -> GraphSpec:
    """그리지 못했을 때 돌 그래프: 쓸 수 있는 기준 그래프, 없으면 카드 순서로 이은 줄."""
    if base is not None and validate_graph(base, {k: True for k in candidates}, default_max_visits=max_rounds).ok:
        return base
    return graph_from_card_order(graph_id, f"카드 순서 · {len(candidates)}명", candidates)


def draft_note(spec: GraphSpec, reason: str, report: GraphReport) -> str:
    """그린 그래프를 기록과 피드에 남기는 문장. 그림은 로스터의 실행 표시가 그립니다."""
    lines = [f"[실행 그래프] **{spec.name or spec.id}**"]
    if reason:
        lines += ["", reason]
    lines.append("")
    lines += _flow_lines(spec)
    lines += ["", f"한 턴에 최대 {report.max_calls}번 호출"]
    lines += [f"- ⚠️ {w}" for w in report.warnings]
    return "\n".join(lines)


def fallback_note(spec: GraphSpec, why: str, report: GraphReport) -> str:
    return "\n".join([
        f"[실행 그래프 작성 실패] {why}",
        "",
        f"대신 “{spec.name or spec.id}” 로 진행합니다.",
        "",
        *_flow_lines(spec),
        "",
        f"한 턴에 최대 {report.max_calls}번 호출",
    ])


def _flow_lines(spec: GraphSpec) -> List[str]:
    """노드마다 "A → B, C" 한 줄. 판정의 갈래는 예/아니오를 붙입니다."""
    names = {n.id: n.display for n in spec.nodes}
    lines: List[str] = []
    for node in spec.nodes:
        for port, label in (("out", ""), ("yes", " (예)"), ("no", " (아니오)")):
            targets = [names.get(e.target[0], e.target[0]) for e in spec.out_edges(node.id, port)]
            if targets:
                lines.append(f"- {node.display}{label} → {', '.join(targets)}")
    return lines
