# ScoreNow API Observer

문서가 충분하지 않은 외부 스포츠 API의 응답을 반복 수집하고, 경기·리그·수집 시점에 따라 JSON 응답 구조가 어떻게 달라지는지 관찰하기 위한 Python CLI 프로젝트입니다.

현재는 BETS API의 Upcoming 엔드포인트로 설정된 종목·리그의 예정 경기를 탐색하고,
Event View 엔드포인트로 선택한 경기를 수집·비교·분석할 수 있습니다. API 토큰은
호출에만 사용하며 원문, 메타데이터, 변화 기록 파일에는 저장하지 않습니다.

현재 구현 구조와 수집·비교·보고서 분석의 실제 함수 호출 흐름은
[구조 문서](ARCHITECTURE.md)에서 확인할 수 있습니다.

Oracle VM에서 `scorenow` 전용 사용자와 systemd로 운영하는 방법은
[`deploy/systemd/README.md`](deploy/systemd/README.md)에서 확인할 수 있습니다. API
토큰은 프로젝트 디렉터리가 아니라 `/etc/scorenow-api-observer/bets-api.env`에서
관리합니다.

## 요구 사항

- Python 3.14 이상
- [uv](https://docs.astral.sh/uv/)

## 빠른 시작

### 1. BETS API 토큰 준비

BETS API를 이용하려면 유료 플랜 결제 후 발급받은 API 토큰이 필요합니다. 실제 토큰은 Git 저장소나 수집 결과 파일에 기록하지 마세요.

### 2. 프로젝트 준비

저장소를 내려받고 프로젝트 루트로 이동한 뒤 의존성을 설치합니다. 현재 저장 경로가 프로젝트 루트 기준의 상대 경로이므로 이후 명령도 프로젝트 루트에서 실행해야 합니다.

```bash
cd ScoreNow-api-observer
uv sync
```

### 3. 환경변수 설정

예제 파일을 복사하여 `.env`를 만듭니다.

```bash
cp .env.example .env
```

`.env`의 `BETS_API_TOKEN`을 발급받은 토큰으로 교체합니다.

```dotenv
BETS_API_BASE_URL=https://api.b365api.com
BETS_API_TOKEN=your-token
```

실제 토큰이 들어 있는 `.env`는 Git에 포함하지 않습니다.

### 4. Upcoming 조회 대상 확인

[`config/betsapi_upcoming_targets.yaml`](config/betsapi_upcoming_targets.yaml)에
Upcoming API로 조회할 종목과 리그가 등록되어 있습니다.

```yaml
targets:
  - sport_id: "16"
    leagues:
      - league_id: "349"
        label: kbo
        auto_watch_enabled: false
      - league_id: "225"
        label: mlb
        auto_watch_enabled: false
```

`sport_id`는 [`config/betsapi_sports.yaml`](config/betsapi_sports.yaml)에 등록된
값이어야 합니다. `label`은 파일명에도 사용되므로 설정 전체에서 고유한 영문 소문자,
숫자, 하이픈 조합이어야 합니다. 종목별 Discovery 디렉터리에 사용하는 `sport_code`도
설정 전체에서 고유한 같은 형식이어야 합니다.

`auto_watch_enabled`는 `auto-watch`가 자동 수집 후보로 사용할 리그인지 나타냅니다.
시즌이 진행 중인 리그만 `true`로 관리합니다. 필드를 생략하면 안전하게 `false`로
해석합니다. `discover-auto-watch`도 이 값이 `true`인 리그만 자동 조회합니다. 이 값은
`discover-upcoming`의 직접 조회 대상에는 영향을 주지 않습니다.

### 5. 예정 경기 탐색

다음 명령은 설정에 등록된 모든 종목·리그를 UTC 기준 2026년 10월 16일로 조회합니다.
BETS API의 `day` 파라미터가 UTC 날짜이므로 한국에서 10월 17일 오전에 시작하는
경기가 UTC로는 10월 16일 경기일 수 있습니다.

```bash
uv run observer discover-upcoming --target-date 2026-10-16
```

Auto-watch용 활성 리그의 UTC 오늘·내일을 자동 선택하려면 먼저 Dry-run으로 대상을
확인한 뒤 실제 Discovery를 실행합니다.

```bash
uv run observer discover-auto-watch --dry-run
uv run observer discover-auto-watch
```

생성된 리그별 Discovery JSON의 `events`에서 `event_id`, UTC·KST 예정 시각, 리그와
대진을 확인한 뒤 관찰할 경기를 선택합니다. 한 번의 Event View 요청에는 이벤트 ID를
최대 10개까지 전달할 수 있습니다. 아래 명령의 `BETS_EVENT_ID_1`,
`BETS_EVENT_ID_2`는 실제로 확인한 값으로 교체합니다.

### 6. 곧 시작하는 경기 후보 확인

저장된 리그별 Discovery 중 최신 사용 가능 결과를 기준으로 현재부터 10분 이내
시작하는 경기를 확인합니다. 이 명령은 API를 호출하지 않습니다.

```bash
uv run observer upcoming-candidates --within-minutes 10
```

특정 종목이나 리그만 확인할 수도 있습니다.

```bash
uv run observer upcoming-candidates \
  --within-minutes 10 \
  --sport-code baseball \
  --league-labels kbo,mlb
```

### 7. 곧 시작하는 경기 자동 반복 수집

저장된 Discovery에서 현재부터 10분 이내 시작하는 경기를 자동으로 선택해 Event View
API를 반복 수집합니다. 후보가 10개를 초과하면 최대 10개씩 여러 요청으로 나눕니다.

```bash
uv run observer watch-upcoming \
  --within-minutes 10 \
  --sport-code baseball \
  --league-labels kbo,mlb \
  --interval 30 \
  --max-cycles 3
```

`--max-cycles`는 개별 API 호출 횟수가 아니라 선택한 후보 전체를 수집하는 최대 주기
횟수입니다. 후보가 11개라면 최초 한 주기에 Event View API를 2회 호출합니다. 종료
감지 후 15분 추가 수집을 마친 이벤트는 다음 주기부터 제외하므로 이후 배치 수와 실제
호출 횟수는 줄어들 수 있습니다. 이 명령은 Upcoming API를 다시 호출하지 않습니다.

### 8. 저장된 Discovery를 계속 확인하며 자동 수집

`auto-watch`는 `auto_watch_enabled: true`인 리그의 저장된 Discovery를 주기적으로 다시
읽습니다. 실행 중 `discover-auto-watch`나 `discover-upcoming`이 새 경기를 저장해도 다음
후보 확인 때 자동 수집 대상에 추가합니다.

```bash
uv run observer auto-watch
```

기본값은 경기 시작 10분 전부터 후보에 추가하고, Discovery 후보는 5분마다 다시
확인하며, 활성 경기는 30초마다 Event View로 수집합니다. `auto-watch` 자체는 Upcoming
API를 호출하지 않으므로 새로운 Discovery를 만들려면 별도 명령이나 외부 스케줄러에서
`discover-auto-watch`를 실행해야 합니다.

활성 이벤트와 상태별 관찰 시작·중단 결정 시각은
`data/state/auto-watch/state.json`에 저장됩니다. 프로세스를 다시 시작하면 이 파일에서
이어서 수집합니다. 상태별 관찰 상한은 `config/auto_watch.yaml`에서 관리합니다.

현재 실행 상태, 현재 정각 구간의 요청 수와 예외 기록은 API를 호출하지 않고 확인할 수
있습니다.

```bash
uv run observer auto-watch-status
```

### 9. 곧 시작하는 경기의 배당률 수집

저장된 Discovery에서 현재부터 10분 이내 시작하는 경기를 선택해 Event Odds API를
이벤트별로 한 번 호출합니다. Upcoming API는 다시 호출하지 않습니다.

```bash
uv run observer collect-upcoming-odds \
  --within-minutes 10 \
  --sport-code baseball \
  --league-labels kbo,mlb
```

후보는 예정 시각만으로 선택하며 Discovery의 `time_status`는 조건으로 사용하지
않습니다. 이미 Odds Snapshot이 있는 이벤트도 다시 호출하고, 유효한 최신 응답으로
같은 UTC 날짜의 Snapshot을 교체합니다.

### 10. 첫 응답 수집

```bash
uv run observer collect --event-ids BETS_EVENT_ID_1
```

여러 이벤트를 한 번에 수집하려면 쉼표로 구분합니다.

```bash
uv run observer collect --event-ids BETS_EVENT_ID_1,BETS_EVENT_ID_2
```

정상적으로 실행되면 HTTP 상태 코드와 다음 두 파일의 저장 위치가 출력됩니다.

```text
data/raw/event-view/YYYY-MM-DD/...
data/metadata/event-view/YYYY-MM-DD/...
```

### 11. 반복 수집 및 구조 변화 관찰

다음 예시는 두 경기를 한 요청으로 묶어 30초 간격으로 3회 수집합니다.

```bash
uv run observer watch \
  --event-ids BETS_EVENT_ID_1,BETS_EVENT_ID_2 \
  --interval 30 \
  --max-cycles 3
```

매 호출의 원문과 메타데이터는 Capture 단위로 한 번 저장합니다. 응답에서 고유하게 식별할 수 있는 각 이벤트에는 EventObservation을 만들고, 이벤트별 직전 응답이 있으면 구조를 비교합니다. 변화가 발견된 경우에는 `data/changes/event-view` 아래에 이벤트별 변화 기록도 저장됩니다.

최대 주기를 제한하지 않으려면 `--max-cycles`를 생략합니다. 모든 이벤트가 종료 감지 후
15분 추가 수집을 마치면 자동 종료하며, 그전에도 `Ctrl+C`로 중단할 수 있습니다.

```bash
uv run observer watch --event-ids BETS_EVENT_ID_1,BETS_EVENT_ID_2 --interval 30
```

### 12. 저장된 최근 응답 비교

같은 경기의 응답이 두 개 이상 저장된 후 다음 명령으로 최근 두 응답을 다시 비교할 수 있습니다.

```bash
uv run observer compare --event-id BETS_EVENT_ID_1
```

### 13. 저장된 자료의 Markdown 보고서 생성

```bash
uv run observer report
```

이 명령은 API를 호출하지 않고 현재 저장된 CaptureMetadata와 EventObservation을 모두
분석합니다. endpoint 전체 보고서와 등록된 각 종목의 보고서, 종목을 분류할 수 없는
Observation 보고서를 같은 UTC 생성 시각으로 저장합니다. 종목 보고서에는 리그별 필드
제공 비교가 포함되고, 표본이 있는 각 리그에는 별도의 상세 보고서를 생성합니다.

## 명령어

### `observer discover-upcoming`

설정에서 선택한 종목·리그를 대상으로 Upcoming API를 한 번씩 호출하고,
원문·메타데이터, 리그별 Discovery와 실행 Run JSON을 저장합니다.

```bash
uv run observer discover-upcoming --target-date 2026-10-16
```

- `--target-date`: BETS API에 전달할 UTC 기준 날짜이며 `YYYY-MM-DD` 형식입니다.
- `--league-labels`: 설정 파일의 리그 label을 쉼표로 구분해 일부 리그만 조회합니다.
  생략하면 설정된 전체 리그를 조회합니다. 중복 label은 한 번만 선택합니다.
- 다음 예시는 같은 날짜에서 KBO와 MLB만 다시 조회합니다.

  ```bash
  uv run observer discover-upcoming \
    --target-date 2026-10-16 \
    --league-labels kbo,mlb
  ```

- 조회 대상 하나의 실패가 다른 종목·리그의 호출을 막지 않습니다.
- 인증·결제·권한·호출 제한 오류(HTTP 401, 402, 403, 429)가 반환되면 불필요한
  후속 호출을 중단하고 조회하지 않은 대상을 실패 내역에 남깁니다.
- 전체 성공은 `completed`, 일부 실패나 응답 이슈는 `partial`, 모든 대상 실패는
  `failed`로 저장합니다.
- `partial`은 경고를 출력하지만 활용 가능한 결과를 보존하고 종료 코드 `0`으로
  끝납니다. `failed`는 리그별 Discovery와 Run을 저장한 뒤 종료 코드 `1`로
  끝납니다.
- 설정 또는 날짜 입력 오류는 API를 호출하지 않고 종료 코드 `2`로 끝납니다.
- 페이징 호출은 수행하지 않습니다. 응답의 `pager.total`이 현재 `results` 개수보다
  크면 `pagination_required` 이슈와 `partial` 상태로 기록합니다.

### `observer discover-auto-watch`

설정에서 `auto_watch_enabled: true`인 리그를 선택하여 명령 시작 시각 기준 UTC 오늘과
내일의 Upcoming Discovery를 차례로 실행합니다.

```bash
uv run observer discover-auto-watch --dry-run
uv run observer discover-auto-watch
```

- `--dry-run`은 기준 시각, UTC 조회 날짜, 활성 리그와 예상 API 호출 횟수를 표시합니다.
  API 설정·토큰을 읽지 않고 API 호출과 파일 저장도 하지 않습니다.
- 예상 최대 호출 횟수는 `활성 리그 수 × 2일`입니다.
- 실제 실행은 기존 Upcoming 원문·CaptureMetadata·리그 Discovery·날짜별 Run 저장
  구조와 공통 BETS API 요청 기록을 그대로 사용합니다.
- 일반적인 연결·HTTP 오류는 즉시 재시도하지 않고 기존 Discovery 정책에 따라 다음
  대상을 처리합니다.
- HTTP 401·402·403·429가 반환되면 현재 날짜의 남은 리그와 다음 UTC 날짜 호출을
  중단합니다. 실제 오류 요청과 현재 날짜의 건너뛴 리그는 기존 요청·Discovery 기록에
  남고, 조회하지 않은 다음 날짜는 CLI 로그로 알립니다.
- 처리한 날짜 중 하나라도 사용 가능한 결과가 있으면 경고와 종료 코드 `0`, 모두
  실패하면 종료 코드 `1`을 반환합니다.
- 이 명령은 한 번 실행한 뒤 종료합니다. 주기적인 실행은 추후 외부 스케줄러가
  담당합니다.

### `observer upcoming-candidates`

저장된 리그별 Discovery를 읽어 현재부터 지정한 시간 안에 시작하는 경기 후보를
출력합니다. BETS API나 API 토큰을 사용하지 않으며 파일도 새로 저장하지 않습니다.

```bash
uv run observer upcoming-candidates --within-minutes 10
```

- `--within-minutes`: 현재부터 후보로 포함할 분 단위 범위입니다. 기본값은 `10`이며
  최소값은 `1`입니다. 현재 시각과 정확히 범위의 마지막 시각도 포함합니다.
- 전체 저장 이력을 읽지 않고 후보 시간 범위가 걸치는 UTC `target_date` 디렉터리만
  탐색합니다. 일반적으로 오늘 하나이며 UTC 자정을 넘는 범위면 오늘과 내일을 읽습니다.
- `--sport-code`: 특정 내부 종목 코드만 조회합니다. 생략하면 전체 종목을 대상으로
  합니다.
- `--league-labels`: 리그 label을 쉼표로 구분해 필터링합니다. 생략하면 전체 리그를
  대상으로 합니다.
- Discovery는 `(target_date, sport_id, league_id)`별로 구분합니다. 각 그룹의 최신
  `completed` 또는 `partial` 결과를 사용합니다.
- 가장 최신 시도가 `failed`이면 이전의 최신 사용 가능 결과를 사용하고 경고합니다.
  최신 사용 가능 결과가 `partial`인 경우도 경고합니다.
- 읽지 못한 파일이나 사용 가능한 결과가 없는 리그가 있어도 다른 리그의 후보 조회는
  계속합니다.
- 같은 이벤트 ID가 여러 Discovery에 있으면 가장 최근에 완료된 Discovery의 값을
  사용해 한 번만 출력하고 중복 사실을 알립니다.
- 후보마다 이벤트 ID, 종목·리그, 대진, UTC·KST 시작 시각, 남은 시간, 사용한
  Discovery 상태·완료 시각·파일 경로를 출력합니다.
- 사용 가능한 Discovery는 있지만 범위 안의 경기가 없으면 후보 `0개`와 종료 코드
  `0`을 반환합니다. 사용할 수 있는 Discovery가 전혀 없으면 종료 코드 `1`, 잘못된
  필터나 시간 범위는 종료 코드 `2`입니다.

### `observer collect-upcoming-odds`

`upcoming-candidates`와 동일한 기준으로 저장된 Discovery에서 곧 시작할 경기를 고른
뒤, 선택한 이벤트마다 Event Odds API를 한 번 호출합니다. Upcoming API는 호출하지
않습니다.

```bash
uv run observer collect-upcoming-odds \
  --within-minutes 10 \
  --sport-code baseball \
  --league-labels kbo,mlb
```

- `--within-minutes`: 현재부터 Odds 수집 대상으로 포함할 분 단위 범위입니다. 기본값은
  `10`이며 최소값은 `1`입니다.
- `--sport-code`, `--league-labels`: `upcoming-candidates`와 동일한 선택 필터입니다.
- `now <= scheduled_at_utc <= now + N분`인 이벤트를 선택합니다. `time_status`는 후보
  조건으로 사용하지 않습니다.
- 같은 이벤트가 여러 Discovery에 있으면 최신 Discovery의 값으로 한 번만 수집합니다.
- 기존 Odds Snapshot의 존재 여부는 후보 조건이 아닙니다. 명령을 다시 실행하면 같은
  이벤트도 다시 호출하고, 유효한 응답만 해당 UTC 날짜의 최신 Snapshot으로
  교체합니다.
- 사용 가능한 Discovery는 있지만 후보가 없으면 API 설정을 읽거나 API를 호출하지
  않고 종료 코드 `0`으로 끝납니다. 사용할 수 있는 Discovery가 전혀 없으면 종료
  코드 `1`, 잘못된 필터나 API 설정은 종료 코드 `2`입니다.
- 이벤트별 수집 실패 정책은 `collect-odds`와 같습니다. 일부 성공은 경고와 종료 코드
  `0`, 모두 실패하면 종료 코드 `1`을 반환합니다.

### `observer watch-upcoming`

`upcoming-candidates`와 동일한 기준으로 저장된 Discovery에서 곧 시작할 경기를 선택한
뒤 Event View API를 반복 호출합니다. Upcoming API는 호출하지 않습니다.

```bash
uv run observer watch-upcoming \
  --within-minutes 10 \
  --sport-code baseball \
  --league-labels kbo,mlb \
  --interval 30 \
  --max-cycles 10
```

- `--within-minutes`: 현재부터 수집 대상으로 포함할 분 단위 범위입니다. 기본값은
  `10`이며 최소값은 `1`입니다.
- `--sport-code`, `--league-labels`: `upcoming-candidates`와 동일한 선택 필터입니다.
- `--interval`, `-i`: 후보 전체를 한 번 수집한 뒤 다음 수집 주기까지 기다릴
  시간입니다. 기본값은 `30`초이며 최소값은 `1`초입니다.
- `--max-cycles`, `-c`: 후보 전체를 반복 수집할 최대 주기 횟수입니다. 생략하면 모든
  이벤트가 종료 후 추가 수집을 마치거나 `Ctrl+C`로 중단할 때까지 계속 수집합니다.
- 후보는 명령 시작 시 한 번 확정합니다. 실행 중 새 Discovery가 저장되거나 예정
  경기가 추가되어도 현재 실행의 수집 대상은 바뀌지 않습니다.
- 명령 시작 시 후보 시간 범위가 걸치는 UTC `target_date` 디렉터리만 읽습니다.
- 활성 후보 순서를 유지하면서 최대 10개씩 Event View 요청 배치로 나눕니다. 종료
  감지 후 15분 추가 수집을 마친 이벤트를 제외하고 매 주기 배치를 다시 구성합니다.
  예를 들어 활성 후보 23개에는 한 주기에 3번의 API 호출이 발생합니다.
- 배치 사이에는 기다리지 않고, 한 수집 주기의 모든 배치 처리가 끝난 뒤에만
  `--interval`만큼 기다립니다.
- 개별 배치의 연결·저장 실패는 출력하고 나머지 배치와 다음 수집 주기를 계속합니다.
  성공한 Capture는 일반 `watch`와 같은 원문·메타데이터·Observation·구조 변화
  기록으로 저장합니다.
- 사용 가능한 Discovery는 있지만 후보가 없으면 API 설정을 읽거나 API를 호출하지
  않고 종료 코드 `0`으로 끝납니다. 사용할 수 있는 Discovery가 전혀 없으면 종료
  코드 `1`, 잘못된 필터나 API 설정은 종료 코드 `2`입니다.
- 이벤트별로 `time_status=3`을 최초 관측한 시각을 기록하고 이후 15분 동안 추가
  수집합니다. 그사이 다른 숫자 상태가 관측되면 종료 감지를 취소하며, 이벤트 누락이나
  해석할 수 없는 상태는 기존 종료 감지를 변경하지 않습니다.
- 모든 이벤트의 추가 수집이 끝나면 `--max-cycles`보다 일찍 자동 종료합니다.

### `observer auto-watch`

시즌 진행 리그로 설정된 저장 Discovery를 계속 다시 읽고, 곧 시작하는 경기를 활성
목록에 추가하여 Event View를 반복 수집합니다.

```bash
uv run observer auto-watch \
  --within-minutes 10 \
  --interval 30 \
  --candidate-check-interval 300
```

- `--within-minutes`: 새 활성 이벤트로 추가할 예정 경기의 시작 범위입니다. 기본값은
  `10`분입니다.
- `--interval`, `-i`: 활성 Event View 배치 전체의 수집 주기입니다. 기본값은
  `30`초입니다.
- `--candidate-check-interval`: 설정과 저장된 Discovery를 다시 읽을 목표 간격입니다.
  기본값은 `300`초입니다. 실제 확인은 수집 주기 시작 시 수행하므로 최대 한 수집
  주기만큼 늦어질 수 있습니다.
- `--max-cycles`, `-c`: 테스트나 제한 실행에 사용할 최대 자동 처리 주기입니다.
  운영 시 생략하면 `Ctrl+C` 또는 중단해야 하는 오류가 생길 때까지 실행합니다.
- `config/betsapi_upcoming_targets.yaml`에서 `auto_watch_enabled: true`인 리그만 새
  후보로 선택합니다. 이미 활성 목록에 들어간 이벤트는 설정이 바뀌어도 중간에
  제거하지 않습니다.
- 매 후보 확인 때 Discovery 파일 목록과 설정을 새로 읽으므로, 실행 중 별도의
  `discover-auto-watch`나 `discover-upcoming`이 저장한 새 예정 경기도 감지할 수
  있습니다.
- 매번 전체 과거 이력을 읽지 않고 `now`부터 `now + within_minutes`까지 걸치는 UTC
  날짜 디렉터리와 `auto_watch_enabled: true`인 리그의 Discovery만 읽습니다. UTC
  자정을 넘는 후보 범위는 두 날짜를 모두 확인합니다. 비활성 리그의 과거 수집 실패는
  Auto-watch 경고에 포함하지 않습니다.
- Upcoming API를 직접 호출하지 않습니다. `discover-auto-watch`의 주기적 실행도 이
  프로세스에 포함하지 않으므로 외부 스케줄러에서 별도로 실행해야 합니다.
- 상태별 관찰 정책은 실행 시작 시 `config/auto_watch.yaml`에서 읽습니다. 실행 중
  설정을 바꾼 경우 재시작해야 하며, 이미 관찰 중인 이벤트의 그룹은 다음 정상 응답에서
  `time_status`를 다시 확인할 때 갱신됩니다.
- `time_status=1`은 계속 수집하고 `3`은 최초 감지 후 15분 추가 수집합니다.
  `0·2`는 예정 시각 이후 2시간, `7·10`은 연속 감지 후 2시간까지 관찰합니다.
  `4·5·6·8·9·11·12·99`는 최초 감지 후 15분 추가 수집합니다. 설정에 없는 숫자나
  해석할 수 없는 상태는 연속 1시간까지 관찰합니다.
- `1`로 돌아오면 이전 상태의 연속 관찰 타이머를 해제합니다. `7`과 `10`처럼 같은
  정책 그룹 안에서 값만 바뀐 경우에는 최초 감지 시각을 유지합니다.
- `3` 이외의 상태로 상한에 도달하면 다음 경로에 예외 JSON을 저장한 뒤 활성
  목록에서 제거합니다.

  ```text
  data/exceptions/auto-watch/time-status-{stop_time_status}/
    {UTC stopped_at 날짜}/{UTC stopped_at 시각 Z}_{event_id}.json
  ```

  숫자로 해석할 수 없는 상태는 `time-status-unknown`에 저장합니다. JSON에는
  `scheduled_at_utc`와 이를 변환한 `scheduled_at_kst`, `stop_time_status`,
  `stopped_at`, 마지막 CaptureMetadata 경로가 포함됩니다.
- 중단 결정 시각을 상태 파일에 먼저 저장한 뒤 예외 JSON을 저장합니다. 예외 저장에
  실패한 이벤트는 활성 목록에 남겨 같은 경로로 재시도하되, 추가 API 요청에서는
  제외합니다.
- HTTP 401, 402, 403, 429는 자동 재시도하지 않고 전체 명령을 종료합니다. 연결 오류와
  그 밖의 HTTP 오류는 즉시 연속 호출하지 않고 다음 Event View 수집 주기에만 다시
  시도합니다.
- Capture를 저장하지 못하거나 API 호출 기록을 저장하지 못하면 결과 없이 유료 호출을
  반복하지 않도록 전체 명령을 중단합니다.
- 시작 직후 `data/state/auto-watch/auto-watch.lock`에 운영체제 파일 잠금을 기다리지
  않고 획득합니다. 이미 다른 Auto-watch가 잠금을 보유하면 기존 프로세스 ID·시작
  시각·호스트를 출력하고 종료 코드 `1`로 끝냅니다. 이때 API 설정, `state.json`,
  `heartbeat.json`과 유료 API에는 접근하지 않습니다.
- `.lock` 파일은 실행이 끝나도 삭제하지 않습니다. 실행 여부는 파일의 존재가 아니라
  macOS·Linux 운영체제가 관리하는 잠금으로 판단합니다. 비정상 종료 시에도 운영체제가
  잠금을 해제하므로 남아 있는 파일을 수동으로 삭제할 필요가 없습니다.
- 잠금은 같은 프로젝트·데이터 디렉터리를 사용하는 macOS 또는 Linux 프로세스 사이에
  적용됩니다. 서로 다른 VM이나 별도 데이터 디렉터리를 함께 막는 분산 잠금은 아닙니다.

#### `state.json`과 `auto_watch.yaml`의 차이

두 파일은 역할과 관리 주체가 다릅니다.

- `data/state/auto-watch/state.json`은 **프로그램이 쓰는 현재 진행 상황**입니다. 현재
  관찰 중인 이벤트, 마지막 `time_status`, 상태별 타이머 시작 시각, 마지막
  CaptureMetadata, 예외 저장을 기다리는 중단 결정 등을 담습니다. `auto-watch`가
  중단되거나 컴퓨터가 재시작되어도 이전 위치에서 이어가기 위해 필요합니다. 실행 중
  자동으로 계속 바뀌며 `data/state/`는 Git에 포함하지 않습니다. 특별한 복구 목적이
  아니라면 사람이 직접 수정하지 않습니다.
- `config/auto_watch.yaml`은 **사람이 정하는 운영 규칙**입니다. 어떤 `time_status`를
  같은 그룹으로 볼지, 각 상태를 얼마나 더 관찰할지, Soccer·Baseball의 시간당 요청
  한도와 경고 기준, 수집 중단 지속 알림 간격을 담습니다. 수집 정책은
  `auto-watch`를 다시 시작할 때, 운영 알림 설정은 다음 점검부터 적용됩니다.

간단히 말하면 `state.json`은 “지금 어디까지 진행했는가”, `auto_watch.yaml`은 “어떤
규칙으로 진행할 것인가”를 저장합니다.

`auto-watch.lock`은 이 두 파일과 달리 같은 데이터 디렉터리에서 Auto-watch가 두 번
실행되지 않도록 보호하는 고정된 잠금 지점입니다. 파일 내부의 PID·시작 시각·호스트는
문제 확인용이며, 실제 실행 여부는 운영체제 잠금으로 판단합니다.

### `observer auto-watch-status`

Auto-watch 관련 로컬 파일만 읽어 현재 상태를 보여줍니다. BETS API와 Upcoming API를
호출하지 않으며 API 토큰도 필요하지 않습니다.

```bash
uv run observer auto-watch-status
```

다음 내용을 여러 구역으로 나누어 표시합니다.

- 명령을 실행한 시각을 KST와 UTC로 함께 표시합니다.
- `data/state/auto-watch/heartbeat.json`을 읽어 Auto-watch가 실행 중인지, 마지막 처리
  주기가 언제였는지 보여줍니다. Heartbeat는 Auto-watch가 시작·반복·종료할 때
  프로그램이 갱신하는 실행 확인 파일입니다.
- 수집 중인 경기와 예상 수집 종료 시각을 보여줍니다. 예외 JSON 저장을 재시도하는
  경기는 별도로 표시하고 이 상태에서는 추가 API를 호출하지 않는다고 명시합니다.
- 명령 실행 시각이 속한 정각 구간의 전체 BETS API 요청 수를 Event View·Upcoming·
  Event Odds별로 보여주고, 축구 전용·야구 전용·혼합·분류 불가로도 나눕니다. 예를 들어
  14:10 KST에는 14:00 이상 15:00 미만 구간을 사용합니다. 혼합·분류 불가 요청은
  안전하게 Soccer와 Baseball 양쪽 한도에 포함하여 계산합니다. 이 값은 현재 저장소에
  기록된 요청만 포함하므로, 같은 API 토큰을 다른 프로그램에서도 사용한다면 그 요청은
  로컬 집계에 잡히지 않습니다.
- 응답에 `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` 헤더가
  있었고 `Reset`이 현재 정각 구간의 종료 시각과 일치하면 가장 최근 값을 요청 분류별로
  표시합니다. 축구 전용·야구 전용 값은 각 종목의 참고값으로 사용하고, 혼합·분류 불가
  응답의 잔여량은 특정 종목의 공식 값으로 합치지 않습니다. 이전 구간의 만료된 헤더는
  현재 잔여량으로 표시하지 않습니다.
- 선택한 KST 날짜의 요청 누적과 예외 전체 집계를 보여줍니다. 예외 상세는 기본
  10개만 표시하지만 집계에는 그 날짜의 모든 예외를 사용합니다.
- 파일 하나를 읽지 못해도 읽을 수 있는 나머지 자료를 표시하고, 마지막에 문제가
  있는 파일과 원인을 경고로 출력합니다. 이 경우 종료 코드는 `1`입니다.

조회 범위는 다음 옵션으로 조절합니다.

```bash
uv run observer auto-watch-status --date 2026-11-18
uv run observer auto-watch-status --recent-exceptions 20
uv run observer auto-watch-status --all-exceptions
```

- `--date`: 일간 요청·예외 집계에 사용할 KST 날짜입니다. 생략하면 현재 KST
  날짜입니다. 현재 정각 구간 요청 수와 실행 상태는 이 옵션과 관계없이 명령 실행
  시각을 기준으로 합니다.
- `--recent-exceptions`: 상세히 표시할 최근 예외 개수이며 기본값은 `10`입니다.
- `--all-exceptions`: 선택한 KST 날짜의 예외를 모두 상세히 표시합니다.

실행 중 실제 HTTP 요청을 시작하기 전에 다음 경로에 호출 기록을 먼저 만듭니다.

```text
data/metrics/bets-api-requests/{UTC 날짜}/{request_id}.json
```

한 파일이 실제 요청 시도 한 번입니다. 요청 완료 후 같은 파일에 HTTP 상태 또는 오류
유형을 기록합니다. 토큰은 저장하지 않으며 endpoint별로 다음 입력만 보존합니다.

- Event View: 요청 이벤트 ID와 확인 가능한 종목
- Upcoming: 종목·리그·조회 날짜
- Event Odds: 이벤트 ID·확인 가능한 종목·배당 마켓

이 영속 기록은 Event View를 사용하는 `collect`, `watch`, `watch-upcoming`, `auto-watch`와
Upcoming을 사용하는 `discover-upcoming`, `discover-auto-watch`, Event Odds를 사용하는
`collect-odds`, `collect-upcoming-odds`에 모두 생성됩니다. 직접 입력한 이벤트처럼 종목을
확정할 근거가 없으면 `unknown`으로 기록합니다. `collect-upcoming-odds`는 Discovery의
종목 정보를 이어받습니다. 응답에 BETS API의 `X-RateLimit-*` 헤더가 있으면 endpoint와
관계없이 같은 요청 파일에 보존합니다. 요청 시작 기록을 저장하지 못하면 과금될 수 있는
API 호출을 하지 않습니다.

기존 `data/metrics/event-view-api-requests/...` 기록은 새로 생성하지 않지만,
`auto-watch-status`가 이전 요청량을 잃지 않도록 계속 읽습니다.

### `observer check-operations-alerts`

운영 타이머는 매분 Auto-watch의 systemd 상태, 현재 실행의 Heartbeat, 축구·야구의
정각 구간 요청량을 확인합니다. `DISCORD_WEBHOOK_URL`을 설정하면 수집 중단,
처리 지연과 재개, 장애 지속, 정상 수집 복구와 요청 한도 경고를 디스코드로 알립니다.
Auto-watch 수집기는 웹훅 없이 Event View 반복 실패·복구, 경기 누락·상태 전이,
연장·승부차기와 예외 종료를 등록합니다. 운영 점검은 다음 발송 기회에 해당 관측을
보내고 실패한 발송을 재시도합니다. 수집 중단의 복구는 재시작한 실행에서 활성 경기의
정상 Event View 수집 주기가 확인될 때 알립니다.

지속 알림은 직전 수집 중단 또는 지속 알림의 발송 확인 시각부터 기본 30분마다
보냅니다. `config/auto_watch.yaml`의 `service_health.reminder_interval_minutes`로
간격을 조정합니다. 서비스 장애, 경기 관측과 발송 대기·확인 상태는
`data/state/operations/auto-watch-health.sqlite3`에 저장합니다. 예약 점검과 전환
절차는 [systemd 운영 문서](deploy/systemd/README.md)에 있습니다.

```bash
uv run observer check-operations-alerts
```

### `observer publish-daily-report`

BETS API 요청·경기 예외 로컬 기록을 집계해 디스코드에 KST 일간 운영 보고서를
발행합니다. 첫 실행에는 `DISCORD_WEBHOOK_URL`을 운영 환경에 설정합니다.
BETS API에는 요청하지 않습니다.

```bash
uv run observer publish-daily-report
uv run observer publish-daily-report --date 2026-11-19
```

기본 대상은 전날 KST 00:00부터 발행 당일 KST 00:00 직전까지입니다. 보고서를
`reports/daily-operations/YYYY-MM-DD.md`에 먼저 저장한 뒤 디스코드 메시지 한
건에 요약 카드와 Markdown 파일을 담습니다. 일부 자료를 읽을 수 없으면 요약과
상세에 부분 집계를 표시합니다.

자동 발행은 같은 날짜의 확인된 발행을 건너뜁니다. 날짜를 직접 지정하면 기존에
저장한 보고서를 다시 보냅니다. 해당 날짜의 파일이 없으면 로컬 기록으로 생성합니다.
전송 오류가 나면 저장된 파일이 보존됩니다. 응답을 받기 전에 연결이 끊긴 경우에는
디스코드 채널을 확인한 뒤 재발행할 수 있습니다.

### `observer collect`

지정한 이벤트를 Event View API로 한 수집 주기 호출하고 원문 응답과 호출 메타데이터를
저장합니다.

```bash
uv run observer collect --event-ids BETS_EVENT_ID_1,BETS_EVENT_ID_2
```

- `--event-ids`, `-e`: 쉼표로 구분한 이벤트 ID입니다.
- 각 ID의 앞뒤 공백은 제거합니다.
- 중복 ID는 제거하고 문자열 기준으로 정렬합니다.
- 빈 ID가 포함되면 API를 호출하지 않고 종료 코드 `2`로 끝납니다.
- 고유 ID가 10개를 초과하면 최대 10개씩 나눠 각 배치를 한 번 호출합니다. 일부 배치가
  실패해도 남은 배치를 계속 처리한 뒤 종료 코드 `1`로 끝납니다.

### `observer collect-odds`

지정한 이벤트마다 Event Odds API를 한 번 호출하여 승무패·아시안 핸디캡·언더/오버
누적 배당률을 수집합니다.

```bash
uv run observer collect-odds --event-ids BETS_EVENT_ID_1,BETS_EVENT_ID_2
```

- `--event-ids`, `-e`: 쉼표로 구분한 이벤트 ID입니다. 공백과 중복을 제거한 뒤
  문자열 기준으로 정렬합니다.
- Event Odds API는 한 요청에 이벤트 하나만 받으므로 이벤트 ID마다 독립적으로
  `odds_market=1,2,3`을 호출합니다.
- HTTP 오류, JSON·응답 구조 오류가 발생하면 기존 Snapshot을 바꾸지 않습니다.
- 유효한 응답은 같은 UTC 날짜·이벤트 ID의 원문과 SnapshotMetadata를 최신 값으로
  교체합니다. 원문 응답 바이트는 변형하지 않습니다.
- 이벤트 하나가 실패해도 나머지 이벤트 수집을 계속하며, 실패 이벤트와 원인을 CLI에
  출력합니다. 실패 실행 이력은 별도 파일로 저장하지 않습니다.
- 전체 성공은 `completed`, 일부 성공은 `partial`, 전체 실패는 `failed`입니다.
  `partial`은 경고와 종료 코드 `0`, `failed`는 종료 코드 `1`을 반환합니다.
- 잘못된 이벤트 ID 입력이나 API 설정 오류는 API를 호출하지 않고 종료 코드 `2`로
  끝납니다.

### `observer watch`

Event View API를 반복 호출하여 매 응답의 원문과 메타데이터를 저장합니다. 직전 수집이 있으면 현재 응답과 JSON 구조를 비교하고, 구조 변화가 발견된 경우에만 변화 기록을 추가로 저장합니다.

```bash
uv run observer watch \
  --event-ids BETS_EVENT_ID_1,BETS_EVENT_ID_2 \
  --interval 30 \
  --max-cycles 10
```

- `--event-ids`, `-e`: `collect`와 동일한 형식의 이벤트 ID 목록입니다. 10개를
  초과하면 활성 이벤트를 최대 10개씩 나눠 호출합니다.
- `--interval`, `-i`: 전체 활성 이벤트를 한 번 수집한 뒤 다음 수집 주기까지 기다릴
  시간입니다. 기본값은 `30`초이며 최소값은 `1`초입니다.
- `--max-cycles`, `-c`: 최대 수집 주기 횟수입니다. 개별 API 호출 횟수가 아닙니다.
  생략하면 모든 이벤트가 완료되거나 `Ctrl+C`로 중단할 때까지 계속 수집합니다.
- 이벤트별로 `time_status=3`을 감지한 후 15분 동안 추가 수집합니다. 완료된 이벤트는
  다음 주기부터 제외하고 남은 활성 이벤트로 요청 배치를 다시 구성합니다.
- 추가 수집 중 다른 숫자 상태가 관측되면 종료 감지를 취소하고, 이후 다시 `3`을
  관측한 시각부터 15분을 새로 계산합니다.
- 각 이벤트의 첫 수집처럼 직전 EventObservation이 없으면 해당 이벤트의 구조 비교를 생략합니다.
- 구조 변화가 없으면 변화 기록 파일을 만들지 않습니다.
- 원문 또는 CaptureMetadata 저장에 실패하면 오류를 출력하고 다음 API 수집을 계속합니다.
- EventObservation 저장에 실패하면 오류를 출력하지만, 생성한 Observation으로 현재 호출의 비교는 계속 시도합니다.
- 변화 기록 저장에 실패해도 오류를 출력하고 다음 API 수집을 계속합니다.
- HTTP 오류 응답도 원문과 메타데이터는 저장하지만 구조 비교는 수행하지 않습니다.

### `observer compare`

저장된 EventObservation에서 같은 경기의 최근 응답 두 개를 찾아 이벤트 JSON 구조를 비교하고 결과를 출력합니다.

```bash
uv run observer compare --event-id BETS_EVENT_ID
```

`compare`는 조회 전용 명령입니다. 변화가 발견되더라도 변화 기록 파일을 만들지 않습니다.

### `observer report`

저장된 Event View 자료를 분석하여 Markdown 보고서를 생성합니다.

```bash
uv run observer report
```

종목 보고서에서 값을 집계할 단일 값 필드는
[`config/event_view_tracked_fields.yaml`](config/event_view_tracked_fields.yaml)에
종목별 JSON 객체 경로로 등록합니다.

```yaml
sports:
  football:
    - $.timer.md
    - $.time_status
  baseball:
    - $.time_status
```

- BETS API를 호출하거나 API 토큰을 읽지 않습니다.
- endpoint 보고서에는 파일 처리 현황, 응답 분석 상태·이슈, 종목별 표본과 분석 실패
  상세가 포함됩니다.
- 종목별 보고서에는 Observation·고유 이벤트 수, 필드별 자료형·제공 현황과 설정된
  필드의 값별 Observation·고유 이벤트 수가 포함됩니다. 또한 `league.id`를 기준으로
  모든 관측 필드의 리그별 항상·일부·미제공 상태를 비교합니다.
- 리그 ID와 표시 순서는
  [`config/betsapi_upcoming_targets.yaml`](config/betsapi_upcoming_targets.yaml)의
  설정을 사용합니다. 유효한 미등록 리그도 분석하며, ID를 분류할 수 없는
  Observation은 종목별 `unclassified` 리그로 집계합니다.
- 표본이 있는 리그에는 해당 리그 범위의 필드 제공 현황과 추적 필드 값 현황을 담은
  상세 보고서를 생성합니다. 설정에는 있지만 표본이 없는 리그는 종목 보고서에 별도
  목록으로 표시하고 상세 보고서는 만들지 않습니다.
- 값 집계는 문자열·정수·실수·boolean·`null`·필드 누락을 서로 다른 상태로
  구분합니다. 객체와 배열은 하나의 값으로 집계하지 않고 제외 현황을 표시합니다.
- 관측값이 없는 등록 종목과 `unclassified` 보고서도 생성합니다.
- 일부 저장 파일을 읽거나 해석하지 못해도 나머지 자료를 분석하고, 실패 상세는
  endpoint 보고서에 남깁니다.
- 설정 로드, 렌더링 또는 보고서 저장에 실패하면 종료 코드 `1`로 끝납니다.

보고서는 다음 경로에 저장합니다.

```text
reports/event-view/{UTC 생성 날짜}/
├── {generated_at}_endpoint.md
├── {generated_at}_sport_{sport_code}.md
└── league/{sport_code}/
    ├── {generated_at}_{league_id}-{league_label}.md
    └── {generated_at}_unclassified.md
```

### `observer inspect-field`

저장된 EventObservation과 원문을 사용하여 특정 JSON 필드의 값 변화를 이벤트별로
분석하고 Markdown 보고서를 생성합니다. BETS API는 호출하지 않습니다.

```bash
uv run observer inspect-field \
  --sport-code baseball \
  --path '$.scores.10'
```

특정 이벤트만 분석하려면 `--event-id`를 추가합니다.

```bash
uv run observer inspect-field \
  --sport-code baseball \
  --event-id BETS_EVENT_ID \
  --path '$.scores.10.home'
```

- `--sport-code`: `config/betsapi_sports.yaml`에 등록된 내부 종목 코드입니다.
- `--path`: `$`, `$.field`, `$.field.child` 형식의 객체 경로입니다.
- `--event-id`, `-e`: 생략하면 해당 종목의 저장된 전체 이벤트에서 요청 경로가 한 번
  이상 관측된 이벤트를 분석합니다. 경로가 끝까지 나타나지 않은 이벤트는 본문에서
  생략하고 개수만 분석 개요에 표시합니다.
- 단일 값 경로는 최초 상태, 값 변경, 등장, 사라짐을 시간순으로 기록합니다.
- 중첩 객체 경로는 모든 Observation에서 관측한 하위 단일 값 경로를 재귀적으로
  펼쳐 각각의 타임라인을 생성하고, 객체 자체의 등장·사라짐도 보여줍니다.
- 필드가 나중에 등장한 이벤트는 등장 전 `필드 없음` 상태부터 보여주지만, 모든
  Observation에서 필드가 없었던 이벤트에는 별도의 타임라인을 만들지 않습니다.
- 값이 `null`인 상태와 필드가 존재하지 않는 상태를 구분합니다.
- 배열 경로는 지원하지 않습니다. 분석 중 배열 값이 발견된 Observation은 제외
  내역에 남기고 나머지 자료를 계속 분석합니다.
- 원문 또는 Observation 일부를 읽지 못해도 실패 상세를 보고서에 남기고 나머지
  자료를 계속 분석합니다.
- 잘못된 경로·종목·이벤트 입력은 종료 코드 `2`, 분석 대상 없음 또는 보고서 생성
  실패는 종료 코드 `1`로 끝납니다.

### `observer inspect-timeline`

저장된 EventObservation과 원문을 사용하여 이벤트 하나의 주요 필드를 같은 시간축에서
비교하는 Markdown 보고서를 생성합니다. BETS API는 호출하지 않습니다.

```bash
uv run observer inspect-timeline --event-id BETS_EVENT_ID
```

타임라인에 표시할 필드는
[`config/event_view_timeline_fields.yaml`](config/event_view_timeline_fields.yaml)에
종목별로 등록합니다. 필드의 표시 순서도 설정 순서를 따릅니다.
축구와 야구는 기본적으로 총점 `$.ss`를 비교합니다. 축구 타이머는 `md`, `tt`, `ta`를
비교하며 분·초인 `tm`, `ts`는 원문이나 `inspect-field`로 확인할 수 있습니다.

- 이벤트 ID에 해당하는 저장 Observation에서 종목을 자동으로 추론합니다. 일부
  Observation의 종목을 분류할 수 없어도, 분류된 나머지 표본이 한 종목으로 일치하면
  함께 분석합니다. 서로 다른 종목이 관측되거나 모두 분류할 수 없으면 실패합니다.
- 모든 Observation을 시간순으로 표시합니다. 최초 유효 시점은 전체 상태를, 이후
  시점은 `변화 없음` 또는 직전 유효 시점과의 차이를 보여줍니다.
- 🟠은 필드 변화, 🔴은 해당 Observation의 분석 실패를 뜻합니다.
- 중첩 객체 설정은 하위 단일 값 경로로 재귀적으로 펼칩니다. `null`, 필드 누락,
  값의 자료형 변화를 서로 다른 상태로 비교합니다.
- 배열은 지원하지 않습니다. 설정 경로나 그 하위에서 배열이 발견된 Observation은
  실패 행으로 남기고, 다음 Observation은 마지막 유효 상태와 비교합니다.
- 결과는
  `reports/event-view/{UTC 날짜}/timeline/{sport_code}/{generated_at}_{event_id}.md`에
  저장합니다.
- 잘못된 이벤트 ID나 설정은 종료 코드 `2`, 분석 대상 없음·종목 추론 실패·보고서
  생성 실패는 종료 코드 `1`로 끝납니다.

### `observer rebuild-event-view-game-list`

프로젝트 디렉터리에서 저장된 Event View 관측으로 날짜별 경기 목록을 구축합니다.
처음 뷰어를 열기 전에 실행합니다. 저장본이 아직 없으면 빈 목록을 구축합니다. 요약 DB는
`data/state/event-view/game-list.sqlite3`에 저장합니다.

```bash
uv run observer rebuild-event-view-game-list
```

원문, 수집 메타데이터, 관측 파일은 읽기 전용으로 사용하며 BETS API 토큰이
필요하지 않습니다. 읽지 못한 저장본이 있으면 사유와 건수를 출력하고, 확인한
경기로 목록을 구축합니다. 파일을 복구한 뒤 같은 명령으로 다시 구축할 수 있습니다.

### `observer serve-timeline`

저장된 Event View의 경기 목록과 경기별 타임라인을 브라우저에서 엽니다. 첫 화면에는
저장본에서 확인한 가장 최근 KST 시작 예정일의 경기가 시작 시각순으로 표시됩니다.
**경기일 (KST)**을 바꾸면 해당 날짜의 시작 예정 시각, 종목명, 리그명, 홈팀명,
원정팀명을 볼 수 있습니다. **리그**에서 원하는 리그를 선택해 목록을 좁힐 수
있습니다. 새 날짜에 이전 리그가 없으면 **전체 리그**로 돌아갑니다.

경기 행을 선택하면 해당 경기의 전체 수집 이력이 열립니다. **경기 목록으로**를
누르면 직전에 선택한 날짜와 리그가 표시됩니다.

확인할 수 없는 이름은 **종목 미상**, **리그 미상**, **팀명 미상**으로 표시합니다.
시작 예정일을 확인할 수 없는 경기는 **BETS 경기 ID**를 입력해 타임라인을 열 수 있습니다.
선택한 날짜에 저장된 경기가 없으면 빈 목록을 안내합니다. 목록을 구축할 때 일부
저장본을 읽지 못했다면 확인 가능한 경기와 함께 그 사실을 표시합니다. 목록 DB가 아직
구축되지 않았거나 읽을 수 없으면 **경기 목록 조회 실패**가 표시됩니다. 이때도
**BETS 경기 ID**로 타임라인과 스냅샷을 열 수 있습니다.

타임라인에서 스냅샷을 선택하면 필드별 이전·이후 값과 해당 경기의 전체 JSON을 볼 수
있습니다.
변경 비교는 `inspect-timeline`과 같은 설정을 사용합니다. KST 수집 시각은 UTC
기록을 표시할 때 변환한 값입니다.

프로젝트 디렉터리에서 아래 명령을 실행하고 브라우저에서
`http://127.0.0.1:8765`를 엽니다. `--port`로 기본 포트인 `8765`를 바꿀 수
있습니다.

```bash
uv run observer serve-timeline
```

뷰어는 실행한 시스템에 저장된 Event View 자료를 읽습니다. BETS API 호출과 토큰
설정은 필요 없습니다. Oracle VM의 수집 기록을 보려면 VM에서 뷰어를 별도로
실행합니다.

```bash
sudo -u scorenow -H sh -c 'cd /opt/scorenow-api-observer && exec .venv/bin/observer serve-timeline'
```

VM에서 SSH 포트 포워딩이 허용돼 있으면, 자신의 컴퓨터에서 평소 사용하는 SSH
접속 대상(`VM_SSH_TARGET`)을 넣어 아래 터널을 엽니다. 브라우저는 자신의 컴퓨터에서
`http://127.0.0.1:8765`로 접속합니다. VM에서 `--port`를 바꿨다면 터널 명령의
마지막 포트도 맞춥니다.

```bash
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 VM_SSH_TARGET
```

#### ScoreNow 테스트 경기에 스냅샷 전송

기본 실행은 조회 전용입니다. **테스트 경기에 적용**을 쓰려면 `--scorenow-test-url`에
뷰어를 실행하는 시스템에서 접속 가능한 테스트용 수신 API의 전체 URL을 지정합니다.
로컬에서 실행할 때는 `SCORENOW_TEST_URL`에 로컬 수신 주소를 넣습니다.

```bash
uv run observer serve-timeline --scorenow-test-url "$SCORENOW_TEST_URL"
```

Oracle VM에서는 개발·테스트 수신 주소를 지정해 뷰어를 실행합니다.

```bash
sudo -u scorenow -H sh -c 'cd /opt/scorenow-api-observer && exec .venv/bin/observer serve-timeline --scorenow-test-url "$1"' sh "$SCORENOW_TEST_URL"
```

PC의 `8765`가 이미 사용 중이면 `ssh -N -L 127.0.0.1:18765:127.0.0.1:8765 VM_SSH_TARGET`
으로 연결하고 브라우저에서 `http://127.0.0.1:18765`를 엽니다. 수신 API는 전송된
BETS 경기 ID를 테스트 경기와 연결해 해당 경기만 적용합니다.

연결·쓰기·읽기 등 HTTP 단계별 제한은 5초이고, 요청을 시작해 응답 본문을 모두
받기까지의 전체 제한은 15초입니다. 응답이 유실되거나 제한 시간을 넘기면 화면에
**적용 여부 확인 불가**가 표시됩니다. 다시 적용하기 전에 화면에 표시된 BETS 경기 ID와
스냅샷 ID로 테스트 경기 연결 정보와 ScoreNow 수신 기록을 확인합니다. 응답을 기다리는
동안에는 해당 스냅샷의 적용 버튼이 비활성화됩니다.

날짜별 경기 목록의 Oracle VM 전후 측정값과 재측정 방법은
[Event View 경기 목록 성능](docs/event-view-game-list-performance.md)에 정리했습니다.

## 다중 이벤트 처리 원칙

- **Capture**는 Event View API 요청 한 번의 기록입니다. 요청 전체의 원문과 HTTP·분석 메타데이터를 한 번만 저장합니다.
- **EventObservation**은 Capture 원문 안에서 특정 이벤트를 찾기 위한 참조입니다. 이벤트 응답 본문을 복제하지 않고 CaptureMetadata 경로와 `results` 배열 인덱스만 저장합니다.
- `requested_event_ids`에는 정규화하여 실제 요청에 사용한 ID를 저장합니다.
- `returned_event_ids`에는 응답에서 확인한 ID를 응답 순서와 중복을 포함해 그대로 저장합니다.
- 요청하지 않은 이벤트가 고유한 ID와 함께 반환되면 이상 현상으로 기록하면서도 EventObservation을 만들고 분석에 포함합니다.
- ID가 없거나 같은 ID가 응답 안에서 중복되면 원문의 특정 이벤트를 안전하게 가리킬 수 없으므로 EventObservation을 만들지 않습니다.

응답 분석 중 발견할 수 있는 `response_issues` 코드는 다음과 같습니다.

| 코드 | 의미 |
|---|---|
| `missing_event_id` | `results` 원소에 이벤트 ID가 없습니다. |
| `missing_requested_event` | 요청한 이벤트가 응답에 없습니다. |
| `unexpected_event_id` | 요청하지 않은 이벤트가 응답에 있습니다. |
| `duplicate_event_id` | 같은 이벤트 ID가 응답에 두 번 이상 있습니다. |

응답이 JSON이 아니거나 Event View 응답의 기본 구조를 분석할 수 없으면 `response_analysis_status`를 각각 `invalid_json`, `invalid_response_shape`로 기록합니다. 이때 `returned_event_ids`, `response_issues`는 빈 목록이며 EventObservation도 만들지 않습니다.

## 저장 구조

모든 경로는 프로젝트 루트를 기준으로 합니다.

```text
data/
├── raw/event-view/YYYY-MM-DD/{capture_file}
├── raw/event-odds/{UTC 수집 날짜}/{event_id}.json
├── raw/events-upcoming/{KST 호출 날짜}/{league_label}_{KST 시각}_KST_capture.json
├── metadata/event-view/YYYY-MM-DD/{capture_file}
├── metadata/event-odds/{UTC 수집 날짜}/{event_id}.json
├── metadata/events-upcoming/{KST 호출 날짜}/{raw와 같은 파일명}
├── observations/event-view/{event_id}/{capture_file}
├── changes/event-view/{event_id}/YYYY-MM-DD/{capture_file}
└── discoveries/events-upcoming/{UTC target_date}/
    ├── runs/{KST run_id}_run.json
    └── leagues/{sport_code}/{league_id}-{league_label}/
        └── {KST run id}_discovery.json

reports/
└── event-view/YYYY-MM-DD/
    ├── {generated_at}_endpoint.md
    ├── {generated_at}_sport_{sport_code}.md
    ├── {generated_at}_sport_unclassified.md
    ├── field/{sport_code}/{generated_at}_{field_path}.md
    └── timeline/{sport_code}/{generated_at}_{event_id}.md
```

보고서 파일명에는 UTC 생성 시각이 `YYYYMMDDTHHMMSSffffffZ` 형식으로 들어갑니다.
같은 실행에서 생성한 모든 파일은 동일한 시각 접두사를 사용합니다. 기존 보고서와 같은
경로가 존재하면 덮어쓰지 않습니다.

### Event Odds Snapshot

Event Odds 응답은 이전 배당률 레코드를 누적하여 제공하므로 호출마다 원문을 추가하지
않고, 같은 UTC 날짜의 이벤트별 최신 Snapshot을 유지합니다.

```text
data/raw/event-odds/2026-10-22/12345678.json
data/metadata/event-odds/2026-10-22/12345678.json
```

원문은 API 응답 바이트이고 `OddsSnapshotMetadata`에는 토큰을 제외한 요청 조건,
반환된 마켓 키, 마켓별 레코드 수, HTTP 및 파일 정보가 들어갑니다. 유효하지 않은
응답은 기존 Snapshot을 교체하지 않습니다.

현재 명령의 이벤트별 결과는 메모리에서 `captured`, `request_failed`,
`response_invalid`, `storage_failed`로 구분하여 CLI에 출력합니다. 실행 이력은 별도
파일로 남기지 않으며, 실패한 이벤트가 있어도 기존의 정상 Snapshot은 유지합니다.

### Upcoming 원문·메타데이터·Discovery

Upcoming 원문과 메타데이터는 사람이 호출 시점을 쉽게 찾을 수 있도록 KST 날짜
디렉터리와 KST 파일명을 사용합니다. 같은 리그를 1초 안에 연속 조회해도 원문이
충돌하지 않도록 파일명에는 마이크로초까지 넣고, `:` 대신 `-`를 사용합니다.

```text
data/raw/events-upcoming/2026-10-17/mlb_2026-10-17T01-55-15-999999_KST_capture.json
data/metadata/events-upcoming/2026-10-17/mlb_2026-10-17T01-55-15-999999_KST_capture.json
```

JSON 안에서 수집 순서를 판별하는 `captured_at`, `started_at`, `completed_at`은 UTC로
저장합니다. 각 경기의 BETS Unix 시작 시각은 두 시간대로 변환합니다.

```json
{
  "event_id": "12345678",
  "sport_id": "16",
  "sport_code": "baseball",
  "time_status": "0",
  "scheduled_at_utc": "2026-10-16T23:00:00Z",
  "scheduled_at_kst": "2026-10-17T08:00:00+09:00",
  "league": {"id": "225", "name": "MLB", "country_code": "us"},
  "home": {"id": "1", "name": "Home Team"},
  "away": {"id": "2", "name": "Away Team"},
  "source_capture_metadata_file_path": "data/metadata/events-upcoming/...",
  "result_index": 0
}
```

Discovery의 `target_date`는 KST 경기 날짜가 아니라 API에 전달한 UTC 날짜입니다.
각 리그 Discovery의 `events`는 `scheduled_at_utc`, `event_id` 순으로 정렬합니다.
각 항목은 원문을 복제하지 않고 CaptureMetadata 경로와 0부터 시작하는
`result_index`로 출처를 가리킵니다.

리그 Discovery는 해당 리그의 한 번의 조회 결과만 담습니다. 성공·일부 응답 이슈는
각각 `completed`·`partial`, 호출·HTTP·응답 분석 실패는 `failed`로 기록합니다.
실패한 시도도 파일로 남기므로 가장 최근 시도가 실패했다는 사실을 확인할 수 있습니다.

Run JSON은 `discover-upcoming` 명령 한 번의 실행 기록입니다. 실행 시각, 전체 상태,
조회 대상과 생성된 리그 Discovery 경로만 담으며 이벤트 목록은 중복 저장하지 않습니다.
따라서 일부 리그만 다시 조회해도 다른 리그의 과거 Discovery와 섞거나 덮어쓰지
않습니다.

Upcoming CaptureMetadata의 `returned_event_ids`는 응답 순서와 중복을 보존합니다.
다음 이슈는 계산 가능한 범위에서 메타데이터에 함께 기록합니다.

| 코드 | 의미 |
|---|---|
| `invalid_event_shape` | `results` 원소가 JSON 객체가 아닙니다. |
| `missing_event_id` | 이벤트 ID가 없거나 문자열이 아닙니다. |
| `duplicate_event_id` | 같은 이벤트 ID가 한 응답에 중복되어 있습니다. |
| `unexpected_sport_id` | 요청한 종목과 반환 이벤트의 종목이 다릅니다. |
| `unexpected_league_id` | 요청한 리그와 반환 이벤트의 리그가 다릅니다. |
| `invalid_scheduled_time` | Unix 시작 시각을 안전하게 변환할 수 없습니다. |
| `pagination_required` | 현재 응답에 전체 결과가 모두 포함되지 않았습니다. |

중복 ID, 예상 밖 종목·리그, 유효하지 않은 시작 시각의 이벤트는 원문과 이슈에는
남기지만 해당 리그 Discovery의 `events`에서는 제외합니다.

### 원문 응답

```text
data/raw/event-view/{captured_at의 UTC 날짜}/{captured_at}_capture.json
```

예시:

```text
data/raw/event-view/2026-09-15/20260915T003206645274Z_capture.json
```

API에서 받은 응답 바이트를 변형하지 않고 그대로 저장합니다. 요청한 이벤트 ID나 실제 반환된 이벤트 ID는 파일명이 아니라 CaptureMetadata에서 확인합니다.

### 호출 메타데이터

```text
data/metadata/event-view/{captured_at의 UTC 날짜}/{원문과 같은 파일명}
```

예시:

```json
{
  "schema_version": 1,
  "response_analysis_status": "completed",
  "captured_at": "2026-09-15T00:32:06.645274Z",
  "provider": "betsapi",
  "endpoint": "/v1/event/view",
  "http_method": "GET",
  "requested_event_ids": ["12322442", "12322443"],
  "returned_event_ids": ["12322442", "12322499"],
  "response_issues": [
    {
      "code": "missing_requested_event",
      "event_id": "12322443",
      "result_indices": []
    },
    {
      "code": "unexpected_event_id",
      "event_id": "12322499",
      "result_indices": [1]
    }
  ],
  "http_status_code": 200,
  "elapsed_ms": 182.47,
  "response_size_bytes": 15324,
  "content_type": "application/json",
  "raw_file_path": "data/raw/event-view/2026-09-15/20260915T003206645274Z_capture.json"
}
```

### EventObservation

```text
data/observations/event-view/{event_id}/{CaptureMetadata와 같은 파일명}
```

예시:

```json
{
  "event_id": "12322442",
  "capture_metadata_file_path": "data/metadata/event-view/2026-09-15/20260915T003206645274Z_capture.json",
  "result_index": 0
}
```

`result_index`는 Capture 원문의 `results` 배열에서 해당 이벤트가 위치한 0부터 시작하는 인덱스입니다. 구조 비교 시 EventObservation을 통해 CaptureMetadata와 원문을 따라가 해당 이벤트 객체만 추출합니다.

### 구조 변화 기록

```text
data/changes/event-view/{event_id}/{current_captured_at의 UTC 날짜}/{현재 원문과 같은 파일명}
```

예시:

```json
{
  "detected_at": "2026-09-15T00:32:17.100000Z",
  "event_id": "12322442",
  "previous_captured_at": "2026-09-15T00:32:06.645274Z",
  "current_captured_at": "2026-09-15T00:32:17.088806Z",
  "previous_raw_file_path": "data/raw/event-view/2026-09-15/20260915T003206645274Z_capture.json",
  "current_raw_file_path": "data/raw/event-view/2026-09-15/20260915T003217088806Z_capture.json",
  "added_paths": ["$.scores"],
  "removed_paths": ["$.status"],
  "type_changes": [
    {
      "path": "$.time",
      "previous_types": ["string"],
      "current_types": ["integer"]
    }
  ]
}
```

변화 기록은 이벤트별 디렉터리 아래에서 현재 원문과 같은 파일명을 사용합니다. 따라서 하나의 Capture에 포함된 여러 이벤트가 동시에 변해도 서로 다른 경로에 저장됩니다. 같은 경로의 변화 기록이 이미 존재하면 기존 파일을 덮어쓰지 않습니다.

## 구조 비교 기준

구조 비교는 Capture 전체가 아니라 EventObservation이 가리키는 이벤트 객체 두 개를 대상으로 합니다. 비교 대상 이벤트 객체의 루트는 `$`, 객체의 키는 `.key`, 배열의 원소는 `[]`로 표현합니다. 예를 들어 이벤트 객체의 `scores` 필드는 `$.scores`입니다.

다음 항목을 구조 변화로 판단합니다.

- 이전 응답에는 없고 현재 응답에 새로 나타난 경로
- 이전 응답에는 있었지만 현재 응답에서 보이지 않는 경로
- 두 응답에 모두 존재하지만 자료형 집합이 달라진 경로

자료형은 `null`, `boolean`, `object`, `array`, `string`, `integer`, `number` 등으로 기록합니다. 하나의 배열에 서로 다른 자료형의 원소가 있으면 같은 경로에 여러 자료형이 함께 기록될 수 있습니다.

다음 항목은 비교하지 않습니다.

- 같은 경로에 있는 실제 값의 변화
- 객체 키나 배열 원소의 순서
- 배열 원소 개수 자체의 변화

경로와 자료형 목록은 변화 기록 결과가 실행마다 일정하도록 정렬하여 저장합니다.

## 시각의 의미와 시간대 정책

- `captured_at`: API 응답을 받은 뒤 원문을 수집한 시각
- `previous_captured_at`: 비교 대상인 직전 응답의 수집 시각
- `current_captured_at`: 비교 기준인 현재 응답의 수집 시각
- `detected_at`: 두 응답의 구조 비교를 완료하고 변화를 기록한 시각

시각은 UTC 기준의 시간대 정보가 포함된 값으로 저장합니다. 파일명의 마지막 `Z`도 UTC를 뜻합니다.

UTC를 기준으로 사용하면 실행 환경의 지역 설정과 무관하게 수집 순서를 비교할 수 있고, 동일한 순간을 하나의 값으로 표현할 수 있습니다. 한국 사용자에게 보여줄 때는 저장된 UTC 시각을 KST(`Asia/Seoul`, UTC+9)로 변환하여 표시하는 방식을 권장합니다.

구조 변화 파일의 날짜와 파일명은 `detected_at`이 아니라 `current_captured_at`을 기준으로 합니다. 나중에 같은 현재 응답을 다시 비교하더라도 동일한 저장 경로를 가리키게 하기 위해서입니다.
