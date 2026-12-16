import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from typing import Any, Never, TypedDict

from pydantic import ValidationError

from scorenow_api_observer.event_view.game_list import (
    UNKNOWN_LEAGUE,
    EventSummary,
    read_game_list,
)
from scorenow_api_observer.event_view.models import EventObservation
from scorenow_api_observer.event_view.observation import (
    InvalidEventObservationReferenceError,
    extract_observed_event,
)
from scorenow_api_observer.event_view.storage import (
    METADATA_DIRECTORY,
    OBSERVATION_DIRECTORY,
    RAW_DATA_DIRECTORY,
    capture_file_name,
    find_event_observation_paths_for_event,
    load_capture_metadata,
    load_event_observation,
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
_CAPTURE_REFERENCE_MISMATCH = "선택한 수집 건과 저장 기록의 참조가 일치하지 않습니다."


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


class SnapshotCopyPayload(TypedDict):
    eventId: str
    snapshotId: str
    capturedAt: str
    rawResponse: str


@dataclass(frozen=True)
class SnapshotCapture:
    event_id: str
    snapshot_id: str
    captured_at: datetime
    raw_response: str
    event_data: dict[str, Any]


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


def _load_observation(path: Path, event_id: str) -> EventObservation:
    observation = load_event_observation(
        resolve_archive_path(path, OBSERVATION_DIRECTORY)
    )
    if observation.event_id != event_id:
        raise ValueError("저장 기록의 경기 ID가 요청한 경기와 일치하지 않습니다.")
    return observation


def _read_observed_event(
    path: Path,
    event_id: str,
    sport_codes_by_id: dict[str, str],
) -> ObservedEvent:
    event = resolve_observed_event(
        observation=_load_observation(path, event_id),
        sport_code_by_id=sport_codes_by_id,
        restrict_to_archive=True,
    )
    if event.captured_at.utcoffset() is None:
        raise ValueError("저장 기록의 수집 시각에 시간대가 없습니다.")
    return event


def _league_options(events: list[EventSummary]) -> list[LeagueOption]:
    names_by_id: dict[str, str] = {}
    for event in events:
        league_id = event["league_id"]
        if (
            league_id is not None
            and names_by_id.get(league_id, UNKNOWN_LEAGUE) == UNKNOWN_LEAGUE
        ):
            names_by_id[league_id] = event["league_name"]
    return [
        LeagueOption(id=league_id, name=name)
        for league_id, name in sorted(
            names_by_id.items(), key=lambda item: (item[1].casefold(), item[0])
        )
    ]


def load_event_list(requested_date: date | None) -> EventListView:
    selected_date, events, partial = read_game_list(requested_date)
    return EventListView(
        date=selected_date,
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


def load_snapshot_copy_payload(event_id: str, snapshot_id: str) -> SnapshotCopyPayload:
    try:
        capture = _load_snapshot(event_id, snapshot_id, require_matching_capture=True)
    except FileNotFoundError:
        raise
    except OSError:
        raise ValueError("스냅샷 저장 파일을 읽을 수 없습니다.") from None
    except InvalidEventObservationReferenceError:
        raise ValueError(
            "저장 원문의 경기 참조가 선택한 경기와 일치하지 않습니다."
        ) from None
    except ValidationError, KeyError, TypeError, OverflowError, RecursionError:
        raise ValueError("스냅샷 저장 기록의 형식이 올바르지 않습니다.") from None
    return SnapshotCopyPayload(
        eventId=capture.event_id,
        snapshotId=capture.snapshot_id,
        capturedAt=capture.captured_at.isoformat(),
        rawResponse=capture.raw_response,
    )


def _reject_non_json_number(value: str) -> Never:
    raise ValueError(f"JSON에서 허용하지 않는 숫자입니다. {value}")


def _load_snapshot(
    event_id: str, snapshot_id: str, *, require_matching_capture: bool
) -> SnapshotCapture:
    event_id = _validated_id(event_id, "경기 ID")
    snapshot_id = _validated_id(snapshot_id, "스냅샷 ID")
    filename = f"{snapshot_id}.json"

    def check_filename(path: Path) -> None:
        if require_matching_capture and path.name != filename:
            raise ValueError(_CAPTURE_REFERENCE_MISMATCH)

    path = resolve_archive_path(
        OBSERVATION_DIRECTORY / event_id / filename, OBSERVATION_DIRECTORY
    )
    check_filename(path)
    if not path.is_file():
        raise SnapshotNotFoundError("이 경기의 스냅샷을 찾을 수 없습니다.")

    try:
        observation = _load_observation(path, event_id)
    except FileNotFoundError:
        raise SnapshotNotFoundError("이 경기의 스냅샷을 찾을 수 없습니다.") from None
    metadata_path = resolve_archive_path(
        Path(observation.capture_metadata_file_path), METADATA_DIRECTORY
    )

    # 구형 메타데이터 로더가 원문을 먼저 읽어도 검증과 복사에는 같은 바이트를 사용합니다.
    @cache
    def read_text(path: Path) -> str:
        return path.read_bytes().decode("utf-8")

    def read_json(path: Path) -> Any:
        check_filename(path)
        label = "메타데이터를" if path == metadata_path else "원문을"
        try:
            return json.loads(
                read_text(path),
                parse_constant=_reject_non_json_number
                if require_matching_capture
                else None,
            )
        except FileNotFoundError:
            raise FileNotFoundError(f"저장된 {label} 찾을 수 없습니다.") from None
        except ValueError:
            raise ValueError(
                f"저장된 {label} UTF-8 JSON으로 읽을 수 없습니다."
            ) from None

    metadata = load_capture_metadata(
        metadata_path, raw_directory=RAW_DATA_DIRECTORY, read_json=read_json
    )
    if metadata.captured_at.utcoffset() is None:
        raise ValueError("저장 기록의 수집 시각에 시간대가 없습니다.")
    captured_at = metadata.captured_at.astimezone(UTC)
    raw_path = resolve_archive_path(Path(metadata.raw_file_path), RAW_DATA_DIRECTORY)
    if require_matching_capture:
        capture_date = captured_at.date().isoformat()
        if (
            filename != capture_file_name(captured_at)
            or metadata_path.parent != METADATA_DIRECTORY.resolve() / capture_date
            or raw_path.parent != RAW_DATA_DIRECTORY.resolve() / capture_date
        ):
            raise ValueError(_CAPTURE_REFERENCE_MISMATCH)
    event_data = extract_observed_event(
        observation=observation, response_json=read_json(raw_path)
    )
    return SnapshotCapture(
        event_id=event_id,
        snapshot_id=snapshot_id,
        captured_at=captured_at,
        raw_response=read_text(raw_path),
        event_data=event_data,
    )


def load_snapshot_view(event_id: str, snapshot_id: str) -> SnapshotView:
    capture = _load_snapshot(event_id, snapshot_id, require_matching_capture=False)
    return SnapshotView(
        event_id=capture.event_id,
        snapshot_id=capture.snapshot_id,
        captured_at=capture.captured_at.isoformat(),
        event_json=json.dumps(capture.event_data, ensure_ascii=False, indent=2),
    )
