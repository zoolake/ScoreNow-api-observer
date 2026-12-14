import asyncio
import json
import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from socket import socket
from threading import Event, current_thread
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from typer.testing import CliRunner

from scorenow_api_observer import cli, snapshot_forwarding
from scorenow_api_observer.cli import app
from scorenow_api_observer.event_view import collector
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
    create_timeline_server,
)
from scorenow_api_observer.timeline_viewer import (
    InvalidTimelineIdError,
    SnapshotNotFoundError,
    load_snapshot_view,
    load_timeline_view,
)

START = datetime(2026, 10, 27, 11, 30, tzinfo=UTC)
GAME_LIST_DB = Path("data/state/event-view/game-list.sqlite3")
SCORENOW_TEST_URL = "http://scorenow.test/event-view"
THIRD_BATCH = b'{ "results" : [ {"id":"other"}, {"id":1324,"time_status":"3"} ] }\n'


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


@pytest.fixture
def forwarding_snapshots(archive):
    first = _capture(1, {"time_status": "1"}, event_id="1324")
    second = _capture(2, {"time_status": "2"}, batch=True, event_id="1324")
    third = _capture(3, {}, batch=True, event_id="1324")
    third[2].write_bytes(THIRD_BATCH)
    return first, second, third


@pytest.fixture
def scorenow_receiver(monkeypatch):
    receiver = SimpleNamespace(
        requests=[], response=httpx.Response(200, json={"outcome": "applied"})
    )

    async def receive(_transport, request):
        receiver.requests.append((request, await request.aread()))
        if isinstance(receiver.response, Exception):
            raise receiver.response
        return receiver.response

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    return receiver


def _multipart_parts(request: httpx.Request, body: bytes):
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: "
        + request.headers["content-type"].encode()
        + b"\r\n\r\n"
        + body
    )
    return list(message.iter_parts())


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


@pytest.mark.parametrize("other_id", ["other", 12457652])
def test_snapshot_rejects_reference_to_a_different_event(archive, other_id):
    observation, _, raw_path = _capture(0, {})
    raw_path.write_text(json.dumps({"results": [{"id": other_id}]}))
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
    path: str,
    *,
    host: str = "127.0.0.1:18765",
    origin: str | None = None,
    method: str = "GET",
    server: TimelineHTTPServer | None = None,
) -> tuple[int, bytes]:
    output: list[bytes] = []
    origin_header = "" if origin is None else f"Origin: {origin}\r\n"
    request = (
        f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n{origin_header}\r\n".encode()
    )
    connection = cast(
        socket,
        SimpleNamespace(makefile=lambda *_: BytesIO(request), sendall=output.append),
    )
    if server is None:
        server = cast(
            TimelineHTTPServer, SimpleNamespace(assets={}, forwarding_url=None)
        )
    TimelineRequestHandler(connection, ("127.0.0.1", 0), server)
    header, _, body = b"".join(output).partition(b"\r\n\r\n")
    return int(header.split()[1]), body


@pytest.fixture
def timeline_server(monkeypatch):
    # HTTP 요청은 소켓 바인딩 없이 기존 테스트와 같은 핸들러 경로로 전달합니다.
    monkeypatch.setattr(TimelineHTTPServer, "server_bind", lambda _: None)
    monkeypatch.setattr(TimelineHTTPServer, "server_activate", lambda _: None)
    with create_timeline_server(8765, scorenow_test_url=SCORENOW_TEST_URL) as server:
        yield server


def test_tunnel_forwarding_uses_browser_port(
    forwarding_snapshots, timeline_server, scorenow_receiver
):
    snapshot, _, _ = forwarding_snapshots[2]
    status, _ = _get_json(
        f"/api/events/1324/snapshots/{snapshot.stem}/send",
        method="POST",
        origin="http://127.0.0.1:18765",
        server=timeline_server,
    )
    assert status == 200
    ((request, _),) = scorenow_receiver.requests
    assert str(request.url) == SCORENOW_TEST_URL


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("127.0.0.1:18765", None),
        ("127.0.0.1:18765", "null"),
        ("127.0.0.1:18765", "http://127.0.0.1:8765"),
        ("127.0.0.1:18765", "http://localhost:18765"),
        ("127.0.0.1:18765", "https://127.0.0.1:18765"),
        ("127.0.0.1:18765:8765", "http://127.0.0.1:18765"),
        ("other.example:18765", "http://other.example:18765"),
    ],
)
def test_invalid_origin_or_host_cannot_forward(
    forwarding_snapshots, timeline_server, scorenow_receiver, host, origin
):
    snapshot, _, _ = forwarding_snapshots[2]
    status, _ = _get_json(
        f"/api/events/1324/snapshots/{snapshot.stem}/send",
        method="POST",
        host=host,
        origin=origin,
        server=timeline_server,
    )
    assert status in {400, 403}
    assert scorenow_receiver.requests == []


