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
    minute: int, event: dict, *, batch: bool = False, event_id: str = "13360209"
) -> tuple[Path, Path, Path]:
    captured_at = START + timedelta(minutes=minute)
    target = {"id": event_id, "sport_id": "16", **event}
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
            event_id=event_id,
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


def test_event_list_uses_kst_game_dates_and_defaults_to_latest(archive, monkeypatch):
    monkeypatch.delenv("BETS_API_TOKEN", raising=False)
    monkeypatch.setattr(httpx, "get", lambda *_a, **_kw: pytest.fail("유료 API 호출"))
    game = {
        "league": {"id": "42", "name": "테스트 리그"},
        "home": {"name": "홈팀"},
        "away": {"name": "원정팀"},
    }
    midnight = int(datetime(2026, 12, 1, 15, tzinfo=UTC).timestamp())
    _capture(0, {**game, "time": midnight + 60}, event_id="3")
    _capture(1, {**game, "time": str(midnight - 60)}, event_id="1")
    _capture(2, {**game, "time": midnight}, event_id="2")

    status, body = _get_json("/api/events")
    assert status == 200
    listing = json.loads(body)
    assert listing["date"] == "2026-12-02"
    assert [game["event_id"] for game in listing["events"]] == ["2", "3"]
    assert listing["events"][0] == {
        "event_id": "2",
        "scheduled_at": "2026-12-02T00:00:00+09:00",
        "sport_name": "야구",
        "league_id": "42",
        "league_name": "테스트 리그",
        "home_name": "홈팀",
        "away_name": "원정팀",
    }

    status, body = _get_json("/api/events?date=2026-12-01")
    assert status == 200
    assert [game["event_id"] for game in json.loads(body)["events"]] == ["1"]


def test_event_list_displays_korean_sport_names(archive):
    noon = int(datetime(2026, 12, 1, 3, tzinfo=UTC).timestamp())
    _capture(0, {"time": noon, "sport_id": "16"}, event_id="1")
    _capture(1, {"time": noon, "sport_id": "1"}, event_id="2")
    _capture(2, {"time": noon, "sport_id": "1"}, event_id="3")
    _capture(3, {"time": noon, "sport_id": "unknown"}, event_id="4")
    _capture(4, {"sport_id": "18"}, event_id="3")
    _capture(5, {"time": noon, "sport_id": None}, event_id="5")

    status, body = _get_json("/api/events?date=2026-12-01")

    assert status == 200
    games = json.loads(body)["events"]
    assert {game["event_id"]: game["sport_name"] for game in games} == {
        "1": "야구",
        "2": "축구",
        "3": "농구",
        "4": "종목 미상",
        "5": "종목 미상",
    }


@pytest.mark.parametrize(
    "date", ["", "20261201", "2026-12-32", "2026-12-01&date=2026-12-02"]
)
def test_event_list_rejects_invalid_date(archive, date):
    assert _get_json(f"/api/events?date={date}")[0] == 400


def test_event_list_rejects_nonlocal_host(archive):
    assert _get_json("/api/events", host="other.example:8765")[0] == 400


def test_event_list_keeps_latest_valid_schedule_and_latest_readable_names(archive):
    midnight = int(datetime(2026, 12, 1, 15, tzinfo=UTC).timestamp())
    _capture(0, {"time": midnight - 600})
    _capture(1, {"time": midnight + 600})
    _capture(2, {"time": midnight + 600})
    observation, _, _ = _capture(3, {"time": True, "home": {"name": "정정 홈팀"}})
    observation.rename(observation.with_name("earlier_filename.json"))

    status, body = _get_json("/api/events?date=2026-12-01")
    assert status == 200
    assert json.loads(body)["events"] == []

    status, body = _get_json("/api/events?date=2026-12-02")
    assert status == 200
    (game,) = json.loads(body)["events"]
    assert game["event_id"] == "13360209"
    assert game["scheduled_at"] == "2026-12-02T00:10:00+09:00"
    assert game["home_name"] == "정정 홈팀"


