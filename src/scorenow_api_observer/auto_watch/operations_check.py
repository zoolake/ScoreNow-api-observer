import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from jinja2 import TemplateError

from scorenow_api_observer.auto_watch.config import (
    AUTO_WATCH_CONFIG_PATH,
    AutoWatchRequestLimits,
    AutoWatchServiceHealth,
    load_auto_watch_config,
)
from scorenow_api_observer.auto_watch.heartbeat import (
    AUTO_WATCH_HEARTBEAT_PATH,
    load_auto_watch_heartbeat,
)
from scorenow_api_observer.auto_watch.service_health import (
    SERVICE_HEALTH_DB_PATH,
    observe_service_health,
    send_service_health_alerts,
)
from scorenow_api_observer.auto_watch.status import (
    ApiRequestRecord,
    Sport,
    StatusReadFailure,
    alert_time,
    current_hour_window,
    latest_valid_rate_limit_records,
    load_request_records,
    request_completion_time,
    sport_request_counts,
)
from scorenow_api_observer.auto_watch.systemd import (
    AUTO_WATCH_UNIT,
    read_auto_watch_service,
)
from scorenow_api_observer.bets_api_request_log import (
    BETS_API_REQUEST_LOG_DIRECTORY,
    RequestCategory,
)
from scorenow_api_observer.discord_alert_state import DiscordAlertState
from scorenow_api_observer.event_view.request_log import (
    EVENT_VIEW_REQUEST_LOG_DIRECTORY,
)
from scorenow_api_observer.operations_storage import lock_operations_file


@dataclass(frozen=True)
class OperationsCheck:
    sent_count: int
    failures: list[StatusReadFailure]


def check_operations_alerts(
    *,
    now: datetime,
    delivery: DiscordAlertState,
    clock: Callable[[], datetime] | None = None,
    health_db_path: Path = SERVICE_HEALTH_DB_PATH,
    heartbeat_path: Path = AUTO_WATCH_HEARTBEAT_PATH,
    config_path: Path = AUTO_WATCH_CONFIG_PATH,
    request_base_directory: Path = BETS_API_REQUEST_LOG_DIRECTORY,
    legacy_base_directory: Path = EVENT_VIEW_REQUEST_LOG_DIRECTORY,
) -> OperationsCheck:
    failures: list[StatusReadFailure] = []
    try:
        config = load_auto_watch_config(config_path)
    except (OSError, ValueError) as error:
        failures.append(StatusReadFailure("요청 한도 설정", config_path, str(error)))
        config = None
    health_config = (
        config.service_health if config is not None else AutoWatchServiceHealth()
    )
    try:
        with lock_operations_file(health_db_path.with_suffix(".lock")):
            sent_count = _check_service_health(
                health_db_path=health_db_path,
                heartbeat_path=heartbeat_path,
                delivery=delivery,
                clock=clock if clock is not None else lambda: now,
                reminder_interval_minutes=health_config.reminder_interval_minutes,
                failures=failures,
            )
    except OSError, sqlite3.Error, TemplateError, ValueError, KeyError, TypeError:
        failures.append(
            StatusReadFailure(
                "서비스 상태 알림",
                health_db_path,
                "Auto-watch 서비스 상태 알림을 처리하지 못했습니다.",
            )
        )
        sent_count = 0
    if config is not None:
        start, end = current_hour_window(now)
        records = [
            record
            for record in load_request_records(
                windows=((start, end),),
                failures=failures,
                request_base_directory=request_base_directory,
                legacy_base_directory=legacy_base_directory,
            )
            if start <= record.requested_at < end and record.requested_at <= now
        ]
        sent_count += _check_request_limits(
            start=start,
            end=end,
            now=now,
            records=records,
            limits=config.request_limits,
            delivery=delivery,
        )
    return OperationsCheck(sent_count, failures)