def test_unconfigured_viewer_keeps_detail_and_rejects_forwarding(
    forwarding_snapshots, scorenow_receiver
):
    snapshot, _, _ = forwarding_snapshots[2]
    path = f"/api/events/1324/snapshots/{snapshot.stem}"
    assert _get_json(path)[0] == 200
    assert (
        _get_json(f"{path}/send", method="POST", origin="http://127.0.0.1:18765")[0]
        == 403
    )
    assert scorenow_receiver.requests == []


@pytest.mark.parametrize(
    ("invalid_reference", "status", "message"),
    [
        ("older_metadata", 422, "선택한 수집 건과"),
        ("older_raw", 422, "선택한 수집 건과"),
        ("aliased_observation", 422, "선택한 수집 건과"),
        ("invalid_id", 400, "올바른 스냅샷 ID"),
        ("missing_raw", 422, "원문을 찾을 수 없습니다"),
        ("outside_raw", 422, "저장 디렉터리 밖"),
        ("outside_metadata", 422, "저장 디렉터리 밖"),
        ("different_event", 422, "일치하지 않습니다"),
    ],
)
def test_invalid_capture_reference_never_reaches_receiver(
    forwarding_snapshots,
    timeline_server,
    scorenow_receiver,
    invalid_reference,
    status,
    message,
):
    _, older_metadata, older_raw = forwarding_snapshots[1]
    observation, metadata, raw = forwarding_snapshots[2]
    snapshot_id = observation.stem
    if invalid_reference == "older_metadata":
        fields = json.loads(observation.read_bytes())
        fields["capture_metadata_file_path"] = str(older_metadata)
        observation.write_text(json.dumps(fields))
    elif invalid_reference == "older_raw":
        fields = json.loads(metadata.read_bytes())
        fields["raw_file_path"] = str(older_raw)
        metadata.write_text(json.dumps(fields))
    elif invalid_reference == "aliased_observation":
        observation.unlink()
        observation.symlink_to(forwarding_snapshots[1][0].resolve())
    elif invalid_reference == "invalid_id":
        snapshot_id = "%2E%2E%2Fcapture"
    elif invalid_reference == "missing_raw":
        raw.unlink()
    elif invalid_reference in {"outside_raw", "outside_metadata"}:
        reference = raw if invalid_reference == "outside_raw" else metadata
        outside = reference.rename(Path("outside.json").resolve())
        reference.symlink_to(outside)
    elif invalid_reference == "different_event":
        raw.write_bytes(b'{"results":[{"id":"1324"},{"id":1325}]}')

    response_status, body = _get_json(
        f"/api/events/1324/snapshots/{snapshot_id}/send",
        method="POST",
        origin="http://127.0.0.1:18765",
        server=timeline_server,
    )
    assert response_status == status
    assert message in json.loads(body)["error"]
    assert scorenow_receiver.requests == []


def test_forwarding_accepts_legacy_metadata_with_matching_references(
    forwarding_snapshots, timeline_server, scorenow_receiver
):
    snapshot, metadata, _ = forwarding_snapshots[2]
    fields = json.loads(metadata.read_bytes())
    fields.pop("schema_version")
    fields["event_ids"] = fields.pop("requested_event_ids")
    metadata.write_text(json.dumps(fields))

    status, body = _get_json(
        f"/api/events/1324/snapshots/{snapshot.stem}/send",
        method="POST",
        origin="http://127.0.0.1:18765",
        server=timeline_server,
    )
    assert status == 200
    assert json.loads(body) == {"outcome": "applied"}
    assert len(scorenow_receiver.requests) == 1


