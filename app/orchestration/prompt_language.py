"""오케스트레이터 지시문의 언어 (2026-12-19).

오케스트레이터에게 주는 지시는 영어로 적습니다. LLM 은 한국어보다 영어 지시를 적은 토큰으로 더 정확히 따릅니다.
지시가 영어여도 사람이 읽는 글(계획·합성·장부·제목)은 유저가 쓴 언어로 나와야 하므로, 그런 호출에는
`REPLY_IN_USER_LANGUAGE` 를 붙입니다. JSON 만 받는 호출(발언자 지명·태스크 분배 등)에는 붙이지 않되,
JSON 안에 사람이 읽을 글이 들어가면 붙입니다.
"""

REPLY_IN_USER_LANGUAGE = (
    "Write everything a person will read (prose, headings, labels, JSON text values) in the language of "
    "the user's request."
)
