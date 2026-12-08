import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest

from scorenow_api_observer.auto_watch.heartbeat import (
    new_auto_watch_heartbeat,
    save_auto_watch_heartbeat,
    touch_auto_watch_heartbeat,
)
from scorenow_api_observer.auto_watch.operations_check import check_operations_alerts
from scorenow_api_observer.auto_watch.service_health import record_successful_collection
from scorenow_api_observer.bets_api_request_log import (
    EventViewRequestDetails,
    RateLimitSnapshot,
    RequestedEvent,
    finish_bets_api_request,
    start_bets_api_request,
)
from scorenow_api_observer.discord_alert_state import DiscordAlertState

START = datetime(2026, 11, 19, 4, tzinfo=UTC)


FAILED_RUN = "a" * 32
CURRENT_RUN = "b" * 32


def service_snapshot(active, invocation_id, *, result="success"):
    return (
        f"LoadState=loaded\nActiveState={active}\nInvocationID={invocation_id}\n"
        f"SubState={'running' if active == 'active' else active}\nResult={result}\n"
        "ExecMainCode=1\nExecMainStatus=1\n"
        "ExecMainExitTimestamp=Thu 2026-11-19 04:00:00 UTC\n"
    )


def check_health(tmp_path, send, now, **paths):
    return check_operations_alerts(
        now=now,
        delivery=DiscordAlertState(send, tmp_path / "alerts"),
        health_db_path=tmp_path / "health.sqlite3",
        heartbeat_path=tmp_path / "heartbeat.json",
        request_base_directory=tmp_path / "requests",
        legacy_base_directory=tmp_path / "legacy",
        **paths,
    )


@pytest.mark.parametrize("old_heartbeat", [False, True])
def test_failed_service_sends_interruption_once_without_current_heartbeat(
    tmp_path, systemd_state, old_heartbeat
):
    if old_heartbeat:
        save_auto_watch_heartbeat(
            new_auto_watch_heartbeat(
                now=START - timedelta(hours=1), interval_seconds=120, process_id=101
            ),
            tmp_path / "heartbeat.json",
        )
    systemd_state.write_text(service_snapshot("failed", FAILED_RUN, result="exit-code"))
    messages = []

    def send(title, description, **kwargs):
        messages.append((title, description))
        return "123"

    assert check_health(tmp_path, send, START).sent_count == 1
    assert check_health(tmp_path, send, START + timedelta(minutes=1)).sent_count == 0
    assert messages == [
        (
            "❌ Auto-watch 수집 중단",
            (
                "- 오류 종료 시각 2026-11-19 13:00:00 KST\n"
                "- systemd 종료 결과 exit-code · 종료 코드 1"
            ),
        )
    ]


def test_manual_stop_does_not_send_interruption(tmp_path, systemd_state):
    systemd_state.write_text(service_snapshot("inactive", FAILED_RUN))

    def send(title, description, **kwargs):
        pytest.fail(title)

    check = check_health(tmp_path, send, START)
    assert check.sent_count == 0
    assert check.failures == []


def test_check_quota_thresholds_and_rate_limit_reset_each_hour(tmp_path, systemd_state):
    systemd_state.write_text(service_snapshot("inactive", FAILED_RUN))
    config = tmp_path / "auto_watch.yaml"
    config.write_text(
        Path("config/auto_watch.yaml").read_text().replace("3600", "10"),
        encoding="utf-8",
    )
    requests = tmp_path / "requests"
    request = EventViewRequestDetails(
        requested_events=[RequestedEvent(event_id="A", sport_code="football")]
    )
    messages = []

    def send(title, description, **kwargs):
        messages.append((title, description))
        return "123"

    def record(when, *, remaining=None, reset=None):
        handle = start_bets_api_request(
            request=request,
            requested_at=when,
            base_directory=requests,
        )
        if remaining is not None:
            finish_bets_api_request(
                handle=handle,
                completed_at=when,
                outcome="completed",
                http_status_code=200,
                rate_limit=RateLimitSnapshot(remaining=remaining, reset_at=reset),
            )

    def check(at):
        return check_operations_alerts(
            now=at,
            config_path=config,
            health_db_path=tmp_path / "health.sqlite3",
            delivery=DiscordAlertState(send, tmp_path / "alerts"),
            heartbeat_path=tmp_path / "heartbeat.json",
            request_base_directory=requests,
            legacy_base_directory=tmp_path / "legacy",
        )

    end = START + timedelta(hours=1)
    now = START + timedelta(minutes=5)
    for _ in range(6):
        record(START)
    record(START, remaining=2, reset=end)
    assert check(now).sent_count == 0
    record(START + timedelta(minutes=1), remaining=123, reset=end + timedelta(hours=1))
    assert check(now).sent_count == 1
    assert "주의" in messages[-1][0]
    assert "8/10회 (80.0%)" in messages[-1][1]
    assert "API 남은 요청 2회" in messages[-1][1]
    assert check(now).sent_count == 0
    record(START + timedelta(minutes=2), remaining=0, reset=end)
    assert check(now).sent_count == 1
    assert "위험" in messages[-1][0]
    assert "9/10회 (90.0%)" in messages[-1][1]
    assert "API 남은 요청 0회" in messages[-1][1]
    assert check(now).sent_count == 0

    assert check(end).sent_count == 0
    for _ in range(9):
        record(end)
    assert check(end).sent_count == 2
    assert "14:00:00 KST" in messages[-1][1]
    assert "남은 요청" not in messages[-1][1]
    assert check(end).sent_count == 0