def _check_service_health(
    *,
    health_db_path: Path,
    heartbeat_path: Path,
    delivery: DiscordAlertState,
    clock: Callable[[], datetime],
    reminder_interval_minutes: int,
    failures: list[StatusReadFailure],
) -> int:
    try:
        service = read_auto_watch_service()
    except ValueError as error:
        failures.append(
            StatusReadFailure("systemd 상태", Path(AUTO_WATCH_UNIT), str(error))
        )
    else:
        heartbeat = None
        if service.state == "running":
            try:
                heartbeat = load_auto_watch_heartbeat(heartbeat_path)
            except OSError, ValueError:
                failures.append(
                    StatusReadFailure(
                        "서비스 상태 기록",
                        heartbeat_path,
                        "Auto-watch 실행 상태 파일을 읽지 못했습니다.",
                    )
                )
        try:
            observe_service_health(
                health_db_path,
                service,
                heartbeat=heartbeat,
                now=clock(),
                reminder_interval_minutes=reminder_interval_minutes,
            )
        except OSError, sqlite3.Error, ValueError:
            failures.append(
                StatusReadFailure(
                    "서비스 상태 기록",
                    health_db_path,
                    "Auto-watch 서비스 상태를 저장하지 못했습니다.",
                )
            )

    def report_delivery_failure() -> None:
        failures.append(
            StatusReadFailure(
                "운영 알림",
                health_db_path,
                "운영 알림 메시지를 만들거나 보내지 못했습니다.",
            )
        )

    return send_service_health_alerts(
        health_db_path,
        sender=delivery.sender,
        clock=clock,
        report_failure=report_delivery_failure,
    )


def _check_request_limits(
    *,
    start: datetime,
    end: datetime,
    now: datetime,
    records: list[ApiRequestRecord],
    limits: AutoWatchRequestLimits,
    delivery: DiscordAlertState,
) -> int:
    counts = sport_request_counts(records)
    limit_records = latest_valid_rate_limit_records(
        [
            record
            for record in records
            if record.rate_limit is not None
            and record.rate_limit.remaining is not None
            and request_completion_time(record) <= now
        ],
        window_end=end,
    )
    sports: tuple[tuple[Sport, str, int, RequestCategory], ...] = (
        ("football", "축구", limits.soccer_per_hour, "football_only"),
        ("baseball", "야구", limits.baseball_per_hour, "baseball_only"),
    )
    severities = (
        ("warning", "주의", "⚠️", limits.warning_percent),
        ("danger", "위험", "❌", limits.danger_percent),
    )
    episode = start.isoformat()
    sent = 0
    for sport, label, limit, category in sports:
        count = counts[sport]
        for severity, severity_label, icon, percent in severities:
            if 100 * count < percent * limit:
                continue
            description = (
                f"- 구간 {alert_time(start)} ~ {alert_time(end)}\n"
                f"- 로컬 요청 {count:,}/{limit:,}회 ({100 * count / limit:.1f}%)\n"
                f"- {severity_label} 기준 {percent}%"
            )
            rate_record = limit_records.get(category)
            if (
                rate_record is not None
                and rate_record.rate_limit is not None
                and rate_record.rate_limit.remaining is not None
            ):
                description += (
                    f"\n- API 남은 요청 {rate_record.rate_limit.remaining:,}회"
                )
            elif shared := _shared_remaining(limit_records):
                description += f"\n- {shared}"
            sent += delivery.notify(
                f"quota:{sport}:{severity}",
                f"{icon} {label} API 요청 한도 {severity_label}",
                description,
                episode=episode,
                can_replace=lambda previous: previous is None or previous < episode,
            )
    return sent


def _shared_remaining(records: dict[RequestCategory, ApiRequestRecord]) -> str | None:
    labels: tuple[tuple[RequestCategory, str], ...] = (
        ("mixed", "혼합"),
        ("unknown", "종목 분류 불가"),
    )
    candidates = [
        (record, label)
        for category, label in labels
        if (record := records.get(category)) is not None
    ]
    if not candidates:
        return None
    record, label = max(candidates, key=lambda entry: request_completion_time(entry[0]))
    if record.rate_limit is None or record.rate_limit.remaining is None:
        return None
    return f"API 남은 요청 {record.rate_limit.remaining:,}회 ({label} 응답)"
