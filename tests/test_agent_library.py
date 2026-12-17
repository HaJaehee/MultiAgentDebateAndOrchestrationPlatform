"""에이전트 라이브러리(`agent_library/*.json`) — 읽기 안전성, 검색, 풀 복사, 추가·수정·삭제, 패키지 설치 검증.

가장 중요한 원칙은 두 가지입니다. **어떤 파일이 놓여 있어도 앱이 멈추지 않으며**, **읽지 못한 파일이나 그사이에 변경된
항목은 덮어쓰지 않는다**는 것입니다.
"""

import copy
import json
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from nicegui import ui

from app.agents import library
from app.agents.library import (
    LibraryError,
    LibraryFilter,
    add_library_agent,
    advanced_fields,
    check_file_name,
    compose_block,
    install_shipped_files,
    missing_references,
    parse_advanced,
    plan_copies,
    pool_block,
    remove_library_agent,
    scan_library,
    update_library_agent,
)
from app.config import add_agent_blocks_to_conf_file, load_config, read_conf_file, write_conf_file
from app.common.errors import UserInputError
from app.services.roster_apply import Notice, RosterApply
from app.services import roster_reads
from app.services.roster_reads import RosterReads
from app.services.roster_writes import RosterWrites
from app.ui import library_page as page_module
from app.ui.components.agent_library import CopyDialog, LibraryBrowser, copy_notes, key_problem
from app.ui.library_page import LibraryEditDialog, LibraryPage

ROOT = Path(__file__).resolve().parents[1]


def _agent(**fields: Any) -> Dict[str, Any]:
    return {"name": "분석가", "role": "데이터 분석", "allowed_mcp_servers": [], **fields}


@pytest.fixture()
def lib(tmp_path: Path) -> Path:
    folder = tmp_path / "agent_library"
    folder.mkdir()
    return folder


def _write(folder: Path, name: str, data: Any) -> Path:
    path = folder / name
    path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


@pytest.fixture()
def conf(tmp_path: Path) -> Path:
    path = tmp_path / "conf.json"
    write_conf_file(path, {
        "// app": "설명",
        "llm": {"model": "openai/gpt-4o", "api_key": "${LLM_API_KEY}"},
        "agents": {
            "orchestrator": {"name": "O", "role": "Moderator"},
            "critic": {"name": "Critic", "role": "Review"},
        },
    })
    return path


# ------------------------------------------------------------ 읽기: 무엇이 놓여 있어도 멈추지 않는다


BROKEN_FILES = {
    "문법 오류": '{"agents": {',
    "빈 파일": "",
    "최상위가 배열": "[]",
    "최상위가 null": "null",
    "NaN": '{"agents": {"a": {"name": "A", "role": "R", "temperature": NaN}}}',
    "무한대": '{"agents": {"a": {"name": "A", "role": "R", "timeout": 1e999}}}',
    "짝 없는 서로게이트": '{"agents": {"a": {"name": "\\ud800", "role": "R"}}}',
    "깊은 중첩": '{"agents": ' + '{"a": ' * 200000 + "1" + "}" * 200001,
    "거대한 정수": '{"agents": {"a": {"name": "A", "role": "R", "max_tokens": ' + "9" * 5000 + "}}}",
}


@pytest.mark.parametrize("text", BROKEN_FILES.values(), ids=BROKEN_FILES.keys())
def test_a_broken_file_is_reported_and_the_others_still_load(lib, text):
    _write(lib, "broken.json", text)
    _write(lib, "good.json", {"agents": {"analyst": _agent()}})
    view = scan_library(lib)
    assert [a.id for a in view.agents] == ["good.json/analyst"]
    assert [i.file for i in view.issues] == ["broken.json"]
    assert "broken.json" not in view.files


def test_files_that_are_not_utf8_or_too_large_are_skipped(lib, monkeypatch):
    (lib / "cp949.json").write_bytes('{"agents": {"a": {"name": "한글", "role": "역할"}}}'.encode("cp949"))
    (lib / "binary.json").write_bytes(b"\x00\xff\xfe\x80" * 50)
    monkeypatch.setattr(library, "MAX_LIBRARY_BYTES", 300)
    _write(lib, "huge.json", {"agents": {"a": _agent(system_prompt="가" * 500)}})
    view = scan_library(lib)
    assert view.agents == () and {i.file for i in view.issues} == {"cp949.json", "binary.json", "huge.json"}


