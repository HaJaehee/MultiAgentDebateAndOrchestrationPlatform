"""에이전트의 LLM 호출: `LLMCaller` (`caller`) 와 그 관심사별 모듈, 결정 LLM (`decision`), 연결 분류 (`connection`).

요청 만들기(`request`), 도구 루프(`loop`), 도구 호출 하나(`tool_calls`), 잘린·빈 답 복구(`recovery`), 맥락 창 맞추기(`context`),
한도 안내(`budget`), 사용량(`usage`), 동시 호출 문(`gate`), 전역 모델 대체(`fallback`) 등. `app.agents.models` 는 이 패키지를 쓰고,
이 패키지는 그 반대로 부르지 않습니다.
"""
