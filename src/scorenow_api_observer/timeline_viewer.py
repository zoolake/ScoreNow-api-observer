import json
import re
from collections import defaultdict
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from scorenow_api_observer.event_view.storage import (
    OBSERVATION_DIRECTORY,
    find_event_observation_paths,
    find_event_observation_paths_for_event,
    load_event_observation,
    load_json_file,
    resolve_archive_path,
)
from scorenow_api_observer.reporting.event_timeline import (
    TimelineRowKind,
    analyze_event_timeline,
    observed_event_sort_key,
)
from scorenow_api_observer.reporting.markdown import format_timeline_field_state
from scorenow_api_observer.reporting.models import ObservedEvent
from scorenow_api_observer.reporting.sources import resolve_observed_event
from scorenow_api_observer.reporting.timeline_config import load_timeline_fields_config
from scorenow_api_observer.sport_config import load_sport_codes_by_id

_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
_KST = ZoneInfo("Asia/Seoul")
_UNKNOWN_LEAGUE = "리그 미상"
_SPORT_NAMES = {"football": "축구", "baseball": "야구", "basketball": "농구"}


class InvalidTimelineIdError(ValueError):
    """경기 또는 스냅샷 ID를 조회에 사용할 수 없습니다."""


class SnapshotNotFoundError(FileNotFoundError):
    """요청한 경기의 스냅샷이 존재하지 않습니다."""


class FieldChangeView(TypedDict):
    path: str
    previous: str
    current: str


class TimelineRowView(TypedDict):
    snapshot_id: str
    captured_at: str
    kind: TimelineRowKind
    changes: list[FieldChangeView]
    failures: list[str]


class TimelineView(TypedDict):
    event_id: str
    rows: list[TimelineRowView]
    read_failures: list[dict[str, str]]
    comparison_error: str | None


class SnapshotView(TypedDict):
    event_id: str
    snapshot_id: str
    captured_at: str
    event_json: str


class EventSummary(TypedDict):
    event_id: str
    scheduled_at: str
    sport_name: str
    league_id: str | None
    league_name: str
    home_name: str
    away_name: str


class LeagueOption(TypedDict):
    id: str
    name: str


class EventListView(TypedDict):
    date: str | None
    events: list[EventSummary]
    leagues: list[LeagueOption]
    partial: bool


def _validated_id(value: str, label: str) -> str:
    value = value.strip()
    if _ID_PATTERN.fullmatch(value) is None:
        raise InvalidTimelineIdError(f"올바른 {label} 하나를 입력해 주세요.")
    return value


def _read_observed_event(
    path: Path,
    event_id: str,
    sport_codes_by_id: dict[str, str],
    *,
    read_json: Callable[[Path], Any] = load_json_file,
) -> ObservedEvent:
    observation = load_event_observation(
        resolve_archive_path(path, OBSERVATION_DIRECTORY)
    )
    if observation.event_id != event_id:
        raise ValueError("저장 기록의 경기 ID가 요청한 경기와 일치하지 않습니다.")
    event = resolve_observed_event(
        observation=observation,
        sport_code_by_id=sport_codes_by_id,
        restrict_to_archive=True,
        read_json=read_json,
    )
    if event.captured_at.utcoffset() is None:
        raise ValueError("저장 기록의 수집 시각에 시간대가 없습니다.")
    return event


def _scheduled_start(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value) is None:
        return None
    try:
        return datetime.fromtimestamp(int(value), UTC).astimezone(_KST)
    except (ValueError, OverflowError, OSError) as _error:
        return None


def _event_field(data: dict[str, Any], group: str, field: str) -> str | None:
    item = data.get(group)
    value = item.get(field) if isinstance(item, dict) else None
    if field == "id" and isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return (value.strip() or None) if isinstance(value, str) else None


def _league_options(events: list[EventSummary]) -> list[LeagueOption]:
    names_by_id: dict[str, str] = {}
    for event in events:
        league_id = event["league_id"]
        if (
            league_id is not None
            and names_by_id.get(league_id, _UNKNOWN_LEAGUE) == _UNKNOWN_LEAGUE
        ):
            names_by_id[league_id] = event["league_name"]
    return [
        LeagueOption(id=league_id, name=name)
        for league_id, name in sorted(
            names_by_id.items(), key=lambda item: (item[1].casefold(), item[0])
        )
    ]