def test_a_file_that_cannot_be_opened_does_not_stop_the_scan(lib, monkeypatch):
    _write(lib, "locked.json", {"agents": {"a": _agent()}})
    _write(lib, "good.json", {"agents": {"b": _agent()}})
    original = Path.read_text

    def read_text(self, *args, **kwargs):
        if self.name == "locked.json":
            raise PermissionError("다른 프로그램이 사용 중입니다")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    view = scan_library(lib)
    assert [a.key for a in view.agents] == ["b"] and view.issues[0].file == "locked.json"


def test_missing_folder_subfolders_and_other_files_are_fine(tmp_path, lib):
    assert scan_library(tmp_path / "없는 폴더") == library.LibraryView()
    (tmp_path / "file").write_text("x", encoding="utf-8")
    assert scan_library(tmp_path / "file").agents == ()
    (lib / "folder.json").mkdir()
    _write(lib, "note.txt", "메모")
    _write(lib, "x.json.tmp", "{")
    assert scan_library(lib) == library.LibraryView()


def test_a_bom_and_comment_keys_are_accepted(lib):
    (lib / "bom.json").write_text(
        json.dumps({"//": "설명", "agents": {"// a": "설명", "a": _agent(**{"// name": "이름"})}}, ensure_ascii=False),
        encoding="utf-8-sig",
    )
    view = scan_library(lib)
    assert [a.key for a in view.agents] == ["a"] and view.issues == ()


BAD_ENTRIES = {
    "객체가 아님": "문자열",
    "이름 없음": {"role": "R"},
    "이름이 공백": {"name": "  ", "role": "R"},
    "이름이 숫자": {"name": 3, "role": "R"},
    "역할 없음": {"name": "A"},
    "온도 범위 밖": _agent(temperature=9),
    "진영 오타": _agent(debate_stance="judge"),
    "도구가 문자열": _agent(allowed_mcp_servers="filesystem"),
    "도구 이름이 객체": _agent(allowed_mcp_servers=[{}]),
    "스킬 이름 오류": _agent(allowed_skills=["../x"]),
    # 카드 테두리의 CSS로 그대로 들어가 화면을 깨뜨리는 값입니다.
    "화면을 깨는 색": _agent(card_color="red;oops"),
    "색이 숫자": _agent(color=3),
    "아이콘 제어 문자": _agent(icon="a\nb"),
    "중첩 설정 오류": _agent(sequential_thinking={"mode": "없는 모드"}),
    "프롬프트가 객체": _agent(system_prompt={"a": 1}),
}


@pytest.mark.parametrize("block", BAD_ENTRIES.values(), ids=BAD_ENTRIES.keys())
def test_a_bad_entry_is_reported_and_its_neighbours_survive(lib, block):
    _write(lib, "mixed.json", {"agents": {"bad": block, "good": _agent()}})
    view = scan_library(lib)
    assert [a.key for a in view.agents] == ["good"]
    assert [(i.file, i.key) for i in view.issues] == [("mixed.json", "bad")] and view.issues[0].message
    assert view.files == ("mixed.json",), "항목 하나가 잘못되어도 그 파일에는 계속 추가할 수 있습니다"


def test_orchestrator_and_bad_keys_are_left_out(lib):
    _write(lib, "a.json", {"agents": {"orchestrator": _agent(), "한글키": _agent(), "": _agent(), "ok-1": _agent()}})
    view = scan_library(lib)
    assert [a.key for a in view.agents] == ["ok-1"] and len(view.issues) == 3


@pytest.mark.parametrize("data", [{}, {"agents": None}, {"agents": []}, {"agents": "x"}])
def test_a_file_without_an_agents_object_is_reported(lib, data):
    _write(lib, "a.json", data)
    view = scan_library(lib)
    assert view.agents == () and len(view.issues) == 1


def test_odd_category_and_tags_do_not_drop_the_agent(lib):
    _write(lib, "a.json", {"agents": {"a": _agent(category=["x"], tags="통계, 시각화"), "b": _agent(category=3, tags={"x": 1})}})
    a, b = scan_library(lib).agents
    assert (a.category, a.tags) == ("x", ("통계", "시각화"))
    assert (b.category, b.tags) == (library.UNCATEGORIZED, ())


def test_unset_environment_variables_do_not_drop_the_agent(lib, monkeypatch):
    monkeypatch.delenv("NO_SUCH_LIBRARY_VAR", raising=False)
    _write(lib, "a.json", {"agents": {"a": _agent(temperature="${NO_SUCH_LIBRARY_VAR}", api_key="${NO_SUCH_LIBRARY_VAR}")}})
    agent, = scan_library(lib).agents
    assert agent.block["api_key"] == "${NO_SUCH_LIBRARY_VAR}"


