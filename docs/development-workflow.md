# 개발 워크플로

OpenSpec을 기반으로 명세 및 변경 사항을 관리하고, Matt Pocock Skills를 활용하여 요구사항 검토, 설계, 구현 및 코드 품질을 개선한다.

## 1. 기본 워크플로

아래 순서와 필수 단계는 OpenSpec으로 관리하는 변경에 적용한다. 독립적인 문구 수정이나 동작에 영향이 없는 설정 정리는 작업 범위에 맞게 검토하고 확인한다. 이미 OpenSpec 변경에 포함된 작업은 해당 변경의 절차를 따른다.

| 순서 | Skill | 목적 | 필수 여부 |
|---|---|---|---|
| 1 | `understand-system` | 현재 시스템의 동작과 예외 처리 확인 | 현재 동작이 불명확할 때만 |
| 2 | `openspec-explore` | 문제, 변경 방향, 대안 탐색 | 방향이 정해지지 않았을 때 |
| 3 | [github-start-issue](../.agents/skills/github-start-issue/SKILL.md) | 합의한 요구사항과 완료 기준으로 이슈를 생성하거나 재사용하고, 연결된 작업 브랜치를 준비한다 | GitHub 이슈로 진행할 때 |
| 4 | `openspec-propose` | 제안서, 변경 명세, 설계 문서, 작업 계획 작성 | 필수 |
| 5 | `review-design` | 제안된 설계를 실제 코드와 대조하고 구현 전 문제와 결정 확인 | 주요 변경에서 실행 |
| 6 | `openspec-apply-change` | TDD 기반 구현 | 필수 |
| 7 | [github-draft-pr](../.agents/skills/github-draft-pr/SKILL.md) | 구현과 로컬 검증 후 변경을 커밋·push하고 draft PR 생성 또는 갱신 | GitHub PR로 제출할 때 |
| 8 | `code-review` 또는 [github-review-pr](../.agents/skills/github-review-pr/SKILL.md) | 로컬 변경은 `code-review`로, 제출한 PR은 새 채팅에서 `github-review-pr`로 구현 품질과 명세 충족 여부 검토 | 권장 |
| 9 | `explain-changes` | 리뷰를 마친 구현의 변경 전후 동작과 검증 근거 설명 | 주요 변경에서 필요할 때만 |
| 10 | `openspec-archive-change` | 정식 명세 반영 및 변경 완료 | 필수 |
| 11 | [github-draft-pr](../.agents/skills/github-draft-pr/SKILL.md) | 보관 결과를 커밋·push하고 기존 PR의 최신 diff 확인 | 기존 PR이 있을 때 |

기존 이슈가 있거나 요구사항과 완료 기준에 이미 합의했다면 3단계에서 작업 브랜치를 준비한 뒤 4단계를 진행한다. 새 이슈의 완료 기준을 OpenSpec에서 구체화해야 한다면 변경 방향에 합의한 뒤 4단계를 먼저 진행한다. 완료 기준이 정리되면 3단계에서 이슈와 작업 브랜치를 연결하고 같은 OpenSpec 변경을 이어간다.

제안서·명세·설계 문서를 작성한 뒤 주요 변경의 설계를 Apply 전에 `$review-design <change-id>`로 검토한다. 새 모듈의 도입, 기존 모듈의 책임 변경이나 재배치, 데이터·상태, 외부 연동, 공통 정책, 인증·권한 또는 호환성에 영향을 주는 변경을 검토한다. 작고 명확한 변경은 검토 범위를 줄이거나 검토를 생략할 수 있다. 설계나 관련 근거가 의미 있게 바뀌면 영향받은 판단을 다시 검토한다. 결과는 해당 변경의 `review/<review-id>/`에 저장한다.

Apply는 [OpenSpec 실행 지침](../openspec/config.yaml)에 따라 필요한 설계 리뷰를 확인한 뒤, 기능을 추가하거나 동작을 변경할 때 `tdd` 스킬을 사용한다. 리뷰 수행 여부는 OpenSpec CLI의 실행 가능 상태와 별개다.

