---
name: spec-code-review
description: 큰 요구사항 문서·설계서와 실제 소스 코드(C++, C#, Python)의 불일치를 MADO(문서 분석·누락 점검)와 CREX MCP(환각 차단 정밀 코드 검증) 협업으로 리뷰할 때 사용합니다.
---

# 문서 기반 코드리뷰 협업 지침 (MADO × CREX)

대용량 설계서·요구사항 문서를 분석하고 실제 구현 코드가 문서와 일치하는지 검증할 때는 역할을 둘로 나누어 수행하십시오. **문서 독해·구조화·누락 점검은 MADO 에이전트가 담당**하고, **코드 라인 단위의 직접 모순·결함 판정은 반드시 CREX MCP 도구에 위임**합니다.

## 1단계: 문서 분석 및 Spec Pack 생성 (문서 분석 에이전트)

1. `filesystem` 또는 `kb`(AnythingLLM) MCP로 요구사항 문서·설계서·회의록을 열람합니다.
2. 문서에서 **코드로 검증 가능한 원자적 요구사항**만 추려 작업 공간의 `.mado/spec_pack.json`에 저장합니다.
   - 모호한 서술은 제외하거나 구체 수치·계약 조건으로 변환합니다.
   - **예외 조건(`counter`) 필수 추출**: 단서 조항을 반드시 `counter`에 적어 CREX 오탐을 방지하십시오.
   - `filesystem`으로 대상 코드 파일 경로를 확인해 `target_paths`에 지정하십시오.

## 2단계: 정밀 코드 검증 실행 (CREX 리뷰 에이전트)

1. 대상 범위에 맞는 CREX MCP 도구를 호출하고 **`spec_file=".mado/spec_pack.json"`**을 전달합니다 (`review_staged`, `review_working_tree`, `review_diff`, `review_file`, `review_directory`).
2. `crex__set_workspace`는 호출하지 마십시오 (세션 작업 공간 격리 유지).

## 3단계: 결과 보존 및 3분할 보고서

- CREX가 반환한 확정 결함·스펙 위반(`any.spec-mismatch / REQ-xx`)·파일:라인·룰 ID·리포트 경로는 원문 그대로 보존합니다.
- 최종 보고는 **① 확정 코드 결함 및 스펙 모순 (CREX 검증 완료)**, **② 요구사항 누락 의심 (체크리스트 — 확인 필요)**, **③ 설계 해석 및 수정 제안**으로 분리해 작성합니다.