def test_same_key_in_two_files_is_two_agents(lib):
    _write(lib, "b.json", {"agents": {"a": _agent(name="B")}})
    _write(lib, "agent_library.json", {"agents": {"a": _agent(name="A")}})
    assert [a.id for a in scan_library(lib).agents] == ["agent_library.json/a", "b.json/a"]


# ------------------------------------------------------------ 저장소에 포함된 라이브러리


def test_the_shipped_library_is_clean():
    view = scan_library(ROOT / "agent_library")
    assert view.issues == ()
    keys = [a.key for a in view.agents]
    assert len(keys) == len(set(keys)), "예제 간에 키가 겹치지 않아야 합니다"
    base = [a for a in view.agents if a.file == library.DEFAULT_LIBRARY_FILE]
    assert {"architect", "coder", "critic", "diagnostician"} <= {a.key for a in base}
    assert len(view.agents) - len(base) >= 200
    for agent in view.agents:
        assert agent.category != library.UNCATEGORIZED and agent.tags and agent.system_prompt, agent.id
        assert not {"model", "api_key", "api_base"} & set(agent.block), f"{agent.id}: 연결 정보는 llm 설정을 상속합니다"
        if agent.stance == "diagnostician":
            assert "sandbox" in agent.servers, f"{agent.id}: 실행 도구가 없으면 발언마다 미검증 경고가 붙습니다"


# ------------------------------------------------------------ 검색과 필터


@pytest.fixture()
def view(lib):
    _write(lib, "a.json", {"agents": {
        "analyst": _agent(category="데이터", tags=["통계", "Python"], system_prompt=["보고서를 씁니다.", "SQL도 씁니다."]),
        "reviewer": _agent(name="SQL 검토자", role="Review", category="품질", tags=["Python"], debate_stance="critic"),
    }})
    _write(lib, "b.json", {"agents": {"writer": _agent(name="작가", role="글쓰기", tags=["통계"])}})
    return scan_library(lib)


@pytest.mark.parametrize("given, expected", [
    ({}, ["analyst", "reviewer", "writer"]),
    ({"query": "python"}, ["analyst", "reviewer"]),
    ({"query": "  보고서   SQL "}, ["analyst"]),
    ({"query": "sql"}, ["reviewer", "analyst"]),  # 이름에 있는 쪽이 앞
    ({"query": "없는말"}, []),
    ({"category": "품질"}, ["reviewer"]),
    ({"category": library.UNCATEGORIZED}, ["writer"]),
    ({"stance": "critic"}, ["reviewer"]),
    ({"file": "b.json"}, ["writer"]),
    ({"tags": ["통계"]}, ["analyst", "writer"]),
    ({"tags": ["통계", "Python"]}, ["analyst"]),
    ({"query": "통계", "file": "a.json"}, ["analyst"]),
])
def test_filter(view, given, expected):
    assert [a.key for a in LibraryFilter(**given).apply(view.agents)] == expected


def test_categories_put_uncategorized_last(view):
    assert view.categories == ["데이터", "품질", library.UNCATEGORIZED]


# ------------------------------------------------------------ 풀에 복사


def test_copies_get_numbered_keys_that_never_collide(view):
    plan = plan_copies([view.agents[0], view.agents[0], view.agents[1]], ["analyst", "analyst_2"])
    assert [key for _, key in plan] == ["analyst_3", "analyst_4", "reviewer"]
    assert library.unique_key("orchestrator", []) == "orchestrator_2"


def test_the_copied_block_keeps_the_source_text_but_not_the_library_fields(lib):
    block = _agent(
        category="데이터", tags=["통계"], debate_priority=5, enabled=False, model="${MY_MODEL:-openai/gpt-4o}",
        api_key="${OPENAI_API_KEY}", allowed_mcp_servers=["ghost"],
        allowed_skills=["ghost-skill"], system_prompt=["한 줄", "두 줄"], **{"// model": "설명"},
    )
    _write(lib, "a.json", {"agents": {"a": block}})
    agent, = scan_library(lib).agents
    copied = pool_block(agent)
    assert copied == {k: v for k, v in block.items() if k not in ("category", "tags", "debate_priority", "enabled")}
    copied["system_prompt"].append("세 줄")
    assert agent.system_prompt == "한 줄\n두 줄" and len(agent.block["system_prompt"]) == 2, "원본과 나눠 갖지 않습니다"


