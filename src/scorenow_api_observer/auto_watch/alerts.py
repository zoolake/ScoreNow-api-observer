import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from scorenow_api_observer.auto_watch.exceptions import AutoWatchExceptionRecord
from scorenow_api_observer.auto_watch.match_alerts import MatchAlerts
from scorenow_api_observer.auto_watch.models import AutoWatchActiveEvent
from scorenow_api_observer.auto_watch.service_health import (
    SERVICE_HEALTH_DB_PATH,
    record_event_view_health,
    record_missing_event_alerts,
    record_observation_alert,
)
from scorenow_api_observer.discord_alert_state import ALERT_STATE_DIRECTORY
from scorenow_api_observer.event_view.models import CaptureMetadata
from scorenow_api_observer.event_view.storage import (
    find_event_observation_paths_for_event,
    load_capture_metadata,
    load_event_observation,
)

CONSECUTIVE_FAILURE_CYCLES = 3
CONSECUTIVE_MISSING_CYCLES = 3
MISSING_EVENTS_PER_RESPONSE = 2
logger = logging.getLogger(__name__)


@dataclass
class MissingEvent:
    last_success_at: datetime | None
    last_missing_cycle: int = 0
    consecutive_cycles: int = 0


class AutoWatchAlerts:
    def __init__(
        self,
        *,
        db_path: Path = SERVICE_HEALTH_DB_PATH,
        legacy_directory: Path = ALERT_STATE_DIRECTORY,
    ):
        self.db_path = db_path
        self.legacy_directory = legacy_directory
        self.matches = MatchAlerts(db_path, self.legacy_directory)
        self._failure_cycles = 0
        self._missing: dict[str, MissingEvent] = {}
        self._last_success: dict[str, datetime] = {}
        self._returned: set[str] = set()

    def finish_cycle(
        self,
        *,
        now: datetime,
        transient_failure: str | None,
        normal_collection: bool,
        active_event_ids: set[str],
    ) -> None:
        self.matches.keep_active(active_event_ids)
        self._missing = {
            event_id: state
            for event_id, state in self._missing.items()
            if event_id in active_event_ids
        }
        self._last_success = {
            event_id: when
            for event_id, when in self._last_success.items()
            if event_id in active_event_ids
        }
        self._failure_cycles = (
            self._failure_cycles + 1 if transient_failure is not None else 0
        )
        if normal_collection or self._failure_cycles >= CONSECUTIVE_FAILURE_CYCLES:
            try:
                record_event_view_health(
                    self.db_path,
                    legacy_directory=self.legacy_directory,
                    observed_at=now,
                    failure=transient_failure,
                    consecutive_cycles=self._failure_cycles,
                )
            except OSError, sqlite3.Error, ValueError:
                logger.warning("⚠️ Event View 수집 장애 상태를 저장하지 못했습니다.")

    def response(
        self,
        metadata: CaptureMetadata,
        *,
        cycle: int,
        events: dict[str, AutoWatchActiveEvent],
    ) -> None:
        if not 200 <= metadata.http_status_code < 300:
            return
        returned = set(metadata.returned_event_ids) & events.keys()
        for event_id in returned:
            if event_id not in self._last_success or event_id in self._missing:
                self._returned.add(event_id)
            self._last_success[event_id] = metadata.captured_at
            self._missing.pop(event_id, None)

        missing_ids = dict.fromkeys(
            issue.event_id
            for issue in metadata.response_issues
            if issue.code == "missing_requested_event"
            and issue.event_id in events
            and issue.event_id is not None
        )
        to_register: dict[str, datetime | None] = {}
        for event_id in missing_ids:
            state = self._missing.get(event_id)
            if state is None:
                last_success = self._last_success.get(event_id)
                if last_success is None:
                    last_success = _read_last_success(events[event_id])
                state = self._missing[event_id] = MissingEvent(last_success)
            if state.last_missing_cycle != cycle:
                state.consecutive_cycles = (
                    state.consecutive_cycles + 1
                    if state.last_missing_cycle == cycle - 1
                    else 1
                )
                state.last_missing_cycle = cycle
            if (
                len(missing_ids) >= MISSING_EVENTS_PER_RESPONSE
                or state.consecutive_cycles >= CONSECUTIVE_MISSING_CYCLES
            ):
                to_register[event_id] = state.last_success_at
        if self._returned or to_register:
            try:
                record_missing_event_alerts(
                    self.db_path,
                    observed_at=metadata.captured_at,
                    returned=self._returned,
                    missing=to_register,
                )
            except OSError, sqlite3.Error:
                logger.warning("⚠️ 경기 누락 알림을 저장하지 못했습니다.")
            else:
                self._returned.clear()

    def exception_saved(self, record: AutoWatchExceptionRecord) -> None:
        try:
            record_observation_alert(
                self.db_path,
                legacy_directory=self.legacy_directory,
                key=f"exception:{record.event_id}:{record.stopped_at.isoformat()}",
                kind="match_exception",
                observed_at=record.stopped_at,
                data={"event_id": record.event_id, "status": record.stop_time_status},
            )
        except OSError, sqlite3.Error, ValueError:
            logger.warning("⚠️ 경기 수집 예외 종료 알림을 저장하지 못했습니다.")


def _read_last_success(event: AutoWatchActiveEvent) -> datetime | None:
    path = event.last_capture_metadata_path
    if path is not None:
        try:
            capture = load_capture_metadata(Path(path))
            if (
                200 <= capture.http_status_code < 300
                and event.event_id in capture.returned_event_ids
            ):
                return capture.captured_at
        except OSError, ValueError, KeyError, TypeError:
            pass
    try:
        paths = find_event_observation_paths_for_event(event.event_id)
    except OSError, ValueError:
        return None
    for observation_path in reversed(paths):
        try:
            observation = load_event_observation(observation_path)
            capture = load_capture_metadata(
                Path(observation.capture_metadata_file_path)
            )
        except OSError, ValueError, KeyError, TypeError:
            continue
        if (
            200 <= capture.http_status_code < 300
            and event.event_id in capture.returned_event_ids
        ):
            return capture.captured_at
    return None
