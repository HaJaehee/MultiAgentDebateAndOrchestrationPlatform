"""프로젝트 루트와 데이터 폴더.

설정(`app.config`)이 아니라 이 잎 모듈에 둡니다. 접속 토큰(`common.security`)과 그래프 폴더
(`common.graph_store`)도 이 경로를 쓰는데, `common` 이 `config` 를 부르면 `config` → `common.errors` /
`common.tool_rules` 와 패키지 순환이 생기기 때문입니다.
"""

from __future__ import annotations

from pathlib import Path

# 저장소(설치) 루트. `app/common/paths.py` 에서 두 단계 위입니다.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 앱이 만들어 쓰는 파일(접속 토큰, 감사 기록, 그래프, 진단 기록 등)의 폴더입니다.
DATA_DIR = PROJECT_ROOT / "data"
