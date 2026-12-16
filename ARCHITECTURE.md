# ScoreNow API Observer 아키텍처

## 1. System Overview

ScoreNow API Observer는 문서가 충분하지 않은 BETS API 응답을 반복 저장해 경기·리그·시점별 JSON 구조를 관찰하는 Python CLI다. Upcoming은 예정 경기 후보를 찾고, Event View는 경기 응답의 수집 이력과 구조 변화의 근거가 된다. Event Odds는 경기별 배당 스냅샷을 수집한다. 저장본은 CLI 보고서와 로컬 웹 뷰어에서 분석하며, 운영 점검과 일간 보고서 발행은 Discord 웹훅을 사용한다.

Oracle VM의 systemd 유닛은 예정 경기 탐색, 장기 실행 수집기인 Auto-watch, 운영 점검, 일간 보고서 발행을 각각 실행한다. 이 프로세스들은 같은 작업 디렉터리의 파일과 SQLite를 통해 자료를 공유한다.

```mermaid
flowchart LR
    Bets["BETS API"] -->|응답| Upcoming["Upcoming 탐색"]
    Bets -->|응답| View["Event View 수집"]
    Bets -->|응답| Odds["Event Odds 수집"]
    Upcoming --> Discovery["저장된 Discovery"]
    Discovery -->|후보| View
    Discovery -->|후보| Odds
    View --> Archive["Event View 원문·메타데이터·관측"]
    View --> Index["SQLite 경기 목록"]
    Archive -->|재구축| Index
    View -->|Auto-watch 관측·실행 상태| OpsData["운영 기록·발송 대기"]
    Upcoming -->|요청 기록| OpsData
    View -->|요청 기록| OpsData
    Odds -->|요청 기록| OpsData
    Odds --> Snapshot["배당 스냅샷"]
    Archive --> Reports["구조 비교·Event View 보고서"]
    Archive --> Web["로컬 웹 뷰어"]
    Index --> Web
    OpsData --> Operations["운영 점검·일간 보고서"]
    Systemd["systemd 상태"] --> Operations
    Operations --> Discord["Discord"]
```

## 2. Code Map

아래 Python 경로는 `src/scorenow_api_observer/` 기준이다. 변경하려는 동작에 해당하는 행에서 파일명이나 코드 식별자를 검색한다.