def test_missing_servers_and_skills_are_named_not_removed(lib):
    _write(lib, "a.json", {"agents": {"a": _agent(allowed_mcp_servers=["filesystem", "ghost"], allowed_skills=["s1"])}})
    agent, = scan_library(lib).agents
    assert missing_references(agent, ["filesystem"], []) == (["ghost"], ["s1"])
    assert pool_block(agent)["allowed_mcp_servers"] == ["filesystem", "ghost"]
    notes = copy_notes(agent, "a_2", {"filesystem"}, [], {"a"})
    assert len(notes) == 3 and "ghost" in notes[0] and "s1" in notes[1] and "tool_security.agents.a" in notes[2]
    assert copy_notes(agent, "a", {"filesystem", "ghost"}, ["s1"], {"a"}) == []


def test_copying_writes_every_agent_at_once_and_the_conf_still_loads(conf, view):
    blocks = {key: pool_block(agent) for agent, key in plan_copies(view.agents, ["critic"])}
    assert add_agent_blocks_to_conf_file(blocks, conf) == ["analyst", "reviewer", "writer"]
    cfg = load_config(conf)
    assert cfg.agents["analyst"].system_prompt == "보고서를 씁니다.\nSQL도 씁니다."
    assert cfg.agents["analyst"].model == "openai/gpt-4o", "적지 않은 항목은 llm을 상속합니다"
    data = read_conf_file(conf)
    assert data["// app"] == "설명" and "category" not in data["agents"]["analyst"]


@pytest.mark.parametrize("blocks, message", [
    ({"new": _agent(), "critic": _agent()}, "이미"),
    ({"new": _agent(), "bad": _agent(temperature=9)}, "올바르지 않습니다"),
    ({"new": _agent(), "bad key": _agent()}, "사용할 수 없습니다"),
    ({"orchestrator": _agent()}, "오케스트레이터"),
])
def test_one_bad_copy_writes_nothing(conf, blocks, message):
    before = conf.read_bytes()
    with pytest.raises(UserInputError, match=message):
        add_agent_blocks_to_conf_file(blocks, conf)
    assert conf.read_bytes() == before


def test_a_refused_copy_does_not_reveal_resolved_secrets(conf, monkeypatch):
    monkeypatch.setenv("LIBRARY_TEST_SECRET", "top-secret-value")
    with pytest.raises(UserInputError) as caught:
        add_agent_blocks_to_conf_file({"a": _agent(api_key="${LIBRARY_TEST_SECRET}", temperature="${LIBRARY_TEST_SECRET}")}, conf)
    assert "top-secret-value" not in str(caught.value)


def test_the_service_refuses_the_same_key_twice(conf, view, monkeypatch):
    monkeypatch.setattr(roster_reads, "conf_path", lambda: str(conf))
    writes = RosterWrites()
    with pytest.raises(ValueError, match="두 번"):
        writes.copy_from_library([(view.agents[0], "x"), (view.agents[1], "x")])
    writes.copy_from_library([(view.agents[0], "x"), (view.agents[1], "y")])
    assert {"x", "y"} <= set(read_conf_file(conf)["agents"])


def test_key_problems_are_explained():
    assert key_problem(["a", "b"], ["c"]) == ""
    assert "사용할 수 없습니다" in key_problem(["a b"], [])
    assert "숫자나 하이픈으로 시작할 수 없습니다" in key_problem(["3d_modeler"], [])
    assert key_problem(["_draft", "agent-2"], []) == "", "밑줄로 시작하거나 중간·끝에 숫자·하이픈이 있는 키는 됩니다"
    assert "이미" in key_problem(["c"], ["c"])
    assert "두 번" in key_problem(["a", "a"], [])


# ------------------------------------------------------------ 추가·수정·삭제


SOURCE = {
    "//": "파일 설명",
    "other": {"keep": [1, 2]},
    "agents": {"// first": "설명", "first": _agent(), "second": _agent(name="둘째", system_prompt=["가", "나"], timeout=30)},
}


@pytest.fixture()
def source(lib):
    return _write(lib, "a.json", SOURCE)


