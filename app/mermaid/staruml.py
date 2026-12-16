"""Mermaid 다이어그램을 StarUML 5.x/6.x 에서 바로 열 수 있는 `.mdj` JSON 프로젝트로 변환합니다.

`classDiagram` 은 클래스·관계로, `sequenceDiagram` 은 생명선·메시지로, 나머지(flowchart·graph·state 등)는
컴포넌트와 의존 관계로 옮깁니다. 입구는 `convert_mermaid_to_staruml_mdj`.
"""

import base64
import json
import re
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple


def _gen_staruml_id() -> str:
    """StarUML 호환 24자리 Base64 스타일 고유 식별자를 생성합니다."""
    uid = uuid.uuid4().bytes
    encoded = base64.b64encode(uid).decode("ascii").replace("/", "+").replace("=", "")
    return "AAAAAAFF+" + encoded[:15]


class MermaidToStarUMLConverter:
    """Mermaid 다이어그램 스크립트를 StarUML .mdj 프로젝트로 변환합니다."""

    def __init__(self, title: str = "Architecture Diagram"):
        self.title = title or "Architecture Diagram"
        self.project_id = _gen_staruml_id()
        self.model_id = _gen_staruml_id()
        self.diagram_id = _gen_staruml_id()

    def convert(self, mermaid_code: str) -> str:
        """Mermaid 코드를 파싱하여 StarUML .mdj JSON 문자열로 반환합니다."""
        raw_code = (mermaid_code or "").strip()
        lines = [
            line.strip()
            for line in raw_code.splitlines()
            if line.strip() and not line.strip().startswith("%%")
        ]

        if not lines:
            return self._build_empty_project(raw_code)

        first_line = lines[0].lower()
        if first_line.startswith(("classdiagram",)):
            return self._convert_class_diagram(lines, raw_code)
        elif first_line.startswith(("sequencediagram",)):
            return self._convert_sequence_diagram(lines, raw_code)
        else:
            # Flowchart, Graph, State, ER, Architecture 등 기본 아키텍처 다이어그램 처리
            return self._convert_flowchart_diagram(lines, raw_code)

    def _build_empty_project(self, raw_code: str) -> str:
        diagram = {
            "_type": "UMLComponentDiagram",
            "_id": self.diagram_id,
            "_parent": {"$ref": self.model_id},
            "name": self.title,
            "visible": True,
            "defaultDiagram": True,
            "ownedViews": [],
        }
        project = {
            "_type": "Project",
            "_id": self.project_id,
            "name": self.title,
            "documentation": f"Generated from MADO (Multi-Agent Debate & Orchestration)\n\n```mermaid\n{raw_code}\n```",
            "ownedElements": [
                {
                    "_type": "UMLModel",
                    "_id": self.model_id,
                    "_parent": {"$ref": self.project_id},
                    "name": "Model",
                    "ownedElements": [diagram],
                }
            ],
        }
        return json.dumps(project, indent=2, ensure_ascii=False)

    def _convert_flowchart_diagram(self, lines: List[str], raw_code: str) -> str:
        nodes, edges = _parse_flow_lines(lines[1:])
        if not nodes:
            nodes["Node1"] = _flow_node("Node1", self.title)

        node_list = list(nodes.values())
        _layout_flow_nodes(node_list)

        owned_elements = [self._component_element(node, nodes, edges) for node in node_list]
        owned_views = [self._component_view(node) for node in node_list]
        for edge in edges:
            src = nodes.get(edge["source"])
            tgt = nodes.get(edge["target"])
            if src and tgt:
                owned_views.append(self._dependency_view(edge, src, tgt))
        return self._flowchart_project_json(owned_views, owned_elements, raw_code)

    def _component_element(
        self, node: Dict[str, Any], nodes: Dict[str, Dict[str, Any]], edges: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """UMLComponent 하나와, 이 노드에서 나가는 의존 관계 (StarUML 은 관계를 출발 요소가 가집니다)."""
        comp_elem = {
            "_type": "UMLComponent",
            "_id": node["elem_id"],
            "_parent": {"$ref": self.model_id},
            "name": node["label"],
            "documentation": f"Mermaid ID: {node['id']}",
            "ownedElements": [],
        }
        for edge in [e for e in edges if e["source"] == node["id"]]:
            target_node = nodes.get(edge["target"])
            if target_node:
                comp_elem["ownedElements"].append({
                    "_type": "UMLDependency",
                    "_id": edge["elem_id"],
                    "_parent": {"$ref": node["elem_id"]},
                    "name": edge["label"],
                    "source": {"$ref": node["elem_id"]},
                    "target": {"$ref": target_node["elem_id"]},
                })
        return comp_elem

    def _component_view(self, node: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "_type": "UMLComponentView",
            "_id": node["view_id"],
            "_parent": {"$ref": self.diagram_id},
            "model": {"$ref": node["elem_id"]},
            "left": node["x"],
            "top": node["y"],
            "width": node["width"],
            "height": node["height"],
            "nameLabel": {
                "_type": "LabelView",
                "_id": _gen_staruml_id(),
                "_parent": {"$ref": node["view_id"]},
                "left": node["x"] + 10,
                "top": node["y"] + 20,
                "width": node["width"] - 20,
                "height": 20,
                "text": node["label"],
            },
        }

    def _dependency_view(
        self, edge: Dict[str, Any], src: Dict[str, Any], tgt: Dict[str, Any]
    ) -> Dict[str, Any]:
        """의존 선 하나. 두 상자의 가운데를 잇고, 라벨은 글이 있을 때만 보입니다."""
        return {
            "_type": "UMLDependencyView",
            "_id": edge["view_id"],
            "_parent": {"$ref": self.diagram_id},
            "model": {"$ref": edge["elem_id"]},
            "head": {"$ref": tgt["view_id"]},
            "tail": {"$ref": src["view_id"]},
            "lineStyle": 1,
            "points": f"{src['x'] + src['width']//2}:{src['y'] + src['height']//2};{tgt['x'] + tgt['width']//2}:{tgt['y'] + tgt['height']//2}",
            "nameLabel": {
                "_type": "EdgeLabelView",
                "_id": _gen_staruml_id(),
                "_parent": {"$ref": edge["view_id"]},
                "model": {"$ref": edge["elem_id"]},
                "visible": bool(edge["label"]),
                "text": edge["label"],
            },
        }

    def _flowchart_project_json(
        self, owned_views: List[Dict[str, Any]], owned_elements: List[Dict[str, Any]], raw_code: str
    ) -> str:
        diagram = {
            "_type": "UMLComponentDiagram",
            "_id": self.diagram_id,
            "_parent": {"$ref": self.model_id},
            "name": self.title,
            "visible": True,
            "defaultDiagram": True,
            "ownedViews": owned_views,
        }

        project = {
            "_type": "Project",
            "_id": self.project_id,
            "name": self.title,
            "documentation": f"Generated from MADO (Multi-Agent Debate & Orchestration)\n\nOriginal Mermaid Code:\n```mermaid\n{raw_code}\n```",
            "ownedElements": [
                {
                    "_type": "UMLModel",
                    "_id": self.model_id,
                    "_parent": {"$ref": self.project_id},
                    "name": "ArchitectureModel",
                    "ownedElements": [diagram] + owned_elements,
                }
            ],
        }
        return json.dumps(project, indent=2, ensure_ascii=False)

    def _parse_attribute(self, raw_attr: str, parent_id: str) -> Dict[str, Any]:
        """Mermaid 속성 라인을 파싱하여 StarUML UMLAttribute 객체를 생성합니다."""
        vis_map = {"+": "public", "-": "private", "#": "protected", "~": "package"}
        raw = raw_attr.strip()
        vis = "public"
        if raw and raw[0] in vis_map:
            vis = vis_map[raw[0]]
            raw = raw[1:].strip()

        # ~Generic~ 표기를 <Generic> 으로 정규화
        raw = raw.replace("~", "<", 1).replace("~", ">")

        if ":" in raw:
            aname, atype = [x.strip() for x in raw.split(":", 1)]
        else:
            parts = raw.split()
            if len(parts) >= 2:
                atype, aname = parts[0], parts[1]
            else:
                aname, atype = parts[0], ""

        attr_id = _gen_staruml_id()
        elem: Dict[str, Any] = {
            "_type": "UMLAttribute",
            "_id": attr_id,
            "_parent": {"$ref": parent_id},
            "name": aname,
            "visibility": vis,
        }
        if atype:
            elem["type"] = atype
        return elem

    def _parse_operation(self, raw_op: str, parent_id: str) -> Dict[str, Any]:
        """Mermaid 메서드 라인을 파싱하여 StarUML UMLOperation 및 UMLParameter 객체를 생성합니다.
        
        StarUML 은 메서드 렌더 시 이름 뒤에 () 를 자동 부착하므로, name 에 () 가
        들어가면 approve()() 처럼 괄호가 두 번 출력됩니다. 괄호와 인자를 온전히
        UMLParameter 구조로 분리하여 내보냅니다.
        """
        vis_map = {"+": "public", "-": "private", "#": "protected", "~": "package"}
        raw = raw_op.strip()
        vis = "public"
        if raw and raw[0] in vis_map:
            vis = vis_map[raw[0]]
            raw = raw[1:].strip()

        # name(param1, param2) return_type 파싱
        m = re.match(r"([A-Za-z0-9_]+)\s*\((.*?)\)\s*(.*)", raw)
        op_id = _gen_staruml_id()
        parameters: List[Dict[str, Any]] = []

        if m:
            name, param_str, ret_type = m.groups()
            name = name.strip()
            if param_str.strip():
                for p in param_str.split(","):
                    p = p.strip().replace("~", "<", 1).replace("~", ">")
                    if not p:
                        continue
                    if ":" in p:
                        pname, ptype = [x.strip() for x in p.split(":", 1)]
                    else:
                        parts = p.split()
                        if len(parts) >= 2:
                            ptype, pname = parts[0], parts[1]
                        else:
                            pname, ptype = parts[0], ""
                    param_elem: Dict[str, Any] = {
                        "_type": "UMLParameter",
                        "_id": _gen_staruml_id(),
                        "_parent": {"$ref": op_id},
                        "name": pname,
                        "direction": "in",
                    }
                    if ptype:
                        param_elem["type"] = ptype
                    parameters.append(param_elem)

            if ret_type.strip():
                ret_clean = ret_type.strip().replace("~", "<", 1).replace("~", ">")
                parameters.append({
                    "_type": "UMLParameter",
                    "_id": _gen_staruml_id(),
                    "_parent": {"$ref": op_id},
                    "name": "return",
                    "type": ret_clean,
                    "direction": "return",
                })
        else:
            name = raw.rstrip("()").strip()

        return {
            "_type": "UMLOperation",
            "_id": op_id,
            "_parent": {"$ref": parent_id},
            "name": name,
            "visibility": vis,
            "parameters": parameters,
        }

    def _convert_class_diagram(self, lines: List[str], raw_code: str) -> str:
        classes, relations = _parse_class_lines(lines[1:])
        if not classes:
            classes["DefaultClass"] = _new_class("Model")

        class_list = list(classes.values())
        _layout_classes(class_list)

        owned_elements = [self._class_element(cls, classes, relations) for cls in class_list]
        owned_views = [self._class_view(cls) for cls in class_list]
        for rel in relations:
            src = classes.get(rel["source"])
            tgt = classes.get(rel["target"])
            if src and tgt:
                owned_views.append(self._relation_view(rel, src, tgt))
        return self._class_project_json(owned_views, owned_elements, raw_code)

    def _class_element(
        self, cls: Dict[str, Any], classes: Dict[str, Dict[str, Any]], relations: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """UMLClass 하나: 속성·연산, 그리고 이 클래스에서 나가는 관계 (StarUML 은 관계를 출발 클래스가 가집니다)."""
        uml_attrs = [self._parse_attribute(attr, cls["elem_id"]) for attr in cls["attrs"]]
        uml_ops = [self._parse_operation(meth, cls["elem_id"]) for meth in cls["methods"]]
        owned = [
            _relation_element(rel, cls, classes[rel["target"]])
            for rel in relations
            if rel["source"] == cls["name"] and classes.get(rel["target"])
        ]
        return {
            "_type": "UMLClass",
            "_id": cls["elem_id"],
            "_parent": {"$ref": self.model_id},
            "name": cls["name"],
            "attributes": uml_attrs,
            "operations": uml_ops,
            "ownedElements": owned,
        }

    def _class_view(self, cls: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "_type": "UMLClassView",
            "_id": cls["view_id"],
            "_parent": {"$ref": self.diagram_id},
            "model": {"$ref": cls["elem_id"]},
            "left": cls["x"],
            "top": cls["y"],
            "width": cls["width"],
            "height": cls["height"],
            "nameLabel": {"_type": "LabelView", "_id": _gen_staruml_id(), "_parent": {"$ref": cls["view_id"]}, "text": cls["name"]},
        }

    def _relation_view(
        self, rel: Dict[str, Any], src: Dict[str, Any], tgt: Dict[str, Any]
    ) -> Dict[str, Any]:
        """관계 선 하나. 두 클래스 상자의 가운데를 잇고, 이름과 (연관이면) 양 끝 다중성 라벨을 붙입니다."""
        rel_view: Dict[str, Any] = {
            "_type": _RELATION_TYPES[rel["kind"]] + "View",
            "_id": rel["view_id"],
            "_parent": {"$ref": self.diagram_id},
            "model": {"$ref": rel["elem_id"]},
            "tail": {"$ref": src["view_id"]},
            "head": {"$ref": tgt["view_id"]},
            "lineStyle": 1,
            "points": f"{src['x'] + src['width']//2}:{src['y'] + src['height']//2};{tgt['x'] + tgt['width']//2}:{tgt['y'] + tgt['height']//2}",
        }
        if rel["label"]:
            rel_view["nameLabel"] = _edge_label(rel["view_id"], rel["elem_id"], rel["label"])
        if rel["kind"] == "association":
            if rel["card1"]:
                rel_view["tailNameLabel"] = _edge_label(rel["view_id"], rel["end1_id"], rel["card1"])
            if rel["card2"]:
                rel_view["headNameLabel"] = _edge_label(rel["view_id"], rel["end2_id"], rel["card2"])
        return rel_view

    def _class_project_json(
        self, owned_views: List[Dict[str, Any]], owned_elements: List[Dict[str, Any]], raw_code: str
    ) -> str:
        diagram = {
            "_type": "UMLClassDiagram",
            "_id": self.diagram_id,
            "_parent": {"$ref": self.model_id},
            "name": self.title,
            "visible": True,
            "defaultDiagram": True,
            "ownedViews": owned_views,
        }

        project = {
            "_type": "Project",
            "_id": self.project_id,
            "name": self.title,
            "documentation": f"Generated from MADO (Multi-Agent Debate & Orchestration)\n\nOriginal Mermaid Code:\n```mermaid\n{raw_code}\n```",
            "ownedElements": [
                {
                    "_type": "UMLModel",
                    "_id": self.model_id,
                    "_parent": {"$ref": self.project_id},
                    "name": "ClassModel",
                    "ownedElements": [diagram] + owned_elements,
                }
            ],
        }
        return json.dumps(project, indent=2, ensure_ascii=False)

    def _convert_sequence_diagram(self, lines: List[str], raw_code: str) -> str:
        participants, messages = _parse_sequence_lines(lines[1:])
        if not participants:
            participants["Participant1"] = _new_participant("Participant1", "Actor")

        part_list = list(participants.values())
        interaction_id = _gen_staruml_id()
        line_length = max(450, 160 + len(messages) * 55)
        _layout_lifelines(part_list, line_length)

        lifelines = [_lifeline_element(p, interaction_id) for p in part_list]
        owned_views = [self._lifeline_view(p, line_length) for p in part_list]
        msg_elements = []
        for idx, msg in enumerate(messages):
            src = participants.get(msg["source"])
            tgt = participants.get(msg["target"])
            if src and tgt:
                msg_elements.append(_message_element(msg, src, tgt, interaction_id))
                owned_views.append(self._message_view(msg, src, tgt, _SEQ_FIRST_Y + idx * _SEQ_STEP_Y))
        return self._sequence_project_json(interaction_id, owned_views, lifelines, msg_elements, raw_code)

    def _lifeline_view(self, p: Dict[str, Any], line_length: int) -> Dict[str, Any]:
        """생명선 하나: 이름 칸(라벨 넷 중 이름만 보임)과 그 아래로 내려가는 점선."""
        name_comp_view = _name_compartment(p)
        line_part_view = {
            "_type": "UMLLinePartView",
            "_id": p["line_part_id"],
            "_parent": {"$ref": p["view_id"]},
            "model": {"$ref": p["elem_id"]},
            "left": p["x"] + p["width"] // 2,
            "top": p["y"] + _SEQ_HEAD_HEIGHT,
            "width": 1,
            "height": line_length - _SEQ_HEAD_HEIGHT,
        }
        return {
            "_type": "UMLSeqLifelineView",
            "_id": p["view_id"],
            "_parent": {"$ref": self.diagram_id},
            "model": {"$ref": p["elem_id"]},
            "subViews": [
                name_comp_view,
                line_part_view,
            ],
            "left": p["x"],
            "top": p["y"],
            "width": p["width"],
            "height": p["height"],
            "nameCompartment": {"$ref": name_comp_view["_id"]},
            "linePart": {"$ref": p["line_part_id"]},
        }

    def _message_view(
        self, msg: Dict[str, Any], src: Dict[str, Any], tgt: Dict[str, Any], curr_y: int
    ) -> Dict[str, Any]:
        """메시지 화살표 하나: 이름·스테레오타입·속성 라벨과 활성 막대 (응답이면 막대를 숨깁니다)."""
        is_reply = "--" in msg["arrow"]
        n_label_id = _gen_staruml_id()
        st_label_id = _gen_staruml_id()
        p_label_id = _gen_staruml_id()
        act_id = _gen_staruml_id()
        return {
            "_type": "UMLSeqMessageView",
            "_id": msg["view_id"],
            "_parent": {"$ref": self.diagram_id},
            "model": {"$ref": msg["elem_id"]},
            "subViews": [
                _message_label(n_label_id, msg, 1.5707963267948966, 10, text=msg["text"]),
                _message_label(st_label_id, msg, 1.5707963267948966, 25),
                _message_label(p_label_id, msg, -1.5707963267948966, 10),
                {
                    "_type": "UMLActivationView",
                    "_id": act_id,
                    "_parent": {"$ref": msg["view_id"]},
                    "model": {"$ref": msg["elem_id"]},
                    "visible": not is_reply,
                },
            ],
            "head": {"$ref": tgt["line_part_id"]},
            "tail": {"$ref": src["line_part_id"]},
            "points": _message_points(src, tgt, curr_y),
            "nameLabel": {"$ref": n_label_id},
            "stereotypeLabel": {"$ref": st_label_id},
            "propertyLabel": {"$ref": p_label_id},
            "activation": {"$ref": act_id},
        }

    def _sequence_project_json(
        self,
        interaction_id: str,
        owned_views: List[Dict[str, Any]],
        lifelines: List[Dict[str, Any]],
        msg_elements: List[Dict[str, Any]],
        raw_code: str,
    ) -> str:
        diagram = {
            "_type": "UMLSequenceDiagram",
            "_id": self.diagram_id,
            "_parent": {"$ref": interaction_id},
            "name": self.title,
            "visible": True,
            "defaultDiagram": True,
            "showSequenceNumber": True,
            "showSignature": True,
            "showActivation": True,
            "ownedViews": owned_views,
        }

        interaction = {
            "_type": "UMLInteraction",
            "_id": interaction_id,
            "_parent": {"$ref": self.model_id},
            "name": "Interaction",
            "ownedElements": [diagram],
            "participants": lifelines,
            "messages": msg_elements,
        }

        project = {
            "_type": "Project",
            "_id": self.project_id,
            "name": self.title,
            "documentation": f"Generated from MADO (Multi-Agent Debate & Orchestration)\n\nOriginal Mermaid Code:\n```mermaid\n{raw_code}\n```",
            "ownedElements": [
                {
                    "_type": "UMLModel",
                    "_id": self.model_id,
                    "_parent": {"$ref": self.project_id},
                    "name": "SequenceModel",
                    "ownedElements": [interaction],
                }
            ],
        }
        return json.dumps(project, indent=2, ensure_ascii=False)


# ------------------------------------------------- 순서도(flowchart·graph 등) 조각


# 노드 및 연결선 정규식
# 예: A[웹 클라이언트] -->|API 요청| B(인증 서비스)
_FLOW_EDGE_RE = re.compile(
    r'([A-Za-z0-9_\-]+)\s*(?:\[\"?([^\"]+?)\"?\]|\(\"?([^\"]+?)\"?\)|\{\"?([^\"]+?)\"?\}|\(\(\"?([^\"]+?)\"?\)\)|\[\[\"?([^\"]+?)\"?\]\]|\[\(\"?([^\"]+?)\"?\)\]|\[\/\"?([^\"]+?)\"?\/\])?\s*(-{1,3}>|={1,3}>|-\.->|-{1,3}|-\.-)\s*(?:\|([^\|]+)\|)?\s*([A-Za-z0-9_\-]+)\s*(?:\[\"?([^\"]+?)\"?\]|\(\"?([^\"]+?)\"?\)|\{\"?([^\"]+?)\"?\}|\(\(\"?([^\"]+?)\"?\)\)|\[\[\"?([^\"]+?)\"?\]\]|\[\(\"?([^\"]+?)\"?\)\]|\[\/\"?([^\"]+?)\"?\/\])?'
)
_FLOW_NODE_RE = re.compile(
    r'([A-Za-z0-9_\-]+)\s*(?:\[\"?([^\"]+?)\"?\]|\(\"?([^\"]+?)\"?\)|\{\"?([^\"]+?)\"?\}|\(\(\"?([^\"]+?)\"?\)\)|\[\[\"?([^\"]+?)\"?\]\]|\[\(\"?([^\"]+?)\"?\)\]|\[\/\"?([^\"]+?)\"?\/\])'
)

# 순서도에서 노드·선으로 읽지 않는 줄 (묶음·꾸밈·동작 지시)
_FLOW_SKIPPED = ("subgraph", "end", "style", "classDef", "click", "linkStyle")


def _flow_node(node_id: str, label: str) -> Dict[str, Any]:
    return {"id": node_id, "label": label, "elem_id": _gen_staruml_id(), "view_id": _gen_staruml_id()}


def _first_label(groups: Sequence[Optional[str]], default: str) -> str:
    """모양 괄호 중 잡힌 첫 라벨 (따옴표 제거). 없으면 `default` (노드 id)."""
    labels = [g for g in groups if g is not None]
    return labels[0].strip("\"'") if labels else default


def _parse_flow_lines(lines: List[str]) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """순서도 본문 줄에서 (노드 id → 노드, 선 목록). 한 줄에서 선은 첫 하나만 읽습니다.

    선의 양 끝 노드는 처음 보면 만들고, 이미 있으면 라벨이 붙었을 때만 라벨을 바꿉니다.
    단독 노드 줄은 언제나 라벨을 바꿉니다.
    """
    nodes: Dict[str, Dict[str, Any]] = {}
    edges: List[Dict[str, Any]] = []
    for line in lines:
        line_str = line.strip()
        if not line_str or line_str.startswith(_FLOW_SKIPPED):
            continue

        m_edge = _FLOW_EDGE_RE.search(line_str)
        if m_edge:
            groups = m_edge.groups()
            for node_id, label in (
                (groups[0], _first_label(groups[1:8], groups[0])),
                (groups[10], _first_label(groups[11:18], groups[10])),
            ):
                if node_id not in nodes:
                    nodes[node_id] = _flow_node(node_id, label)
                elif label != node_id:
                    nodes[node_id]["label"] = label
            edges.append({
                "source": groups[0],
                "target": groups[10],
                "label": (groups[9] or "").strip(),
                "elem_id": _gen_staruml_id(),
                "view_id": _gen_staruml_id(),
                "arrow": groups[8],
            })
            continue

        m_node = _FLOW_NODE_RE.search(line_str)
        if m_node:
            n_id = m_node.group(1)
            n_label = _first_label(m_node.groups()[1:], n_id)
            if n_id not in nodes:
                nodes[n_id] = _flow_node(n_id, n_label)
            else:
                nodes[n_id]["label"] = n_label
    return nodes, edges


def _layout_flow_nodes(node_list: List[Dict[str, Any]]) -> None:
    """노드를 정사각형에 가까운 격자로 놓습니다 (열 수 ≈ √노드 수)."""
    cols = max(1, int(len(node_list) ** 0.5 + 0.5))
    node_w, node_h = 160, 70
    spacing_x, spacing_y = 80, 70
    start_x, start_y = 80, 80

    for idx, node in enumerate(node_list):
        row = idx // cols
        col = idx % cols
        node["x"] = start_x + col * (node_w + spacing_x)
        node["y"] = start_y + row * (node_h + spacing_y)
        node["width"] = node_w
        node["height"] = node_h


# ------------------------------------------------- 시퀀스 다이어그램 조각


_SEQ_PARTICIPANT_RE = re.compile(r'^\s*(?:participant|actor)\s+([A-Za-z0-9_]+)(?:\s+as\s+[\"\']?([^\r\n\"\']+)[\"\']?)?')
_SEQ_MESSAGE_RE = re.compile(r'^\s*([A-Za-z0-9_]+)\s*(-->>|->>|-->|->)\s*([A-Za-z0-9_]+)\s*:\s*(.+)')

# 생명선 배치: 머리 높이, 첫 메시지의 높이와 메시지 사이 간격
_SEQ_HEAD_HEIGHT = 40
_SEQ_FIRST_Y = 120
_SEQ_STEP_Y = 50


def _new_participant(participant_id: str, name: str) -> Dict[str, Any]:
    return {
        "id": participant_id,
        "name": name,
        "elem_id": _gen_staruml_id(),
        "view_id": _gen_staruml_id(),
        "line_part_id": _gen_staruml_id(),
    }


def _parse_sequence_lines(lines: List[str]) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """시퀀스 본문 줄에서 (참여자 id → 참여자, 메시지 목록). 메시지에만 나온 참여자는 id 를 이름으로 만듭니다."""
    participants: Dict[str, Dict[str, Any]] = {}
    messages: List[Dict[str, Any]] = []
    for line in lines:
        line_str = line.strip()
        if not line_str or line_str.startswith(("autonumber", "box")) or line_str == "end":
            continue

        p_m = _SEQ_PARTICIPANT_RE.match(line_str)
        if p_m and not _SEQ_MESSAGE_RE.match(line_str):
            p_id, p_alias = p_m.groups()
            if p_id not in participants:
                participants[p_id] = _new_participant(p_id, (p_alias or p_id).strip().strip('"\''))
            continue

        m_m = _SEQ_MESSAGE_RE.match(line_str)
        if m_m:
            s_id, arrow, t_id, text = m_m.groups()
            for p in (s_id, t_id):
                if p not in participants:
                    participants[p] = _new_participant(p, p)
            messages.append({
                "source": s_id,
                "target": t_id,
                "text": text.strip(),
                "arrow": arrow,
                "elem_id": _gen_staruml_id(),
                "view_id": _gen_staruml_id(),
            })
    return participants, messages


def _layout_lifelines(part_list: List[Dict[str, Any]], line_length: int) -> None:
    """생명선을 왼쪽부터 같은 간격으로 놓습니다. 높이는 메시지 수에 맞춘 `line_length`."""
    for idx, p in enumerate(part_list):
        p["x"] = 80 + idx * 220
        p["y"] = 40
        p["width"] = 140
        p["height"] = line_length


def _lifeline_element(p: Dict[str, Any], interaction_id: str) -> Dict[str, Any]:
    return {
        "_type": "UMLLifeline",
        "_id": p["elem_id"],
        "_parent": {"$ref": interaction_id},
        "name": p["name"],
        "isMultiInstance": False,
    }


def _name_compartment(p: Dict[str, Any]) -> Dict[str, Any]:
    """생명선 머리의 이름 칸. StarUML 이 기대하는 라벨 넷(스테레오타입·이름·이름공간·속성) 중 이름만 보입니다."""
    name_comp_id = _gen_staruml_id()
    st_label_id = _gen_staruml_id()
    n_label_id = _gen_staruml_id()
    ns_label_id = _gen_staruml_id()
    p_label_id = _gen_staruml_id()

    def hidden(label_id: str) -> Dict[str, Any]:
        return {"_type": "LabelView", "_id": label_id, "_parent": {"$ref": name_comp_id}, "visible": False}

    return {
        "_type": "UMLNameCompartmentView",
        "_id": name_comp_id,
        "_parent": {"$ref": p["view_id"]},
        "model": {"$ref": p["elem_id"]},
        "subViews": [
            hidden(st_label_id),
            {"_type": "LabelView", "_id": n_label_id, "_parent": {"$ref": name_comp_id}, "text": p["name"]},
            hidden(ns_label_id),
            hidden(p_label_id),
        ],
        "stereotypeLabel": {"$ref": st_label_id},
        "nameLabel": {"$ref": n_label_id},
        "namespaceLabel": {"$ref": ns_label_id},
        "propertyLabel": {"$ref": p_label_id},
    }


def _message_element(
    msg: Dict[str, Any], src: Dict[str, Any], tgt: Dict[str, Any], interaction_id: str
) -> Dict[str, Any]:
    """UMLMessage 하나. 점선 화살표(`--`)는 응답, 나머지는 동기 호출."""
    return {
        "_type": "UMLMessage",
        "_id": msg["elem_id"],
        "_parent": {"$ref": interaction_id},
        "name": msg["text"],
        "source": {"$ref": src["elem_id"]},
        "target": {"$ref": tgt["elem_id"]},
        "messageSort": "reply" if "--" in msg["arrow"] else "synchCall",
    }


def _message_points(src: Dict[str, Any], tgt: Dict[str, Any], curr_y: int) -> str:
    """메시지 선의 꺾은점. 자기 자신에게 보내면 오른쪽으로 나갔다 돌아오는 고리입니다."""
    src_cx = src["x"] + src["width"] // 2
    tgt_cx = tgt["x"] + tgt["width"] // 2
    if src["id"] == tgt["id"]:
        return f"{src_cx}:{curr_y};{src_cx + 45}:{curr_y};{src_cx + 45}:{curr_y + 25};{src_cx}:{curr_y + 25}"
    return f"{src_cx}:{curr_y};{tgt_cx}:{curr_y}"


def _message_label(
    label_id: str, msg: Dict[str, Any], alpha: float, distance: int, *, text: Optional[str] = None
) -> Dict[str, Any]:
    """메시지 선에 붙는 라벨 하나. `text` 가 있으면 보이는 이름 라벨, 없으면 숨긴 라벨입니다."""
    label: Dict[str, Any] = {
        "_type": "EdgeLabelView",
        "_id": label_id,
        "_parent": {"$ref": msg["view_id"]},
        "model": {"$ref": msg["elem_id"]},
    }
    if text is None:
        label["visible"] = False
    else:
        label["text"] = text
    label.update({"alpha": alpha, "distance": distance, "edgePosition": 1})
    return label


# ------------------------------------------------- 클래스 다이어그램 조각


# 클래스 간 관계 (User "1" --> "*" Order : places 등 모든 표기 지원)
_CLASS_RELATION_RE = re.compile(
    r'^\s*([A-Za-z0-9_]+)\s*(?:\"([^\"]*)\")?\s*'
    r'([<*o]?\|?--\|?[*o>]?|[<*o]?\|?\.\.\|?[*o>]?|<--|-->|--|\.\.>|<\.\.|\.\.)\s*'
    r'(?:\"([^\"]*)\")?\s*([A-Za-z0-9_]+)'
    r'(?:\s*:\s*(.*))?$'
)

# 관계 종류 → StarUML 모델 타입 (선 타입은 뒤에 "View").
_RELATION_TYPES = {
    "generalization": "UMLGeneralization",
    "realization": "UMLInterfaceRealization",
    "dependency": "UMLDependency",
    "association": "UMLAssociation",
}


def _new_class(name: str) -> Dict[str, Any]:
    return {"name": name, "attrs": [], "methods": [], "elem_id": _gen_staruml_id(), "view_id": _gen_staruml_id()}


def _ensure_class(classes: Dict[str, Dict[str, Any]], name: str) -> None:
    if name not in classes:
        classes[name] = _new_class(name)


def _parse_class_lines(
    lines: List[str],
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """`classDiagram` 다음 줄들 → (이름별 클래스, 관계 목록). 클래스는 처음 나온 순서를 지킵니다."""
    classes: Dict[str, Dict[str, Any]] = {}
    relations: List[Dict[str, Any]] = []
    current: Optional[str] = None
    for line in lines:
        text = line.strip()
        if not text:
            continue
        if text.startswith("class ") and "{" in text:
            current = text.replace("class ", "").split("{")[0].strip()
            _ensure_class(classes, current)
            continue
        if text == "}":
            current = None
            continue
        if current:
            member = "methods" if "(" in text and ")" in text else "attrs"
            classes[current][member].append(text)
            continue
        match = _CLASS_RELATION_RE.match(text)
        if match:
            relations.append(_relation_from_match(match, classes))
            continue
        if text.startswith("class "):
            _ensure_class(classes, text.replace("class ", "").strip())
    return classes, relations


def _relation_from_match(match: "re.Match[str]", classes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """관계 한 줄. 양 끝 클래스가 아직 없으면 만들고, 화살표가 왼쪽을 향하면 출발·도착을 뒤집습니다."""
    c1, card1, rel_type, card2, c2, lbl = match.groups()
    for c in (c1, c2):
        _ensure_class(classes, c)

    card1 = (card1 or "").strip()
    card2 = (card2 or "").strip()
    if "<|--" in rel_type or "<|.." in rel_type or "<.." in rel_type:
        source, target, card_src, card_tgt = c2, c1, card2, card1
    else:
        source, target, card_src, card_tgt = c1, c2, card1, card2

    agg1, agg2 = _aggregation(rel_type)
    return {
        "source": source,
        "target": target,
        "label": (lbl or "").strip().strip('"\''),
        "card1": card_src,
        "card2": card_tgt,
        "kind": _relation_kind(rel_type),
        "agg1": agg1,
        "agg2": agg2,
        "nav2": "-->" in rel_type or "<--" in rel_type or agg1 != "none" or agg2 != "none",
        "elem_id": _gen_staruml_id(),
        "view_id": _gen_staruml_id(),
        "end1_id": _gen_staruml_id(),
        "end2_id": _gen_staruml_id(),
    }


def _relation_kind(rel_type: str) -> str:
    if "<|--" in rel_type or "--|>" in rel_type:
        return "generalization"
    if "<|.." in rel_type or "..|>" in rel_type:
        return "realization"
    if rel_type in ("..>", "<..", ".."):
        return "dependency"
    return "association"


def _aggregation(rel_type: str) -> Tuple[str, str]:
    """(출발 쪽, 도착 쪽) 집약: 마름모가 붙은 쪽이 전체입니다 (`*` 합성, `o` 공유)."""
    if "*--" in rel_type:
        return "composite", "none"
    if "--*" in rel_type:
        return "none", "composite"
    if "o--" in rel_type:
        return "shared", "none"
    if "--o" in rel_type:
        return "none", "shared"
    return "none", "none"


def _layout_classes(class_list: List[Dict[str, Any]]) -> None:
    """클래스 상자를 거의 정사각형 격자로 놓습니다. 높이는 속성·연산 줄 수에 맞춥니다."""
    cols = max(1, int(len(class_list) ** 0.5 + 0.5))
    for idx, cls in enumerate(class_list):
        row = idx // cols
        col = idx % cols
        cls["x"] = 80 + col * 280
        cls["y"] = 80 + row * 220
        cls["width"] = 230
        cls["height"] = max(110, 60 + (len(cls["attrs"]) + len(cls["methods"])) * 22)


def _relation_element(rel: Dict[str, Any], cls: Dict[str, Any], target_cls: Dict[str, Any]) -> Dict[str, Any]:
    """출발 클래스(`cls`)가 가지는 관계 모델 하나."""
    element: Dict[str, Any] = {
        "_type": _RELATION_TYPES[rel["kind"]],
        "_id": rel["elem_id"],
        "_parent": {"$ref": cls["elem_id"]},
    }
    if rel["kind"] == "association":
        element["name"] = rel["label"]
        element["end1"] = _association_end(
            rel["end1_id"], rel["elem_id"], cls["elem_id"], rel["agg1"], rel["card1"]
        )
        element["end2"] = _association_end(
            rel["end2_id"], rel["elem_id"], target_cls["elem_id"], rel["agg2"], rel["card2"],
            navigable=rel["nav2"],
        )
        return element
    if rel["kind"] == "dependency":
        element["name"] = rel["label"]
    element["source"] = {"$ref": cls["elem_id"]}
    element["target"] = {"$ref": target_cls["elem_id"]}
    return element


def _association_end(
    end_id: str,
    association_id: str,
    class_id: str,
    aggregation: str,
    multiplicity: str,
    *,
    navigable: Optional[bool] = None,
) -> Dict[str, Any]:
    end: Dict[str, Any] = {
        "_type": "UMLAssociationEnd",
        "_id": end_id,
        "_parent": {"$ref": association_id},
        "reference": {"$ref": class_id},
    }
    if navigable is not None:
        end["navigable"] = navigable
    end["aggregation"] = aggregation
    if multiplicity:
        end["multiplicity"] = multiplicity
    return end


def _edge_label(view_id: str, model_id: str, text: str) -> Dict[str, Any]:
    return {
        "_type": "EdgeLabelView",
        "_id": _gen_staruml_id(),
        "_parent": {"$ref": view_id},
        "model": {"$ref": model_id},
        "text": text,
        "visible": True,
    }


def convert_mermaid_to_staruml_mdj(title: str, mermaid_code: str) -> str:
    """Mermaid 다이어그램을 StarUML .mdj JSON 포맷으로 변환합니다."""
    converter = MermaidToStarUMLConverter(title=title)
    return converter.convert(mermaid_code)