@pytest.mark.parametrize("misplaced", ["metadata", "raw", "both"])
def test_forwarding_rejects_same_named_files_in_another_capture_date(
    forwarding_snapshots, timeline_server, scorenow_receiver, misplaced
):
    observation, metadata, raw = forwarding_snapshots[2]
    fields = json.loads(metadata.read_bytes())
    if misplaced in {"raw", "both"}:
        misplaced_raw = raw.parent.with_name("2026-10-28") / raw.name
        misplaced_raw.parent.mkdir()
        misplaced_raw.write_bytes(raw.read_bytes())
        fields["raw_file_path"] = str(misplaced_raw)
    if misplaced == "both":
        fields["captured_at"] = "2026-10-28T11:33:00Z"
    if misplaced in {"metadata", "both"}:
        metadata = metadata.parent.with_name("2026-10-28") / metadata.name
        metadata.parent.mkdir()
        reference = json.loads(observation.read_bytes())
        reference["capture_metadata_file_path"] = str(metadata)
        observation.write_text(json.dumps(reference))
    metadata.write_text(json.dumps(fields))

    status, body = _get_json(
        f"/api/events/1324/snapshots/{observation.stem}/send",
        method="POST",
        origin="http://127.0.0.1:18765",
        server=timeline_server,
    )

    assert status == 422
    assert "선택한 수집 건과" in json.loads(body)["error"]
    assert scorenow_receiver.requests == []


def test_forwarding_action_is_available_only_when_configured(timeline_server):
    assert b'id="send-snapshot"' in _get_json("/", server=timeline_server)[1]
    # 서버 시작 시 렌더링하는 화면은 설정 없이 따로 실행해서 확인합니다.
    with create_timeline_server(8765) as viewer:
        assert b'id="send-snapshot"' not in _get_json("/", server=viewer)[1]


def test_forwarding_rejects_a_receiver_url_with_an_invalid_port(timeline_server):
    with (
        pytest.raises(ValueError, match="HTTP\\(S\\) URL"),
        create_timeline_server(
            8765, scorenow_test_url="http://localhost:65536/event-view"
        ),
    ):
        pass


def test_forwarding_sends_the_third_batch_and_metadata_without_writing_archive(
    forwarding_snapshots, timeline_server, scorenow_receiver, monkeypatch
):
    monkeypatch.delenv("BETS_API_TOKEN", raising=False)
    monkeypatch.setattr(httpx, "get", lambda *_a, **_kw: pytest.fail("유료 API 호출"))
    snapshot, metadata, _ = forwarding_snapshots[2]
    fields = json.loads(metadata.read_bytes())
    fields["captured_at"] = "2026-10-28T01:33:00+14:00"
    metadata.write_text(json.dumps(fields))
    _rebuild_game_list()
    original_files = {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for path in Path("data").rglob("*")
        if path.is_file()
    }
    status, body = _get_json(
        f"/api/events/1324/snapshots/{snapshot.stem}/send",
        method="POST",
        origin="http://127.0.0.1:18765",
        server=timeline_server,
    )

    assert status == 200
    assert json.loads(body) == {"outcome": "applied"}
    ((request, body),) = scorenow_receiver.requests
    assert request.method == "POST"
    assert str(request.url) == SCORENOW_TEST_URL
    event_id, snapshot_id, captured_at, raw_response = _multipart_parts(request, body)
    assert [
        (
            part.get_param("name", header="content-disposition"),
            part.get_payload(decode=True),
        )
        for part in (event_id, snapshot_id, captured_at, raw_response)
    ] == [
        ("eventId", b"1324"),
        ("snapshotId", b"20261027T113300000000Z_capture"),
        ("capturedAt", b"2026-10-27T11:33:00+00:00"),
        ("rawResponse", THIRD_BATCH),
    ]
    assert raw_response.get_content_type() == "application/json"
    assert raw_response.get_filename() == snapshot.name
    assert {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for path in Path("data").rglob("*")
        if path.is_file()
    } == original_files


