"""DuckDuckGo 웹 검색 MCP 서버 실행기 (`web_search`).

`duckduckgo-mcp-server`(PyPI, 0.6.x)를 그대로 띄우되, 검색 요청이 흉내 내는 브라우저만 바꿉니다.

## 왜 필요한가

html.duckduckgo.com 은 TLS 지문이 마음에 들지 않는 클라이언트에게 HTTP 202 와 빈 결과 페이지(봇 검사)를
돌려줍니다. 그러면 서버는 "No results were found ..." 만 답합니다. 패키지는 이때 `curl_cffi` 로 브라우저의
TLS 핸드셰이크를 흉내 내어 다시 묻는데, 흉내 낼 브라우저가 코드에 `chrome131` 로 고정되어 있습니다.
2026-12-19 확인에서 DuckDuckGo 는 chrome131·chrome 흉내에도 202 를 주었고, safari 흉내에는 200 과 결과
10건을 주었습니다 (html·lite 주소 모두).

그래서 여기서는 `curl_cffi.requests.AsyncSession` 을 흉내 대상만 바꾼 하위 클래스로 갈아 끼운 뒤 패키지의
`main()` 을 부릅니다. 패키지는 요청할 때마다 `from curl_cffi.requests import AsyncSession` 으로 가져오므로
이 교체가 그대로 적용됩니다. 패키지 파일은 고치지 않으므로 다시 설치해도 이 동작은 유지됩니다.

브라우저를 띄우는 것이 아닙니다. curl 이 TLS 지문·HTTP/2 설정·헤더 순서만 Safari 처럼 맞춥니다. DuckDuckGo 가
자바스크립트 챌린지나 IP 차단으로 바꾸면 이 방법으로는 넘지 못합니다.

## 설정 (환경 변수, conf.json 의 `env` 블록으로 줍니다)

  DDG_IMPERSONATE      흉내 낼 브라우저 (기본 safari). curl_cffi 가 아는 이름: safari, chrome, edge, firefox …
  DDG_SEARCH_BACKEND   기본 curl. 패키지 기본값(auto)은 httpx 로 먼저 물어 202 를 받은 뒤에야 curl 로
                       넘어가므로, 막히는 줄 아는 요청을 매번 한 번 더 보냅니다. auto·httpx 로 되돌릴 수 있습니다.
  그 밖의 DDG_* 는 패키지가 그대로 읽습니다 (DDG_SAFE_SEARCH, DDG_REGION 등).

필요한 패키지: pip install "duckduckgo-mcp-server[browser]<0.7"  ([browser] 가 curl_cffi 를 설치합니다.
0.7 부터는 mcp 2.x 를 요구해 git·fetch 등 mcp<2 서버가 깨집니다.)

실행: python server.py  (stdio)
"""

from __future__ import annotations

import os
import sys

DEFAULT_IMPERSONATE = "safari"
DEFAULT_SEARCH_BACKEND = "curl"


def _use_impersonation(target: str) -> bool:
    """`curl_cffi.requests.AsyncSession` 이 늘 `target` 브라우저를 흉내 내게 바꿉니다. curl_cffi 가 없으면 False."""
    try:
        import curl_cffi.requests as curl_requests
    except ImportError:
        return False

    base = curl_requests.AsyncSession

    class ImpersonatingSession(base):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs):
            kwargs["impersonate"] = target
            super().__init__(*args, **kwargs)

    curl_requests.AsyncSession = ImpersonatingSession
    return True


def main() -> None:
    # 패키지는 가져오는 순간 DDG_* 환경 변수를 읽으므로, 기본값은 가져오기 전에 둡니다.
    os.environ.setdefault("DDG_SEARCH_BACKEND", DEFAULT_SEARCH_BACKEND)
    target = os.environ.get("DDG_IMPERSONATE", "").strip() or DEFAULT_IMPERSONATE
    if not _use_impersonation(target):
        print(
            "Warning: curl_cffi is not installed, so searches cannot impersonate a browser and DuckDuckGo "
            "may return no results. Install it with: pip install \"duckduckgo-mcp-server[browser]<0.7\"",
            file=sys.stderr,
        )
        if os.environ.get("DDG_SEARCH_BACKEND") == DEFAULT_SEARCH_BACKEND:
            os.environ["DDG_SEARCH_BACKEND"] = "httpx"

    from duckduckgo_mcp_server.server import main as ddg_main

    ddg_main()


if __name__ == "__main__":
    main()
