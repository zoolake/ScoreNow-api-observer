# /// script
# requires-python = ">=3.11"
# dependencies = ["Jinja2>=3.1.6,<4", "jsonschema>=4.23,<5"]
# ///
"""Validate design reviews, capture their input versions, and render offline HTML."""

import argparse
import hashlib
import json
import subprocess
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import wrap
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateError
from jsonschema import Draft202012Validator

SKILL = Path(__file__).resolve().parents[1]
STANDARD_DOCS = {"proposal.md", "design.md", "tasks.md"}
AREAS = {
    "requirements": "요구사항 적합성",
    "architecture": "아키텍처와 모듈 책임",
    "complexity": "복잡성과 추상화",
    "configuration": "설정과 정책",
    "reliability": "실패 처리와 신뢰성",
    "data_integrity": "데이터 정합성과 상태",
    "security_operability": "보안과 운영성",
    "testability": "테스트 가능성",
    "compatibility": "호환성과 마이그레이션",
}
SEVERITIES = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_digest(data: dict[str, Any]) -> str:
    return digest(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def checked_path(root: Path, name: str) -> Path:
    relative = Path(name)
    forbidden = {".git", ".env", ".env.local"}
    if (
        relative.is_absolute()
        or relative.as_posix() != name
        or not relative.parts
        or ".." in relative.parts
        or "\\" in name
        or any(part in forbidden or part.startswith(".env.") for part in relative.parts)
    ):
        raise ValueError(f"스냅샷에 사용할 수 없는 상대 경로입니다. {name}")
    candidate = root / relative
    if candidate.resolve() != candidate:
        raise ValueError(f"스냅샷 경로에 심볼릭 링크를 사용할 수 없습니다. {name}")
    return candidate


def file_manifest(root: Path, names: Iterable[str]) -> dict[str, str | None]:
    files = {}
    for name in sorted(set(names)):
        path = checked_path(root, name)
        if path.exists() and not path.is_file():
            raise ValueError(f"스냅샷 입력은 일반 파일이어야 합니다. {name}")
        files[name] = digest(path.read_bytes()) if path.is_file() else None
    return files


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    ).stdout


