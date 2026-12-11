# /// script
# requires-python = ">=3.11"
# dependencies = ["Jinja2>=3.1.6,<4", "jsonschema>=4.23,<5"]
# ///
"""Validate a briefing JSON document and render a single offline HTML report."""

import argparse
import difflib
import json
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from jsonschema import Draft202012Validator

SKILL = Path(__file__).resolve().parent.parent
NODE_WIDTH = 224
NODE_HEIGHT = 72
COLUMN_STEP = 276
ROW_STEP = 116
PADDING = 16


def json_pointer(parts: Any) -> str:
    escaped = (str(part).replace("~", "~0").replace("/", "~1") for part in parts)
    return "#" + "".join(f"/{part}" for part in escaped)


def load_report(path: Path) -> dict[str, Any]:
    schema_path = SKILL / "references" / "briefing-schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    report = json.loads(path.read_text(encoding="utf-8"))
    errors = sorted(
        Draft202012Validator(schema).iter_errors(report),
        key=lambda error: json_pointer(error.absolute_path),
    )
    if errors:
        issues = (
            f"{json_pointer(error.absolute_path)}: {error.message}" for error in errors
        )
        raise ValueError("\n".join(issues))
    return report


def edge_points(start: dict[str, Any], end: dict[str, Any]) -> str:
    start_x, start_y = start["x"], start["y"]
    end_x, end_y = end["x"], end["y"]
    if start_x != end_x:
        direction = 1 if start_x < end_x else -1
        x1 = start_x + (NODE_WIDTH if direction > 0 else 0)
        x2 = end_x + (0 if direction > 0 else NODE_WIDTH)
        y1, y2 = start_y + NODE_HEIGHT // 2, end_y + NODE_HEIGHT // 2
        midpoint = (x1 + x2) // 2
        return f"{x1},{y1} {midpoint},{y1} {midpoint},{y2} {x2},{y2}"
    direction = 1 if start_y < end_y else -1
    x = start_x + NODE_WIDTH // 2
    y1 = start_y + (NODE_HEIGHT if direction > 0 else 0)
    y2 = end_y + (0 if direction > 0 else NODE_HEIGHT)
    return f"{x},{y1} {x},{y2}"


def prepare_diagram(diagram: dict[str, Any], side: str) -> dict[str, Any]:
    nodes = {}
    cells = set()
    path = f"#/architecture/{side}"
    for index, node in enumerate(diagram["nodes"]):
        cell = (node["row"], node["column"])
        if node["id"] in nodes or cell in cells:
            raise ValueError(
                f"{path}/nodes/{index}: 노드 ID와 위치는 각각 고유해야 합니다."
            )
        cells.add(cell)
        nodes[node["id"]] = {
            "label": node["label"],
            "x": PADDING + cell[1] * COLUMN_STEP,
            "y": PADDING + cell[0] * ROW_STEP,
            "lines": textwrap.wrap(node["label"], width=15),
        }

    edges = []
    for index, edge in enumerate(diagram["edges"]):
        source, target = edge["from"], edge["to"]
        if source == target or source not in nodes or target not in nodes:
            raise ValueError(
                f"{path}/edges/{index}: 서로 다른 기존 노드 두 개를 지정하세요."
            )
        start, end = nodes[source], nodes[target]
        edges.append(
            {
                "points": edge_points(start, end),
                "from_label": start["label"],
                "to_label": end["label"],
                "label": edge["label"],
            }
        )

    return {
        "description": diagram["description"],
        "nodes": list(nodes.values()),
        "edges": edges,
        "w": max((node["x"] for node in nodes.values()), default=PADDING)
        + NODE_WIDTH
        + PADDING,
        "h": max((node["y"] for node in nodes.values()), default=PADDING)
        + NODE_HEIGHT
        + PADDING,
        "node_width": NODE_WIDTH,
        "node_height": NODE_HEIGHT,
    }


def diff_lines(before: dict[str, Any] | None, after: dict[str, Any] | None):
    old_lines = before["text"].splitlines() if before else []
    new_lines = after["text"].splitlines() if after else []
    old_number = before["location"]["line"] if before else 1
    new_number = after["location"]["line"] if after else 1
    for group in difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=False
    ).get_grouped_opcodes():
        for tag, i, j, k, l in group:
            if tag == "equal":
                for offset, line in enumerate(old_lines[i:j]):
                    yield (
                        "context",
                        old_number + i + offset,
                        new_number + k + offset,
                        line,
                    )
                continue
            for offset, line in enumerate(old_lines[i:j]):
                yield ("removed", old_number + i + offset, "", line)
            for offset, line in enumerate(new_lines[k:l]):
                yield ("added", "", new_number + k + offset, line)


def write_html(path: Path, html: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=".briefing-",
        delete=False,
    ) as output:
        temporary = Path(output.name)
    try:
        temporary.write_text(html, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="briefing.json을 검증하고 단일 HTML 브리핑으로 변환합니다."
    )
    parser.add_argument("input", type=Path, metavar="briefing.json")
    parser.add_argument("--output", type=Path, metavar="briefing.html")
    args = parser.parse_args()
    output = args.output or args.input.with_name("briefing.html")
    if args.input.resolve() == output.resolve():
        parser.error("입력과 출력은 서로 다른 경로를 사용하세요.")

    try:
        report = load_report(args.input)
        diagrams = {
            side: prepare_diagram(report["architecture"][side], side)
            for side in ("before", "after")
        }
        env = Environment(
            loader=FileSystemLoader(SKILL / "assets"),
            autoescape=select_autoescape(default=True),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        html = env.get_template("briefing-template.html").render(
            report=report, diagrams=diagrams, diff_lines=diff_lines
        )
        write_html(output, html)
    except (OSError, ValueError) as exc:
        print(f"브리핑을 생성할 수 없습니다.\n{exc}", file=sys.stderr)
        return 1
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
