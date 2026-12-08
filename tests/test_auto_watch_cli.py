from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from scorenow_api_observer import cli
from scorenow_api_observer.auto_watch import state as state_storage
from scorenow_api_observer.auto_watch.alerts import AutoWatchAlerts
from scorenow_api_observer.auto_watch.config import load_auto_watch_config
from scorenow_api_observer.auto_watch.lock import (
    AutoWatchAlreadyRunningError,
    AutoWatchLockMetadata,
)
from scorenow_api_observer.auto_watch.models import (
    AutoWatchActiveEvent,
    AutoWatchState,
)
from scorenow_api_observer.discord_alert_state import DiscordAlertState
from scorenow_api_observer.discord_webhook import DiscordWebhook
from scorenow_api_observer.settings import Settings
from scorenow_api_observer.upcoming.targets import UpcomingTarget


class _FakeSecret:
    def get_secret_value(self) -> str:
        return "test-token"


class _FakeSettings:
    bets_api_base_url = "https://example.test"
    bets_api_token = _FakeSecret()


def _active_event(
    *,
    event_id: str,
    sport_code: str,
    now: datetime,
) -> AutoWatchActiveEvent:
    return AutoWatchActiveEvent(
        event_id=event_id,
        sport_code=sport_code,
        league_id="94" if sport_code == "football" else "349",
        league_label="premier-league" if sport_code == "football" else "kbo",
        scheduled_at_utc=now + timedelta(minutes=5),
        added_at=now,
    )


def _capture_result(status_code: int, now: datetime):
    response = httpx.Response(
        status_code,
        json={"success": 1, "results": []},
        request=httpx.Request("GET", "https://example.test/v1/event/view"),
    )
    response.elapsed = timedelta(milliseconds=1)
    return SimpleNamespace(
        response=response,
        raw_file_path=Path("raw.json"),
        metadata_file_path=Path("metadata.json"),
        metadata=SimpleNamespace(
            response_analysis_status="completed",
            captured_at=now,
        ),
        observation_save_failures=[],
        event_observations=[],
    )


