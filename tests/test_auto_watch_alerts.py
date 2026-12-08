import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest

from scorenow_api_observer.auto_watch.alerts import AutoWatchAlerts
from scorenow_api_observer.auto_watch.models import AutoWatchActiveEvent
from scorenow_api_observer.auto_watch.operations_check import check_operations_alerts
from scorenow_api_observer.discord_alert_state import DiscordAlertState
from scorenow_api_observer.event_view.models import CaptureMetadata
from scorenow_api_observer.event_view.response import EventViewResponseIssue

START = datetime(2026, 11, 19, 4, tzinfo=UTC)


def check_alerts(tmp_path, send, at):
    return check_operations_alerts(
        now=at,
        delivery=DiscordAlertState(send, tmp_path / "legacy-alerts"),
        health_db_path=tmp_path / "alerts.sqlite3",
        request_base_directory=tmp_path / "requests",
        legacy_base_directory=tmp_path / "legacy-requests",
    )


def event(event_id, sport="football"):
    return AutoWatchActiveEvent(
        event_id=event_id,
        sport_code=sport,
        league_id="1",
        league_label="league",
        scheduled_at_utc=START,
        added_at=START,
    )


def metadata(cycle, requested, missing):
    return CaptureMetadata(
        captured_at=START + timedelta(minutes=cycle),
        endpoint="/v1/event/view",
        provider="betsapi",
        http_method="GET",
        response_analysis_status="completed",
        requested_event_ids=requested,
        returned_event_ids=[
            event_id for event_id in requested if event_id not in missing
        ],
        response_issues=[
            EventViewResponseIssue("missing_requested_event", event_id, [])
            for event_id in missing
        ],
        http_status_code=200,
        elapsed_ms=0,
        response_size_bytes=0,
        content_type=None,
        raw_file_path="raw.json",
    )


