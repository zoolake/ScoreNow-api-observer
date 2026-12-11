---
name: github-review-pr
description: 새 채팅에서 GitHub PR URL 하나로 코드 변경과 연결 이슈의 요구사항을 독립적으로 검토하고 채팅에 리뷰 결과를 보고할 때 사용한다.
---

# PR URL로 독립 리뷰

입력은 `$github-review-pr <PR URL>`이다. 이전 채팅이나 구현자의 인수인계 없이 다음 순서로 근거를 수집한다.

1. URL이 가리키는 저장소와 PR에서 base/head의 저장소, ref, **커밋 SHA**, 본문, 연결 이슈와 검사 상태를 조회한다. 예를 들어 `gh pr view <URL> --json url,title,body,baseRefName,baseRefOid,headRefName,headRefOid,headRepositoryOwner,closingIssuesReferences,statusCheckRollup`을 사용한다. 본문에 일반 링크로 적은 부분 구현 이슈도 읽는다.
2. 확보한 SHA로 `git diff <base-SHA>...<head-SHA>`를 확인하고 해당 head의 호출부와 테스트까지 읽는다. 현재 체크아웃이 다른 브랜치이거나 미커밋 변경이 있어도 리뷰 대상으로 섞지 않는다. 로컬에 객체가 없으면 URL의 저장소에서 PR ref와 base를 가져와 SHA를 대조하거나 GitHub에서 해당 커밋의 파일과 diff를 읽는다. API diff가 잘렸으면 원본 커밋에서 보완한다.
3. 두 관점으로 검토한다. **구현과 저장소 규칙**에서는 실제 실행 경로의 오류, 회귀, 실패 처리와 테스트 공백을 찾는다. **요구사항**에서는 이슈 완료 기준과 관련 OpenSpec(보관된 변경 포함)을 코드에 대조한다. PR 설명의 주장은 테스트, 코드 또는 해당 커밋의 검사 결과로 확인한다. 요구사항 자료가 없거나 검사 결과를 조회할 수 없어도 가능한 코드 리뷰를 수행하고 확인 범위를 밝힌다.
4. 발견 사항부터 영향이 큰 순서로 한국어로 보고한다. 각 항목에 검토한 파일·줄, 문제가 발생하는 조건과 실제 영향을 적는다. 끝에 PR URL, 검토한 head SHA, 수행한 검증과 미검증 항목을 남긴다. 발견 사항이 없으면 그렇게 밝힌다. 보고 전 원격 head가 달라졌다면 새 커밋까지 확인하거나 보고서가 적용되는 SHA를 명시한다.

기본 결과물은 채팅의 리뷰 보고서다. GitHub 댓글·승인·변경 요청 게시와 코드 수정은 사용자가 별도로 요청한 경우에만 수행한다.