def _data(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_add_keeps_everything_else_in_the_file(lib, source):
    add_library_agent("a.json", "third", _agent(name="셋째"), root=lib)
    data = _data(source)
    assert data["agents"].pop("third")["name"] == "셋째"
    assert data == SOURCE and list(lib.glob("*.tmp")) == []


def test_add_to_a_new_file_and_a_new_folder(tmp_path):
    folder = tmp_path / "없던 폴더"
    add_library_agent("내 에이전트", "a", _agent(), new_file=True, root=folder)
    assert [a.id for a in scan_library(folder).agents] == ["내 에이전트.json/a"]
    with pytest.raises(LibraryError, match="이미 있습니다"):
        add_library_agent("내 에이전트.json", "b", _agent(), new_file=True, root=folder)


def test_update_replaces_one_entry_in_place(lib, source):
    _, second = scan_library(lib).agents
    update_library_agent("a.json", "second", "renamed", _agent(name="새 이름"), expected=second.block, root=lib)
    data = _data(source)
    assert list(data["agents"]) == ["// first", "first", "renamed"] and data["agents"]["renamed"]["name"] == "새 이름"
    assert data["agents"]["first"] == SOURCE["agents"]["first"] and data["other"] == SOURCE["other"]


def test_remove_keeps_the_file_and_the_comments(lib, source):
    first, second = scan_library(lib).agents
    remove_library_agent("a.json", "first", expected=first.block, root=lib)
    remove_library_agent("a.json", "second", expected=second.block, root=lib)
    assert _data(source) == {**SOURCE, "agents": {"// first": "설명"}}


def test_an_entry_changed_elsewhere_is_not_overwritten(lib, source):
    first, second = scan_library(lib).agents
    changed = copy.deepcopy(SOURCE)
    changed["agents"]["first"]["role"] = "다른 사람이 고침"
    del changed["agents"]["second"]
    _write(lib, "a.json", changed)
    with pytest.raises(LibraryError, match="수정되었습니다"):
        update_library_agent("a.json", "first", "first", _agent(), expected=first.block, root=lib)
    with pytest.raises(LibraryError, match="수정되었습니다"):
        remove_library_agent("a.json", "first", expected=first.block, root=lib)
    with pytest.raises(LibraryError, match="없습니다"):
        remove_library_agent("a.json", "second", expected=second.block, root=lib)
    assert _data(source) == changed


@pytest.mark.parametrize("text", [
    '{"agents": {', "[]", '{"agents": []}',
    '{"agents": {"a": {"name": "A", "role": "R"}, "a": {"name": "B", "role": "R"}}}',
], ids=["깨진 파일", "배열", "agents가 배열", "같은 키 두 번"])
def test_a_file_that_cannot_be_read_safely_is_never_rewritten(lib, text):
    path = _write(lib, "a.json", text)
    before = path.read_bytes()
    with pytest.raises(LibraryError):
        add_library_agent("a.json", "new", _agent(), root=lib)
    with pytest.raises(LibraryError):
        remove_library_agent("a.json", "a", expected={"name": "B", "role": "R"}, root=lib)
    assert path.read_bytes() == before


@pytest.mark.parametrize("key, block", [
    ("orchestrator", _agent()), ("한글", _agent()), ("a", _agent(temperature=9)), ("a", {"name": "A"}),
    ("a", _agent(name="\ud800")), ("first", _agent()),
])
def test_an_invalid_entry_is_never_saved(lib, source, key, block):
    before = source.read_bytes()
    with pytest.raises(LibraryError):
        add_library_agent("a.json", key, block, root=lib)
    assert source.read_bytes() == before


def test_a_failed_write_reports_and_leaves_the_original(lib, source, monkeypatch):
    before = source.read_bytes()

    def refuse(*args):
        raise PermissionError("다른 프로그램이 사용 중입니다")

    monkeypatch.setattr("app.config.loader.os.replace", refuse)
    with pytest.raises(LibraryError, match="저장하지 못했습니다"):
        add_library_agent("a.json", "new", _agent(), root=lib)
    assert source.read_bytes() == before and list(lib.glob("*.tmp")) == []


@pytest.mark.parametrize("name", [
    "", "   ", "..", "../x", "..\\x", "a/b", "C:x", "con", "NUL.json", "com1.x", ".json", "a\x00", "x" * 70, "a?", "a .json",
])
def test_unsafe_file_names_are_refused(tmp_path, name):
    with pytest.raises(LibraryError):
        add_library_agent(name, "a", _agent(), new_file=True, root=tmp_path / "lib")
    assert not (tmp_path / "lib").exists() and list(tmp_path.rglob("*.json")) == []


@pytest.mark.parametrize("file", ["../conf.json", "..\\conf.json", "/etc/x.json", "a.txt", "", "sub/a.json"])
def test_existing_file_names_cannot_leave_the_folder(lib, file):
    for write in (
        lambda: add_library_agent(file, "a", _agent(), root=lib),
        lambda: remove_library_agent(file, "a", expected={}, root=lib),
        lambda: update_library_agent(file, "a", "a", _agent(), expected={}, root=lib),
    ):
        with pytest.raises(LibraryError):
            write()


def test_good_file_names():
    assert check_file_name("my_agents") == "my_agents.json"
    assert check_file_name(" 우리팀 에이전트.json ") == "우리팀 에이전트.json"


# ------------------------------------------------------------ 양식 ↔ 블록


def test_saving_a_form_without_changes_keeps_the_block_as_written(lib):
    block = {
        "role": "R", "name": "A", "// 메모": "설명", "color": "#112233", "system_prompt": ["가", "나"],
        "allowed_mcp_servers": ["ghost"], "temperature": 0.3, "tags": ["t"],
        "sequential_thinking": {"enabled": True}, "enabled": False,
    }
    _write(lib, "a.json", {"agents": {"a": block}})
    agent, = scan_library(lib).agents
    basic = {
        "name": agent.name, "role": agent.role, "category": "", "tags": ", ".join(agent.tags),
        "card_color": agent.card_color, "icon": agent.icon, "debate_stance": agent.stance,
        "allowed_mcp_servers": list(agent.servers), "allowed_skills": [], "system_prompt": agent.system_prompt,
    }
    advanced = parse_advanced(json.dumps(advanced_fields(agent.block), ensure_ascii=False))
    saved = compose_block(basic, advanced, agent.block)
    expected = {("card_color" if k == "color" else k): v for k, v in block.items()}
    assert saved == expected and list(saved) == list(expected), "자리도 그대로입니다"


def test_form_values_are_normalized():
    block = compose_block({"name": " A ", "role": "R", "tags": "a, b,a, ", "debate_stance": "neutral",
                           "system_prompt": "가\r\n나\n"}, {})
    assert block == {"name": "A", "role": "R", "tags": ["a", "b"], "allowed_mcp_servers": [], "system_prompt": ["가", "나"]}


@pytest.mark.parametrize("text, message", [
    ("{", "문법"), ("[]", "객체"), ('{"temperature": NaN}', "읽지 못했습니다"), ('{"name": "x"}', "위 양식"),
    ('{"color": "x"}', "위 양식"), ('{"temprature": 1}', "모르는"), ('{"model": "a", "model": "b"}', "두 번"),
])
def test_bad_advanced_json_is_explained(text, message):
    with pytest.raises(LibraryError, match=message):
        parse_advanced(text)


def test_unknown_fields_already_in_the_file_can_stay():
    assert parse_advanced('{"memo": 1}', {"memo": 2}) == {"memo": 1}
    with pytest.raises(LibraryError, match="모르는"):
        parse_advanced('{"memo": 1}', {"name": "A"})


def test_advanced_json_accepts_comments_aliases_and_blank():
    assert parse_advanced("  ") == {}
    assert parse_advanced('{"// 메모": "x", "api_url": "http://x", "temperature": 0.1}')["api_url"] == "http://x"


# ------------------------------------------------------------ 패키지 반입


def test_shipped_files_fill_only_what_is_missing(lib):
    _write(lib, "mine.json", {"agents": {"mine": _agent()}})
    before = (lib / "mine.json").read_bytes()
    _write(lib, "mine.json.new", {"agents": {}})
    _write(lib, "fresh.json.new", {"agents": {"a": _agent()}})
    assert install_shipped_files(lib) == ["fresh.json"]
    assert (lib / "mine.json").read_bytes() == before
    assert sorted(p.name for p in lib.iterdir()) == ["fresh.json", "mine.json"]
    (lib / "mine.json").unlink()
    assert install_shipped_files(lib) == [] and not (lib / "mine.json").exists(), "지운 파일이 되살아나지 않습니다"


def test_installing_shipped_files_never_raises(tmp_path, lib, monkeypatch):
    assert install_shipped_files(tmp_path / "없는 폴더") == []
    _write(lib, "a.json.new", "{}")
    monkeypatch.setattr(library.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError("잠김")))
    assert install_shipped_files(lib) == [] and (lib / "a.json.new").exists()