def test_single_missing_needs_three_consecutive_cycles_and_resets_when_returned(
    tmp_path,
    systemd_state,
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    sent = []

    def send(title, description, **kwargs):
        sent.append((title, description))
        return "123"

    alerts = AutoWatchAlerts(
        db_path=tmp_path / "alerts.sqlite3", legacy_directory=tmp_path
    )
    events = {"A": event("A")}
    alerts.response(metadata(1, ["A"], []), cycle=1, events=events)
    for cycle in (2, 3, 5, 6, 6):
        alerts.response(metadata(cycle, ["A"], ["A"]), cycle=cycle, events=events)
    assert check_alerts(tmp_path, send, START + timedelta(minutes=6)).sent_count == 0
    for cycle in (7, 8):
        alerts.response(metadata(cycle, ["A"], ["A"]), cycle=cycle, events=events)
    assert sent == []
    assert check_alerts(tmp_path, send, START + timedelta(minutes=8)).sent_count == 1
    assert "경기 A" in sent[0][1]
    assert "13:01:00 KST" in sent[0][1]
    alerts.response(metadata(9, ["A"], []), cycle=9, events=events)
    for cycle in (10, 11, 12):
        alerts.response(metadata(cycle, ["A"], ["A"]), cycle=cycle, events=events)
    assert check_alerts(tmp_path, send, START + timedelta(minutes=12)).sent_count == 1
    assert "13:09:00 KST" in sent[1][1]


def test_two_missing_events_alert_immediately_and_repeated_absence_is_deduplicated(
    tmp_path,
    systemd_state,
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    sent = []

    def send(title, description, **kwargs):
        sent.append(description)
        return "123"

    alerts = AutoWatchAlerts(
        db_path=tmp_path / "alerts.sqlite3", legacy_directory=tmp_path
    )
    events = {event_id: event(event_id) for event_id in ("A", "B")}
    for cycle in (1, 2, 3):
        if cycle == 2:
            alerts = AutoWatchAlerts(
                db_path=tmp_path / "alerts.sqlite3", legacy_directory=tmp_path
            )
        alerts.response(
            metadata(cycle, ["A", "B"], ["A", "B"]), cycle=cycle, events=events
        )
    assert sent == []
    assert check_alerts(tmp_path, send, START + timedelta(minutes=3)).sent_count == 1
    assert "경기 A" in sent[0] and "경기 B" in sent[0]


def test_missing_alert_registration_retries_after_database_write_failure(
    tmp_path, systemd_state, caplog
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    path = tmp_path / "alerts.sqlite3"
    path.mkdir()
    alerts = AutoWatchAlerts(db_path=path, legacy_directory=tmp_path)
    games = {event_id: event(event_id) for event_id in ("A", "B")}
    alerts.response(metadata(1, ["A", "B"], ["A", "B"]), cycle=1, events=games)
    assert "알림을 저장하지 못했습니다" in caplog.text
    path.rmdir()

    alerts.response(metadata(2, ["A", "B"], ["A", "B"]), cycle=2, events=games)
    assert (
        check_alerts(
            tmp_path, lambda *_: "123", START + timedelta(minutes=2)
        ).sent_count
        == 1
    )


def test_operations_retries_same_missing_alert_and_saves_confirmation(
    tmp_path, systemd_state
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    path = tmp_path / "alerts.sqlite3"
    alerts = AutoWatchAlerts(db_path=path, legacy_directory=tmp_path)
    games = {event_id: event(event_id) for event_id in ("A", "B")}
    alerts.response(metadata(1, ["A", "B"], ["A", "B"]), cycle=1, events=games)
    sent = []

    def send(title, description):
        sent.append((title, description))
        return "123" if len(sent) == 2 else None

    assert check_alerts(tmp_path, send, START + timedelta(minutes=1)).sent_count == 0
    alerts.response(metadata(2, ["A", "B"], ["A", "B"]), cycle=2, events=games)
    assert check_alerts(tmp_path, send, START + timedelta(seconds=90)).sent_count == 0
    assert check_alerts(tmp_path, send, START + timedelta(minutes=2)).sent_count == 1
    assert sent[0] == sent[1]
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT message_id, sent_at, attempt_count FROM health_alert"
        ).fetchall() == [("123", "2026-11-19T04:02:00.000000+00:00", 2)]


def test_collection_can_register_while_operations_waits_for_discord(
    tmp_path, systemd_state
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    path = tmp_path / "alerts.sqlite3"
    alerts = AutoWatchAlerts(db_path=path, legacy_directory=tmp_path)
    games = {event_id: event(event_id) for event_id in ("A", "B", "C", "D")}
    alerts.response(metadata(1, ["A", "B"], ["A", "B"]), cycle=1, events=games)
    sending, release = Event(), Event()

    def send(title, description):
        sending.set()
        assert release.wait(timeout=5)
        return "123"

    at = START + timedelta(minutes=2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        check = pool.submit(check_alerts, tmp_path, send, at)
        try:
            assert sending.wait(timeout=5)
            registration = pool.submit(
                alerts.response,
                metadata(2, ["C", "D"], ["C", "D"]),
                cycle=2,
                events=games,
            )
            registration.result(timeout=3)
        finally:
            release.set()
        assert check.result(timeout=5).sent_count == 1

    def send_new(title, description):
        assert "경기 C" in description and "경기 D" in description
        return "456"

    assert check_alerts(tmp_path, send_new, at).sent_count == 1


def test_delivery_error_on_one_alert_does_not_skip_the_next(tmp_path, systemd_state):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    alerts = AutoWatchAlerts(
        db_path=tmp_path / "alerts.sqlite3",
        legacy_directory=tmp_path,
    )
    games = {event_id: event(event_id) for event_id in ("A", "B", "C", "D")}
    for cycle, ids in enumerate((["A", "B"], ["C", "D"]), start=1):
        alerts.response(metadata(cycle, ids, ids), cycle=cycle, events=games)

    def send(title, description):
        if "경기 A" in description:
            raise RuntimeError("private webhook URL")
        return "123"

    result = check_alerts(tmp_path, send, START + timedelta(minutes=2))
    assert result.sent_count == 1
    assert len(result.failures) == 1
    assert "private" not in result.failures[0].error_message


@pytest.mark.parametrize("recover_while_sending", [False, True])
def test_repeated_failure_recovery_respects_warning_confirmation(
    tmp_path, systemd_state, recover_while_sending
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    path = tmp_path / "alerts.sqlite3"
    messages = []

    def send(title, description):
        messages.append(title)
        if recover_while_sending and "반복 실패" in title:
            recover()
        return "123"

    alerts = AutoWatchAlerts(db_path=path, legacy_directory=tmp_path)
    for cycle in range(1, 4):
        alerts.finish_cycle(
            now=START + timedelta(minutes=cycle),
            transient_failure="연결 실패",
            normal_collection=False,
            active_event_ids={"A"},
        )

    def recover():
        alerts.finish_cycle(
            now=START + timedelta(minutes=4),
            transient_failure=None,
            normal_collection=True,
            active_event_ids={"A"},
        )

    assert messages == []
    if not recover_while_sending:
        recover()
    check_alerts(tmp_path, send, START + timedelta(minutes=4))
    check_alerts(tmp_path, send, START + timedelta(minutes=5))
    check_alerts(tmp_path, send, START + timedelta(minutes=6))
    if recover_while_sending:
        assert messages == ["⚠️ Event View 수집 반복 실패", "ℹ️ Event View 수집 복구"]
    else:
        assert messages == []
        with sqlite3.connect(path) as db:
            assert db.execute(
                "SELECT cancelled_at IS NOT NULL FROM health_alert"
            ).fetchall() == [(1,)]


def test_repeated_failure_adopts_legacy_warning_and_allows_a_new_outage(
    tmp_path, systemd_state
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    path = tmp_path / "alerts.sqlite3"
    legacy = DiscordAlertState(
        lambda title, description, **kwargs: "old-message", tmp_path / "legacy-alerts"
    )
    assert legacy.notify("auto-watch:event-view-failures", "기존 경고", "")
    alerts = AutoWatchAlerts(db_path=path, legacy_directory=legacy.directory)
    messages = []

    def send(title, description):
        messages.append(title)
        return "123"

    def observe(cycle, failure):
        at = START + timedelta(minutes=cycle)
        alerts.finish_cycle(
            now=at,
            transient_failure=failure,
            normal_collection=failure is None,
            active_event_ids={"A"},
        )
        check_alerts(tmp_path, send, at)

    for cycle in range(1, 4):
        observe(cycle, "HTTP 503")
    assert messages == []
    observe(4, None)
    assert messages == ["ℹ️ Event View 수집 복구"]
    alerts = AutoWatchAlerts(db_path=path, legacy_directory=legacy.directory)
    for cycle in range(5, 8):
        observe(cycle, "연결 실패")
    assert messages == ["ℹ️ Event View 수집 복구", "⚠️ Event View 수집 반복 실패"]


def test_time_status_two_waits_for_thirty_minutes_after_schedule_and_continuous_observations(
    tmp_path,
    systemd_state,
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    sent = []

    def send(title, description, **kwargs):
        sent.append((title, description))
        return "123"

    alerts = AutoWatchAlerts(
        db_path=tmp_path / "alerts.sqlite3", legacy_directory=tmp_path
    ).matches
    match = event("A")
    match.scheduled_at_utc = START + timedelta(minutes=15)

    def observe(cycle, minutes, status):
        alerts.observe(
            match,
            {"time_status": status},
            observed_at=START + timedelta(minutes=minutes),
            cycle=cycle,
        )

    observe(1, 0, 2)
    observe(2, 44, "2")
    assert check_alerts(tmp_path, send, START + timedelta(minutes=44)).sent_count == 0
    observe(3, 45, "2")
    observe(4, 46, "2")
    assert check_alerts(tmp_path, send, START + timedelta(minutes=46)).sent_count == 1
    assert "시간 미정" in sent[0][0]

    observe(5, 47, 0)
    observe(6, 48, 2)
    observe(8, 80, 2)
    assert check_alerts(tmp_path, send, START + timedelta(minutes=80)).sent_count == 0
    observe(9, 110, 2)
    assert check_alerts(tmp_path, send, START + timedelta(minutes=110)).sent_count == 1


def test_match_status_transition_and_extra_period_alerts_survive_restart(
    tmp_path, systemd_state
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    sent = []

    def send(title, description, **kwargs):
        sent.append((title, description))
        return "123"

    def new_alerts():
        return AutoWatchAlerts(
            db_path=tmp_path / "alerts.sqlite3", legacy_directory=tmp_path
        ).matches

    def check():
        return check_alerts(tmp_path, send, START).sent_count

    football = event("A")
    football.last_time_status = 3
    football.finished_detected_at = START
    baseball = event("B", "baseball")
    alerts = new_alerts()
    alerts.observe(
        football,
        {"time_status": "1", "timer": {"md": "3"}},
        observed_at=START,
        cycle=1,
    )
    assert sent == []
    assert check() == 2
    assert {item[0] for item in sent} == {
        "ℹ️ 축구 연장 후반 최초 관측",
        "⚠️ 종료 경기에서 경기 중 상태 관측",
    }
    assert any("3 → 1" in item[1] for item in sent)
    alerts.observe(football, {"time_status": "7"}, observed_at=START, cycle=2)
    alerts.observe(football, {"time_status": 7}, observed_at=START, cycle=3)
    assert check() == 1

    scores = {"7": {"home": "3"}, "8": {"home": "", "away": None}}
    alerts.observe(
        baseball,
        {"time_status": 1, "extra": {"numberofperiods": "7"}, "scores": scores},
        observed_at=START,
        cycle=3,
    )
    assert check() == 0
    scores["8"]["away"] = 0
    alerts.observe(
        baseball,
        {"time_status": 1, "extra": {"numberofperiods": 7}, "scores": scores},
        observed_at=START,
        cycle=4,
    )
    assert check() == 1
    assert any("8회 점수" in item[1] for item in sent)

    alerts = new_alerts()
    alerts.observe(football, {"time_status": 7}, observed_at=START, cycle=1)
    assert check() == 0
    alerts.observe(
        football,
        {"time_status": 1, "timer": {"md": 2}},
        observed_at=START,
        cycle=2,
    )
    assert check() == 0
    football.last_time_status = 1
    for cycle in (3, 4):
        alerts.observe(
            football,
            {"time_status": 1, "timer": {"md": "4"}},
            observed_at=START,
            cycle=cycle,
        )
    assert check() == 1
    assert sent[-1][0] == "ℹ️ 축구 승부차기 최초 관측"
    scores["10"] = {"home": 2}
    alerts.observe(
        baseball,
        {"time_status": 1, "extra": {"numberofperiods": 7}, "scores": scores},
        observed_at=START,
        cycle=4,
    )
    assert check() == 0


def test_legacy_match_observations_suppress_duplicates_until_a_new_status(
    tmp_path, systemd_state
):
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    path = tmp_path / "alerts.sqlite3"
    legacy = DiscordAlertState(
        lambda title, description, **kwargs: "old-message", tmp_path / "legacy-alerts"
    )
    assert legacy.notify("match:A:status", "기존 경기 상태", "", episode="7")
    assert legacy.notify("match:A:penalties", "기존 승부차기", "")
    assert legacy.notify(
        "match:A:resumed", "기존 종료 전이", "", episode=START.isoformat()
    )

    match = event("A")
    match.last_time_status = 3
    match.finished_detected_at = START
    alerts = AutoWatchAlerts(db_path=path, legacy_directory=legacy.directory).matches
    messages = []

    def send(title, description):
        messages.append((title, description))
        return "123"

    alerts.observe(match, {"time_status": 7}, observed_at=START, cycle=1)
    assert check_alerts(tmp_path, send, START).sent_count == 0
    alerts.observe(match, {"time_status": 3}, observed_at=START, cycle=2)
    alerts.observe(
        match,
        {"time_status": 1, "timer": {"md": 4}},
        observed_at=START,
        cycle=3,
    )
    alerts.observe(match, {"time_status": 7}, observed_at=START, cycle=4)
    assert check_alerts(tmp_path, send, START).sent_count == 1
    assert "time_status=7" in messages[-1][1]

    match.last_time_status = 7
    alerts = AutoWatchAlerts(db_path=path, legacy_directory=legacy.directory).matches
    alerts.observe(match, {"time_status": 7}, observed_at=START, cycle=1)
    assert check_alerts(tmp_path, send, START).sent_count == 0

    alerts.observe(match, {"time_status": 0}, observed_at=START, cycle=2)
    later = START + timedelta(minutes=1)
    alerts.observe(match, {"time_status": 7}, observed_at=later, cycle=3)
    alerts.observe(match, {"time_status": 0}, observed_at=later, cycle=4)
    assert check_alerts(tmp_path, send, later).sent_count == 1
    assert "13:01:00 KST" in messages[-1][1]
    assert "time_status=7" in messages[-1][1]