새 작업 환경에서 `tdd` 등 Matt Pocock 스킬이 보이지 않으면 [Matt Pocock Skills 설치 안내](https://github.com/mattpocock/skills#installation-30-second-setup)에 따라 사용하는 에이전트에 설치한다. 프로젝트에 설치한 Matt Pocock 스킬은 `.agents/skills/`에 로컬로 유지한다.

### 코드 리뷰와 검증

PR을 독립적으로 검토하려면 이 저장소에서 새 채팅을 열고 `github-draft-pr`이 반환한 리뷰 명령 한 줄을 입력한다. PR #2를 검토하는 예시는 다음과 같다.

```text
$github-review-pr https://github.com/zoolake/ScoreNow-api-observer/pull/2
```

리뷰어는 URL에서 연결 이슈와 PR의 base/head SHA를 확인하고, 해당 diff를 이슈 완료 기준과 관련 OpenSpec에 대조한다. 발견 사항, 검토한 head SHA와 미검증 항목은 새 채팅에 보고한다. 수정이 필요하면 작업 브랜치에서 수정·재검증한 뒤 `github-draft-pr`로 같은 PR을 갱신하고 최신 커밋을 다시 검토한다.

- 커밋된 변경이 있으면 `code-review`에 구현 시작 전 커밋과 해당 OpenSpec 변경 명세 경로를 전달한다. 스테이징된 변경, 스테이징하지 않은 변경, Git 미추적 새 파일이 검토 범위에 포함되면 함께 확인한다. 커밋 간 변경 내역이 비어 있으면 이 범위를 직접 읽고 코드 품질과 명세 충족 여부를 검토한다.
- 진행 중인 변경이 수정하는 요구사항은 해당 변경 명세를, 그 밖의 요구사항은 [현행 명세](../openspec/specs/)를 기준으로 검증한다. 명세 누락의 영향이 큰 변경에서 `openspec-verify-change`를 사용할 수 있으면 별도 검증한다. 스킬을 사용할 수 없으면 관련 요구사항과 시나리오를 구현 및 테스트 근거에 직접 대조하고, 검증 결과와 남은 항목을 기록한다.

### 변경 브리핑과 보관

`explain-changes`는 수집·저장 흐름, 상태 전이, 장애 복구, 기존 데이터 호환성 등이 달라지고 개발자가 변경 전후 동작과 검증 근거를 별도로 검토해야 할 때만 사용한다. 코드 리뷰와 리뷰에서 나온 수정·재검증을 마친 뒤 브리핑을 만든다. 문서나 설정 문구 수정처럼 리뷰와 테스트 결과로 설명이 충분한 변경은 브리핑을 생략하고 기존 보관 절차를 따른다.

브리핑이 필요한 변경을 보관할 때는 변경 ID와 최종 구현 기준이 일치하고 최신 검증 결과를 반영한 브리핑을 재사용한다. 적합한 브리핑이 없으면 코드 리뷰와 재검증을 마친 뒤 생성하거나 갱신한다. 보관 확인 시 브리핑 경로와 남은 미검증 항목을 개발자에게 보여준다. 코드 리뷰나 재검증이 남아 있으면 해당 항목을 알린다.

기존 PR이 있으면 보관 후 같은 작업 브랜치에서 `github-draft-pr`을 다시 호출한다. 현행 명세 반영과 변경 디렉터리의 아카이브 이동을 함께 커밋·push하고, 같은 PR의 최신 diff에 두 결과가 들어 있는지 확인한다.

## 2. 상황별 Skill 선택

| 상황 | Skill |
|---|---|
| 현재 시스템의 동작이 불명확함 | `understand-system` |
| 신규 기능 아이디어 회의 | `openspec-explore` |
| 요구사항의 모호함 및 숨은 가정 검증 | `grill-me` |
| 도메인 용어 및 설계 결정 관리 | `grill-with-docs` |
| 인터페이스 및 모듈 설계 | `codebase-design` |
| 원인이 불명확한 버그 진단 | `diagnosing-bugs` |
| 기존 코드 아키텍처 개선 | `improve-codebase-architecture` |
| 이미 작성된 기술 설계의 구현 전 검증 | `review-design` |
| 기존 변경의 요구사항 및 설계 수정 | `openspec-update-change` |
| 주요 변경에서 명세와 구현의 일치 여부를 별도로 검증해야 함 | `openspec-verify-change` |
| 주요 변경의 코드 리뷰 후 별도 브리핑이 필요함 | `explain-changes` |
| 개발 프로세스 및 에이전트 환경 회고 | `retro` |

## 3. 구현 이후 개선점 발견 시

- 기존 요구사항의 구현 결함: 현재 Change에서 수정한다.
- 기존 요구사항 또는 설계 변경: `openspec-update-change` → 필요한 범위의 `review-design` → `openspec-apply-change`
- 독립적인 신규 요구사항: 별도의 Change로 진행한다.

수정 이후 필요한 코드 리뷰와 검증을 다시 수행한다.

## 4. 운영 원칙

- 모든 Skill을 기계적으로 실행하지 않는다.
- 변경의 복잡도와 위험도에 따라 필요한 Skill을 선택한다.
- 명세 및 작업 상태는 OpenSpec에서 관리한다.
- 각 Skill의 세부 방법론은 해당 Skill의 `SKILL.md`를 따른다.
- 반복적으로 적용할 OpenSpec 실행 지침은 `openspec/config.yaml`에서 관리한다.

## 5. 구현·검토 규칙

### 개발 검사

코드를 수정하기 전에 `make check`로 Ruff 검사·포맷, Pyright, Import Linter, pytest 결과를 확인하고 짧게 요약한다. 수정 후에는 변경 범위와 위험에 맞는 검사를 실행해 결과를 알린다. 개별 실행 대상은 `make lint`, `make format-check`, `make typecheck`, `make import-check`, `make test`다.

GitHub Actions의 `python-checks`도 `.python-version`과 `uv.lock`으로 환경을 준비한 뒤 `make check`를 실행한다.

`uv` 캐시 권한 문제로 실행이 막히면 해당 도구를 `.venv/bin`에서 직접 실행하고 그 사실을 알린다. Pyright의 대체 명령은 `.venv/bin/pyright --pythonversion 3.14`다. `respx` 기반 HTTP 테스트는 사용자가 다시 요청하기 전까지 추가하지 않는다.

### CLI 출력 규칙

- 사용자용 로그는 짧고 자연스러운 한국어로 작성하고 `경기`, `수집 간격`, `새 후보`처럼 사용자가 바로 이해할 수 있는 표현을 쓴다.
- 명령 시작 설정이나 결과처럼 여러 항목을 안내할 때는 제목 아래 들여쓴 글머리표로 표시한다.
- 이모지는 로그 종류를 구분할 때만 사용한다. 기본 표기는 `🤖` 명령 시작, `🔎` 탐색 결과, `ℹ️` 안내, `⏱️` 시간 정책, `➕` 대상 추가, `💾` 저장, `⚠️` 경고, `❌` 실패, `⛔` 사용자 중단 안내다.
- 설정값은 CLI 옵션과 동일한 단위로 표시한다. 사용자가 요청한 경우에만 초를 분으로 바꾼 값도 함께 표시한다.

### 검토와 변경 설명

- 리뷰를 요청받으면 문제와 근거부터 설명한다. 구현을 함께 요청받은 경우 그 범위에서만 코드를 수정한다.
- 결론을 먼저 말하고 근거를 제시한다. 기술 용어는 쉬운 설명 뒤에 괄호로 적고, 코드의 클래스명이나 함수명이 시스템에서 어떤 역할을 하는지 설명한다.
- 변경할 동작은 현재 동작과 비교한다. 복잡한 흐름은 Mermaid로, 예외 상황과 정책값은 표로 정리한다.
- 확인된 사실, 추론, 제안 사항을 구분한다. 설계 대안별 장단점과 사용자가 결정할 사항을 명시한다.

## 6. 참고 자료

- [OpenSpec 공식 문서](https://openspec.dev/docs/quickstart)
- [Matt Pocock Skills](https://github.com/mattpocock/skills)
