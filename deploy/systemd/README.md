# Oracle VM systemd 운영 파일

이 디렉터리는 Oracle VM에서 Auto-watch를 자동 실행하기 위한 systemd 원본 파일을
관리합니다. 서비스는 모두 `scorenow` 사용자로 실행하며 프로젝트 위치는
`/opt/scorenow-api-observer`로 고정합니다.

```text
scorenow-discover-auto-watch.timer (6시간마다)
└── scorenow-discover-auto-watch.service
    └── discover-auto-watch → Upcoming Discovery 저장

scorenow-daily-report.timer (매일 09:00 KST)
└── scorenow-daily-report.service
    └── publish-daily-report → 전날 KST 일간 보고서 저장 및 디스코드 발행

scorenow-operations-alerts.timer (1분마다)
└── scorenow-operations-alerts.service
    └── check-operations-alerts → systemd 서비스 상태와 정각 구간 요청량 점검

scorenow-auto-watch.service (계속 실행)
└── 저장된 Discovery 확인 → Event View 반복 수집
```

## 파일 역할

- `scorenow-auto-watch.service`: Auto-watch를 계속 실행합니다.
- `scorenow-discover-auto-watch.service`: 활성 리그의 UTC 오늘·내일 Discovery를 한 번
  실행합니다.
- `scorenow-discover-auto-watch.timer`: Discovery 서비스를 UTC 00·06·12·18시에
  예약합니다. KST로는 09·15·21시와 다음 날 03시이며, 최대 5분의 무작위 지연을
  적용합니다.
- `scorenow-daily-report.service`와 `scorenow-daily-report.timer`는 전날 KST
  보고서의 발행을 매일 09:00 KST(00:00 UTC)에 시작합니다. 무작위 지연은 0이며
  VM이 종료되어 놓친 날짜는 수동으로 지정합니다.
- `scorenow-operations-alerts.service`와 `scorenow-operations-alerts.timer`는
  Auto-watch 밖에서 1분마다 로컬 실행 상태와 요청량을 점검합니다.

## API 설정 파일

Oracle VM에서 BETS API를 호출하는 서비스는 `EnvironmentFile`로 다음 파일을 읽습니다.
이 파일은 `/opt/scorenow-api-observer` 밖에서 root가 만들고 `scorenow` 그룹만 읽을 수
있게 관리합니다.

```text
/etc/scorenow-api-observer/bets-api.env
```

처음 만들 때는 다음 명령을 사용합니다.

```bash
sudo install -d -o root -g scorenow -m 0750 /etc/scorenow-api-observer
sudo install -o root -g scorenow -m 0640 /dev/null \
  /etc/scorenow-api-observer/bets-api.env
sudoedit /etc/scorenow-api-observer/bets-api.env
```

파일 내용은 다음 두 환경변수만 사용합니다.

```dotenv
BETS_API_BASE_URL=https://api.b365api.com
BETS_API_TOKEN=replace-with-your-token
```

## 디스코드 웹훅 설정

웹훅 URL은 저장소 밖의 `/etc/scorenow-api-observer/discord.env`에 저장합니다.
처음 만들 때 파일 소유자를 `root:scorenow`, 권한을 `0640`으로 설정합니다.

```bash
sudo install -o root -g scorenow -m 0640 /dev/null \
  /etc/scorenow-api-observer/discord.env
sudoedit /etc/scorenow-api-observer/discord.env
```

파일에는 디스코드 웹훅 URL을 `DISCORD_WEBHOOK_URL` 환경변수로 설정합니다.
운영 점검과 일간 보고서 서비스가 이 파일을 읽습니다. Auto-watch 수집기는 웹훅
설정 없이 관측 알림을 SQLite에 등록합니다. 웹훅 값은 작은따옴표로 감싸면 수동
명령에서 같은 환경 파일을 읽을 수 있습니다.

## 설치와 문법 검증

