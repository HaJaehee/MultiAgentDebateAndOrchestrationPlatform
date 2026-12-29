---
name: spec-code-review
description: 큰 요구사항 문서·설계서와 실제 소스 코드(C++, C#, Python)의 불일치를 MADO(문서 분석·누락 점검)와 CREX MCP(환각 차단 정밀 코드 검증) 협업으로 리뷰할 때 사용합니다.
---

# 문서 기반 코드리뷰 협업 지침 (MADO × CREX)

대용량 설계서·요구사항 문서를 분석하고 실제 구현 코드가 문서와 일치하는지 검증할 때는 역할을 둘로 나누어 수행하십시오. **문서 독해·구조화·누락 점검은 MADO 에이전트가 담당**하고, **코드 라인 단위의 직접 모순·결함 판정은 반드시 CREX MCP 도구에 위임**합니다.

## 1단계: 문서 분석 및 Spec Pack 생성 (문서 분석 에이전트)

1. `filesystem` 또는 `kb`(AnythingLLM) MCP로 요구사항 문서·설계서·회의록을 열람합니다.
2. 문서에서 **코드로 검증 가능한 원자적 요구사항**만 추려 작업 공간의 `.mado/spec_pack.json`에 저장합니다.
   - 모호한 서술("빠르게 처리한다", "적절히 검증한다")은 제외하거나 문서 내 구체 수치·계약 조건으로 변환합니다.
   - **예외 조건(`counter`) 필수 추출**: 문서에 적힌 단서 조항("단, 관리자·테스트·헬스체크 경로는 제외")을 반드시 `counter`에 적어 CREX 오탐을 방지하십시오.
   - 가능하면 `filesystem`으로 대상 코드 파일 경로를 확인해 `target_paths`에 지정하십시오.

### `.mado/spec_pack.json` 형식

```json
{
  "source": "docs/design_v2.md",
  "requirements": [
    {
      "id": "REQ-01",
      "title": "결제 재시도 상한 및 타임아웃 오류 코드",
      "condition": "결제 API 호출 실패 시 재시도는 최대 3회로 제한하고, 타임아웃 시 ERR_TIMEOUT을 반환해야 한다.",
      "counter": "헬스체크 엔드포인트(/health) 및 테스트 스텁에는 적용하지 않는다.",
      "source_ref": "§3.2 재시도 정책",
      "target_paths": ["src/payment/client.py"],
      "severity": "high"
    }
  ]
}
```

- `id`: `REQ-01`, `REQ-02` 형태 (영문자·숫자·`.`·`_`·`-`만 허용, `NONE` 금지, 중복 금지).
- `severity`: `high` | `medium` | `low`.

## 2단계: 정밀 코드 검증 실행 (CREX 리뷰 에이전트)

1. 대상 변경 범위에 맞는 CREX MCP 도구를 호출하고 **`spec_file=".mado/spec_pack.json"`**을 전달합니다 (긴 JSON 배열을 인라인 `requirements`로 넘기지 마십시오).
   - 커밋 전 스테이징 변경: `crex__review_staged(paths=..., spec_file=".mado/spec_pack.json")`
   - 작업 트리 전체 변경: `crex__review_working_tree(paths=..., spec_file=".mado/spec_pack.json")`
   - 브랜치·커밋 비교: `crex__review_diff(from_ref="main", paths=..., spec_file=".mado/spec_pack.json")`
   - 특정 파일 전체 감사: `crex__review_file(path="src/payment/client.py", spec_file=".mado/spec_pack.json")`
   - 일반 코드 결함 없이 스펙 대조만 빠르게 돌릴 때는 `spec_only=true`를 함께 지정합니다.
2. `crex__set_workspace`는 호출하지 마십시오 (세션 작업 공간 격리 유지).

## 3단계: CREX 결과 보존 규약 (필수)

- **CREX가 반환한 확정 결함·스펙 위반(`any.spec-mismatch / REQ-xx`)·파일 경로·라인 번호·룰 ID는 원문 그대로 보존**하십시오.
- CREX가 지적하지 않은 코드 라인 번호를 임의로 창작해 "확정 결함"으로 덧붙이지 마십시오.
- CREX가 오류 또는 "지적 사항 없음"을 반환했다면 그 사실을 숨기지 말고 그대로 보고하십시오.
- 상세 리포트 파일 경로를 함께 안내하되, 대용량 리포트 본문 전체를 발언에 그대로 붙여 넣지 마십시오.

## 4단계: 최종 3분할 보고서 작성

최종 보고와 토론 정리는 아래 세 영역을 **반드시 분리**해 제시합니다.

1. **확정 코드 결함 및 스펙 모순 (CREX 검증 완료)**
   - CREX MCP가 반환한 요약(위치, 룰 ID, `REQ-xx`, 내용, 전체 리포트 경로)을 그대로 기재합니다.
2. **요구사항 누락 의심 (체크리스트 — 확인 필요)**
   - `.mado/spec_pack.json`의 전체 `REQ` 목록 중 CREX 위반에도 걸리지 않았고 대상 파일·diff에서도 구현 흔적을 찾지 못한 항목만 별도로 나열합니다.
   - 다른 모듈이나 상위 계층에 구현되었을 가능성이 있으므로 "확정 버그"가 아니라 **확인 필요 항목**으로 표기합니다.
3. **설계 해석 및 수정 제안**
   - 확정 위반 항목의 수정 방향과 문서 자체의 모호함·상충 사항에 대한 개선안을 정리합니다.
