"""도구가 어떤 경로로도 닿으면 안 되는 MADO 자신의 파일.

도구 호출 검사(`manager` → `policy.hard_block`)와, 샌드박스가 confine 에서 읽기까지 막을 목록
(`client.host_server_env`) 이 같은 목록을 씁니다. 두 모듈이 모두 여기서 가져갑니다.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from app.config import active_config_path, get_config
from app.common.paths import PROJECT_ROOT
from app.database.session import sqlite_file_path


def protected_files() -> List[Path]:
    """도구가 어떤 경로로도 닿으면 안 되는 MADO 자신의 파일 (`policy.hard_block`).

    대부분은 설치 폴더 보호에 이미 들어 있습니다. 여기 따로 적는 것은 설정·DB 를
    설치 폴더 **밖**에 둔 경우까지 막기 위해서입니다. 플러그인 폴더는 다음 시작 때 앱 권한으로
    실행되므로, 작업 공간 안쪽을 가리키더라도 도구로 건드릴 수 없어야 합니다.
    """
    files: List[Path] = [PROJECT_ROOT / ".env", Path.cwd() / ".env"]
    config_path = active_config_path()
    if config_path is not None:
        files.append(config_path)
    try:
        files.extend(get_config().plugins.folders.values())
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 설치 폴더 보호는 남습니다
        pass
    try:
        # 서버 DB(PostgreSQL)는 지킬 파일이 없습니다. 주소의 `database` 는 파일이 아니라 DB 이름입니다.
        db_path = sqlite_file_path(get_config().app.db_url)
        if db_path is not None:
            if not db_path.is_absolute():
                db_path = Path.cwd() / db_path
            files.extend(db_path.with_name(db_path.name + suffix) for suffix in ("", "-wal", "-shm", "-journal"))
    except Exception:  # noqa: BLE001 - 주소를 못 풀어도 설치 폴더 보호는 남습니다
        pass
    return files
