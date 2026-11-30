# 개발 워크플로

OpenSpec을 기반으로 명세 및 변경 사항을 관리하고, Matt Pocock Skills를 활용하여 요구사항 검토, 설계, 구현 및 코드 품질을 개선한다.

## 1. 기본 워크플로

| 순서 | Skill | 목적 | 필수 여부 |
|---|---|---|---|
| 1 | `openspec-explore` | 아이디어 발굴 및 대안 탐색 | 선택 |
| 2 | `grill-me` 또는 `grill-with-docs` | 요구사항 및 설계 심층 검토 | 선택 |
| 3 | `openspec-propose` | 변경 명세 및 작업 계획 작성 | 필수 |
| 4 | `openspec-apply-change` | TDD 기반 구현 | 필수 |
| 5 | `code-review` | 코드 품질 및 설계 검토 | 권장 |
| 6 | `openspec-verify-change` | 명세와 구현의 일치 여부 검증 | 권장 |
| 7 | `openspec-archive-change` | 정식 명세 반영 및 변경 완료 | 필수 |

Apply 단계에서는 `openspec/config.yaml`의 지침에 따라 `tdd` Skill을 사용한다.

## 2. 상황별 Skill 선택

| 상황 | Skill |
|---|---|
| 신규 기능 아이디어 회의 | `openspec-explore` |
| 요구사항의 모호함 및 숨은 가정 검증 | `grill-me` |
| 도메인 용어 및 설계 결정 관리 | `grill-with-docs` |
| 인터페이스 및 모듈 설계 | `codebase-design` |
| 원인이 불명확한 버그 진단 | `diagnosing-bugs` |
| 기존 코드 아키텍처 개선 | `improve-codebase-architecture` |
| 기존 변경의 요구사항 및 설계 수정 | `openspec-update-change` |
| 개발 프로세스 및 에이전트 환경 회고 | `retro` |

## 3. 구현 이후 개선점 발견 시

- 기존 요구사항의 구현 결함: 현재 Change에서 수정한다.
- 기존 요구사항 또는 설계 변경: `openspec-update-change` → `openspec-apply-change`
- 독립적인 신규 요구사항: 별도의 Change로 진행한다.

수정 이후 필요한 코드 리뷰와 검증을 다시 수행한다.

## 4. 운영 원칙

- 모든 Skill을 기계적으로 실행하지 않는다.
- 변경의 복잡도와 위험도에 따라 필요한 Skill을 선택한다.
- 명세 및 작업 상태는 OpenSpec에서 관리한다.
- 각 Skill의 세부 방법론은 해당 Skill의 `SKILL.md`를 따른다.
- 반복적으로 적용할 OpenSpec 실행 지침은 `openspec/config.yaml`에서 관리한다.

## 5. 참고 자료

- [OpenSpec 공식 문서](https://openspec.dev/docs/quickstart)
- [Matt Pocock Skills](https://github.com/mattpocock/skills)