def _patch_storage(monkeypatch, tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(
        cli,
        "save_auto_watch_state",
        lambda state: state_storage.save_auto_watch_state(state, state_path),
    )


def test_auto_watch_start_summary_is_grouped_and_readable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli._print_auto_watch_start_summary(
        enabled_target_count=33,
        active_event_count=1,
        within_minutes=10,
        interval_seconds=300,
        candidate_check_interval_seconds=300,
        max_cycles=None,
    )

    output = capsys.readouterr().out
    assert "🤖 Auto-watch를 시작합니다." in output
    assert "[실행 설정]" in output
    assert "  • 수집 대상 리그: 33개" in output
    assert "  • Event View 수집 간격: 300초" in output
    assert "  • 실행 횟수 제한: 제한 없음" in output
    assert "[저장 파일]" in output
    assert "중복 실행 잠금: data/state/auto-watch/auto-watch.lock" in output
    assert "저장된 Discovery만 확인합니다" in output


def test_auto_watch_lock_conflict_exits_before_initialization(
    monkeypatch,
    tmp_path: Path,
) -> None:
    started_at = datetime(2026, 11, 17, 1, tzinfo=UTC)
    lock_error = AutoWatchAlreadyRunningError(
        file_path=tmp_path / "auto-watch.lock",
        metadata=AutoWatchLockMetadata(
            process_id=1234,
            started_at=started_at,
            host_name="oracle-vm",
        ),
    )

    def reject_second_process(**_kwargs):
        raise lock_error

    def fail_if_initialization_starts():
        raise AssertionError("중복 실행에서는 초기화를 시작하면 안 됩니다.")

    monkeypatch.setattr(
        cli,
        "acquire_auto_watch_process_lock",
        reject_second_process,
    )
    monkeypatch.setattr(
        cli,
        "load_upcoming_targets",
        fail_if_initialization_starts,
    )

    result = CliRunner().invoke(cli.app, ["auto-watch"])

    assert result.exit_code == 1
    assert "Auto-watch가 이미 실행 중입니다" in result.output
    assert "프로세스 ID: 1234" in result.output
    assert "시작 시각: 2026-11-17 10:00:00 KST" in result.output
    assert "실행 호스트: oracle-vm" in result.output


def test_auto_watch_candidate_summary_uses_multiple_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli._print_auto_watch_candidate_summary(
        target_dates=(date(2026, 11, 16),),
        discovery_file_count=43,
        selected_discovery_count=43,
        candidate_count=0,
        added_event_count=0,
        within_minutes=10,
    )

    assert capsys.readouterr().out == (
        "\n"
        "🔎 후보 확인 완료 — 대상 UTC 날짜: 2026-11-16\n"
        "  • 확인한 Discovery 파일: 43개\n"
        "  • 실제 사용한 최신 Discovery: 43개\n"
        "  • 10분 안에 시작할 경기: 0개\n"
        "  • 새로 추가한 경기: 0개\n"
    )


def test_auto_watch_refresh_scans_only_dates_touched_by_candidate_window(
    monkeypatch,
) -> None:
    now = datetime(2026, 11, 13, 23, 55, tzinfo=UTC)
    state = AutoWatchState(updated_at=now, active_events=[])
    received_target_dates: tuple[date, ...] | None = None
    received_target_keys: tuple[tuple[str, str, str], ...] | None = None

    def find_paths(*, target_dates, target_keys):
        nonlocal received_target_dates, received_target_keys
        received_target_dates = target_dates
        received_target_keys = tuple(target_keys)
        return []

    monkeypatch.setattr(
        cli,
        "load_upcoming_targets",
        lambda: [
            UpcomingTarget("16", "baseball", "349", "kbo", True),
            UpcomingTarget("1", "football", "6388", "uefa-super-cup", False),
        ],
    )
    monkeypatch.setattr(cli, "find_league_upcoming_discovery_paths", find_paths)

    added_event_ids = cli._refresh_auto_watch_candidates(
        state=state,
        now=now,
        within_minutes=10,
    )

    assert added_event_ids == []
    assert received_target_dates == (
        now.date(),
        (now + timedelta(days=1)).date(),
    )
    assert received_target_keys == (("baseball", "349", "kbo"),)


def test_auto_watch_detects_new_events_while_running_and_counts_mixed_request(
    monkeypatch,
    tmp_path: Path,
) -> None:
    current_time = datetime(2026, 11, 13, 1, tzinfo=UTC)
    state = AutoWatchState(updated_at=current_time, active_events=[])
    refresh_count = 0
    captured_batches: list[list[str]] = []

    def refresh_candidates(*, state, now, within_minutes):
        nonlocal refresh_count
        refresh_count += 1
        if refresh_count == 1:
            state.active_events.append(
                _active_event(event_id="B", sport_code="baseball", now=now)
            )
            state.updated_at = now
            return ["B"]
        state.active_events.append(
            _active_event(event_id="F", sport_code="football", now=now)
        )
        state.updated_at = now
        return ["F"]

    def capture_event_view(**kwargs):
        captured_batches.append(kwargs["requested_event_ids"])
        return _capture_result(200, current_time)

    def advance_time(seconds: float) -> None:
        nonlocal current_time
        current_time += timedelta(seconds=seconds)

    _patch_storage(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_refresh_auto_watch_candidates", refresh_candidates)
    monkeypatch.setattr(cli, "capture_event_view", capture_event_view)
    monkeypatch.setattr(cli, "_utc_now", lambda: current_time)
    monkeypatch.setattr(cli.time, "sleep", advance_time)

    completed = cli._run_auto_watch(
        settings=cast(Settings, _FakeSettings()),
        state=state,
        within_minutes=10,
        interval_seconds=1,
        candidate_check_interval_seconds=1,
        max_cycles=2,
        auto_watch_config=load_auto_watch_config(),
    )

    assert completed
    assert captured_batches == [["B"], ["B", "F"]]
    assert [event.event_id for event in state.active_events] == ["B", "F"]


@pytest.mark.parametrize("startup_failure", [False, True])
def test_auto_watch_leaves_known_stop_reason_for_operations_check(
    monkeypatch, tmp_path, systemd_state, startup_failure
):
    now = datetime(2026, 11, 19, 4, tzinfo=UTC)
    config = Path("config/auto_watch.yaml").read_text()
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    Path("config/auto_watch.yaml").write_text(config)
    monkeypatch.setenv("INVOCATION_ID", "a" * 32)
    monkeypatch.setattr(cli, "Settings", _FakeSettings)
    monkeypatch.setattr(cli, "_utc_now", lambda: now)
    monkeypatch.setattr(
        cli,
        "load_upcoming_targets",
        lambda: (
            []
            if startup_failure
            else [UpcomingTarget("1", "football", "94", "premier-league", True)]
        ),
    )
    monkeypatch.setattr(cli, "_refresh_auto_watch_candidates", lambda **kwargs: [])
    state_storage.save_auto_watch_state(
        AutoWatchState(
            updated_at=now,
            active_events=[_active_event(event_id="B", sport_code="baseball", now=now)],
        )
    )
    captures = []

    def capture_event_view(**kwargs):
        captures.append(kwargs)
        return _capture_result(429, now)

    monkeypatch.setattr(cli, "capture_event_view", capture_event_view)
    messages = []

    def send(title, description, **kwargs):
        messages.append((title, description))
        return "123"

    monkeypatch.setattr(cli, "load_discord_webhook", lambda: SimpleNamespace(send=send))
    runner = CliRunner()
    result = runner.invoke(cli.app, ["auto-watch", "--max-cycles", "2"])
    assert result.exit_code == (2 if startup_failure else 1), result.output
    assert len(captures) == (0 if startup_failure else 1)
    assert not messages

    systemd_state.write_text(
        f"LoadState=loaded\nActiveState=failed\nInvocationID={'a' * 32}\n"
        "Result=exit-code\nExecMainExitTimestamp=Thu 2026-11-19 04:00:00 UTC\n"
    )
    result = runner.invoke(cli.app, ["check-operations-alerts"])
    assert result.exit_code == 0, result.output
    (message,) = messages
    assert "수집 중단" in message[0]
    reason = (
        "자동 수집 대상 리그 없음" if startup_failure else "/v1/event/view HTTP 429"
    )
    assert reason in message[1]


def test_due_non_finished_event_saves_exception_before_removal(
    monkeypatch,
    tmp_path: Path,
    systemd_state,
) -> None:
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    now = datetime(2026, 11, 17, 1, tzinfo=UTC)
    event = _active_event(event_id="B", sport_code="baseball", now=now)
    event.last_time_status = 10
    event.status_policy_group = "temporarily_stopped"
    event.status_policy_started_at = now - timedelta(hours=2)
    event.last_capture_metadata_path = "metadata.json"
    state = AutoWatchState(updated_at=now, active_events=[event])
    saved_records = []
    sent = []

    _patch_storage(monkeypatch, tmp_path)

    def save_exception(record):
        saved_records.append(record)
        return tmp_path / "exception.json"

    monkeypatch.setattr(cli, "save_auto_watch_exception_record", save_exception)

    def send(title, description, **kwargs):
        assert len(saved_records) == 1
        sent.append((title, description))
        return "123"

    db_path = tmp_path / "alerts.sqlite3"
    alerts = AutoWatchAlerts(db_path=db_path, legacy_directory=tmp_path / "alerts")
    stopped_ids, exception_count, succeeded = cli._process_due_auto_watch_events(
        state=state,
        now=now,
        auto_watch_config=load_auto_watch_config(),
        alerts=alerts,
    )

    assert succeeded
    assert stopped_ids == ["B"]
    assert exception_count == 1
    assert len(saved_records) == 1
    assert saved_records[0].stop_time_status == 10
    assert saved_records[0].scheduled_at_kst.utcoffset() == timedelta(hours=9)
    assert state.active_events == []
    assert sent == []
    alerts.exception_saved(saved_records[0])
    result = cli.check_operations_alerts(
        now=now,
        delivery=DiscordAlertState(send, tmp_path / "alerts"),
        health_db_path=db_path,
        request_base_directory=tmp_path / "requests",
        legacy_base_directory=tmp_path / "legacy",
    )
    assert result.sent_count == 1
    assert len(sent) == 1
    assert "경기 B" in sent[0][1]
    assert "time_status=10" in sent[0][1]
    assert "2026-11-17 10:00:00 KST" in sent[0][1]


def test_exception_save_failure_keeps_event_with_fixed_stop_time(
    monkeypatch,
    tmp_path: Path,
    systemd_state,
) -> None:
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    now = datetime(2026, 11, 17, 1, tzinfo=UTC)
    event = _active_event(event_id="B", sport_code="baseball", now=now)
    event.last_time_status = 4
    event.status_policy_group = "closing"
    event.status_policy_started_at = now - timedelta(minutes=15)
    state = AutoWatchState(updated_at=now, active_events=[event])

    _patch_storage(monkeypatch, tmp_path)
    monkeypatch.setattr(
        cli,
        "save_auto_watch_exception_record",
        lambda _record: (_ for _ in ()).throw(OSError("disk unavailable")),
    )

    def send(title, description, **kwargs):
        raise AssertionError("예외 저장 실패는 경기 예외 종료 알림을 보내면 안 됩니다.")

    db_path = tmp_path / "alerts.sqlite3"
    alerts = AutoWatchAlerts(db_path=db_path, legacy_directory=tmp_path / "alerts")
    stopped_ids, exception_count, succeeded = cli._process_due_auto_watch_events(
        state=state,
        now=now,
        auto_watch_config=load_auto_watch_config(),
        alerts=alerts,
    )

    assert succeeded
    assert stopped_ids == []
    assert exception_count == 0
    assert len(state.active_events) == 1
    assert state.active_events[0].stop_decided_at == now

    loaded = state_storage.load_auto_watch_state(tmp_path / "state.json")
    assert loaded is not None
    assert loaded.active_events[0].stop_decided_at == now
    assert (
        cli.check_operations_alerts(
            now=now,
            delivery=DiscordAlertState(send, tmp_path / "alerts"),
            health_db_path=db_path,
            request_base_directory=tmp_path / "requests",
            legacy_base_directory=tmp_path / "legacy",
        ).sent_count
        == 0
    )


def test_auto_watch_alert_counts_failed_cycles_and_recovers_after_webhook_error(
    monkeypatch,
    tmp_path,
    systemd_state,
):
    now = datetime(2026, 11, 19, 4, tzinfo=UTC)
    state = AutoWatchState(
        updated_at=now,
        active_events=[
            _active_event(event_id=str(i), sport_code="football", now=now)
            for i in range(11)
        ],
    )
    _patch_storage(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "_refresh_auto_watch_candidates", lambda **kwargs: [])
    monkeypatch.setattr(cli, "_utc_now", lambda: now)
    systemd_state.write_text("LoadState=loaded\nActiveState=inactive\n")
    captures = 0
    messages = []

    def capture_event_view(**kwargs):
        nonlocal captures
        captures += 1
        if captures <= 8:
            if captures % 2 == 1:
                raise httpx.ConnectError("연결 실패")
            return _capture_result(503, now)
        result = _capture_result(200, now)
        result.metadata.http_status_code = 200
        result.metadata.returned_event_ids = kwargs["requested_event_ids"]
        result.metadata.response_issues = []
        return result

    def transport(request):
        messages.append((captures, request.content.decode()))
        if len(messages) == 1:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, json={"id": "123"})

    webhook = DiscordWebhook(
        SecretStr("https://discord.example/api/webhooks/123/private"),
        httpx.MockTransport(transport),
    )
    alerts = AutoWatchAlerts(
        db_path=tmp_path / "alerts.sqlite3",
        legacy_directory=tmp_path / "alerts",
    )

    def check():
        cli.check_operations_alerts(
            now=now,
            delivery=DiscordAlertState(webhook.send, tmp_path / "alerts"),
            health_db_path=tmp_path / "alerts.sqlite3",
            request_base_directory=tmp_path / "requests",
            legacy_base_directory=tmp_path / "legacy",
        )

    def wait_for_next_cycle(_seconds):
        nonlocal now
        check()
        now += timedelta(minutes=1)

    monkeypatch.setattr(cli.time, "sleep", wait_for_next_cycle)
    monkeypatch.setattr(cli, "capture_event_view", capture_event_view)
    assert cli._run_auto_watch(
        settings=cast(Settings, _FakeSettings()),
        state=state,
        within_minutes=10,
        interval_seconds=1,
        candidate_check_interval_seconds=300,
        max_cycles=6,
        auto_watch_config=load_auto_watch_config(),
        alerts=alerts,
    )
    check()
    assert captures == 12
    assert [capture for capture, _ in messages] == [6, 8, 10]
    assert "3주기" in messages[0][1]
    assert messages[1][1] == messages[0][1]
    assert "수집 복구" in messages[2][1]


def test_operations_sends_recovery_after_current_invocation_collects_successfully(
    monkeypatch, tmp_path, systemd_state
):
    now = datetime(2026, 11, 19, 4, tzinfo=UTC)
    config = Path("config/auto_watch.yaml").read_text()
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    Path("config/auto_watch.yaml").write_text(config)
    monkeypatch.setattr(cli, "Settings", _FakeSettings)
    monkeypatch.setattr(cli, "_utc_now", lambda: now)
    monkeypatch.setattr(
        cli,
        "load_upcoming_targets",
        lambda: [UpcomingTarget("1", "football", "94", "premier-league", True)],
    )
    monkeypatch.setattr(cli, "_refresh_auto_watch_candidates", lambda **kwargs: [])

    def capture_event_view(**kwargs):
        result = _capture_result(200, now)
        result.metadata.http_status_code = 200
        result.metadata.returned_event_ids = kwargs["requested_event_ids"]
        result.metadata.response_issues = []
        return result

    monkeypatch.setattr(cli, "capture_event_view", capture_event_view)
    messages = []

    def send(title, description, **kwargs):
        messages.append(title)
        return "123"

    monkeypatch.setattr(cli, "load_discord_webhook", lambda: SimpleNamespace(send=send))
    runner = CliRunner()

    def check():
        result = runner.invoke(cli.app, ["check-operations-alerts"])
        assert result.exit_code == 0, result.output

    def collect(invocation_id, *, has_games):
        monkeypatch.setenv("INVOCATION_ID", invocation_id)
        events = (
            [_active_event(event_id="A", sport_code="football", now=now)]
            if has_games
            else []
        )
        state_storage.save_auto_watch_state(
            AutoWatchState(updated_at=now, active_events=events)
        )
        result = runner.invoke(cli.app, ["auto-watch", "--max-cycles", "1"])
        assert result.exit_code == 0, result.output

    failing, current, previous = ("a" * 32, "b" * 32, "c" * 32)
    systemd_state.write_text(
        f"LoadState=loaded\nActiveState=failed\nInvocationID={failing}\n"
        "Result=exit-code\nExecMainExitTimestamp=Thu 2026-11-19 04:00:00 UTC\n"
    )
    check()
    assert messages == ["❌ Auto-watch 수집 중단"]

    now += timedelta(minutes=1)
    collect(previous, has_games=True)
    collect(current, has_games=False)
    systemd_state.write_text(
        f"LoadState=loaded\nActiveState=active\nSubState=running\nInvocationID={current}\n"
    )
    check()
    assert messages == ["❌ Auto-watch 수집 중단"]

    DiscordAlertState(lambda title, description, **kwargs: "456").notify(
        "auto-watch:interruption", "이전 버전 중단 알림", ""
    )
    now += timedelta(minutes=1)
    collect(current, has_games=True)
    assert messages == ["❌ Auto-watch 수집 중단"]
    check()
    check()
    assert messages == ["❌ Auto-watch 수집 중단", "ℹ️ Auto-watch 수집 복구"]