| 바꾸려는 동작 | 먼저 볼 위치와 책임 | 이어서 볼 경계 |
|---|---|---|
| CLI 옵션, 출력, 실행 순서 | `pyproject.toml`의 `observer` → `cli.py`의 Typer `app`. 명령 입력·출력, 배치 조합, `_run_event_view_watch`와 `_run_auto_watch` 반복 실행을 담당한다. | 수집은 기능별 진입점, 상태 판단은 `event_view/watching.py`와 `auto_watch/policy.py`에서 시작한다. |
| 예정 경기 탐색과 후보 선택 | `upcoming/discovery.py`의 `discover_upcoming_events`가 리그별 `LeagueUpcomingDiscovery`와 실행 요약을 저장한다. `upcoming/candidates.py`의 `select_upcoming_candidates`는 저장된 탐색 결과에서 후보를 고른다. | 대상 계획은 `upcoming/targets.py`와 `upcoming/auto_discovery.py`, 선택한 경기의 실제 수집은 Event View 또는 Event Odds 경로에 있다. |
| Event View 응답 해석과 저장 | `event_view/collector.py`의 `capture_event_view`가 한 요청의 원문·`CaptureMetadata`·`EventObservation`을 저장한다. ID와 응답 이상 판정은 `event_view/response.py`, 파일 형식은 `event_view/models.py`와 `event_view/storage.py`에 있다. | 반복 여부와 변화 파일 저장은 CLI 호출부가 결정한다. 응답 한 건에서 경기 객체를 꺼내는 공통 진입점은 `event_view/observation.py`의 `extract_observed_event`다. |
| JSON 구조 비교와 반복 수집 종료 | `event_view/comparison.py`의 `compare_observations`와 `json_structure.py`가 경기 객체의 JSON 경로와 자료형을 비교한다. `event_view/watching.py`는 일반 watch의 경기별 종료 판정을 담당한다. | 변화 파일을 쓰는 곳은 `cli.py`의 `_compare_and_save_structure_change`다. 설정에 따른 Auto-watch 종료는 `auto_watch/policy.py`에 있다. 필드 값 비교는 `reporting/`에서 찾는다. |
| 배당 스냅샷 수집 | `event_odds/collector.py`의 `collect_event_odds`가 경기별 요청과 부분 실패를 집계한다. `event_odds/storage.py`가 경기·UTC 날짜별 최신 유효 원문과 `OddsSnapshotMetadata`를 교체한다. | 후보를 자동 선택하는 명령은 `upcoming/candidates.py`에서 후보를 얻는다. |
| Auto-watch 재시작 복구와 운영 상태 | `auto_watch/policy.py`가 상태 전이와 수집 종료를 판정한다. `auto_watch/state.py`와 `auto_watch/heartbeat.py`가 `AutoWatchState`와 실행 상태를, `auto_watch/exceptions.py`가 경기별 예외 종료를 저장한다. `auto_watch/status.py`의 `build_auto_watch_status_report`는 로컬 기록을 집계한다. | 주기와 배치는 `cli.py`, 알림 조건에 맞는 관측의 등록은 `auto_watch/alerts.py`와 `auto_watch/match_alerts.py`에서 찾는다. |
| Event View 보고서와 타임라인 비교 | `reporting/sources.py`가 저장 참조를 `ObservedEvent`로 해석한다. `reporting/analysis.py`와 `reporting/field_inspection.py`는 보고서·필드 분석을, `reporting/event_timeline.py`의 `analyze_event_timeline`은 Markdown과 웹이 공유하는 타임라인 비교를 담당한다. | Markdown 출력은 `reporting/markdown.py`, 브라우저 출력은 `timeline_viewer.py`가 조합한다. |
| 웹 조회 및 날짜별 경기 목록 | `timeline_server.py`의 `create_timeline_server`는 `web/` 자산과 조회 HTTP API를 제공한다. `timeline_viewer.py`가 목록·타임라인·스냅샷 응답을 조합한다. `event_view/game_list.py`가 SQLite 목록의 조회·증분 갱신·재구축을 담당한다. | 목록 갱신은 `capture_event_view`와 `rebuild-event-view-game-list`에서 시작한다. 경기 타임라인·상세는 아카이브를 읽는다. |
| 관리자 적용용 스냅샷 복사 | `timeline_server.py`가 루프백과 요청 출처를 확인하고 `timeline_viewer.py`의 `load_snapshot_copy_payload`로 선택한 수집 건의 참조를 검증한다. | `web/timeline.js`가 검증한 전체 배치와 메타데이터를 브라우저 클립보드에 쓴다. 자동 복사에 실패하면 같은 JSON을 수동으로 복사할 수 있다. |
| BETS 전송과 요청 기록 | `bets_api_client.py`는 BETS HTTP 전송을, `bets_api_request_log.py`는 공통 `BetsApiRequestRecord` 저장을 담당한다. | 기록의 시작과 완료는 각 수집 진입점이 맡는다. 운영 점검과 일간 집계가 이 기록을 읽는다. |
| 운영 알림과 일간 발행 | `auto_watch/operations_check.py`의 `check_operations_alerts`와 `auto_watch/service_health.py`가 운영 상태 판정과 알림 등록·발송을 조합한다. `reporting/daily_operations.py`와 `reporting/daily_publication.py`의 `publish_daily_report`는 일간 집계와 보고서 발행을 맡는다. | systemd 조회는 `auto_watch/systemd.py`, Discord 전송은 `discord_webhook.py`의 `DiscordSender`를 사용한다. |

## 3. System Boundaries