def test_packages_carry_the_library_under_the_shipped_name(tmp_path, monkeypatch):
    import package_offline
    import package_source

    names = sorted(p.name for p in (ROOT / "agent_library").glob("*.json"))
    items = package_source.collect_agent_library()
    assert [rel for _, rel in items] == [f"agent_library/{n}.new" for n in names] and names
    assert package_source.scan_for_secrets(items) == []

    monkeypatch.setattr(package_offline, "STAGING_DIR", tmp_path)
    mine = tmp_path / "agent_library" / "software.json"
    mine.parent.mkdir()
    mine.write_text('{"agents": {}}', encoding="utf-8")
    (mine.parent / "old.json.new").write_text("{}", encoding="utf-8")
    package_offline.stage_agent_library()
    assert mine.read_text(encoding="utf-8") == '{"agents": {}}', "번들에서 고친 파일은 건드리지 않습니다"
    assert sorted(p.name for p in mine.parent.glob("*.new")) == [f"{n}.new" for n in names]
    # 압축 파일에는 배포용 이름(*.json.new)만 포함합니다 (원래 이름이 들어가면 압축 해제 시 대상 PC의 파일을 덮어씁니다).
    assert package_offline._is_excluded(Path("agent_library/software.json"))  # noqa: SLF001
    assert not package_offline._is_excluded(Path("agent_library/software.json.new"))  # noqa: SLF001


