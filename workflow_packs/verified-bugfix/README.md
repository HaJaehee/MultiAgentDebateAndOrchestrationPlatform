# 진단 완료 버그 수정 (`until_verified`)

추가 외부 MCP 서버나 환경변수 설정 없이, MADO 기본 구성(`coder`, `critic`, `diagnostician` + `filesystem`, `sandbox`, `git`)만으로 **재현 → 수정 → 실행 검증** 루프를 자동 수행하는 제로-설정 워크플로 팩입니다.

## 동작 방식
- `round_mode: "until_verified"` (`safety_max_rounds: 8`)로 시작합니다.
- 오케스트레이터가 고정 완료 기준(`[AC-1..N]`)을 수립하고, 매 라운드 마지막에 `diagnostician`이 실제 실행 증거(테스트 통과·재현 실패 해소)를 검증해 모든 AC가 충족될 때 종료합니다.
- 동일한 실패가 반복되면 정체 회로 차단기가 자동으로 재설계 단계로 전환합니다.