- **수집과 외부 HTTP**. 현재 호출 방향은 `cli.py` → 각 엔드포인트의 수집 함수 → `bets_api_request_log.py`와 `bets_api_client.py`다. 탐색과 자동 수집의 접점은 `LeagueUpcomingDiscovery` 파일이다. `auto-watch`는 저장된 탐색 결과를 읽고 Event View를 호출한다. Upcoming 호출은 탐색 프로세스가 맡는다.
- **아카이브와 파생 조회**. 한 Event View 응답의 바이트 원문과 `CaptureMetadata`는 `data/raw/`와 `data/metadata/`에, 경기별 참조는 `data/observations/`에 저장된다. `EventObservation` → `CaptureMetadata` → 원문의 `results[result_index]`로 경기 객체를 해석한다. `data/state/event-view/game-list.sqlite3`는 저장된 관측에서 다시 만들 수 있는 날짜별 요약이다. 수집기와 재구축 명령이 갱신하고, 웹은 읽기 전용으로 연다. 타임라인과 상세는 경기 목록 DB와 독립적으로 아카이브를 조회한다.
- **로컬 웹 조회**. `serve-timeline`은 `127.0.0.1`에서 화면 자산과 `GET /api/events`, `GET /api/events/{event_id}/timeline`, `GET /api/events/{event_id}/snapshots/{snapshot_id}`를 제공한다.
- **관리자 적용용 스냅샷 복사**. `GET /api/events/{event_id}/snapshots/{snapshot_id}/copy-payload`는 사용자가 복사를 요청했을 때 로컬 아카이브에서 `eventId`, `snapshotId`, UTC `capturedAt`과 배치 전체의 UTF-8 `rawResponse`를 준비한다. 브라우저가 JSON을 복사하며, 대상 경기 선택과 적용은 ScoreNow 관리자 흐름에서 담당한다.
- **운영 상태와 Discord 발송**. Auto-watch는 활성 목록, Heartbeat와 예외를 파일로 저장하고 알림 관측을 `data/state/operations/auto-watch-health.sqlite3`에 등록한다. 별도 점검이 systemd의 실행 상태와 같은 실행의 기록을 대조하고, 대기열을 발송한 뒤 Discord 확인을 기록한다. 요청 한도 알림과 일간 보고서는 공통 요청 기록을 읽고 각각 자체 발송 확인 기록을 남긴다.

## 4. Architectural Invariants

### 명시된 규칙

| 근거 | 유지할 조건 | 코드와 검증 |
|---|---|---|
| `AGENTS.md` | 유료 호출은 명시 요청이 있을 때 실행한다. 세 수집 경로는 공통 시작 기록 저장에 성공한 뒤에만 BETS API를 호출한다. 메타데이터·변화 기록·로그는 토큰 없이 남긴다. | 세 수집기의 시작 기록 실패 테스트가 HTTP 호출 생략을 확인한다. `test_collector.py`는 연결 오류 기록에서 토큰 제외를 확인한다. 실호출 승인은 운영 규칙이다. |
| `AGENTS.md`, Event View 타임라인 명세 | 저장하는 원문은 수신 바이트를 유지한다. Event View의 정수 ID는 비교와 참조용 문자열로 정규화하되 원문의 자료형은 보존한다. | `test_event_view_response.py`, `test_event_observation.py`, `test_timeline_viewer.py`에서 응답 분석부터 저장본 조회까지 검증한다. |
| `AGENTS.md` | `compare`는 조회와 출력에 한정한다. 반복 수집은 구조 변화가 있을 때만 변화 파일을 쓰고, 이 파일의 저장에 실패해도 `watch`는 계속한다. | `test_comparison.py`와 `test_cli.py`에서 구조 비교, 변화 기록 생성, 쓰기 실패 이후 계속 수집하는 동작을 검증한다. |
| Event View 타임라인 명세 | 웹은 루프백에서 기존 저장본을 읽는 경로다. 경기 목록은 저장에 성공한 관측에서 파생되며, 요약 쓰기에 실패해도 수집 자료를 보존하고 반복 수집을 계속한다. | `test_timeline_viewer.py`에서 토큰 없는 조회, 아카이브 경로 경계, 요약 갱신 실패와 재구축을 검증한다. |
| Discord 운영 알림 명세, systemd 운영 문서 | 수집기는 관측 등록, 운영 점검은 발송과 재시도를 담당한다. 발송 실패는 수집 상태와 독립적이다. Auto-watch의 운영상 중단은 systemd에서 즉시 반복 재시작하지 않는다. | `test_auto_watch_alerts.py`와 `test_operations_check.py`에서 등록·발송 분리와 실패 후 재시도를 검증한다. 재시작 정책은 배포 유닛의 `Restart=on-abnormal`에 있다. |

### 코드에서 관찰한 의존 방향