@pytest.mark.parametrize(
    ("response", "outcome", "reason"),
    [
        (
            httpx.Response(200, json={"outcome": "applied", "testEventId": "test-1"}),
            "applied",
            None,
        ),
        (
            httpx.Response(
                200, json={"outcome": "skipped", "reason": "이미 적용된 수집 건"}
            ),
            "skipped",
            "이미 적용된 수집 건",
        ),
        (
            httpx.Response(
                422, json={"outcome": "rejected", "reason": "연결된 테스트 경기 없음"}
            ),
            "failed",
            "연결된 테스트 경기 없음",
        ),
        (
            httpx.Response(307, headers={"Location": "/another-receiver"}),
            "failed",
            "리다이렉트",
        ),
        (httpx.Response(200), "unknown", None),
        (httpx.Response(200, text="invalid JSON"), "unknown", None),
        (httpx.Response(200, json=[]), "unknown", None),
        (
            httpx.Response(200, json={"outcome": "skipped", "reason": " "}),
            "unknown",
            None,
        ),
        (httpx.Response(400, json={"outcome": "rejected"}), "unknown", None),
        (httpx.Response(202, json={"outcome": "applied"}), "unknown", None),
        (httpx.Response(503, json={"outcome": "applied"}), "unknown", None),
        (
            httpx.RemoteProtocolError("connection closed without response"),
            "unknown",
            None,
        ),
    ],
)
def test_forwarding_only_confirms_the_results_defined_by_the_receiver_contract(
    forwarding_snapshots, timeline_server, scorenow_receiver, response, outcome, reason
):
    scorenow_receiver.response = response
    snapshot, _, _ = forwarding_snapshots[2]

    status, body = _get_json(
        f"/api/events/1324/snapshots/{snapshot.stem}/send",
        method="POST",
        origin="http://127.0.0.1:18765",
        server=timeline_server,
    )

    assert status == 200
    result = json.loads(body)
    assert result["outcome"] == outcome
    if reason is not None:
        assert reason in result["reason"]
    if isinstance(response, httpx.Response) and response.status_code == 307:
        assert "적용 여부 확인 불가" in result["reason"]
    ((request, _),) = scorenow_receiver.requests
    assert str(request.url) == SCORENOW_TEST_URL


