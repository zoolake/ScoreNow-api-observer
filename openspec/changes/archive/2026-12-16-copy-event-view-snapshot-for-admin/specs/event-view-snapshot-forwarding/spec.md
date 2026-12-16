# Spec Delta

## REMOVED Requirements

### Requirement: 설정한 테스트 수신 주소로만 전송

**Reason**: 복사 방식에서는 Observer에서 ScoreNow 수신 주소에 연결하는 네트워크 경로가 필요 없다.

**Migration**: 실행 명령에서 `--scorenow-test-url`을 제거한다. 기존 `serve-timeline`과 필요 시 SSH 터널로 뷰어를 연다.

### Requirement: 선택한 저장 원문의 단건 전송

**Reason**: 수집 배치와 메타데이터를 운영자가 복사해 기존 관리자 경로에 전달한다.

**Migration**: `POST .../send` 대신 타임라인의 **관리자 적용용 JSON 복사**를 사용한다. 실제 적용 대상은 ScoreNow 관리자 쪽에서 선택한다.

### Requirement: 선택한 스냅샷의 전송 결과 표시

**Reason**: Observer에서 완료하는 작업은 클립보드 복사이며, 실제 적용은 ScoreNow 관리자 요청에서 처리된다.

**Migration**: Observer에서 복사 결과를 확인하고, 적용 결과와 저장된 경기 상태는 ScoreNow 관리자 경로에서 확인한다.
