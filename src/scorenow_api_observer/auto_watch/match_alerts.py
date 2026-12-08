import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from scorenow_api_observer.auto_watch.models import AutoWatchActiveEvent
from scorenow_api_observer.auto_watch.service_health import (
    record_match_alert_status,
    record_observation_alert,
)
from scorenow_api_observer.event_view.watching import normalize_time_status

UNSCHEDULED_STATUS_PERIOD = timedelta(minutes=30)
logger = logging.getLogger(__name__)


class MatchAlerts:
    def __init__(self, db_path: Path, legacy_directory: Path):
        self.db_path = db_path
        self.legacy_directory = legacy_directory
        self._last_status: dict[str, int] = {}
        self._recorded_status: dict[str, tuple[int, bool]] = {}
        self._unscheduled: dict[str, tuple[datetime, int]] = {}

    def keep_active(self, event_ids: set[str]) -> None:
        self._last_status = {
            event_id: status
            for event_id, status in self._last_status.items()
            if event_id in event_ids
        }
        self._unscheduled = {
            event_id: observation
            for event_id, observation in self._unscheduled.items()
            if event_id in event_ids
        }
        self._recorded_status = {
            event_id: state
            for event_id, state in self._recorded_status.items()
            if event_id in event_ids
        }

    def observe(
        self,
        event: AutoWatchActiveEvent,
        data: dict[str, object],
        *,
        observed_at: datetime,
        cycle: int,
    ) -> None:
        status = normalize_time_status(data.get("time_status"))
        prefix = f"match:{event.event_id}"

        if status != 2:
            self._unscheduled.pop(event.event_id, None)
        if status is not None:
            self._observe_status(event, status, observed_at, cycle, prefix)

        if event.sport_code == "football":
            period = normalize_time_status(_object_field(data.get("timer"), "md"))
            if period in (2, 3, 4):
                kind = "penalties" if period == 4 else "extra-time"
                self._register(
                    f"{prefix}:{kind}",
                    "football_period",
                    observed_at,
                    {"event_id": event.event_id, "period": period},
                )
        if event.sport_code == "baseball" and status == 1:
            inning = _first_extra_inning(data)
            if inning is not None:
                self._register(
                    f"{prefix}:extra-innings",
                    "baseball_extra_innings",
                    observed_at,
                    {"event_id": event.event_id, "inning": inning},
                )

    def _observe_status(
        self,
        event: AutoWatchActiveEvent,
        status: int,
        observed_at: datetime,
        cycle: int,
        prefix: str,
    ) -> None:
        previous = self._last_status.get(event.event_id)
        self._last_status[event.event_id] = status
        alertable = status not in (0, 1, 3)
        if status == 2:
            start, previous_cycle = self._unscheduled.get(
                event.event_id, (observed_at, cycle)
            )
            if previous_cycle < cycle - 1:
                start = observed_at
            self._unscheduled[event.event_id] = (start, cycle)
            alertable = (
                observed_at - max(start, event.scheduled_at_utc)
                >= UNSCHEDULED_STATUS_PERIOD
            )

        if self._recorded_status.get(event.event_id) != (status, alertable):
            try:
                record_match_alert_status(
                    self.db_path,
                    legacy_directory=self.legacy_directory,
                    event_id=event.event_id,
                    status=status,
                    observed_at=observed_at,
                    alertable=alertable,
                )
            except OSError, sqlite3.Error, ValueError:
                logger.warning("⚠️ 경기 상태 알림을 저장하지 못했습니다.")
            else:
                self._recorded_status[event.event_id] = (status, alertable)

        if status == 1 and (
            previous == 3 or (previous is None and event.last_time_status == 3)
        ):
            ended_at = event.finished_detected_at or observed_at
            self._register(
                f"{prefix}:resumed",
                "match_resumed",
                observed_at,
                {"event_id": event.event_id},
                episode=ended_at,
            )

    def _register(
        self,
        key: str,
        kind: str,
        observed_at: datetime,
        data: dict[str, object],
        *,
        episode: str | datetime = "sent",
    ) -> None:
        try:
            record_observation_alert(
                self.db_path,
                legacy_directory=self.legacy_directory,
                key=key,
                kind=kind,
                observed_at=observed_at,
                data=data,
                episode=episode,
            )
        except OSError, sqlite3.Error, ValueError:
            logger.warning("⚠️ 경기 관측 알림을 저장하지 못했습니다.")


def _object_field(value: object, key: str) -> object:
    return value.get(key) if isinstance(value, dict) else None


def _first_extra_inning(data: dict[str, object]) -> int | None:
    regular = normalize_time_status(_object_field(data.get("extra"), "numberofperiods"))
    scores = data.get("scores")
    if regular is None or regular < 1 or not isinstance(scores, dict):
        return None
    innings: list[int] = []
    for key, score in scores.items():
        inning = normalize_time_status(key)
        if inning is None or inning <= regular:
            continue
        for side in ("home", "away"):
            points = normalize_time_status(_object_field(score, side))
            if points is not None and points >= 0:
                innings.append(inning)
                break
    return min(innings, default=None)