def test_systemd_read_failure_still_sends_pending_and_quota(tmp_path, systemd_state):
    systemd_state.write_text(service_snapshot("failed", FAILED_RUN, result="exit-code"))
    assert check_health(tmp_path, lambda *args: None, START).sent_count == 0

    systemd_state.unlink()
    config = tmp_path / "auto_watch.yaml"
    config.write_text(Path("config/auto_watch.yaml").read_text().replace("3600", "1"))
    start_bets_api_request(
        request=EventViewRequestDetails(
            requested_events=[RequestedEvent(event_id="A", sport_code="football")]
        ),
        requested_at=START,
        base_directory=tmp_path / "requests",
    )
    messages = []

    def send(title, description, **kwargs):
        messages.append(title)
        return "123"

    result = check_health(
        tmp_path, send, START + timedelta(minutes=1), config_path=config
    )
    assert result.sent_count == 3
    assert len(result.failures) == 1
    assert "systemd" in result.failures[0].error_message
    assert messages == [
        "❌ Auto-watch 수집 중단",
        "⚠️ 축구 API 요청 한도 주의",
        "❌ 축구 API 요청 한도 위험",
    ]


@pytest.mark.parametrize("failed_after_delay", [False, True])
def test_only_current_running_invocation_can_delay_and_resume(
    tmp_path, systemd_state, failed_after_delay
):
    systemd_state.write_text(service_snapshot("active", CURRENT_RUN))
    path = tmp_path / "heartbeat.json"
    heartbeat = new_auto_watch_heartbeat(
        now=START, interval_seconds=120, process_id=101, invocation_id=FAILED_RUN
    )
    save_auto_watch_heartbeat(heartbeat, path)
    messages = []

    def send(title, description, **kwargs):
        messages.append((title, description))
        return "123"

    assert check_health(tmp_path, send, START + timedelta(seconds=241)).sent_count == 0
    heartbeat.invocation_id = CURRENT_RUN
    save_auto_watch_heartbeat(heartbeat, path)
    assert check_health(tmp_path, send, START + timedelta(seconds=240)).sent_count == 0
    assert check_health(tmp_path, send, START + timedelta(seconds=241)).sent_count == 1
    assert check_health(tmp_path, send, START + timedelta(seconds=300)).sent_count == 0
    assert messages[0][0] == "⚠️ Auto-watch 처리 지연"
    assert "마지막 처리 시각 2026-11-19 13:00:00 KST" in messages[0][1]

    resumed_at = START + timedelta(seconds=301)
    if failed_after_delay:
        systemd_state.write_text(
            service_snapshot("failed", CURRENT_RUN, result="exit-code").replace(
                "04:00:00", "04:05:01"
            )
        )
        expected = "❌ Auto-watch 수집 중단"
    else:
        expected = "ℹ️ Auto-watch 처리 재개"
    touch_auto_watch_heartbeat(heartbeat, now=resumed_at)
    save_auto_watch_heartbeat(heartbeat, path)
    assert check_health(tmp_path, send, resumed_at).sent_count == 1
    assert messages[-1][0] == expected
    assert check_health(tmp_path, send, resumed_at).sent_count == 0


@pytest.mark.parametrize("interval", [30, 10])
def test_reminders_follow_confirmations_and_share_outage_across_failed_runs(
    tmp_path, systemd_state, interval
):
    config = Path("config/auto_watch.yaml")
    if interval != 30:
        custom_config = tmp_path / "auto_watch.yaml"
        custom_config.write_text(
            config.read_text().replace(
                "reminder_interval_minutes: 30",
                f"reminder_interval_minutes: {interval}",
            )
        )
        config = custom_config
    messages = []

    def send(title, description, **kwargs):
        messages.append((title, description))
        return "123"

    def check(minutes):
        return check_health(
            tmp_path, send, START + timedelta(minutes=minutes), config_path=config
        )

    systemd_state.write_text(service_snapshot("failed", FAILED_RUN, result="exit-code"))
    assert check(0).sent_count == 1
    systemd_state.write_text(
        service_snapshot("failed", CURRENT_RUN, result="timeout").replace(
            "04:00:00", "04:01:00"
        )
    )
    assert check(interval - 1).sent_count == 0
    assert check(interval).sent_count == 1
    assert check(interval).sent_count == 0
    assert messages[-1][0] == "⚠️ Auto-watch 수집 중단 지속"
    assert f"장애 경과 {interval}분" in messages[-1][1]
    assert "timeout" in messages[-1][1]

    systemd_state.write_text(service_snapshot("active", "c" * 32))
    assert check(interval * 4).sent_count == 1
    assert check(interval * 4).sent_count == 0
    assert "정상 수집 확인 대기" in messages[-1][1]
    assert len(messages) == 3