def load_event_list(requested_date: date | None) -> EventListView:
    sport_codes: dict[str, str] = {}
    with suppress(OSError, ValueError):
        sport_codes = load_sport_codes_by_id()

    read_json = cache(load_json_file)
    snapshots_by_event: dict[str, list[ObservedEvent]] = defaultdict(list)
    partial = False
    for path in find_event_observation_paths():
        if path.parent.parent != OBSERVATION_DIRECTORY:
            continue
        try:
            event_id = _validated_id(path.parent.name, "경기 ID")
            event = _read_observed_event(
                path, event_id, sport_codes, read_json=read_json
            )
        except (OSError, ValueError, KeyError, TypeError) as _error:
            partial = True
            continue
        snapshots_by_event[event.event_id].append(event)

    scheduled_events: list[tuple[datetime, EventSummary]] = []
    for event_id, snapshots in snapshots_by_event.items():
        snapshots.sort(key=observed_event_sort_key, reverse=True)
        start = next(
            (
                time
                for snapshot in snapshots
                if (time := _scheduled_start(snapshot.event_data.get("time")))
                is not None
            ),
            None,
        )
        if start is None:
            continue
        latest = snapshots[0]
        data = latest.event_data
        summary = EventSummary(
            event_id=event_id,
            scheduled_at=start.isoformat(),
            sport_name=_SPORT_NAMES.get(latest.sport_code or "", "종목 미상"),
            league_id=_event_field(data, "league", "id"),
            league_name=_event_field(data, "league", "name") or _UNKNOWN_LEAGUE,
            home_name=_event_field(data, "home", "name") or "팀명 미상",
            away_name=_event_field(data, "away", "name") or "팀명 미상",
        )
        scheduled_events.append((start, summary))

    selected_date = requested_date or max(
        (start.date() for start, _ in scheduled_events), default=None
    )
    sorted_events = sorted(
        (
            (start, game)
            for start, game in scheduled_events
            if start.date() == selected_date
        ),
        key=lambda item: (item[0].astimezone(UTC), item[1]["event_id"]),
    )
    events = [game for _, game in sorted_events]
    return EventListView(
        date=selected_date.isoformat() if selected_date is not None else None,
        events=events,
        leagues=_league_options(events),
        partial=partial,
    )


def load_timeline_view(event_id: str) -> TimelineView:
    event_id = _validated_id(event_id, "경기 ID")
    resolve_archive_path(OBSERVATION_DIRECTORY / event_id, OBSERVATION_DIRECTORY)
    view = TimelineView(
        event_id=event_id, rows=[], read_failures=[], comparison_error=None
    )
    paths = find_event_observation_paths_for_event(event_id)
    if not paths:
        return view

    try:
        sport_codes = load_sport_codes_by_id()
    except (OSError, ValueError) as error:
        sport_codes = {}
        view["comparison_error"] = str(error)

    snapshots: list[tuple[str, ObservedEvent]] = []
    for path in paths:
        try:
            event = _read_observed_event(path, event_id, sport_codes)
        except (OSError, ValueError, KeyError, TypeError) as error:
            view["read_failures"].append(
                {"snapshot_id": path.stem, "message": str(error)}
            )
        else:
            snapshots.append((path.stem, event))
    if not snapshots:
        return view

    snapshots.sort(key=lambda item: observed_event_sort_key(item[1]))
    view["rows"] = [
        TimelineRowView(
            snapshot_id=snapshot_id,
            captured_at=event.captured_at.astimezone(UTC).isoformat(),
            kind="failed",
            changes=[],
            failures=[],
        )
        for snapshot_id, event in snapshots
    ]
    if view["comparison_error"] is not None:
        return view

    try:
        config = load_timeline_fields_config()
        analysis = analyze_event_timeline(
            observed_events=[event for _, event in snapshots],
            resolution_failures=[],
            event_id=event_id,
            paths_by_sport_code=config.paths_by_sport_code,
        )
    except (OSError, ValueError) as error:
        view["comparison_error"] = str(error)
        return view

    for row, comparison in zip(view["rows"], analysis.rows, strict=True):
        row["kind"] = comparison.kind
        row["changes"] = [
            FieldChangeView(
                path=change.path,
                previous=format_timeline_field_state(change.previous),
                current=format_timeline_field_state(change.current),
            )
            for change in comparison.changes
        ]
        row["failures"] = [failure.error_message for failure in comparison.failures]
    return view


def load_snapshot_view(event_id: str, snapshot_id: str) -> SnapshotView:
    event_id = _validated_id(event_id, "경기 ID")
    snapshot_id = _validated_id(snapshot_id, "스냅샷 ID")
    path = OBSERVATION_DIRECTORY / event_id / f"{snapshot_id}.json"
    resolve_archive_path(path, OBSERVATION_DIRECTORY)
    if not path.is_file():
        raise SnapshotNotFoundError("이 경기의 스냅샷을 찾을 수 없습니다.")

    event = _read_observed_event(path, event_id, {})
    return SnapshotView(
        event_id=event_id,
        snapshot_id=snapshot_id,
        captured_at=event.captured_at.astimezone(UTC).isoformat(),
        event_json=json.dumps(event.event_data, ensure_ascii=False, indent=2),
    )
