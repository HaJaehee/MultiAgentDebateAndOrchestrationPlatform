"""화면 경로(URL) 상수 정의. 여러 화면 패키지가 서로를 참조할 때 이 모듈을 사용합니다.

체험 화면이 쉬운 화면으로, 전문가 화면이 쉬운 화면으로 이동하는 버튼이 있습니다. 각 화면
패키지에 URL을 직접 두면 버튼 하나 때문에 패키지끼리 서로를 import하게 되므로, 이곳에 한데 모아 둡니다.
"""

TRIAL_HOME = "/trial"
TRIAL_LOGIN_PATH = "/trial/login"
TRIAL_LOGOUT_PATH = "/trial/logout"
TRIAL_ADMIN = "/trial/admin"

# 세션 비교 페이지 경로 (v1.5, `app/ui/compare_page.py`). 사이드바 및 분기 알림 링크에서 사용됩니다.
COMPARE_PAGE = "/compare"


def compare_url(a: str, b: str = "") -> str:
    """두 세션을 나란히 비교하는 페이지 URL을 반환합니다. `b`를 생략하고 `a`가 분기 세션인 경우 원본 세션이 반대쪽에 자동으로 배치됩니다."""
    return f"{COMPARE_PAGE}?a={a}" + (f"&b={b}" if b else "")

# 발언 모아 보기 창 경로 (`app/ui/focus/page.py`). 선택한 에이전트의 발언만 따로 띄우는 별도 브라우저 창입니다.
FOCUS_PAGE = "/focus"


def focus_url(session_id: str, agent_keys: list) -> str:
    """특정 대화에서 선택한 에이전트의 발언만 모아 보는 페이지 URL을 반환합니다."""
    return f"{FOCUS_PAGE}/{session_id}?agents=" + ",".join(agent_keys)

# 파일 변경 내역 창 경로 (`app/ui/changes/page.py`, ADR-066). 쓰기 도구가 수정한 파일의 변경점을 호출별로 확인하는 별도 브라우저 창입니다.
CHANGES_PAGE = "/changes"


def changes_url(session_id: str, agent_keys: list, call: str = "") -> str:
    """파일 변경 내역 창 URL을 반환합니다. `agent_keys`가 비어 있으면 전체 에이전트를 표시하며, `call`은 처음 선택할 호출 키(`<발언 ID>:<순번>`)입니다."""
    url = f"{CHANGES_PAGE}/{session_id}?agents=" + ",".join(agent_keys)
    return url + (f"&call={call}" if call else "")

# 휴대폰 화면 경로 (`app/ui/mobile/page.py`). `/mobile` 은 대화 목록, `/mobile/{session_id}` 는 대화 하나입니다.
MOBILE_PAGE = "/mobile"


def mobile_url(session_id: str = "") -> str:
    """휴대폰 화면 URL. 대화 ID 를 주면 그 대화를, 없으면 대화 목록을 엽니다."""
    return f"{MOBILE_PAGE}/{session_id}" if session_id else MOBILE_PAGE

# 3D 토론장 경로 (`app/ui/stage/page.py`). `/stage` 는 대화 목록, `/stage/{session_id}` 는 대화 하나입니다.
STAGE_PAGE = "/stage"


def stage_url(session_id: str = "") -> str:
    """3D 토론장 URL. 대화 ID 를 주면 그 대화를, 없으면 대화 목록을 엽니다."""
    return f"{STAGE_PAGE}/{session_id}" if session_id else STAGE_PAGE

# 에이전트 라이브러리 관리 페이지 경로 (`app/ui/library_page.py`).
LIBRARY_PAGE = "/agent-library"

# 워크플로 팩 카탈로그·설치 페이지 경로 (`app/ui/packs_page.py`, ADR-071).
PACKS_PAGE = "/packs"

EASY_HOME = "/trial/easy"
EASY_BUILD = f"{EASY_HOME}/build"
EASY_RUN = f"{EASY_HOME}/run"
