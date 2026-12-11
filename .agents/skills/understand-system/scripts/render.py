# /// script
# requires-python = ">=3.11"
# dependencies = ["Jinja2>=3.1.6,<4", "jsonschema>=4.23,<5"]
# ///
"""Validate a system understanding snapshot and render an offline HTML report."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import wrap
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from jsonschema import Draft202012Validator

SKILL = Path(__file__).resolve().parent.parent
NODE_WIDTH = 216
MIN_NODE_HEIGHT = 72
COLUMN_STEP = 268
ROW_GAP = 44
PADDING = 24
EVIDENCE_REFERENCES = {
    "evidence_ids",
    "spec_evidence_ids",
    "implementation_evidence_ids",
}


def json_pointer(parts: Any) -> str:
    return "#" + "".join(
        "/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts
    )


def unique_properties(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 객체에서 중복 속성을 발견했습니다.")
        result[key] = value
    return result


def load_report(path: Path) -> dict[str, Any]:
    schema_path = SKILL / "references" / "understanding-schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    report = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=unique_properties
    )
    errors = sorted(
        Draft202012Validator(schema).iter_errors(report),
        key=lambda error: json_pointer(error.absolute_path),
    )
    if errors:
        issues = []
        for error in errors:
            pointer = json_pointer(error.absolute_path)
            # Validation errors can contain raw input values, including secrets.
            if error.validator == "required":
                missing = ", ".join(
                    key for key in error.validator_value if key not in error.instance
                )
                issues.append(f"{pointer}: 필수 항목이 없습니다 ({missing}).")
            else:
                issues.append(
                    f"{pointer}: 스키마 규칙 {error.validator}에 맞지 않습니다."
                )
        raise ValueError("\n".join(dict.fromkeys(issues)))

    try:
        datetime.fromisoformat(report["snapshot"]["analyzed_at"])
    except ValueError:
        raise ValueError(
            "#/snapshot/analyzed_at: 올바른 UTC 시각을 입력하세요."
        ) from None
    return report


def index_by_id(items: list[dict[str, Any]], path: str) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(items):
        if item["id"] in by_id:
            raise ValueError(f"{path}/{index}/id: ID는 섹션 내에서 고유해야 합니다.")
        by_id[item["id"]] = item
    return by_id


def validate_evidence_refs(
    value: Any, evidence: dict[str, Any], path: str = "#"
) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}/{key}"
            if key in EVIDENCE_REFERENCES:
                for index, evidence_id in enumerate(item):
                    if evidence_id not in evidence:
                        raise ValueError(
                            f"{child}/{index}: 등록되지 않은 근거 ID입니다."
                        )
            else:
                validate_evidence_refs(item, evidence, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            validate_evidence_refs(item, evidence, f"{path}/{index}")


def prepare_evidence(report: dict[str, Any]) -> dict[str, Any]:
    evidence = index_by_id(report["evidence"], "#/evidence")
    test_runs = index_by_id(report.get("test_runs", []), "#/test_runs")
    validate_evidence_refs(report, evidence)
    for index, entry in enumerate(evidence.values()):
        if entry["status"] == "test_run":
            run = test_runs.get(entry["test_run_id"])
            if run is None or run["status"] == "not_run":
                raise ValueError(
                    f"#/evidence/{index}/test_run_id: 실행된 테스트를 참조하세요."
                )
            entry["run"] = run

        location = entry.get("location")
        if location is None:
            continue
        start = location["line"]
        lines = location.get("excerpt", "").splitlines()
        excerpt_end = start + len(lines) - 1
        end = location.get("end_line", max(start, excerpt_end))
        if end < max(start, excerpt_end):
            raise ValueError(
                f"#/evidence/{index}/location: 줄 범위가 발췌를 포함해야 합니다."
            )
        highlighted = set(location.get("highlight_lines", []))
        if not highlighted.issubset(range(start, excerpt_end + 1)):
            raise ValueError(
                f"#/evidence/{index}/location: 강조할 줄은 발췌에 있어야 합니다."
            )
        location["end_line"] = end
        location["lines"] = [
            (number, line, number in highlighted)
            for number, line in enumerate(lines, start=start)
        ]

    confirmed = {
        entry["id"]
        for entry in evidence.values()
        if entry["status"] in {"code", "test_code"}
        or (entry["status"] == "test_run" and entry["run"]["status"] == "passed")
    }
    for index, question in enumerate(report["knowledge_check"]):
        if confirmed.isdisjoint(question["evidence_ids"]):
            raise ValueError(
                f"#/knowledge_check/{index}: 코드 또는 테스트 근거가 필요합니다."
            )
        if "choices" in question and question["answer"] not in question["choices"]:
            raise ValueError(
                f"#/knowledge_check/{index}/answer: 정답은 선택지에 있어야 합니다."
            )
    return evidence


def edge_points(start: dict[str, Any], end: dict[str, Any], node_height: int) -> str:
    start_x, start_y = start["x"], start["y"]
    end_x, end_y = end["x"], end["y"]
    if start is end:
        right = start_x + NODE_WIDTH
        middle = start_y + node_height // 2
        bottom = start_y + node_height
        center = start_x + NODE_WIDTH // 2
        return (
            f"{right},{middle} {right + 14},{middle} {right + 14},{bottom + 14} "
            f"{center},{bottom + 14} {center},{bottom}"
        )
    if start_x != end_x:
        goes_right = start_x < end_x
        x1 = start_x + (NODE_WIDTH if goes_right else 0)
        x2 = end_x + (0 if goes_right else NODE_WIDTH)
        y1, y2 = start_y + node_height // 2, end_y + node_height // 2
        # Turn in the first column gap so a long edge can change rows there.
        bend = x1 + (COLUMN_STEP - NODE_WIDTH) // 2 * (1 if goes_right else -1)
        return f"{x1},{y1} {bend},{y1} {bend},{y2} {x2},{y2}"
    goes_down = start_y < end_y
    center = start_x + NODE_WIDTH // 2
    y1 = start_y + (node_height if goes_down else 0)
    y2 = end_y + (0 if goes_down else node_height)
    return f"{center},{y1} {center},{y2}"


def prepare_graph(graph: dict[str, Any], path: str) -> dict[str, Any]:
    nodes = index_by_id(graph["nodes"], f"{path}/nodes")
    cells = set()
    for index, node in enumerate(nodes.values()):
        cell = (node["row"], node["column"])
        if cell in cells:
            raise ValueError(f"{path}/nodes/{index}: 노드 위치가 겹칩니다.")
        cells.add(cell)
        node["lines"] = wrap(node["label"], width=14)

    max_lines = max(len(node["lines"]) for node in nodes.values())
    node_height = max(MIN_NODE_HEIGHT, max_lines * 16 + 20)
    for node in nodes.values():
        node["x"] = PADDING + node["column"] * COLUMN_STEP
        node["y"] = PADDING + node["row"] * (node_height + ROW_GAP)

    for index, edge in enumerate(graph["edges"]):
        start = nodes.get(edge["from"])
        end = nodes.get(edge["to"])
        if start is None or end is None:
            raise ValueError(f"{path}/edges/{index}: 등록되지 않은 노드에 연결됩니다.")
        edge["points"] = edge_points(start, end, node_height)
        edge["source"] = start["label"]
        edge["target"] = end["label"]

    graph["width"] = max(node["x"] for node in nodes.values()) + NODE_WIDTH + PADDING
    graph["node_height"] = node_height
    graph["height"] = max(node["y"] for node in nodes.values()) + node_height + PADDING
    return graph


def render(report: dict[str, Any]) -> str:
    evidence = prepare_evidence(report)
    behavior = report["behavior"]
    scenarios = index_by_id(behavior["scenarios"], "#/behavior/scenarios")
    prepare_graph(behavior["normal_flow"], "#/behavior/normal_flow")
    for index, scenario in enumerate(scenarios.values()):
        if "flow" in scenario:
            prepare_graph(scenario["flow"], f"#/behavior/scenarios/{index}/flow")
    diagrams = report["architecture"]["diagrams"]
    for kind, graph in diagrams.items():
        prepare_graph(graph, f"#/architecture/diagrams/{kind}")
    data_state = report.get("data_state", {})
    if "transitions" in data_state:
        prepare_graph(data_state["transitions"], "#/data_state/transitions")

    stats = {
        "modules": len(report["architecture"]["modules"]),
        "policies": len(report["policies"]),
        "scenarios": len(scenarios),
        "unknowns": sum(
            item["kind"] == "unknown" and item["importance"] == "important"
            for item in report.get("findings", [])
        ),
    }
    env = Environment(
        loader=FileSystemLoader(SKILL / "assets"),
        autoescape=select_autoescape(default=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    return env.get_template("understanding-template.html").render(
        report=report,
        evidence=evidence,
        stats=stats,
        node_width=NODE_WIDTH,
    )


def write_html(path: Path, html: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".understanding-",
            delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(html)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="understanding.json을 검증하고 오프라인 HTML 리포트로 변환합니다."
    )
    parser.add_argument("input", type=Path, metavar="understanding.json")
    parser.add_argument("--output", type=Path, metavar="understanding.html")
    args = parser.parse_args()
    output = args.output or args.input.with_name("understanding.html")
    if args.input.resolve() == output.resolve():
        parser.error("입력과 출력은 서로 다른 경로를 사용하세요.")

    try:
        write_html(output, render(load_report(args.input)))
    except (OSError, ValueError) as error:
        print(f"리포트를 생성할 수 없습니다.\n{error}", file=sys.stderr)
        return 1
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
