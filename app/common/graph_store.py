"""그래프 토론의 그래프 파일이 놓이는 폴더 — `data/graphs/`.

파일 읽기·쓰기는 `app/orchestration/graphs/graph_files.py` 에 있습니다. 이 모듈은 폴더 위치만 정합니다.
외부 구동기(MADOWarGame)가 `from app.common.graph_store import graphs_dir` 로 이 폴더에 그래프 파일을 직접
써 넣으므로, 이 경로와 이름은 고정된 공개 표면입니다 (`tests/test_public_surface.py`).
"""

from pathlib import Path

from app.common.paths import DATA_DIR


def graphs_dir() -> Path:
    return DATA_DIR / "graphs"
