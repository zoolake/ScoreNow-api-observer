import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from socket import socket
from types import SimpleNamespace
from typing import cast

import httpx
import pytest

from scorenow_api_observer.event_view.models import CaptureMetadata, EventObservation
from scorenow_api_observer.event_view.storage import (
    save_capture_metadata,
    save_event_observation,
    save_raw_response,
)
from scorenow_api_observer.reporting.event_timeline import analyze_event_timeline
from scorenow_api_observer.reporting.markdown import render_event_timeline_markdown
from scorenow_api_observer.reporting.sources import resolve_observed_events
from scorenow_api_observer.reporting.timeline_config import load_timeline_fields_config
from scorenow_api_observer.timeline_server import (
    TimelineHTTPServer,
    TimelineRequestHandler,
)
from scorenow_api_observer.timeline_viewer import (
    InvalidTimelineIdError,
    SnapshotNotFoundError,
    load_snapshot_view,
    load_timeline_view,
)

START = datetime(2026, 10, 27, 11, 30, tzinfo=UTC)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    for path in ("betsapi_sports.yaml", "event_view_timeline_fields.yaml"):
        source = Path("config") / path
        target = tmp_path / source
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(source.read_bytes())
    monkeypatch.chdir(tmp_path)


def _capture(
    minute: int, event: dict, *, batch: bool = False
) -> tuple[Path, Path, Path]:
    captured_at = START + timedelta(minutes=minute)
    target = {"id": "13360209", "sport_id": "16", **event}
    results = [{"id": "other"}, target] if batch else [target]
    response = json.dumps({"results": results}).encode()
    raw_path = save_raw_response(response, captured_at)
    metadata_path = save_capture_metadata(
        CaptureMetadata(
            captured_at=captured_at,
            provider="betsapi",
            endpoint="/v1/event/view",
            http_method="GET",
            requested_event_ids=[item["id"] for item in results],
            returned_event_ids=[item["id"] for item in results],
            response_issues=[],
            response_analysis_status="completed",
            http_status_code=200,
            elapsed_ms=1,
            response_size_bytes=len(response),
            content_type="application/json",
            raw_file_path=str(raw_path),
        )
    )
    observation_path = save_event_observation(
        EventObservation(
            event_id="13360209",
            capture_metadata_file_path=str(metadata_path),
            result_index=int(batch),
        )
    )
    return observation_path, metadata_path, raw_path


def test_timeline_keeps_repeated_and_failed_rows_with_markdown_comparison(archive):
    initial, _, _ = _capture(0, {"time_status": "3", "scores": {"6": {"away": ""}}})
    repeated, _, _ = _capture(1, {"time_status": "3", "scores": {"6": {"away": ""}}})
    failed, _, _ = _capture(2, {"time_status": "2", "scores": []})
    missing, _, raw_path = _capture(3, {"time_status": "2"})
    raw_path.unlink()
    changed, _, _ = _capture(4, {"time_status": "1", "scores": {"6": {"away": "0"}}})

    view = load_timeline_view("13360209")
    rows = view["rows"]
    assert [row["snapshot_id"] for row in rows] == [
        path.stem for path in (initial, repeated, failed, changed)
    ]
    assert [row["kind"] for row in rows] == [
        "initial",
        "unchanged",
        "failed",
        "changed",
    ]
    assert [failure["snapshot_id"] for failure in view["read_failures"]] == [
        missing.stem
    ]
    assert rows[-1]["changes"] == [
        {"path": "$.time_status", "previous": '"3"', "current": '"1"'},
        {"path": "$.scores.6.away", "previous": '""', "current": '"0"'},
    ]

    resolution = resolve_observed_events(
        observation_file_paths=[changed, failed, repeated, initial],
        sport_code_by_id={"16": "baseball"},
    )
    analysis = analyze_event_timeline(
        observed_events=resolution.observed_events,
        resolution_failures=resolution.failures,
        event_id="13360209",
        paths_by_sport_code=load_timeline_fields_config().paths_by_sport_code,
    )
    markdown = render_event_timeline_markdown(analysis=analysis, generated_at=START)
    for change in rows[-1]["changes"]:
        assert (
            f"`{change['path']}`: {change['previous']} → {change['current']}"
            in markdown
        )


def test_unclassified_game_can_still_list_snapshots(archive):
    _capture(0, {"sport_id": "unknown"})
    view = load_timeline_view("13360209")
    assert view["rows"][0]["kind"] == "failed"
    assert "종목을 분류할 수 있는" in (view["comparison_error"] or "")