def test_event_list_reports_partial_reads_and_keeps_readable_games(archive):
    noon = int(datetime(2026, 12, 1, 3, tzinfo=UTC).timestamp())
    _, metadata_path, _ = _capture(
        0,
        {
            "time": noon,
            "sport_id": "unknown",
            "league": {"id": "42"},
            "home": {"name": "홈팀"},
            "away": {"name": " "},
        },
        batch=True,
    )
    legacy = json.loads(metadata_path.read_text())
    legacy.pop("schema_version")
    legacy["event_ids"] = legacy["requested_event_ids"]
    metadata_path.write_text(json.dumps(legacy))
    no_date, _, _ = _capture(1, {"time": "잘못된 시각"}, event_id="2")
    _, _, missing_raw = _capture(2, {"time": noon}, event_id="3")
    missing_raw.unlink()

    status, body = _get_json("/api/events?date=2026-12-01")
    assert status == 200
    listing = json.loads(body)
    (game,) = listing["events"]
    assert game["event_id"] == "13360209"
    assert game["league_name"] == "리그 미상"
    assert game["home_name"] == "홈팀"
    assert game["away_name"] == "팀명 미상"
    assert listing["partial"] is True

    status, body = _get_json("/api/events/2/timeline")
    assert status == 200
    assert json.loads(body)["rows"][0]["snapshot_id"] == no_date.stem
    status, body = _get_json("/api/events/13360209/timeline")
    assert status == 200
    assert json.loads(body)["rows"][0]["kind"] == "failed"


def test_event_list_distinguishes_empty_results_from_partial_reads(archive):
    _capture(0, {})
    status, body = _get_json("/api/events")
    assert status == 200
    assert json.loads(body) == {
        "date": None,
        "events": [],
        "partial": False,
        "leagues": [],
    }
    status, body = _get_json("/api/events?date=2026-12-01")
    assert status == 200
    assert json.loads(body) == {
        "date": "2026-12-01",
        "events": [],
        "partial": False,
        "leagues": [],
    }


def test_event_list_offers_leagues_by_id_for_the_selected_date(archive):
    noon = int(datetime(2026, 12, 1, 3, tzinfo=UTC).timestamp())
    _capture(0, {"time": noon, "league": {"id": "42"}}, event_id="1")
    _capture(1, {"time": noon, "league": {"id": 42, "name": "컵 대회"}}, event_id="2")
    _capture(2, {"time": noon, "league": {"id": "56", "name": "컵 대회"}}, event_id="3")
    _capture(3, {"time": noon}, event_id="4")
    _capture(
        4,
        {"time": noon + 86400, "league": {"id": "99", "name": "챔피언십"}},
        event_id="5",
    )

    status, body = _get_json("/api/events?date=2026-12-01")
    assert status == 200
    listing = json.loads(body)
    assert [game["league_id"] for game in listing["events"]] == ["42", "42", "56", None]
    assert listing["leagues"] == [
        {"id": "42", "name": "컵 대회"},
        {"id": "56", "name": "컵 대회"},
    ]
    status, body = _get_json("/api/events?date=2026-12-02")
    assert status == 200
    assert json.loads(body)["leagues"] == [{"id": "99", "name": "챔피언십"}]


def test_listed_game_can_open_its_timeline_across_kst_midnight(archive):
    start = int(datetime(2026, 10, 27, 14, 50, tzinfo=UTC).timestamp())
    first, _, _ = _capture(209, {"time": start, "time_status": "1"})
    last, _, _ = _capture(211, {"time": start, "time_status": "3"})
    status, body = _get_json("/api/events?date=2026-10-27")
    assert status == 200
    (game,) = json.loads(body)["events"]

    path = f"/api/events/{game['event_id']}"
    status, body = _get_json(f"{path}/timeline")
    assert status == 200
    assert [row["snapshot_id"] for row in json.loads(body)["rows"]] == [
        first.stem,
        last.stem,
    ]
    status, body = _get_json(f"{path}/snapshots/{last.stem}")
    assert status == 200
    assert json.loads(json.loads(body)["event_json"])["time_status"] == "3"