def capture_snapshot(
    repo: Path,
    change: Path,
    paths: Iterable[str],
    extra_artifacts: Iterable[str],
) -> dict[str, Any]:
    repo = Path(
        git(repo.resolve(strict=True), "rev-parse", "--show-toplevel").decode().strip()
    )
    change = change.resolve(strict=True)
    if not change.is_dir():
        raise ValueError("변경 디렉터리를 지정하세요.")
    commit = git(repo, "rev-parse", "--verify", "HEAD").decode().strip()

    specs = checked_path(change, "specs")
    documents = STANDARD_DOCS | set(extra_artifacts)
    documents.update(
        path.relative_to(change).as_posix() for path in specs.glob("**/*.md")
    )
    design_files = file_manifest(change, documents)

    files = file_manifest(repo, paths)
    status = (
        git(
            repo,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--no-renames",
            "--",
            *files,
        )
        if files
        else b""
    )
    return {
        "kind": "project",
        "analyzed_at": datetime.now(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z"),
        "commit": commit,
        "working_tree": {
            "dirty": bool(status),
            "sha256": manifest_digest({"status_sha256": digest(status), "files": files})
            if status
            else None,
            "files": files,
        },
        "design_inputs": {
            "sha256": manifest_digest(design_files),
            "files": design_files,
        },
    }


def unique_properties(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 필드가 중복됩니다. {key}")
        result[key] = value
    return result


def json_pointer(parts: Iterable[Any]) -> str:
    escaped = [str(part).replace("~", "~0").replace("/", "~1") for part in parts]
    return "/" + "/".join(escaped) if escaped else "/"


def index(
    items: list[dict[str, Any]], key: str, label: str
) -> dict[str, dict[str, Any]]:
    by_key = {item[key]: item for item in items}
    if len(by_key) != len(items):
        raise ValueError(f"{label}의 {key} 값은 고유해야 합니다.")
    return by_key


def require_refs(ids: Iterable[str], available: dict[str, Any], label: str) -> None:
    missing = set(ids) - available.keys()
    if missing:
        raise ValueError(
            f"{label}에서 찾을 수 없는 ID가 있습니다. {', '.join(sorted(missing))}"
        )


def check_diagram(diagram: dict[str, Any]) -> None:
    nodes = index(diagram["nodes"], "id", diagram["title"])
    coordinates = {(node["row"], node["column"]) for node in nodes.values()}
    if len(coordinates) != len(nodes):
        raise ValueError(f"같은 위치에 둘 이상의 노드가 있습니다. {diagram['title']}")
    for edge in diagram["edges"]:
        require_refs((edge["from"], edge["to"]), nodes, diagram["title"])
        if edge["from"] == edge["to"]:
            raise ValueError(
                f"반복 흐름에는 별도 노드를 사용하세요. {diagram['title']}"
            )


def check_history(
    report_id: str,
    history: dict[str, Any],
    current: dict[str, Any],
    evidence: dict[str, Any],
) -> None:
    if history["previous_review_id"] == report_id:
        raise ValueError("재검토에는 이전 리포트의 ID가 필요합니다.")
    previous_ids = []
    current_ids = []
    for item in history["items"]:
        status = item["status"]
        previous_id = item["previous_finding_id"]
        current_id = item["finding_id"]
        if (previous_id is None) != (status == "new"):
            raise ValueError("재검토 상태와 이전 발견 사항 ID가 일치하지 않습니다.")
        continuing = status in {"new", "partially_resolved", "unresolved"}
        if (current_id is not None) != continuing:
            raise ValueError("재검토 상태와 현재 발견 사항 ID가 일치하지 않습니다.")
        if previous_id is not None:
            previous_ids.append(previous_id)
        if current_id is not None:
            current_ids.append(current_id)
        require_refs(
            item["evidence_ids"], evidence, f"재검토 {previous_id or current_id}"
        )
        if status == "risk_accepted" and not any(
            evidence[item_id]["kind"] == "user_decision"
            for item_id in item["evidence_ids"]
        ):
            raise ValueError("위험 수용에는 사용자의 명시적 결정 근거가 필요합니다.")
    if sorted(previous_ids) != sorted(history["previous_finding_ids"]):
        raise ValueError("이전 발견 사항은 재검토 이력에 한 번씩 들어가야 합니다.")
    if sorted(current_ids) != sorted(current):
        raise ValueError("현재 발견 사항은 재검토 이력에 한 번씩 들어가야 합니다.")


def validate_report(path: Path) -> dict[str, Any]:
    if path.suffix.lower() != ".json":
        raise ValueError("입력 파일은 JSON이어야 합니다.")
    schema = json.loads(
        (SKILL / "references/design-review-schema.json").read_text(encoding="utf-8")
    )
    Draft202012Validator.check_schema(schema)
    report = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=unique_properties
    )
    errors = list(Draft202012Validator(schema).iter_errors(report))
    if errors:
        messages = [
            f"{json_pointer(error.absolute_path)}: {error.message}" for error in errors
        ]
        raise ValueError("JSON Schema 검증 실패\n" + "\n".join(sorted(messages)))

    snapshot = report["snapshot"]
    datetime.fromisoformat(snapshot["analyzed_at"])
    design_inputs = snapshot["design_inputs"]
    if design_inputs["sha256"] != manifest_digest(design_inputs["files"]):
        raise ValueError("설계 문서 목록과 SHA-256이 일치하지 않습니다.")
    if (
        snapshot["kind"] == "project"
        and not STANDARD_DOCS <= design_inputs["files"].keys()
    ):
        raise ValueError("현행 프로젝트는 기본 산출물의 존재 여부를 기록해야 합니다.")

    evidence = index(report["evidence"], "id", "근거")
    findings = index(report["findings"], "id", "발견 사항")
    decisions = index(report["decisions"], "id", "결정")
    matrix = index(report["review_matrix"], "area", "검토 매트릭스")
    index(report["alternatives"], "id", "대안 비교")
    if set(matrix) != set(AREAS):
        raise ValueError("검토 매트릭스에 9개 영역이 각각 필요합니다.")

    require_refs(report["design"]["evidence_ids"], evidence, "설계 개요")
    for area, row in matrix.items():
        require_refs(row["evidence_ids"], evidence, area)
        expected = {
            item_id for item_id, finding in findings.items() if finding["area"] == area
        }
        if set(row["finding_ids"]) != expected:
            raise ValueError(
                f"검토 매트릭스와 발견 사항의 영역이 일치하지 않습니다. {area}"
            )

    for item_id, item in findings.items():
        require_refs(item["evidence_ids"], evidence, item_id)
        expected = {
            key
            for key, decision in decisions.items()
            if item_id in decision["finding_ids"]
        }
        if set(item["decision_ids"]) != expected:
            raise ValueError(
                f"발견 사항과 사용자 결정의 연결이 일치하지 않습니다. {item_id}"
            )
    for item_id, decision in decisions.items():
        require_refs(decision["finding_ids"], findings, item_id)
        options = index(decision["options"], "id", item_id)
        require_refs([decision["recommended_option_id"]], options, item_id)
    for item in report["alternatives"]:
        require_refs(item["finding_ids"], findings, item["id"])
    for item in report["verification"]["plan"]:
        require_refs(item["finding_ids"], findings, item["scenario"])
        require_refs(item["evidence_ids"], evidence, item["scenario"])
    for entry in [
        report["design"]["as_is"],
        report["design"]["to_be"],
        *findings.values(),
    ]:
        if "diagram" in entry:
            check_diagram(entry["diagram"])
    if "re_review" in report:
        check_history(report["review_id"], report["re_review"], findings, evidence)

    can_start = (
        not decisions
        and not any(item["blocks_implementation"] for item in findings.values())
        and not any(row["result"] == "unmet" for row in matrix.values())
    )
    if report["overview"]["verdict"] == "ready" and not can_start:
        raise ValueError(
            "미충족 영역, 구현 차단 사항 또는 사용자 결정이 남아 있어 진행 가능으로 표시할 수 없습니다."
        )
    return report


def graph_layout(diagram: dict[str, Any]) -> dict[str, Any]:
    box_width, box_height = 172, 80
    x_spacing, y_spacing = 276, 148
    margin = 16
    nodes = {
        node["id"]: {
            **node,
            "x": margin + node["column"] * x_spacing,
            "y": margin + node["row"] * y_spacing,
            "lines": wrap(node["label"], width=12),
        }
        for node in diagram["nodes"]
    }
    edges = []
    for edge in diagram["edges"]:
        start, end = nodes[edge["from"]], nodes[edge["to"]]
        x1, y1 = start["x"] + box_width / 2, start["y"] + box_height / 2
        x2, y2 = end["x"] + box_width / 2, end["y"] + box_height / 2
        if y1 != y2:
            direction = 1 if y2 > y1 else -1
            y1 += direction * box_height / 2
            y2 -= direction * box_height / 2
        else:
            direction = 1 if x2 > x1 else -1
            x1 += direction * box_width / 2
            x2 -= direction * box_width / 2
        edges.append(
            {
                **edge,
                "points": (x1, y1, x2, y2),
                "start_label": start["label"],
                "end_label": end["label"],
            }
        )
    return {
        **diagram,
        "nodes": list(nodes.values()),
        "edges": edges,
        "box_width": box_width,
        "box_height": box_height,
        "width": max(node["x"] for node in nodes.values()) + box_width + margin,
        "height": max(node["y"] for node in nodes.values()) + box_height + margin,
    }


def render(report: dict[str, Any]) -> str:
    findings = report["findings"]
    stats = {
        key: sum(item["severity"] == key for item in findings) for key in SEVERITIES
    }
    stats.update(
        blockers=sum(item["blocks_implementation"] for item in findings),
        decisions=len(report["decisions"]),
    )
    environment = Environment(
        loader=FileSystemLoader(SKILL / "assets"),
        autoescape=True,
        undefined=StrictUndefined,
    )
    template = environment.get_template("design-review-template.html")
    return template.render(
        report=report,
        areas=AREAS,
        severities=SEVERITIES,
        stats=stats,
        evidence_lookup=index(report["evidence"], "id", "근거"),
        layout=graph_layout,
    )


def write_html(path: Path, html: str) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", dir=path.parent, encoding="utf-8", suffix=".tmp", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(html)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def changed_files(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return sorted(
        name
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name) or (name in before) != (name in after)
    )