def test_packaging_stops_when_the_library_is_missing(tmp_path, monkeypatch):
    import package_offline
    import package_source

    monkeypatch.setattr(package_offline, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(package_offline, "STAGING_DIR", tmp_path / "bundle")
    with pytest.raises(FileNotFoundError, match="agent_library"):
        package_offline.stage_agent_library()

    monkeypatch.setattr(package_source, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["package_source.py", "--out-dir", str(tmp_path / "dist")])
    with pytest.raises(SystemExit, match="agent_library"):
        package_source.main()
    assert not (tmp_path / "dist").exists(), "반쪽짜리 패키지를 남기지 않습니다"


# ------------------------------------------------------------ 화면


def _texts(element: ui.element) -> str:
    return "\n".join(str(getattr(e, "text", "")) for e in element.descendants())


@pytest.mark.asyncio
async def test_the_browser_filters_pages_and_keeps_the_selection(ui_page, lib):
    _write(lib, "a.json", {"agents": {f"agent_{n:02}": _agent(name=f"이름{n:02}", category="짝" if n % 2 == 0 else "홀")
                                      for n in range(45)}})
    with ui_page:
        browser = LibraryBrowser(on_selection_changed=lambda: None)
        browser.build()
        browser.set_view(scan_library(lib))
        assert "이름00" in _texts(browser.list_box) and "이름20" not in _texts(browser.list_box)
        browser._toggle("a.json/agent_44", True)  # noqa: SLF001
        browser.category_in.set_value("홀")
        assert "이름00" not in _texts(browser.list_box) and "이름01" in _texts(browser.list_box)
        browser._select_all_shown()  # noqa: SLF001
        assert len(browser.selected) == 23, "조건이 바뀌어도 앞서 고른 것이 남습니다"
        browser.reset_filter()
        assert "45개 표시" in browser.count_label.text
        # 파일에서 사라진 항목은 선택에서도 빠지고, 없어진 분야로 걸러 둔 조건은 풀립니다.
        browser.category_in.set_value("홀")
        _write(lib, "a.json", {"agents": {"agent_44": _agent(category="짝")}})
        browser.set_view(scan_library(lib))
        assert [a.key for a in browser.selected] == ["agent_44"] and browser.filter.category == ""


@pytest.mark.asyncio
async def test_a_row_that_cannot_be_drawn_does_not_blank_the_list(ui_page, view, monkeypatch):
    from app.ui.components import agent_library as module

    original = module.agent_avatar

    def avatar(agent, size="sm"):
        if agent.key == "reviewer":
            raise RuntimeError("그릴 수 없음")
        original(agent, size)

    monkeypatch.setattr(module, "agent_avatar", avatar)
    with ui_page:
        browser = LibraryBrowser(on_selection_changed=lambda: None)
        browser.build()
        browser.set_view(view)
    text = _texts(browser.list_box)
    assert "a.json/reviewer 항목을 표시하지 못했습니다" in text and "작가" in text


class PageService(RosterReads, RosterApply):
    """페이지의 조회와 반영. 쓰기는 진짜 `RosterWrites` 가 `roster_reads.conf_path` 로 이 conf 에 합니다."""

    def __init__(self, root: Path, conf_path: Path):
        self.root, self.conf, self.lock, self.applied = root, conf_path, "", []

    def conf_path(self):  # noqa: D102
        return str(self.conf)

    def config(self):
        return load_config(self.conf)

    def configured_agents(self):
        return dict(load_config(self.conf).agents)

    def skills_view(self):
        return [], None

    def running_debate_lock_reason(self):
        return self.lock

    async def library_view(self):
        return scan_library(self.root)

    async def apply_to_running_app(self, done_message, restart_servers=True):
        self.applied.append((done_message, restart_servers))
        return Notice(done_message, "positive")


@pytest.fixture()
def page_parts(lib, conf, monkeypatch):
    monkeypatch.setattr(library, "LIBRARY_DIR", lib)
    notes = []
    monkeypatch.setattr(page_module, "_notify", lambda message, level="positive": notes.append((level, message)))
    monkeypatch.setattr(ui, "notify", lambda message, **kw: notes.append((kw.get("type"), message)))
    monkeypatch.setattr(roster_reads, "conf_path", lambda: str(conf))
    return PageService(lib, conf), notes


@pytest.mark.asyncio
async def test_the_page_opens_with_only_broken_files(ui_page, lib, page_parts):
    service, _ = page_parts
    _write(lib, "broken.json", "{")
    with ui_page:
        page = LibraryPage(service, RosterWrites(), service)
        await page.build()
        assert page.issues_box.visible and "broken.json" in _texts(page.issues_box)
        page.edit_dialog.open(page.view)
        assert page.edit_dialog.file_in.value == page_module.NEW_FILE, "쓸 수 있는 파일이 없으면 새 파일로 시작합니다"


@pytest.mark.asyncio
async def test_the_page_adds_edits_and_deletes(ui_page, lib, page_parts):
    service, notes = page_parts
    with ui_page:
        page = LibraryPage(service, RosterWrites(), service)
        await page.build()
        form: LibraryEditDialog = page.edit_dialog

        form.open(page.view)
        await form._save()  # noqa: SLF001 - 빈 양식은 저장되지 않습니다
        assert notes[-1][0] == "warning" and page.view.agents == ()
        form.key_in.set_value("writer")
        form.name_in.set_value("작가")
        form.role_in.set_value("글쓰기")
        form.category_in.set_value("글")
        form.tags_in.set_value("소설, 창작")
        form.prompt_in.set_value("첫 줄\n둘째 줄")
        form.advanced_in.set_value('{"temperature": 0.9}')
        await form._save()  # noqa: SLF001
        agent, = page.view.agents
        assert (agent.file, agent.key, agent.tags) == ("agent_library.json", "writer", ("소설", "창작"))
        assert agent.block["temperature"] == 0.9 and not page.issues_box.visible

        form.open(page.view, agent)
        form.advanced_in.set_value('{"temperature": 9}')
        await form._save()  # noqa: SLF001
        assert notes[-1][0] == "warning" and page.view.agents[0] == agent, "잘못된 값은 저장되지 않습니다"
        form.advanced_in.set_value("")
        form.key_in.set_value("novelist")
        await form._save()  # noqa: SLF001
        agent, = page.view.agents
        assert agent.key == "novelist" and "temperature" not in agent.block and agent.system_prompt == "첫 줄\n둘째 줄"

        page._open_delete(agent)  # noqa: SLF001
        await page._delete()  # noqa: SLF001
        assert page.view.agents == () and (lib / "agent_library.json").is_file()


@pytest.mark.asyncio
async def test_the_page_copies_to_the_pool_unless_a_debate_is_running(ui_page, lib, conf, page_parts):
    service, notes = page_parts
    _write(lib, "a.json", {"agents": {"critic": _agent(name="비평가", tags=["t"]), "other": _agent()}})
    with ui_page:
        page = LibraryPage(service, RosterWrites(), service)
        await page.build()
        critic, other = page.view.agents
        service.lock = "토론 중"
        page._open_copy([critic])  # noqa: SLF001
        assert notes[-1][0] == "warning" and page.copy_dialog._agents == []  # noqa: SLF001

        service.lock = ""
        page._open_copy([critic, other])  # noqa: SLF001
        dialog: CopyDialog = page.copy_dialog
        assert dialog._inputs[critic.id].value == "critic_2"  # noqa: SLF001
        dialog._inputs[critic.id].set_value("critic")  # noqa: SLF001
        await dialog._confirm()  # noqa: SLF001
        assert notes[-1][0] == "warning" and "other" not in read_conf_file(conf)["agents"]

        dialog._inputs[critic.id].set_value("my_critic")  # noqa: SLF001
        # 확인 창을 연 사이에 토론이 시작되었을 수 있습니다.
        service.lock = "토론 중"
        await dialog._confirm()  # noqa: SLF001
        assert "my_critic" not in read_conf_file(conf)["agents"]
        service.lock = ""
        await dialog._confirm()  # noqa: SLF001
        agents = read_conf_file(conf)["agents"]
        assert agents["my_critic"]["name"] == "비평가" and "tags" not in agents["my_critic"] and "other" in agents
        assert service.applied and service.applied[-1][1] is False, "도구 서버를 다시 띄우지 않습니다"
