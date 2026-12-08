# Proposal

## Why

2026년 12월 3일 Event View가 경기 ID 네 개를 JSON 정수로 반환하자 Auto-watch가 문자열 목록을 요구하는 수집 메타데이터를 만들지 못하고 종료됐다. 수집을 재개하려면 응답을 분석할 때와 저장된 관측이 가리키는 경기를 찾을 때 같은 ID 판정 규칙이 필요하다. [GitHub 이슈 #1](https://github.com/zoolake/ScoreNow-api-observer/issues/1)

## What Changes

- Event View 결과의 정수 ID를 문자열로 정규화해 요청 대조, 중복 판정, 메타데이터, 경기별 관측에 사용한다.
- 저장된 관측을 읽을 때도 같은 규칙으로 원문의 경기 ID를 비교한다. 원문 바이트와 JSON 자료형을 보존한다.
- 저장된 장애 응답과 같은 정수 ID 배치를 재현하고, 문자열 ID 및 두 형식이 섞인 배치의 처리와 수집 직후 경기 목록 반영을 검증한다.

## Capabilities

### New Capabilities

### Modified Capabilities

- `event-view-timeline-inspection`: 정수 또는 문자열 경기 ID가 담긴 Event View 수집본의 경기 식별, 관측 읽기, 목록 반영 동작을 명시한다.

## Impact

- Event View 응답 분석, 수집 메타데이터 생성, 관측 참조 해석에 영향을 준다. 관측 읽기를 공유하는 경기 목록 갱신·재구축, 구조 비교, 타임라인과 보고서에서도 동일한 경기 ID를 사용한다.
- 회귀 검증은 로컬 테스트 응답과 임시 아카이브를 사용한다.