def run_snapshot(args: argparse.Namespace) -> int:
    snapshot = capture_snapshot(args.repo, args.change_dir, args.path, args.artifact)
    print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    return 0


def run_check(args: argparse.Namespace) -> int:
    report = validate_report(args.input)
    old = report["snapshot"]
    if old["kind"] == "synthetic":
        raise ValueError("가상 데이터의 분석 기준은 실제 저장소와 비교할 수 없습니다.")
    old_design_files = old["design_inputs"]["files"]
    extras = old_design_files.keys() - STANDARD_DOCS
    current = capture_snapshot(
        args.repo, args.change_dir, old["working_tree"]["files"], extras
    )
    design = changed_files(old_design_files, current["design_inputs"]["files"])
    code = changed_files(old["working_tree"]["files"], current["working_tree"]["files"])
    stale = bool(design or code)
    print(
        json.dumps(
            {
                "status": "stale" if stale else "current",
                "design_paths": design,
                "project_paths": code,
                "analyzed_commit": old["commit"],
                "current_commit": current["commit"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if stale else 0


def run_validate(args: argparse.Namespace) -> int:
    validate_report(args.input)
    print("리포트 데이터를 검증했습니다.")
    return 0


def run_render(args: argparse.Namespace) -> int:
    report = validate_report(args.input)
    output = args.input.with_suffix(".html")
    write_html(output, render(report))
    print(output)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    snapshot = commands.add_parser("snapshot", help="분석 기준을 JSON으로 출력합니다.")
    check = commands.add_parser("check", help="검토 이후 입력 변경 경로를 확인합니다.")
    for command in (snapshot, check):
        command.add_argument(
            "--repo", type=Path, default=Path.cwd(), help="실제 코드 저장소"
        )
        command.add_argument(
            "--change-dir", type=Path, required=True, help="OpenSpec 변경 디렉터리"
        )
    snapshot.add_argument(
        "--path", action="append", default=[], help="코드 저장소의 관련 상대 경로"
    )
    snapshot.add_argument(
        "--artifact",
        action="append",
        default=[],
        help="변경 디렉터리의 추가 산출물 상대 경로",
    )
    snapshot.set_defaults(run=run_snapshot)
    check.add_argument("input", type=Path)
    check.set_defaults(run=run_check)

    for name, action, help_text in (
        ("validate", run_validate, "JSON Schema와 참조를 확인합니다."),
        ("render", run_render, "검증 후 입력과 같은 위치에 HTML을 생성합니다."),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("input", type=Path)
        command.set_defaults(run=action)

    args = parser.parse_args()
    run: Callable[[argparse.Namespace], int] = args.run
    try:
        return run(args)
    except subprocess.CalledProcessError as exc:
        print(
            f"Git 분석 기준을 읽지 못했습니다. {exc.stderr.decode(errors='replace').strip()}",
            file=sys.stderr,
        )
    except (OSError, TemplateError, ValueError) as exc:
        print(f"설계 리뷰 처리 실패\n{exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