def test_forwarding_stops_waiting_for_a_trickling_response(
    forwarding_snapshots, timeline_server, scorenow_receiver, monkeypatch
):
    monkeypatch.setattr(snapshot_forwarding, "TOTAL_TIMEOUT_SECONDS", 0.1)
    chunks = []

    class TricklingResponse(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in (b"{", b'"out', b'come"', b":", b'"applied"', b"}"):
                await asyncio.sleep(0.025)
                chunks.append(chunk)
                yield chunk

    scorenow_receiver.response = httpx.Response(200, stream=TricklingResponse())
    snapshot, _, _ = forwarding_snapshots[2]
    status, body = _get_json(
        f"/api/events/1324/snapshots/{snapshot.stem}/send",
        method="POST",
        origin="http://127.0.0.1:18765",
        server=timeline_server,
    )

    assert status == 200
    assert json.loads(body) == {"outcome": "unknown"}
    assert b"}" not in chunks
    assert len(scorenow_receiver.requests) == 1


def test_rebuild_game_list_groups_legacy_capture_and_keeps_archive_read_only(
    archive, monkeypatch
):
    midnight = int(datetime(2026, 12, 1, 15, tzinfo=UTC).timestamp())
    first, legacy_metadata, first_raw = _capture(
        0, {"time": midnight - 600}, batch=True
    )
    legacy = json.loads(legacy_metadata.read_text())
    legacy.pop("schema_version")
    legacy["event_ids"] = legacy.pop("requested_event_ids")
    legacy_metadata.write_text(json.dumps(legacy))
    payload = json.loads(first_raw.read_bytes())
    payload["results"][0]["time"] = midnight - 60
    first_raw.write_text(json.dumps(payload))
    save_event_observation(
        EventObservation(
            event_id="other",
            capture_metadata_file_path=str(legacy_metadata),
            result_index=0,
        )
    )
    _capture(1, {"time": midnight + 600, "home": {"name": "정정 홈팀"}})
    _capture(2, {"home": {"name": "새 이름"}})
    _, _, missing_raw = _capture(3, {"time": midnight}, event_id="missing")
    missing_raw.unlink()
    invalid, _, _ = _capture(4, {"time": midnight}, event_id="invalid")
    fields = json.loads(invalid.read_text())
    invalid.write_text(json.dumps({**fields, "result_index": 5}))
    wrong_id = first.parent.with_name("wrong-id") / first.name
    wrong_id.parent.mkdir()
    wrong_id.write_bytes(first.read_bytes())
    outside_observation = first.with_name("outside.json")
    outside = Path("outside.json")
    outside.write_bytes(first.read_bytes())
    outside_observation.symlink_to(outside.resolve())
    _, outside_metadata, _ = _capture(5, {"time": midnight}, event_id="outside")
    fields = json.loads(outside_metadata.read_text())
    outside_metadata.write_text(json.dumps({**fields, "raw_file_path": str(outside)}))
    _, _, mismatched_raw = _capture(6, {"time": midnight}, event_id="12456948")
    mismatched_raw.write_text(
        json.dumps({"results": [{"id": 12457652, "time": midnight}]})
    )

    original_files = {path: path.read_bytes() for path in Path(".").rglob("*.json")}
    monkeypatch.delenv("BETS_API_TOKEN", raising=False)
    monkeypatch.setattr(httpx, "get", lambda *_a, **_kw: pytest.fail("유료 API 호출"))
    read_counts: dict[Path, int] = {}
    read_text = Path.read_text

    def count_reads(path, *args, **kwargs):
        if path in {legacy_metadata.resolve(), first_raw.resolve()}:
            read_counts[path] = read_counts.get(path, 0) + 1
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", count_reads)
    result = CliRunner().invoke(app, ["rebuild-event-view-game-list"])

    assert result.exit_code == 0, result.output
    assert "경기 2개" in result.stdout
    assert "읽지 못한 저장본 6건" in result.stderr
    assert read_counts == {legacy_metadata.resolve(): 1, first_raw.resolve(): 1}
    with closing(sqlite3.connect(GAME_LIST_DB)) as database:
        assert database.execute(
            "SELECT event_id, game_date, home_name FROM games ORDER BY game_date"
        ).fetchall() == [
            ("other", "2026-12-01", "팀명 미상"),
            ("13360209", "2026-12-02", "정정 홈팀"),
        ]
    assert {path: path.read_bytes() for path in original_files} == original_files


def test_rebuild_game_list_accepts_empty_archive(archive):
    result = CliRunner().invoke(app, ["rebuild-event-view-game-list"])

    assert result.exit_code == 0, result.output
    assert "경기 0개" in result.stdout
    assert result.stderr == ""
    assert GAME_LIST_DB.is_file()


def _rebuild_game_list() -> None:
    result = CliRunner().invoke(app, ["rebuild-event-view-game-list"])
    assert result.exit_code == 0, result.output


def _collect_games(
    monkeypatch: pytest.MonkeyPatch, minute: int, *events: dict[str, object]
) -> collector.CaptureResult:
    class CaptureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return START + timedelta(minutes=minute)

    response = httpx.Response(
        200,
        content=(json.dumps({"results": events}, indent=2) + "\n").encode(),
        headers={"content-type": "application/json"},
        request=httpx.Request("GET", "https://example.test"),
    )
    response.elapsed = timedelta(milliseconds=1)
    monkeypatch.setattr(collector, "datetime", CaptureClock)
    monkeypatch.setattr(collector, "get_event_view", lambda **_kwargs: response)
    return collector.capture_event_view(
        base_url="https://example.test",
        token="test-token",
        requested_event_ids=[str(event["id"]) for event in events],
    )


def test_collection_lists_games_with_integer_ids_and_preserves_raw_response(
    archive, monkeypatch
):
    _rebuild_game_list()
    start = int(START.timestamp())
    capture = _collect_games(
        monkeypatch,
        0,
        {"id": 12457652, "sport_id": "1", "time": start},
        {"id": 12456948, "sport_id": "1", "time": start},
    )

    assert capture.raw_file_path.read_bytes() == capture.response.content
    metadata = json.loads(capture.metadata_file_path.read_text())
    assert metadata["returned_event_ids"] == ["12457652", "12456948"]
    assert metadata["response_issues"] == []
    observation_path = (
        Path("data/observations/event-view/12456948") / capture.metadata_file_path.name
    )
    observation = json.loads(observation_path.read_text())
    assert observation["event_id"] == "12456948"
    assert observation["result_index"] == 1

    status, body = _get_json("/api/events?date=2026-10-27")
    assert status == 200
    assert {game["event_id"] for game in json.loads(body)["events"]} == {
        "12456948",
        "12457652",
    }
    detail = load_snapshot_view("12456948", observation_path.stem)
    raw_id = json.loads(detail["event_json"])["id"]
    assert type(raw_id) is int
    assert raw_id == 12456948


def test_collection_indexes_only_saved_observations_and_keeps_latest_valid_game(
    archive, monkeypatch
):
    _rebuild_game_list()
    # 일반 파일로 막힌 경기 폴더에는 관측을 저장할 수 없습니다.
    blocked = Path("data/observations/event-view/blocked")
    blocked.parent.mkdir(parents=True)
    blocked.touch()
    start = int(START.timestamp())
    game = {"id": "1", "time": start, "home": {"name": "가장 최근 유효 경기"}}
    capture = _collect_games(
        monkeypatch,
        3,
        game,
        {"id": "blocked", "time": start},
        {"id": "undated"},
    )
    assert [failure.event_id for failure in capture.observation_save_failures] == [
        "blocked"
    ]
    assert [observation.event_id for observation in capture.event_observations] == [
        "1",
        "blocked",
        "undated",
    ]

    status, body = _get_json("/api/events")
    assert status == 200
    (indexed,) = json.loads(body)["events"]
    assert indexed["home_name"] == "가장 최근 유효 경기"

    _collect_games(monkeypatch, 3, game)
    _collect_games(monkeypatch, 2, {**game, "time": start - 86400})
    _collect_games(monkeypatch, 4, {"id": "1", "home": {"name": "시각 없는 경기"}})

    assert _get_json("/api/events") == (200, body)
    _, earlier = _get_json("/api/events?date=2026-10-26")
    assert json.loads(earlier)["events"] == []


def test_watch_keeps_collecting_after_game_list_transaction_rolls_back(
    archive, monkeypatch
):
    start = int(START.timestamp())
    for event_id in ("1", "2"):
        _capture(0, {"time": start, "home": {"name": "기존 이름"}}, event_id=event_id)
    _rebuild_game_list()
    normal_listing = _get_json("/api/events")
    with closing(sqlite3.connect(GAME_LIST_DB)) as database:
        database.execute(
            """
            CREATE TRIGGER fail_second_game BEFORE INSERT ON games
            WHEN NEW.event_id = '2' AND NEW.home_name = '실패'
            BEGIN
                SELECT RAISE(ABORT, 'test-token: 공개할 수 없는 SQLite 메시지');
            END
            """
        )

    minute = 0

    class CaptureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return START + timedelta(minutes=minute)

    def next_response(**_kwargs):
        nonlocal minute
        minute += 1
        name = "실패" if minute == 1 else "복구"
        response = httpx.Response(
            200,
            json={
                "results": [
                    {"id": event_id, "time": start, "home": {"name": name}}
                    for event_id in ("1", "2")
                ]
                + [{"id": "undated"}]
            },
            request=httpx.Request("GET", "https://example.test"),
        )
        response.elapsed = timedelta(milliseconds=1)
        return response

    def check_failed_batch(_seconds):
        assert _get_json("/api/events") == normal_listing

    monkeypatch.setenv("BETS_API_TOKEN", "test-token")
    monkeypatch.setenv("BETS_API_BASE_URL", "https://example.test")
    monkeypatch.setattr(collector, "datetime", CaptureClock)
    monkeypatch.setattr(collector, "get_event_view", next_response)
    monkeypatch.setattr(cli.time, "sleep", check_failed_batch)
    result = CliRunner().invoke(
        app, ["watch", "--event-ids", "1,2,undated", "--max-cycles", "2"]
    )

    assert result.exit_code == 0, result.output
    assert minute == 2
    warning = "⚠️ 경기 목록 갱신 실패"
    assert result.stderr.count(warning) == 1
    assert warning not in result.stdout
    assert "test-token" not in result.output
    assert "SQLite 제약 조건 위반" in result.stderr
    assert "SQLITE_CONSTRAINT_TRIGGER" in result.stderr
    assert "갱신 대상 경기 ID: 1, 2" in result.stderr
    snapshot_id = "20261027T113100000000Z_capture"
    metadata = Path(f"data/metadata/event-view/2026-10-27/{snapshot_id}.json")
    assert str(metadata) in result.stderr
    assert metadata.is_file()
    assert Path(json.loads(metadata.read_text())["raw_file_path"]).is_file()
    for event_id in ("1", "2", "undated"):
        assert _get_json(f"/api/events/{event_id}/snapshots/{snapshot_id}")[0] == 200
    assert [
        game["home_name"] for game in json.loads(_get_json("/api/events")[1])["events"]
    ] == [
        "복구",
        "복구",
    ]


def test_rebuild_rechecks_restored_and_added_observations(archive, monkeypatch):
    start = int(START.timestamp())
    _capture(0, {"time": start}, event_id="existing")
    _, _, missing = _capture(1, {"time": start}, event_id="restored")
    original_raw = missing.read_bytes()
    missing.unlink()
    _rebuild_game_list()
    assert json.loads(_get_json("/api/events")[1])["partial"] is True

    read_text = Path.read_text
    restored = False

    def restore_after_read_failure(path, *args, **kwargs):
        nonlocal restored
        if path == missing.resolve() and not restored:
            restored = True
            with pytest.raises(FileNotFoundError):
                read_text(path, *args, **kwargs)
            missing.write_bytes(original_raw)
            _capture(2, {"time": start}, event_id="added")
            raise FileNotFoundError(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", restore_after_read_failure)
    _rebuild_game_list()

    assert restored
    listing = json.loads(_get_json("/api/events")[1])
    assert [game["event_id"] for game in listing["events"]] == [
        "added",
        "existing",
        "restored",
    ]
    assert listing["partial"] is False


def test_capture_saved_after_final_scan_waits_until_rebuild_is_published(
    archive, monkeypatch
):
    start = int(START.timestamp())
    _capture(0, {"time": start}, event_id="existing")
    _rebuild_game_list()
    _capture(1, {"time": start}, event_id="unindexed")
    original_listing = _get_json("/api/events")
    rebuild_thread = current_thread()
    writer_started = Event()
    connect = sqlite3.connect

    def observe_connection(*args, **kwargs):
        database = connect(*args, **kwargs)
        if current_thread() != rebuild_thread:
            database.set_trace_callback(
                lambda sql: writer_started.set() if sql == "BEGIN IMMEDIATE" else None
            )
        return database

    iterdir = Path.iterdir
    scans = 0
    pending: Future[collector.CaptureResult] | None = None
    with ThreadPoolExecutor(max_workers=1) as executor:

        def collect_after_final_scan(path):
            nonlocal scans, pending
            children = list(iterdir(path))
            if path == Path("data/observations/event-view"):
                scans += 1
                if scans == 2:
                    pending = executor.submit(
                        _collect_games,
                        monkeypatch,
                        2,
                        {"id": "concurrent", "time": start},
                    )
                    assert writer_started.wait(3)
                    assert _get_json("/api/events") == original_listing
                    assert not pending.done()
            return iter(children)

        monkeypatch.setattr(sqlite3, "connect", observe_connection)
        monkeypatch.setattr(Path, "iterdir", collect_after_final_scan)
        _rebuild_game_list()
        assert pending is not None
        assert not pending.result(timeout=3).observation_save_failures

    listing = json.loads(_get_json("/api/events")[1])
    assert [game["event_id"] for game in listing["events"]] == [
        "concurrent",
        "existing",
        "unindexed",
    ]


def test_rebuild_publication_failure_preserves_previous_games_and_status(archive):
    start = int(START.timestamp())
    _capture(0, {"time": start}, event_id="original")
    _, _, missing = _capture(1, {"time": start}, event_id="restored")
    original_raw = missing.read_bytes()
    missing.unlink()
    _rebuild_game_list()
    original_listing = _get_json("/api/events")
    missing.write_bytes(original_raw)
    with closing(sqlite3.connect(GAME_LIST_DB)) as database:
        database.execute(
            """
            CREATE TRIGGER fail_publication BEFORE INSERT ON build_status
            BEGIN
                SELECT RAISE(ABORT, '게시 실패 주입');
            END
            """
        )

    result = CliRunner().invoke(app, ["rebuild-event-view-game-list"])

    assert result.exit_code == 1
    assert "경기 목록을 구축하지 못했습니다" in result.stderr
    assert _get_json("/api/events") == original_listing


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
    assert _get_json("/api/events/1/timeline", method="POST")[0] == 404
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
    _rebuild_game_list()
    Path("data/observations").rename("observations")
    Path("data/raw").rename("raw")
    Path("data/metadata").rename("metadata")
    original_database = GAME_LIST_DB.read_bytes()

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
    assert GAME_LIST_DB.read_bytes() == original_database
    assert list(GAME_LIST_DB.parent.iterdir()) == [GAME_LIST_DB]


def test_event_list_displays_korean_sport_names(archive):
    noon = int(datetime(2026, 12, 1, 3, tzinfo=UTC).timestamp())
    _capture(0, {"time": noon, "sport_id": "16"}, event_id="1")
    _capture(1, {"time": noon, "sport_id": "1"}, event_id="2")
    _capture(2, {"time": noon, "sport_id": "1"}, event_id="3")
    _capture(3, {"time": noon, "sport_id": "unknown"}, event_id="4")
    _capture(4, {"sport_id": "18"}, event_id="3")
    _capture(5, {"time": noon, "sport_id": None}, event_id="5")
    _rebuild_game_list()

    status, body = _get_json("/api/events?date=2026-12-01")

    assert status == 200
    games = json.loads(body)["events"]
    assert {game["event_id"]: game["sport_name"] for game in games} == {
        "1": "야구",
        "2": "축구",
        "3": "축구",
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


def test_event_list_keeps_schedule_and_names_from_the_same_valid_snapshot(archive):
    midnight = int(datetime(2026, 12, 1, 15, tzinfo=UTC).timestamp())
    _capture(0, {"time": midnight - 600})
    _capture(1, {"time": midnight + 600})
    _capture(2, {"time": midnight + 600, "home": {"name": "당시 홈팀"}})
    observation, _, _ = _capture(3, {"time": True, "home": {"name": "정정 홈팀"}})
    observation.rename(observation.with_name("earlier_filename.json"))
    _rebuild_game_list()

    status, body = _get_json("/api/events?date=2026-12-01")
    assert status == 200
    assert json.loads(body)["events"] == []

    status, body = _get_json("/api/events?date=2026-12-02")
    assert status == 200
    (game,) = json.loads(body)["events"]
    assert game["event_id"] == "13360209"
    assert game["scheduled_at"] == "2026-12-02T00:10:00+09:00"
    assert game["home_name"] == "당시 홈팀"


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
    _rebuild_game_list()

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
    _rebuild_game_list()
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


@pytest.mark.parametrize("database_state", ["missing", "corrupt", "unbuilt"])
def test_unavailable_game_list_returns_503_and_leaves_event_details_available(
    archive, database_state
):
    observation, _, _ = _capture(0, {"time": 1764558000})
    if database_state != "missing":
        GAME_LIST_DB.parent.mkdir(parents=True)
        if database_state == "corrupt":
            GAME_LIST_DB.write_bytes(b"invalid sqlite database")
        else:
            with closing(sqlite3.connect(GAME_LIST_DB)) as database:
                database.execute(
                    "CREATE TABLE build_status (id INTEGER, read_failures INTEGER)"
                )

    status, body = _get_json("/api/events")
    assert status == 503
    assert json.loads(body) == {"error": "경기 목록 조회 실패"}
    assert GAME_LIST_DB.exists() == (database_state != "missing")
    assert _get_json("/api/events/13360209/timeline")[0] == 200
    assert _get_json(f"/api/events/13360209/snapshots/{observation.stem}")[0] == 200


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
    _rebuild_game_list()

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


def test_rebuild_and_integer_capture_feed_game_list_timeline_and_comparison(
    archive, monkeypatch
):
    start = int(datetime(2026, 10, 27, 14, 50, tzinfo=UTC).timestamp())
    first, _, _ = _capture(209, {"time": start, "time_status": "1"})
    _rebuild_game_list()
    status, body = _get_json("/api/events?date=2026-10-27")
    assert status == 200
    (original,) = json.loads(body)["events"]
    assert original["home_name"] == "팀명 미상"

    latest = _collect_games(
        monkeypatch,
        211,
        {
            "id": 13360209,
            "sport_id": "16",
            "time": start,
            "time_status": "3",
            "home": {"name": "서울"},
        },
    )
    last_id = latest.metadata_file_path.stem
    status, body = _get_json("/api/events?date=2026-10-27")
    assert status == 200
    (game,) = json.loads(body)["events"]
    assert game["home_name"] == "서울"

    path = f"/api/events/{game['event_id']}"
    status, body = _get_json(f"{path}/timeline")
    assert status == 200
    assert [row["snapshot_id"] for row in json.loads(body)["rows"]] == [
        first.stem,
        last_id,
    ]
    status, body = _get_json(f"{path}/snapshots/{last_id}")
    assert status == 200
    assert json.loads(json.loads(body)["event_json"])["time_status"] == "3"

    comparison = CliRunner().invoke(app, ["compare", "--event-id", "13360209"])
    assert comparison.exit_code == 0, comparison.output
    assert "$.id: string → integer" in comparison.stdout
    assert not Path("data/changes/event-view").exists()