def test_snapshot_contains_only_the_selected_event_and_all_its_fields(archive):
    data = {"events": [{"description": "득점", "id": 9007199254740993}], "scores": []}
    observation, _, _ = _capture(0, data, batch=True)

    detail = load_snapshot_view("13360209", observation.stem)
    assert detail["captured_at"] == START.isoformat()
    assert json.loads(detail["event_json"]) == {
        "id": "13360209",
        "sport_id": "16",
        **data,
    }
    assert "9007199254740993" in detail["event_json"]


@pytest.mark.parametrize("snapshot_id", ["../capture", "one,two", ""])
def test_snapshot_rejects_invalid_ids(archive, snapshot_id):
    with pytest.raises(InvalidTimelineIdError):
        load_snapshot_view("13360209", snapshot_id)


def test_snapshot_distinguishes_missing_observations_and_missing_raw(archive):
    observation, _, raw_path = _capture(0, {})

    with pytest.raises(SnapshotNotFoundError):
        load_snapshot_view("other", observation.stem)
    raw_path.unlink()
    with pytest.raises(FileNotFoundError) as failure:
        load_snapshot_view("13360209", observation.stem)
    assert not isinstance(failure.value, SnapshotNotFoundError)


def test_snapshot_rejects_reference_to_a_different_event(archive):
    observation, _, raw_path = _capture(0, {})
    raw_path.write_text('{"results":[{"id":"other"}]}')
    with pytest.raises(ValueError, match="일치하지 않습니다"):
        load_snapshot_view("13360209", observation.stem)


@pytest.mark.parametrize("legacy", [False, True])
def test_snapshot_rejects_raw_file_outside_archive_before_loading(archive, legacy):
    observation, metadata, raw_path = _capture(0, {})
    outside = Path("outside.json")
    if legacy:
        fields = json.loads(metadata.read_text())
        fields.pop("schema_version")
        fields["event_ids"] = fields["requested_event_ids"]
        fields["raw_file_path"] = str(outside)
        metadata.write_text(json.dumps(fields))
    else:
        raw_path.unlink()
        raw_path.symlink_to(outside.resolve())

    with pytest.raises(ValueError, match="저장 디렉터리 밖"):
        load_snapshot_view("13360209", observation.stem)


def _get_json(
    path: str, *, host: str = "127.0.0.1:18765", method: str = "GET"
) -> tuple[int, bytes]:
    output: list[bytes] = []
    request = f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode()
    connection = cast(
        socket,
        SimpleNamespace(makefile=lambda *_: BytesIO(request), sendall=output.append),
    )
    server = cast(TimelineHTTPServer, SimpleNamespace(assets={}))
    TimelineRequestHandler(connection, ("127.0.0.1", 0), server)
    header, _, body = b"".join(output).partition(b"\r\n\r\n")
    return int(header.split()[1]), body


def test_read_only_http_routes_work_without_token_and_report_partial_failure(
    archive, monkeypatch
):
    snapshot, _, _ = _capture(0, {"time_status": 1}, batch=True)
    broken, _, raw_path = _capture(1, {})
    raw_path.unlink()
    original_files = {
        path: path.read_bytes() for path in Path(".").rglob("*") if path.is_file()
    }
    monkeypatch.delenv("BETS_API_TOKEN", raising=False)
    monkeypatch.setattr(httpx, "get", lambda *_a, **_kw: pytest.fail("유료 API 호출"))

    status, body = _get_json("/api/events/13360209/timeline")
    assert status == 200
    listing = json.loads(body)
    assert listing["rows"][0]["snapshot_id"] == snapshot.stem
    assert listing["read_failures"][0]["snapshot_id"] == broken.stem
    status, body = _get_json(f"/api/events/13360209/snapshots/{snapshot.stem}")
    assert status == 200
    assert json.loads(json.loads(body)["event_json"])["id"] == "13360209"
    assert _get_json(f"/api/events/13360209/snapshots/{broken.stem}")[0] == 422
    assert {
        path: path.read_bytes() for path in Path(".").rglob("*") if path.is_file()
    } == original_files


def test_http_rejects_invalid_input_unknown_routes_and_nonlocal_host(archive):
    assert _get_json("/api/events/1%2C2/timeline")[0] == 400
    assert _get_json("/api/events/1/snapshots/missing")[0] == 404
    assert _get_json("/data/raw/event-view/file.json")[0] == 404
    assert _get_json("/api/events/1/timeline", method="POST")[0] == 501
    assert _get_json("/api/events/1/timeline", host="other.example:8765")[0] == 400
