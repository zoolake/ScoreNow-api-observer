# Design

## Context

타임라인 상세는 관측의 `result_index`로 찾은 경기 객체를 표시용 JSON으로 직렬화한다. 기존 직접 전송은 같은 저장 모델을 사용하되 `load_snapshot_capture()`로 선택한 수집 건의 참조를 더 엄격하게 확인하고, 검증한 배치 바이트를 멀티파트 요청으로 보낸다. 변경의 배경은 [제안서](proposal.md)에 있다. [뷰어 구현](../../../src/scorenow_api_observer/timeline_viewer.py), [전송 구현](../../../src/scorenow_api_observer/snapshot_forwarding.py)

## Goals / Non-Goals

**목표**

- 검증한 저장본에서 ScoreNow 관리자 API의 JSON 요청 본문을 한 번의 복사로 준비한다.
- 날짜별 경기 목록과 스냅샷 탐색의 조회량을 유지하고, 복사 실패가 상세 조회를 막지 않게 한다.

**범위 경계**

- Observer가 완료하는 작업은 JSON 복사다. 관리자 화면의 붙여넣기·대상 선택·적용·결과 표시는 ScoreNow의 별도 변경에서 다룬다.

## Decisions

```mermaid
sequenceDiagram
    actor Operator as 운영자
    participant Browser as PC 타임라인 브라우저
    participant Observer as 루프백 Observer
    participant Archive as Event View 아카이브
    participant Clipboard as PC 클립보드

    Operator->>Browser: 스냅샷 선택
    Browser->>Observer: 기존 상세 GET
    Observer-->>Browser: 수집 정보와 해당 경기 JSON
    Operator->>Browser: 관리자 적용용 JSON 복사
    Browser->>Observer: 선택한 스냅샷의 복사 데이터 GET
    Observer->>Archive: 관측·메타데이터·배치 원문 읽기와 참조 검증
    Archive-->>Observer: 검증할 원문과 수집 정보
    Observer-->>Browser: 관리자 적용용 JSON 한 건
    Browser->>Clipboard: JSON을 텍스트로 쓰기
    Clipboard-->>Browser: 쓰기 결과
    Browser-->>Operator: 복사 완료 또는 수동 복사 안내
```

### 1. 서버 요청 본문을 클립보드 형식으로 사용

