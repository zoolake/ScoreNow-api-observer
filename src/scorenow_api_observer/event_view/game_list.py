import errno
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple, TypedDict
from zoneinfo import ZoneInfo

from scorenow_api_observer.event_view.models import CaptureMetadata, EventObservation
from scorenow_api_observer.event_view.observation import extract_observed_event
from scorenow_api_observer.event_view.storage import (
    METADATA_DIRECTORY,
    OBSERVATION_DIRECTORY,
    RAW_DATA_DIRECTORY,
    load_capture_metadata,
    load_event_observation,
    load_json_file,
    resolve_archive_path,
)
from scorenow_api_observer.sport_classification import classify_event_sport
from scorenow_api_observer.sport_config import load_sport_codes_by_id

GAME_LIST_DATABASE = Path("data/state/event-view/game-list.sqlite3")
UNKNOWN_LEAGUE = "리그 미상"
_KST = ZoneInfo("Asia/Seoul")
_SPORT_NAMES = {"football": "축구", "baseball": "야구", "basketball": "농구"}
_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
_ARCHIVE_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, RecursionError)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS games (
        event_id TEXT PRIMARY KEY NOT NULL,
        game_date TEXT NOT NULL,
        scheduled_at TEXT NOT NULL,
        sport_name TEXT NOT NULL,
        league_id TEXT,
        league_name TEXT NOT NULL,
        home_name TEXT NOT NULL,
        away_name TEXT NOT NULL,
        captured_at TEXT NOT NULL,
        raw_path TEXT NOT NULL,
        result_index INTEGER NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS games_by_date
    ON games (game_date, scheduled_at, event_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS build_status (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        read_failures INTEGER NOT NULL CHECK (read_failures >= 0)
    )
    """,
)

_UPSERT = """
    INSERT INTO games VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT (event_id) DO UPDATE SET
        game_date = excluded.game_date,
        scheduled_at = excluded.scheduled_at,
        sport_name = excluded.sport_name,
        league_id = excluded.league_id,
        league_name = excluded.league_name,
        home_name = excluded.home_name,
        away_name = excluded.away_name,
        captured_at = excluded.captured_at,
        raw_path = excluded.raw_path,
        result_index = excluded.result_index
    WHERE (excluded.captured_at, excluded.raw_path, excluded.result_index)
        > (games.captured_at, games.raw_path, games.result_index)
"""


class _GameRow(NamedTuple):
    event_id: str
    game_date: str
    scheduled_at: str
    sport_name: str
    league_id: str | None
    league_name: str
    home_name: str
    away_name: str
    captured_at: str
    raw_path: str
    result_index: int


@dataclass(frozen=True)
class GameListBuild:
    game_count: int
    failure_counts: Counter[str]


class EventSummary(TypedDict):
    event_id: str
    scheduled_at: str
    sport_name: str
    league_id: str | None
    league_name: str
    home_name: str
    away_name: str


def read_game_list(
    requested_date: date | None,
) -> tuple[str | None, list[EventSummary], bool]:
    """선택 날짜와 경기, 구축 상태를 같은 읽기 시점에서 확인합니다."""
    uri = GAME_LIST_DATABASE.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as database:
        database.execute("BEGIN")
        status = database.execute(
            "SELECT read_failures FROM build_status WHERE id = 1"
        ).fetchone()
        if status is None:
            raise ValueError("경기 목록 구축 기록이 없습니다.")
        selected_date = (
            requested_date.isoformat()
            if requested_date is not None
            else database.execute("SELECT MAX(game_date) FROM games").fetchone()[0]
        )
        events = [
            EventSummary(
                event_id=event_id,
                scheduled_at=datetime.fromisoformat(start).astimezone(_KST).isoformat(),
                sport_name=sport_name,
                league_id=league_id,
                league_name=league_name,
                home_name=home_name,
                away_name=away_name,
            )
            for event_id, start, sport_name, league_id, league_name, home_name, away_name in database.execute(
                """
                SELECT event_id, scheduled_at, sport_name, league_id, league_name,
                    home_name, away_name
                FROM games
                WHERE game_date = ?
                ORDER BY scheduled_at, event_id
                """,
                (selected_date,),
            )
        ]
        return selected_date, events, status[0] > 0


def _scheduled_start(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value) is None:
        return None
    try:
        return datetime.fromtimestamp(int(value), UTC).astimezone(_KST)
    except ValueError, OverflowError, OSError:
        return None


def _event_field(data: dict[str, Any], group: str, field: str) -> str | None:
    item = data.get(group)
    value = item.get(field) if isinstance(item, dict) else None
    if field == "id" and isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return re.sub(r"[\ud800-\udfff]", "\ufffd", value.strip()) or None
    return None


def _make_game_row(
    observation: EventObservation,
    metadata: CaptureMetadata,
    event: dict[str, Any],
    sport_codes: dict[str, str],
) -> _GameRow | None:
    start = _scheduled_start(event.get("time"))
    if start is None:
        return None
    sport = classify_event_sport(event=event, sport_code_by_id=sport_codes)
    return _GameRow(
        event_id=observation.event_id,
        game_date=start.date().isoformat(),
        scheduled_at=start.astimezone(UTC).isoformat(),
        sport_name=_SPORT_NAMES.get(sport or "", "종목 미상"),
        league_id=_event_field(event, "league", "id"),
        league_name=_event_field(event, "league", "name") or UNKNOWN_LEAGUE,
        home_name=_event_field(event, "home", "name") or "팀명 미상",
        away_name=_event_field(event, "away", "name") or "팀명 미상",
        captured_at=metadata.captured_at.astimezone(UTC).isoformat(
            timespec="microseconds"
        ),
        raw_path=str(Path(metadata.raw_file_path)),
        result_index=observation.result_index,
    )


def _load_sport_codes() -> dict[str, str]:
    with suppress(OSError, ValueError):
        return load_sport_codes_by_id()
    return {}


def _archive_observations() -> tuple[set[Path], dict[Path, str]]:
    observations: set[Path] = set()
    failures: dict[Path, str] = {}
    try:
        directories = list(OBSERVATION_DIRECTORY.iterdir())
    except FileNotFoundError:
        return observations, failures
    except OSError:
        return observations, {OBSERVATION_DIRECTORY: "관측 폴더 읽기 실패"}

    for directory in directories:
        if not directory.is_dir(follow_symlinks=False):
            continue
        try:
            observations.update(
                path for path in directory.iterdir() if path.suffix == ".json"
            )
        except OSError:
            failures[directory] = "관측 폴더 읽기 실패"
    return observations, failures


def _read_capture(path: Path) -> tuple[CaptureMetadata, Any]:
    # 구형 메타데이터를 변환할 때 읽은 원문도 같은 Capture 안에서 재사용합니다.
    read_json = cache(load_json_file)
    metadata = load_capture_metadata(
        path, raw_directory=RAW_DATA_DIRECTORY, read_json=read_json
    )
    if metadata.captured_at.utcoffset() is None:
        raise ValueError("수집 시각에 시간대가 없습니다.")
    raw_path = resolve_archive_path(Path(metadata.raw_file_path), RAW_DATA_DIRECTORY)
    return metadata, read_json(raw_path)


def _rows_from_capture(
    metadata_path: Path,
    observations: list[tuple[Path, EventObservation]],
    sport_codes: dict[str, str],
    failures: dict[Path, str],
) -> Iterable[_GameRow]:
    try:
        metadata, response = _read_capture(metadata_path)
    except _ARCHIVE_READ_ERRORS:
        failures.update(
            (path, "수집 메타데이터 또는 원문 읽기 실패") for path, _ in observations
        )
        return
    for path, observation in observations:
        try:
            event = extract_observed_event(
                observation=observation, response_json=response
            )
            row = _make_game_row(observation, metadata, event, sport_codes)
        except (*_ARCHIVE_READ_ERRORS, OverflowError):
            failures[path] = "경기 관측 참조가 올바르지 않음"
        else:
            if row is not None:
                yield row


def _index_observations(
    database: sqlite3.Connection, paths: set[Path], sport_codes: dict[str, str]
) -> dict[Path, str]:
    captures: dict[Path, list[tuple[Path, EventObservation]]] = defaultdict(list)
    failures: dict[Path, str] = {}
    for path in paths:
        try:
            observation = load_event_observation(
                resolve_archive_path(path, OBSERVATION_DIRECTORY)
            )
            if (
                observation.event_id != path.parent.name
                or _ID_PATTERN.fullmatch(observation.event_id) is None
            ):
                raise ValueError("관측 폴더와 경기 ID가 일치하지 않습니다.")
            metadata_path = resolve_archive_path(
                Path(observation.capture_metadata_file_path), METADATA_DIRECTORY
            )
        except _ARCHIVE_READ_ERRORS:
            failures[path] = "관측 파일 또는 메타데이터 참조 읽기 실패"
        else:
            captures[metadata_path].append((path, observation))
    for metadata_path, observations in captures.items():
        database.executemany(
            _UPSERT,
            _rows_from_capture(metadata_path, observations, sport_codes, failures),
        )
    return failures


def _create_schema(database: sqlite3.Connection) -> None:
    for statement in _SCHEMA:
        database.execute(statement)


def _open_game_list_for_write() -> sqlite3.Connection:
    GAME_LIST_DATABASE.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(GAME_LIST_DATABASE, timeout=30)


def game_list_write_error_reason(error: OSError | sqlite3.Error) -> str:
    """오류 메시지의 경로나 입력값을 제외하고 쓰기 실패 원인을 표시합니다."""
    if isinstance(error, OSError):
        code = errno.errorcode.get(error.errno) if error.errno is not None else None
        reason = "요약 파일을 열거나 쓸 수 없음"
    else:
        code = getattr(error, "sqlite_errorname", None)
        primary_code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        reason = {
            sqlite3.SQLITE_BUSY: "다른 작업이 SQLite를 사용 중",
            sqlite3.SQLITE_LOCKED: "다른 작업이 SQLite를 사용 중",
            sqlite3.SQLITE_READONLY: "SQLite 파일이 읽기 전용",
            sqlite3.SQLITE_IOERR: "SQLite 입출력 실패",
            sqlite3.SQLITE_CORRUPT: "SQLite 파일 손상",
            sqlite3.SQLITE_FULL: "SQLite를 쓸 저장 공간 부족",
            sqlite3.SQLITE_CANTOPEN: "SQLite 파일을 열 수 없음",
            sqlite3.SQLITE_CONSTRAINT: "SQLite 제약 조건 위반",
            sqlite3.SQLITE_NOTADB: "올바른 SQLite 파일이 아님",
        }.get(primary_code, "SQLite 쓰기 실패")
    return f"{reason} ({code})" if code else reason


def apply_capture_to_game_list(
    metadata: CaptureMetadata,
    metadata_path: Path,
    observations: list[EventObservation],
    response: Any,
) -> None:
    """저장된 관측에 해당하는 요약만 한 트랜잭션으로 반영합니다."""
    if not observations:
        return

    sport_codes = _load_sport_codes()
    rows: list[_GameRow] = []
    for observation in observations:
        if _ID_PATTERN.fullmatch(observation.event_id) is None:
            continue
        event = extract_observed_event(observation=observation, response_json=response)
        row = _make_game_row(observation, metadata, event, sport_codes)
        if row is not None:
            rows.append(row)
    if not rows:
        return

    try:
        with closing(_open_game_list_for_write()) as database, database:
            database.execute("BEGIN IMMEDIATE")
            _create_schema(database)
            database.executemany(_UPSERT, rows)
    except (OSError, sqlite3.Error) as error:
        if metadata_path.is_absolute():
            metadata_path = (
                metadata_path.relative_to(Path.cwd())
                if metadata_path.is_relative_to(Path.cwd())
                else Path(metadata_path.name)
            )
        event_ids = ", ".join(row.event_id for row in rows)
        print(
            "⚠️ 경기 목록 갱신 실패\n"
            f"  • 수집 메타데이터: {metadata_path}\n"
            f"  • 갱신 대상 경기 ID: {event_ids}\n"
            f"  • 원인: {game_list_write_error_reason(error)}",
            file=sys.stderr,
        )


def rebuild_event_view_game_list() -> GameListBuild:
    """저장된 관측으로 날짜별 경기 목록을 구축합니다."""
    sport_codes = _load_sport_codes()
    with TemporaryDirectory(prefix="observer-game-list-") as temporary:
        staging_path = Path(temporary) / "game-list.sqlite3"
        with closing(sqlite3.connect(staging_path)) as staging:
            with staging:
                _create_schema(staging)
                paths, _ = _archive_observations()
                first_failures = _index_observations(staging, paths, sport_codes)

            with closing(_open_game_list_for_write()) as active, active:
                # 최종 대조부터 게시까지 새 수집분의 SQLite 쓰기를 기다리게 합니다.
                active.execute("BEGIN IMMEDIATE")
                final_paths, failures = _archive_observations()
                with staging:
                    if paths - final_paths:
                        # 삭제된 관측이 요약에 선택됐을 수 있어 남은 관측으로 다시 계산합니다.
                        staging.execute("DELETE FROM games")
                        pending = final_paths
                    else:
                        pending = (final_paths - paths) | (
                            first_failures.keys() & final_paths
                        )
                    failures.update(_index_observations(staging, pending, sport_codes))
                    (game_count,) = staging.execute(
                        "SELECT COUNT(*) FROM games"
                    ).fetchone()

                active.execute("ATTACH DATABASE ? AS rebuilt", (str(staging_path),))
                _create_schema(active)
                active.execute("DELETE FROM games")
                active.execute("INSERT INTO games SELECT * FROM rebuilt.games")
                active.execute(
                    "INSERT OR REPLACE INTO build_status VALUES (1, ?)",
                    (len(failures),),
                )

    return GameListBuild(game_count, Counter(failures.values()))
