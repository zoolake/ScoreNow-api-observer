# Proposal

## Why

12월 3일 Auto-watch가 예외로 종료됐을 때 systemd는 실패를 기록했지만 운영 점검은 오래된 Heartbeat를 근거로 처리 지연을 알렸다. 실제 중단, 계속되는 장애, 정상 수집 재개를 운영 점검에서 일관되게 알릴 수 있어야 한다. [GitHub 이슈 #3](https://github.com/zoolake/ScoreNow-api-observer/issues/3)

## What Changes

- **BREAKING** 기존 즉시 중단 알림 요건을 오류 종료를 처음 확인한 1분 운영 점검에서 등록하고 발송을 시도하는 요건으로 바꾼다. systemd로 종료를 확인하고 현재 실행의 Heartbeat로 처리 지연과 재개를 판단한다.
- 서비스 중단·지연·처리 재개·장애 지속·수집 복구의 발송을 운영 점검으로 일원화한다. 수집 프로그램은 실행과 정상 수집에 관한 관측 결과를 기록한다.
- 지속되는 중단에는 기본 30분 간격으로 리마인더를 보낸다. 재시작 후에는 수집 확인 대기 상태를 알릴 수 있고, 정상 수집이 확인되면 해당 장애의 복구를 한 번 알린다.
- 장애·발송 대기·재시도·발송 확인을 SQLite에 보관하고, 알림 종류별 메시지를 템플릿으로 관리한다.

## Capabilities

### New Capabilities

### Modified Capabilities

- `discord-operations-alerts`: Auto-watch 서비스 상태 알림의 감지·발송 시점, 장애 지속과 복구 시나리오, 발송 상태 보존 및 재시도를 규정한다.

## Impact

- Auto-watch CLI의 시작·수집 주기·종료 기록, 운영 점검, 디스코드 발송과 운영 문서에 영향을 준다.
- 변경 범위는 서비스 상태 알림이다. 경기 누락·상태 변화·반복 연결 오류와 HTTP 5xx 알림의 이전은 후속 변경으로 다룬다.
