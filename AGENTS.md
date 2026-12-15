# ScoreNow API Observer 작업 안내

BETS API 응답을 반복 수집해 JSON 구조 변화를 관찰하는 Python CLI다.
Event View가 주 관찰 대상이며, Upcoming은 예정 경기 탐색에, Event Odds는 배당 수집에 사용한다.

## 필수 규칙

- 실제 유료 API 호출은 사용자가 명시적으로 요청한 경우에만 수행한다. systemd 서비스·타이머의 시작과 활성화에는 사용자의 명시적 승인을 받는다.
- 모든 BETS API 호출은 HTTP 요청 전에 공통 요청 시작 기록을 저장한다. 시작 기록 저장에 성공한 뒤에만 요청을 보낸다.
- API 토큰을 Git, 메타데이터, 변화 기록, 로그에 남기지 않는다. API 원문은 받은 그대로 저장한다.
- 사용자가 만든 기존 데이터 파일과 작업 범위 밖의 변경을 보존한다.
- `compare`는 조회 전용이다. 반복 수집은 구조 변화가 있을 때만 변화 기록을 저장한다. 다른 중단 조건이 없으면 변화 기록 저장에 실패해도 `watch`를 계속한다.

## 작업 시작

- 관련 파일 구조, 주요 구현, `git status`, `git diff`를 먼저 확인한다.
- 작업 브랜치가 정해졌으면 첫 파일 수정 전에 `git rev-parse --show-toplevel`과 `git branch --show-current`로 worktree의 절대 경로와 브랜치를 확인한다. 다른 위치에서 시작했다면 `git worktree list --porcelain`으로 작업 브랜치가 체크아웃된 worktree를 찾는다. OpenSpec 명령, 파일 수정, 검증은 확인한 경로에서 실행한다.
- 현재 동작의 근거는 코드와 테스트에서 찾는다. 진행 중인 변경이 수정하는 요구사항에는 해당 변경 명세를, 그 밖의 요구사항에는 [현행 OpenSpec 명세](openspec/specs/)를 적용한다. 문서나 명세와 실제 동작이 다르면 차이를 보고한다.
- 사용자와 한국어로 논의한다.

## 작업별로 읽을 문서

- **Python 요구 버전·의존성·CLI 진입점·개발 도구 설정**을 확인할 때 [pyproject.toml](pyproject.toml)을 읽는다.
- **수집·저장·비교·조회 흐름**을 이해하거나 수정할 때 [코드 지도](ARCHITECTURE.md#2-code-map)와 [유지할 동작](ARCHITECTURE.md#4-architectural-invariants)을 읽는다.
- **CLI 사용법·저장 형식**을 확인할 때 [명령어](README.md#명령어)와 [저장 구조](README.md#저장-구조)를 읽는다. **수집·변화 감지 시각**을 다룰 때 [시간대 정책](README.md#시각의-의미와-시간대-정책)을 읽는다.
- **기능 설계·OpenSpec 변경**을 진행할 때 [개발 워크플로](docs/development-workflow.md), [개발 원칙](docs/engineering-principles.md), [OpenSpec 실행 지침](openspec/config.yaml)을 읽는다.
- **코드 수정 전과 변경 후 검증**에는 [개발 검사와 테스트 규칙](docs/development-workflow.md#개발-검사)을 따른다. **CLI 메시지**를 수정할 때 [출력 규칙](docs/development-workflow.md#cli-출력-규칙)을 읽는다.
- **리뷰·변경 설명**을 작성할 때 [검토 및 설명 규칙](docs/development-workflow.md#검토와-변경-설명)을 읽는다.
- **BETS API 자격 증명**을 설정할 때 [로컬 환경변수](README.md#3-환경변수-설정) 또는 [Oracle VM API 설정](deploy/systemd/README.md#api-설정-파일)을 읽는다.
- **Oracle VM 배포·장애 대응**을 할 때 [systemd 운영 문서](deploy/systemd/README.md)를 읽는다.
