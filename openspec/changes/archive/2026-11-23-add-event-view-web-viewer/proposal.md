# Event View 웹 뷰어 제안서

## Why

저장된 경기의 변경 내역을 조사하려면 현재 Markdown 타임라인에서 수집 시각과 경로를 찾고, 별도로 배치 원문을 열어 해당 경기 객체를 찾아야 한다. 웹에서 한 경기의 수집 이력과 선택한 응답을 함께 보여주면 변경의 근거를 바로 확인할 수 있다.

## What Changes

- BETS 경기 ID 하나로 Event View 스냅샷 전체를 수집 시각 오름차순으로 조회하는 읽기 전용 웹 뷰어를 추가한다.
- 왼쪽 목록에서 설정된 필드가 바뀐 행을 강조하고, 오른쪽에서 선택한 스냅샷의 전체 경기 JSON과 필드 경로별 이전·이후 값을 보여준다.
- 웹 뷰어와 `inspect-timeline`이 같은 타임라인 설정과 비교 규칙을 사용한다. 축구와 야구에 `$.ss`를 추가하고, 축구의 `$.timer` 객체 경로를 `$.timer.md`, `$.timer.tt`, `$.timer.ta`로 교체한다.
- Observer가 HTML·JavaScript 화면과 읽기 전용 조회 API를 하나의 뷰어 프로세스에서 제공한다. Oracle VM에서는 뷰어를 별도로 실행해 그곳의 기존 수집본을 읽고, 사용자는 기존 SSH 접속을 통한 포트 포워딩으로 자신의 브라우저에서 조회한다.

## Capabilities

### New Capabilities

- `event-view-timeline-inspection` — 저장된 Event View의 경기별 시계열 비교와 스냅샷 상세 조회.

### Modified Capabilities

## Impact

- Observer의 타임라인 분석, EventObservation 원문 참조, 타임라인 필드 설정, CLI 진입점과 사용자 문서가 대상이다.
- 축구 Markdown 타임라인의 타이머 비교 범위가 좁아지고, 축구와 야구 Markdown 타임라인에 총점 비교가 추가된다.
- 조회 대상은 Observer가 관측한 BETS Event View다. ScoreNow가 별도로 호출해 저장한 상태 및 재생 기능은 범위 밖이다.