```bash
sudo install -o root -g root -m 0644 \
  deploy/systemd/scorenow-auto-watch.service \
  deploy/systemd/scorenow-discover-auto-watch.service \
  deploy/systemd/scorenow-daily-report.service \
  deploy/systemd/scorenow-operations-alerts.service \
  /etc/systemd/system/
sudo install -o root -g root -m 0644 \
  deploy/systemd/scorenow-discover-auto-watch.timer \
  deploy/systemd/scorenow-daily-report.timer \
  deploy/systemd/scorenow-operations-alerts.timer \
  /etc/systemd/system/
sudo systemd-analyze verify \
  /etc/systemd/system/scorenow-auto-watch.service \
  /etc/systemd/system/scorenow-discover-auto-watch.service \
  /etc/systemd/system/scorenow-discover-auto-watch.timer \
  /etc/systemd/system/scorenow-daily-report.service \
  /etc/systemd/system/scorenow-daily-report.timer \
  /etc/systemd/system/scorenow-operations-alerts.service \
  /etc/systemd/system/scorenow-operations-alerts.timer
TZ=Asia/Seoul systemd-analyze calendar '*-*-* 00:00:00 UTC'
sudo systemctl daemon-reload
```

설치와 문법 검증은 서비스·타이머를 등록하고 설정을 확인하는 절차입니다. 시작하거나
활성화하기 전에는 [필수 규칙](../../AGENTS.md#필수-규칙)의 승인 조건을 확인합니다.
Auto-watch와 Discovery는 BETS API를 호출하며, 디스코드 발행과 주기 점검은 운영 웹훅
설정과 발송 승인이 필요합니다.

## 재시작 정책

Auto-watch는 연결 오류처럼 다시 시도 가능한 문제를 다음 정상 수집 주기에 처리합니다.
401·402·403·429, 설정 오류, 로컬 저장 실패로 프로세스가 종료되면 운영자 확인 전에는
다시 시작하지 않습니다. systemd의 `Restart=on-abnormal`은 종료 코드가 있는 일반
실패가 아니라 신호·타임아웃 같은 비정상 종료에서만 Auto-watch를 다시 시작합니다.

Discovery 서비스는 실패 직후 재시도하지 않습니다. 다음 6시간 예약 시각에 다시
실행합니다. `Persistent=true`이므로 VM이 꺼져 예약을 놓친 경우에는 다음 부팅 후 누락된
작업을 한 번 실행합니다.

## 상태와 로그 확인

```bash
systemctl status scorenow-auto-watch.service
systemctl status scorenow-discover-auto-watch.timer
journalctl -u scorenow-auto-watch.service
journalctl -u scorenow-discover-auto-watch.service
```

프로그램이 저장한 상태와 요청량은 API를 호출하지 않고 다음 명령으로 확인할 수
있습니다.

```bash
sudo -u scorenow -H sh -c \
  'cd /opt/scorenow-api-observer && .venv/bin/observer auto-watch-status'
```

## Event View 경기 목록 갱신 경고와 복구

Auto-watch가 수집 파일을 저장한 후 목록 DB를 갱신하지 못하면 배치당 한 번
`경기 목록 갱신 실패` 경고를 남깁니다. 같은 로그의 수집 메타데이터 경로,
경기 ID, 오류 사유와 SQLite 오류 코드로 해당 배치를 확인합니다.

```bash
journalctl -u scorenow-auto-watch.service -n 100
```

수집은 다음 주기를 계속 실행합니다. 해당 경기의 후속 수집만으로 갱신되지 않은
기록을 반영하려면 쓰기 실패 원인을 해결한 뒤 저장본으로 목록을 다시 구축합니다.

```bash
sudo -u scorenow -H sh -c \
  'cd /opt/scorenow-api-observer && .venv/bin/observer rebuild-event-view-game-list'
```

결과에 읽지 못한 저장본이 표시되면 해당 사유를 확인하고 파일을 복구한 뒤 재구축합니다.

### 기존 아카이브 전환과 롤백

1. 기존 아카이브를 대상으로 새 버전의 구축 명령을 실행하고 경기 수와 읽기 실패
   건수를 확인합니다. 초기 구축 중에는 구버전 수집기가 계속 저장할 수 있습니다.
2. 구버전 수집기를 종료하고 마지막 배치의 파일 저장이 끝났는지 확인합니다.
   위 구축 명령을 다시 실행해 마지막 배치까지 대조합니다. 전환 이후의 수집은
   목록을 함께 갱신하는 새 버전으로 실행합니다.
3. 구축 명령이 성공한 뒤 새 버전의 `serve-timeline`으로 전환합니다. 가장 최근
   경기일과 다른 날짜를 조회하고, 경기 ID로 타임라인과 스냅샷을 확인합니다.
   새 버전 운영 중 재구축하면 최종 대조 전에 저장된 관측은 대조에 포함되고, 대조
   뒤에 저장된 배치의 SQLite 갱신은 게시가 끝난 다음 처리됩니다.
4. 게시가 실패하면 마지막으로 게시된 목록으로 계속 조회할 수 있습니다. 배포를
   롤백할 때는 새 버전 수집기를 종료한 뒤 구버전 코드로 수집기와 뷰어를 되돌립니다.
   구버전 뷰어는 아카이브에서 목록을 직접 조회합니다. 새 버전으로 다시 전환할
   때는 마지막 구버전 배치까지 포함해 재구축합니다.

## 디스코드 운영 알림 점검

```bash
systemctl status scorenow-operations-alerts.timer
systemctl list-timers scorenow-operations-alerts.timer
journalctl -u scorenow-operations-alerts.service
```

운영 점검은 `scorenow` 계정으로 매분 `scorenow-auto-watch.service`의 systemd
상태를 읽습니다. 오류 종료를 처음 확인한 점검에서 수집 중단 알림을 등록하고 발송을
시도합니다. 정상적인 수동 중지는 새 장애를 열지 않습니다. 자동 재시작이 두 점검
사이에 완료되면 그 사이에 발생한 오류 종료는 점검에서 관측하지 못할 수 있습니다.

- 실행 ID가 같은 Heartbeat의 주기 시작 시각이
  `max(수집 간격 × 2, 수집 간격 + 60초)`를 초과하면 처리 지연을 알립니다.
  같은 실행에서 주기가 다시 진행되면 처리 재개를 알립니다.
- 중단 알림의 발송을 확인하면 중단 또는 직전 지속 알림의 확인 시각부터 기본
  30분마다 지속 알림을 보냅니다. `config/auto_watch.yaml`의
  `service_health.reminder_interval_minutes`에 분 단위 양의 정수를 설정합니다.
  복구 전에 다시 실패하면 같은 장애에 최신 실패를 기록합니다. 점검을 여러 차례
  놓쳤다면 현재 상태를 담은 지속 알림 한 건을 등록합니다.
- 새 실행에서 활성 경기 대상 Event View 배치가 모두 HTTP에 성공하고 응답 분석을
  마친 첫 주기를 확인하면 장애를 닫습니다. 중단이나 지속 알림의 발송이 확인된
  장애는 복구를 한 번 알립니다.
- 수집기는 Event View 연결 오류와 HTTP 5xx가 연속 3주기 발생하면 경고를 한 건
  등록합니다. 한 주기에 여러 배치가 실패해도 한 번 셉니다. 정상 수집이 돌아오면
  운영 점검은 미발송 경고를 취소하고, 발송이 확인된 경고에는 복구를 한 번 보냅니다.
- 같은 경기의 연속 3주기 누락과 정상 응답 한 건의 2경기 이상 누락은 해당 응답을
  처리할 때 등록합니다. 여러 경기의 누락은 한 메시지로 보내며, 마지막 정상 응답
  시각이 확인되면 함께 표시합니다.
- `time_status=2`의 예정 시각 이후 연속 30분 관측, 특이 상태와 `3 → 1` 전이,
  축구 연장·승부차기, 야구 연장 이닝은 관측 시에 등록합니다. 경기별 예외 종료는
  예외 기록을 저장한 뒤 등록합니다.
- 요청 한도는 `config/auto_watch.yaml`의 종목별 시간당 한도와 주의 80%·위험 90%
  기본값을 사용합니다. 정각 구간마다 각 기준을 한 번씩 알립니다.

서비스 상태, 경기 관측, 발송 대기·확인은
`data/state/operations/auto-watch-health.sqlite3`에 저장합니다. 운영 점검은 다음
발송 기회에 관측 시각을 KST로 표시해 보내고, 디스코드가 반환한 메시지 ID와
발송 확인 UTC 시각을 기록합니다. 실패하면 1분 후 같은 알림을 재시도합니다.
복구로 취소된 경고도 DB에 보존합니다. 디스코드가 메시지를 받은 뒤 확인 결과를
저장하기 전에 점검이 종료되면 재시도 시 같은 메시지가 다시 나갈 수 있습니다.
systemd 조회에 실패해도 대기 알림 발송과 요청 한도 점검은 계속합니다.

구버전이 `data/state/discord-alerts/`에 남긴 경기 알림과 Event View 반복 실패의
발송 여부는 해당 상황을 처음 확인할 때 이어받습니다. 요청 한도의 발송 기록은
같은 디렉터리를 계속 사용합니다.

주기 점검을 수동으로 실행하면 같은 로컬 기록과 알림 상태를 사용합니다. 명령이
디스코드 메시지를 전송할 수 있습니다.

```bash
sudo -u scorenow -H sh -c '
  cd /opt/scorenow-api-observer
  set -a
  . /etc/scorenow-api-observer/discord.env
  set +a
  exec .venv/bin/observer check-operations-alerts
'
```

### 수집기와 운영 점검 전환 및 롤백

1. 운영 변경 시간을 잡고 운영 점검 타이머와 실행 중인 점검을 중지합니다. 수집기를
   정상 중지하고 활성 경기 상태와 마지막 저장 기록을 확인합니다.
2. SQLite와 이전 발송 파일을 보존하고 `scorenow` 계정이 `data/state/`를 읽고
   쓸 수 있는지 확인합니다. 새 알림을 읽을 수 있는 운영 점검을 먼저 준비한 뒤
   같은 버전의 수집기와 `discord.env` 주입을 제거한 수집 유닛을 설치합니다. 유닛을
   교체한 뒤 systemd 설정을 새로 읽습니다.
3. 디스코드 발송과 수집 시작 승인을 각각 확인한 뒤 운영 점검 타이머, 수집기 순으로
   시작합니다. 점검 로그에서 SQLite 등록과 발송 확인을 살펴봅니다.
4. 롤백할 때도 타이머와 실행 중인 점검, 수집기를 먼저 정상 중지한 뒤 두 명령과
   유닛을 같은 이전 버전으로 되돌립니다. 구버전 수집 유닛의 `discord.env` 설정을
   복원하고 SQLite와 `data/state/discord-alerts/`를 보존합니다. SQLite에서만
   발송을 확인한 경기 알림은 구버전에서 다시 발송될 수 있고, 새 대기 행은 해당
   종류를 지원하는 운영 점검이 처리합니다. 재가동은 전환과 같은 승인 절차를 따릅니다.

## 일간 보고서 확인과 재발행

```bash
systemctl status scorenow-daily-report.timer
systemctl list-timers scorenow-daily-report.timer
journalctl -u scorenow-daily-report.service
```

놓친 날짜를 발행하거나 저장된 보고서를 다시 보낼 때는 KST 날짜를 지정합니다.
날짜를 직접 지정한 경우에는 이전 발행 기록이 있어도 디스코드로 전송합니다.

```bash
sudo -u scorenow -H sh -c '
  cd /opt/scorenow-api-observer
  set -a
  . /etc/scorenow-api-observer/discord.env
  set +a
  exec .venv/bin/observer publish-daily-report --date 2026-11-19
'
```