def test_recovery_cancels_an_unconfirmed_reminder(tmp_path, systemd_state):
    messages = []
    systemd_state.write_text(service_snapshot("failed", FAILED_RUN, result="exit-code"))

    def send(title, description, **kwargs):
        messages.append(title)
        return None if title == "⚠️ Auto-watch 수집 중단 지속" else "123"

    assert check_health(tmp_path, send, START).sent_count == 1
    later = START + timedelta(minutes=30)
    assert check_health(tmp_path, send, later).sent_count == 0

    recovered_at = later + timedelta(minutes=1)
    record_successful_collection(
        CURRENT_RUN, completed_at=recovered_at, path=tmp_path / "health.sqlite3"
    )
    systemd_state.write_text(service_snapshot("active", CURRENT_RUN))
    assert check_health(tmp_path, send, recovered_at).sent_count == 1
    assert check_health(tmp_path, send, later + timedelta(hours=2)).sent_count == 0
    assert messages == [
        "❌ Auto-watch 수집 중단",
        "⚠️ Auto-watch 수집 중단 지속",
        "ℹ️ Auto-watch 수집 복구",
    ]


def test_retry_updates_same_alert_with_discord_confirmation(tmp_path, systemd_state):
    systemd_state.write_text(service_snapshot("failed", FAILED_RUN, result="exit-code"))
    messages = []

    def send(title, description, **kwargs):
        messages.append((title, description))
        return None if len(messages) == 1 else "321"

    assert check_health(tmp_path, send, START).sent_count == 0
    assert check_health(tmp_path, send, START + timedelta(seconds=59)).sent_count == 0
    retried_at = START + timedelta(minutes=1)
    assert check_health(tmp_path, send, retried_at).sent_count == 1
    assert len(messages) == 2
    assert messages[0] == messages[1]
    with sqlite3.connect(tmp_path / "health.sqlite3") as db:
        [(message_id, sent_at, attempts)] = db.execute(
            "SELECT message_id, sent_at, attempt_count FROM health_alert"
        ).fetchall()
    assert (message_id, datetime.fromisoformat(sent_at), attempts) == (
        "321",
        retried_at,
        2,
    )


def test_unconfirmed_interruption_is_cancelled_at_recovery(tmp_path, systemd_state):
    systemd_state.write_text(service_snapshot("failed", FAILED_RUN, result="exit-code"))
    assert (
        check_health(tmp_path, lambda title, description: None, START).sent_count == 0
    )

    recovered_at = START + timedelta(minutes=1)
    record_successful_collection(
        CURRENT_RUN, completed_at=recovered_at, path=tmp_path / "health.sqlite3"
    )
    systemd_state.write_text(service_snapshot("active", CURRENT_RUN))

    def send(title, description, **kwargs):
        pytest.fail(title)

    assert check_health(tmp_path, send, recovered_at).sent_count == 0
    with sqlite3.connect(tmp_path / "health.sqlite3") as db:
        [(cancelled_at,)] = db.execute(
            "SELECT cancelled_at FROM health_alert"
        ).fetchall()
    assert datetime.fromisoformat(cancelled_at) == recovered_at


def test_overlapping_checks_serialize_sends_without_blocking_collector(
    tmp_path, systemd_state
):
    systemd_state.write_text(service_snapshot("failed", FAILED_RUN, result="exit-code"))
    waiting_for_discord, confirm, second_check_started = Event(), Event(), Event()
    attempts = []

    def send(title, description, **kwargs):
        attempts.append(title)
        waiting_for_discord.set()
        assert confirm.wait(timeout=5)
        return "321"

    def second_check():
        second_check_started.set()
        return check_health(tmp_path, send, START)

    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(check_health, tmp_path, send, START)
        try:
            assert waiting_for_discord.wait(timeout=3)
            second = pool.submit(second_check)
            assert second_check_started.wait(timeout=3)
            write = pool.submit(
                record_successful_collection,
                CURRENT_RUN,
                completed_at=START + timedelta(minutes=1),
                path=tmp_path / "health.sqlite3",
            )
            write.result(timeout=2)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.2)
            assert attempts == ["❌ Auto-watch 수집 중단"]
        finally:
            confirm.set()
        assert first.result(timeout=3).sent_count == 1
        assert second.result(timeout=3).sent_count == 0
        assert attempts == ["❌ Auto-watch 수집 중단"]
