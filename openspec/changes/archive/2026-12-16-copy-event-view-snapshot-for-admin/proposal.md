# Proposal

## Why

Oracle VM에서 ScoreNow 테스트 서버로 직접 전송하는 경로에는 별도 네트워크 구성이 필요하며, 현재 검토한 구성에서는 로드밸런서 비용이 든다. 운영자가 타임라인에서 고른 저장본 한 건을 복사하면 기존 ScoreNow 관리자 경로에서 수동 테스트 경기에 적용할 수 있다.

## What Changes

- 타임라인의 선택한 스냅샷 상세에 **관리자 적용용 JSON 복사**를 제공한다. 한 번의 복사로 같은 수집 건의 전체 Event View 배치 원문과 `eventId`, `snapshotId`, `capturedAt`을 ScoreNow 관리자 API가 받는 JSON 한 건으로 준비한다.
- 복사 전에 관측·메타데이터·원문이 선택한 수집 건에 속하는지 확인한다. 복사 결과를 표시하고, 클립보드 쓰기가 막히면 같은 JSON을 직접 선택해 복사할 수 있게 한다.
- **BREAKING** `serve-timeline --scorenow-test-url`, 스냅샷 `POST .../send`, 직접 전송 버튼과 전송 결과 표시를 제거한다. 기존 실행 명령에서는 수신 URL 옵션을 빼고 `serve-timeline`을 사용한다.

## Capabilities

### New Capabilities

### Modified Capabilities

- `event-view-timeline-inspection` — 선택한 저장본을 관리자 적용용 JSON으로 복사하는 동작을 추가하고, 루프백 뷰어의 전송 관련 요구사항을 제거한다.
- `event-view-snapshot-forwarding` — 테스트 수신 주소 설정, 단건 전송, 전송 결과 표시에 관한 요구사항을 폐기한다.

## Impact

- Observer 타임라인의 저장본 로더, 조회 HTTP 경로, 상세 UI, `serve-timeline` 옵션, 관련 테스트와 사용 문서가 바뀐다. 기존 아카이브로 복사할 수 있으며 데이터 마이그레이션은 필요 없다.
- 복사 형식은 `score-now-server`의 `apply-event-view-snapshots-from-admin` 요청 계약을 사용한다. `score-now-admin-fe`의 붙여넣기·적용 화면은 별도 변경으로 진행한다. 대상 경기 선택과 실제 적용 결과는 ScoreNow 관리자 흐름에서 처리한다.
