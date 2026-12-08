# Tasks

## 1. 정수 ID 배치의 수집과 조회

- [x] 1.1 정수 ID가 포함된 Event View 배치를 임시 아카이브에 수집하는 실패 테스트를 먼저 작성한다. 응답 분석과 관측 읽기에 공통 정규화를 적용하고 `tests/test_timeline_viewer.py`에서 메타데이터·관측의 문자열 ID, 원문 바이트 일치, 경기 목록 반영과 스냅샷의 JSON 정수 ID를 확인한다.
- [x] 1.2 저장본 조회 회귀 테스트로 기존 문자열 ID를 계속 읽을 수 있고, 문자열 관측 ID와 다른 정수 ID를 가진 원문 객체는 읽기 실패로 처리하는지 확인한다. `tests/test_timeline_viewer.py`의 스냅샷 참조 검증과 저장본 재구축 경로를 사용한다.

## 2. 혼합 배치의 요청 대조와 중복 판정

- [x] 2.1 `tests/test_event_view_response.py`에서 정수와 문자열로 반환된 서로 다른 요청 경기의 반환 순서와 요청 대조를 확인한다. 같은 경기가 두 자료형으로 반환되면 두 위치를 중복으로 기록하고 관측 대상에서 제외하는지 확인한다.
- [x] 2.2 `tests/test_event_view_response.py`에서 JSON 불리언 ID의 식별 실패와 기존 누락·예상 밖·중복 문자열 ID 결과를 확인한다.

## 3. 통합 검증

- [x] 3.1 유료 API를 호출하지 않는 로컬 테스트로 수집·조회·비교 경로를 함께 검증한다. `uv run ruff check .`, `uv run ruff format --check src tests`, `uv run pyright`, `uv run pytest`를 실행하고, `uv` 캐시 권한에 막히면 `.venv/bin`의 실행 파일로 같은 검사를 수행한다.
