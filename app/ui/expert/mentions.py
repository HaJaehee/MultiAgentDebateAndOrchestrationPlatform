"""전문가 화면의 @언급과 업로드: 작업 공간 파일·전문가·스킬 지목, 입력창 제안, 첨부 파일 저장.

로스터만 압니다. 작업 공간은 로스터의 작업 공간 칸이 정하고, 지목할 수 있는 전문가는 로스터의 참여자입니다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

from nicegui import run as ng_run, ui

from app.agents.media import attachment_notices
from app.agents.skills import scan_skills
from app.config import resolve_workspace_dir
from app.workdir.files import (
    MentionReport,
    UPLOAD_SUBDIR,
    agents_for_mentions,
    expand_mentions,
    get_workspace_index,
    skills_for_mentions,
    store_workspace_upload,
    suggest_mentions,
)


class Mentions:
    def __init__(self, roster_control: Any) -> None:
        self.roster_control = roster_control

    def workspace_root(self) -> Path:
        """이 대화의 작업 공간. 엔진이 턴을 열 때 쓰는 것과 같은 해석입니다."""
        return resolve_workspace_dir(self.roster_control.state.workspace_dir or None)

    def agents(self):
        return agents_for_mentions(
            self.roster_control.roster_agents(), self.roster_control.get_active_agent_keys()
        )

    def skills(self):
        # 스킬은 실시간입니다 (켜기·끄기, 폴더 추가). 지정은 이번 턴에 한해 allowed_skills 밖의
        # 스킬도 줄 수 있으므로, 이 전문가의 것만이 아니라 쓸 수 있는 스킬 전부가 후보입니다.
        return skills_for_mentions(scan_skills())

    async def provider(self, query: str) -> List[Dict[str, str]]:
        """입력창의 @ 제안. 폴더를 훑는 일은 디스크를 읽으므로 이벤트 루프 밖에서 합니다."""
        scan = await ng_run.io_bound(get_workspace_index().get, self.workspace_root())
        skills = await ng_run.io_bound(self.skills)
        return [
            s.to_dict()
            for s in suggest_mentions(query, scan.entries, self.agents(), skills=skills)
        ]

    async def on_upload_file(self, filename: str, content: bytes) -> str:
        return await ng_run.io_bound(store_workspace_upload, self.workspace_root(), filename, content)

    def upload_destination(self) -> str:
        return str(self.workspace_root() / UPLOAD_SUBDIR)

    async def with_references(self, text: str) -> Tuple[str, MentionReport]:
        """전송할 메시지의 @언급을 해석해 참조 블록을 첨부하고, 제외된 언급은 사용자에게 알립니다.

        본문에는 파일 내용 대신 경로만 남기며, 전문가 지목도 텍스트로만 전달합니다.
        지정된 스킬과 첨부 파일은 메타데이터(`MentionReport`)로 함께 반환하여, 엔진이 해당 전문가의 발언마다
        스킬을 사전 로드하고 입력 형식을 켠 에이전트에게는 파일 내용을 직접 실어 보낼 수 있게 합니다.
        """
        skills = await ng_run.io_bound(self.skills)
        expanded, report = await ng_run.io_bound(
            expand_mentions, text, self.workspace_root(), self.agents(), skills
        )
        for warning in report.warnings():
            ui.notify(warning, type="warning", position="bottom-right", multi_line=True)
        active = set(self.roster_control.get_active_agent_keys())
        notices, oversized = attachment_notices(
            report.files, [a for a in self.roster_control.roster_agents() if a.key in active],
        )
        for warning in oversized:
            ui.notify(warning, type="warning", position="bottom-right", multi_line=True)
        for notice in notices:
            ui.notify(notice, type="info", position="bottom-right", multi_line=True)
        return expanded, report