`score-now-server`의 `apply-event-view-snapshots-from-admin` 설계와 요청 파서가 받는 네 필드를 그대로 사용한다. `eventId`는 관측과 대조한 BETS 경기 ID 문자열, `snapshotId`는 선택한 관측 파일의 식별자, `capturedAt`은 해당 수집의 UTC 시각을 시간대와 함께 표현한 ISO 8601 문자열이다. `rawResponse`는 전체 배치의 저장 바이트를 UTF-8로 디코딩한 문자열이다. 원문에서 경기 ID가 정수여도 원문 텍스트는 그대로 JSON 문자열 값에 담는다. 바깥 JSON의 이스케이프를 해제했을 때 `rawResponse` 값이 저장 텍스트와 같아야 한다. [ScoreNow 요청 파서](https://github.com/score-now-org/score-now-server/blob/7d01666820dd46f0db0411e71c8a4ac8db1c87d0/src/main/java/com/scorenow/scorenow_api/domain/match/dto/request/EventViewSnapshotRequest.java#L18)

원문과 메타데이터를 따로 복사하는 방식은 붙여넣기 과정에서 수집 건을 서로 섞을 수 있다. 한 JSON 객체로 복사하면 네 값이 함께 이동한다. 서버는 `eventId`로 배치에서 경기 한 건을 고른다. 대상 내부 `matchId`는 관리자가 선택한 경기의 적용 URL에서 결정된다. [ScoreNow 적용 경로](https://github.com/score-now-org/score-now-server/blob/7d01666820dd46f0db0411e71c8a4ac8db1c87d0/src/main/java/com/scorenow/scorenow_api/domain/match/controller/AdminEventViewSnapshotController.java#L18)

### 2. 명시적 복사 요청에 검증한 배치 제공

`GET /api/events/{event_id}/snapshots/{snapshot_id}/copy-payload`에서 JSON 한 건을 반환한다. 이 경로는 `load_snapshot_capture()`의 엄격한 검증을 재사용한다. 관측·메타데이터·원문이 아카이브 안에 있는지 확인하고, 수집 파일 식별자와 UTC 날짜를 대조하며, 원문에서 `result_index`가 가리키는 경기 ID를 확인한다. 같은 바이트로 참조를 검증하고 출력할 원문 텍스트를 얻는다. 기존 로더가 지원하는 구형 메타데이터에도 같은 검증을 적용한다.

복사 경로에는 기존 조회의 루프백 바인딩, `Host` 확인, 동일 출처 화면의 요청과 `Cache-Control: no-store`를 사용한다. ID 형식 오류, 선택한 관측 없음, 읽기 또는 참조 검증 실패는 기존 조회 경로와 같은 `400`, `404`, `422`로 응답한다. 응답에 원문이나 내부 경로를 담는 오류 메시지는 피하고, 사용자가 조치할 수 있는 사유만 전달한다. 기존 상세 GET에 배치까지 포함하는 방안은 스냅샷을 넘길 때마다 추가 데이터를 전송하므로, 복사 시점의 별도 읽기로 범위를 제한한다. [기존 조회 경로와 응답 헤더](../../../src/scorenow_api_observer/timeline_server.py)

### 3. 선택한 스냅샷과 복사 결과를 연결

선택한 상세가 로드되면 복사 버튼을 제공한다. 버튼을 누른 시점의 `eventId`와 `snapshotId`로 요청을 고정하고, 복사 작업이 진행되는 동안 추가 복사 실행을 막는다. 탐색은 계속할 수 있으며 완료·실패 상태와 수동 복사 텍스트는 요청을 시작한 경기·스냅샷의 상세에 표시한다.

지원 브라우저에서는 클릭 핸들러 안에서 `navigator.clipboard.write()`를 호출하고, 조회할 JSON 텍스트를 제공하는 Promise를 `text/plain` `ClipboardItem`에 넣는다. 네트워크 응답이 온 뒤에 쓰기를 시작하는 방식은 브라우저가 클릭과 쓰기 사이의 사용자 동작을 인정하지 않을 수 있다. 클립보드 기능이 없거나 쓰기가 거부된 경우에는 조회한 동일 텍스트를 읽기 전용 입력란에서 선택해 수동으로 복사할 수 있게 한다. 저장본 조회에 실패하면 읽기 오류만 표시한다. 자동 복사 완료는 브라우저가 쓰기 성공을 알린 뒤에 표시한다. [WebKit 클립보드 API](https://webkit.org/blog/10855/async-clipboard-api/), [ClipboardItem 입력 형식](https://developer.mozilla.org/en-US/docs/Web/API/ClipboardItem/ClipboardItem)

### 4. 직접 전송 진입점 폐기

복사 기능이 제공되는 Observer 버전에서 `--scorenow-test-url`, `/send` POST 처리, 수신 주소 검증, 전송 어댑터(`snapshot_forwarding.py`), 타임라인의 원격 적용 상태 처리를 함께 제거한다. 기존 옵션과 경로를 호환용으로 남기면 계속 직접 적용할 수 있다는 인상을 주므로, 이전 입력은 실패시키고 README에 새 절차를 안내한다. `httpx`는 BETS 수집과 Discord 등에서 사용하며 프로젝트 의존성으로 유지한다. [현재 CLI 옵션](../../../src/scorenow_api_observer/cli.py#L1644), [직접 전송 요구사항 제거](specs/event-view-snapshot-forwarding/spec.md)

## Risks / Trade-offs

- 배치 하나에 여러 경기가 들어갈 수 있다. 복사용 전체 배치는 버튼을 누를 때만 가져오고, 사용자는 붙여넣은 뒤 관리자 화면에서 대상 경기를 확인한다.
- 브라우저 권한이나 구현 차이로 자동 복사가 실패할 수 있다. 같은 텍스트를 수동 복사할 수 있게 하고, 루프백과 SSH 터널에서 선택한 저장본을 붙여넣어 결과를 확인한다.

## Migration Plan

1. 기존 실행 스크립트와 운영 절차에서 `--scorenow-test-url`을 빼고 `serve-timeline`을 실행한다. Oracle VM의 저장본은 같은 방식으로 SSH 포트 포워딩을 사용한다.
2. 기존 아카이브를 복사해 파싱한 네 필드와 배치 원문을 대조한다. 관리자 화면이 준비되면 복사한 JSON을 해당 흐름에서 사용한다. 데이터 마이그레이션은 필요 없다.
3. 복사 기능 배포를 되돌려야 하면 이전 Observer 버전을 데이터 변경 없이 실행할 수 있다. 직접 전송 옵션은 이전 버전에서 별도로 설정해야 켜진다.
4. 구현 검증 후 OpenSpec을 보관할 때 직접 전송 요구사항 세 가지를 제거한다. 변경의 `retire_capabilities: true` 설정으로 요구사항이 모두 제거되는 `event-view-snapshot-forwarding` 현행 명세를 폐기한다.