BETS HTTP 전송은 `bets_api_client.py`에 모여 있고, 현재 앱에서 해당 함수를 호출하는 곳은 세 수집 경로다. 웹 뷰어와 보고서는 Event View 저장 모델을 사용하고, 일간 보고서는 `auto_watch/status.py`의 기록 조회를 재사용한다.

`make import-check`는 기능 패키지와 타임라인에서 `cli.py`를 참조하는 경로, 타임라인 서버·뷰어에서 실시간 수집기 또는 BETS HTTP 클라이언트를 참조하는 경로를 검사한다. 직접·간접 의존 모두 [Import Linter 계약](pyproject.toml)으로 검사한다.

## 5. Cross-cutting Concerns

| 관심사 | 정책과 구현 위치 |
|---|---|
| 설정과 자격 증명 | 수집 명령은 `settings.py`의 `Settings`에서 환경변수와 로컬 `.env`를 읽는다. 종목 ID·리그·Auto-watch 정책·보고서 필드는 `config/`의 YAML과 기능별 로더에서 관리한다. VM의 작업 디렉터리와 BETS·Discord 환경 파일 주입은 `deploy/systemd/`가 정한다. |
| 오류와 로그 | 수집 함수는 엔드포인트별 실패 정보를 반환하거나 예외를 올리고, `cli.py`가 한국어 출력과 종료 코드를 결정한다. 연결 오류는 Auto-watch의 다음 정상 주기에서 다시 처리하고, 인증·결제·권한·호출 제한 또는 필수 저장 실패는 중단 경로로 보낸다. 공통 요청 기록은 시도·완료·요청 한도 정보를 보존한다. Discord 전송 경고와 비밀 가리기는 `discord_webhook.py`에 있다. |
| 시간대와 저장 호환성 | 수집·요청·변화 감지 시각은 UTC를 기준으로 한다. [시간대 정책](README.md#시각의-의미와-시간대-정책)에서 저장 필드와 표시 기준을 확인한다. Upcoming의 파일 배치에는 KST 호출일, Discovery 조회에는 UTC 대상일을 사용한다. 웹의 경기일과 일간 운영 집계는 KST가 기준이다. Event View 저장 로더와 운영 기록 조회는 각각 구형 메타데이터와 구형 Event View 요청 기록도 읽는다. |
| 파일 일관성과 동시 실행 | Event View는 원문·메타데이터·관측을 순서대로 저장하고 부분 실패를 드러낸다. Event Odds는 일간 파일 교체 중 메타데이터 저장이 실패하면 이전 원문 복구를 시도한다. Auto-watch는 데이터 디렉터리별 실행 잠금을 사용한다. 경기 목록과 운영 알림은 서로 다른 SQLite 트랜잭션을 사용하며, 알림의 Discord 요청은 DB 쓰기 트랜잭션 밖에서 실행한다. |
| 테스트와 정적 검사 | `tests/`는 가짜 HTTP·systemd 응답과 임시 저장소로 외부 경계와 파일 흐름을 검증한다. 실행 명령과 테스트 규칙은 [개발 검사](docs/development-workflow.md#개발-검사)를 참고한다. |

## 6. Related Documents

- [README.md](README.md)에는 명령 사용법, 비교 방식과 저장 형식 예시가 있다.
- [AGENTS.md](AGENTS.md)와 [개발 원칙](docs/engineering-principles.md)은 프로젝트 작업 규칙과 설계 판단 기준을 제공한다. [개발 워크플로](docs/development-workflow.md)는 OpenSpec 변경 절차를 안내한다.
- [OpenSpec 현재 명세](openspec/specs/)에는 Event View 타임라인·경기 목록, Discord 운영 알림, 일간 운영 보고서의 동작 요구사항이 있다. 설계 배경과 대안은 [보관된 변경의 설계 문서](openspec/changes/archive/)에서 각 변경의 `design.md`를 찾아본다.
- [systemd 운영 문서](deploy/systemd/README.md)는 배포 유닛과 환경 설정, 장애 대응을, [경기 목록 성능 문서](docs/event-view-game-list-performance.md)는 SQLite 전환 배경과 계측을 다룬다.
- 문서 구성은 [matklad의 ARCHITECTURE.md 글](https://matklad.github.io/2021/02/06/ARCHITECTURE.md.html)을 참고했다.
