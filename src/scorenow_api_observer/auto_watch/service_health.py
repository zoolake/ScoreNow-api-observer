import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from jinja2 import Environment, PackageLoader, StrictUndefined

from scorenow_api_observer.auto_watch.heartbeat import (
    AutoWatchHeartbeat,
    heartbeat_stale_after_seconds,
)
from scorenow_api_observer.auto_watch.policy import (
    NON_RETRYABLE_AUTO_WATCH_STATUS_CODES,
)
from scorenow_api_observer.auto_watch.status import alert_time
from scorenow_api_observer.auto_watch.systemd import AUTO_WATCH_UNIT, AutoWatchService
from scorenow_api_observer.bets_api_client import EVENT_VIEW_ENDPOINT
from scorenow_api_observer.discord_alert_state import read_confirmed_alert_episode
from scorenow_api_observer.discord_webhook import DiscordSender

_RETRY_DELAY = timedelta(minutes=1)
_REPEATED_FAILURE_LEGACY_KEY = "auto-watch:event-view-failures"
SERVICE_HEALTH_DB_PATH = Path("data/state/operations/auto-watch-health.sqlite3")
_TEMPLATES = Environment(
    loader=PackageLoader("scorenow_api_observer.auto_watch", "templates"),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
_TEMPLATES.filters["local_time"] = lambda value: alert_time(
    datetime.fromisoformat(value)
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS invocation (
    unit TEXT NOT NULL,
    invocation_id TEXT NOT NULL,
    stop_cause TEXT,
    endpoint TEXT,
    http_status INTEGER,
    last_success_at TEXT,
    outage_id INTEGER REFERENCES outage(id),
    PRIMARY KEY (unit, invocation_id)
);
CREATE TABLE IF NOT EXISTS outage (
    id INTEGER PRIMARY KEY,
    unit TEXT NOT NULL,
    first_invocation TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    latest_invocation TEXT NOT NULL,
    latest_failure_at TEXT NOT NULL,
    latest_failure_data TEXT NOT NULL,
    state TEXT NOT NULL,
    closed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS open_outage
    ON outage(unit) WHERE closed_at IS NULL;
CREATE TABLE IF NOT EXISTS processing_delay (
    id INTEGER PRIMARY KEY,
    unit TEXT NOT NULL,
    invocation_id TEXT NOT NULL,
    last_cycle_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS open_processing_delay
    ON processing_delay(unit) WHERE closed_at IS NULL;
CREATE TABLE IF NOT EXISTS health_alert (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    outage_id INTEGER REFERENCES outage(id),
    occurred_at TEXT NOT NULL,
    data TEXT NOT NULL,
    alert_key TEXT NOT NULL UNIQUE,
    sent_at TEXT,
    message_id TEXT,
    cancelled_at TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_attempt_at TEXT,
    next_retry_at TEXT
);
CREATE INDEX IF NOT EXISTS health_alert_outage ON health_alert(outage_id);
CREATE INDEX IF NOT EXISTS pending_health_alert ON health_alert(next_retry_at)
    WHERE sent_at IS NULL AND cancelled_at IS NULL;
CREATE TABLE IF NOT EXISTS missing_event_alert (
    event_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS event_view_outage (
    id INTEGER PRIMARY KEY,
    recovered_at TEXT,
    legacy_sent INTEGER NOT NULL DEFAULT 0,
    reconciled INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS open_event_view_outage
    ON event_view_outage((1)) WHERE recovered_at IS NULL;
CREATE TABLE IF NOT EXISTS legacy_alert_state (
    alert_key TEXT PRIMARY KEY,
    episode TEXT
);
CREATE TABLE IF NOT EXISTS match_alert_status (
    event_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    generation INTEGER NOT NULL,
    registered INTEGER NOT NULL
);
"""


class StopCause(StrEnum):
    LOCK = "process-lock"
    UPCOMING_CONFIG = "upcoming-config"
    NO_TARGETS = "no-targets"
    AUTO_WATCH_CONFIG = "auto-watch-config"
    API_SETTINGS = "bets-api-settings"
    INITIAL_STATE = "initial-state"
    INITIAL_HEARTBEAT = "initial-heartbeat"
    HEARTBEAT = "heartbeat"
    CANDIDATES = "candidates"
    STATE = "state"
    REQUEST_LOG = "request-log"
    CAPTURE_STORAGE = "capture-storage"
    HTTP = "http"


_STOP_LABELS: dict[str, str] = {
    StopCause.LOCK: "중복 실행 잠금 준비 실패",
    StopCause.UPCOMING_CONFIG: "Upcoming 조회 대상 설정 오류",
    StopCause.NO_TARGETS: "자동 수집 대상 리그 없음",
    StopCause.AUTO_WATCH_CONFIG: "Auto-watch 상태 정책 설정 오류",
    StopCause.API_SETTINGS: "BETS API 설정 오류",
    StopCause.INITIAL_STATE: "수집 상태 파일 초기화 실패",
    StopCause.INITIAL_HEARTBEAT: "실행 상태 파일 저장 실패",
    StopCause.HEARTBEAT: "Heartbeat 저장 실패",
    StopCause.CANDIDATES: "후보 확인 실패",
    StopCause.STATE: "상태 저장 실패",
    StopCause.REQUEST_LOG: "요청 기록 저장 실패",
    StopCause.CAPTURE_STORAGE: "수집 기록 저장 실패",
}


def _stop_label(
    cause: str, endpoint: str | None, http_status: int | None
) -> str | None:
    if cause == StopCause.HTTP:
        if (
            endpoint == EVENT_VIEW_ENDPOINT
            and http_status in NON_RETRYABLE_AUTO_WATCH_STATUS_CODES
        ):
            return f"{endpoint} HTTP {http_status}"
        return None
    label = _STOP_LABELS.get(cause)
    if label and endpoint == EVENT_VIEW_ENDPOINT:
        return f"{endpoint} {label}"
    return label


@dataclass(frozen=True)
class CollectionStop:
    cause: StopCause
    http_status: int | None = None

    @property
    def endpoint(self) -> str | None:
        if self.cause in (
            StopCause.HTTP,
            StopCause.REQUEST_LOG,
            StopCause.CAPTURE_STORAGE,
        ):
            return EVENT_VIEW_ENDPOINT
        return None

    @property
    def label(self) -> str:
        return (
            _stop_label(self.cause, self.endpoint, self.http_status)
            or "중단 사유 미확인"
        )


def record_collection_stop(
    invocation_id: str, stop: CollectionStop, path: Path = SERVICE_HEALTH_DB_PATH
) -> None:
    with _connect(path) as db, db:
        db.execute(
            """
            INSERT INTO invocation (unit, invocation_id, stop_cause, endpoint, http_status)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (unit, invocation_id) DO UPDATE SET
                stop_cause = excluded.stop_cause,
                endpoint = excluded.endpoint,
                http_status = excluded.http_status
            """,
            (
                AUTO_WATCH_UNIT,
                invocation_id,
                stop.cause,
                stop.endpoint,
                stop.http_status,
            ),
        )


def record_successful_collection(
    invocation_id: str, *, completed_at: datetime, path: Path = SERVICE_HEALTH_DB_PATH
) -> None:
    with _connect(path) as db, db:
        db.execute(
            """
            INSERT INTO invocation (unit, invocation_id, last_success_at)
            VALUES (?, ?, ?)
            ON CONFLICT (unit, invocation_id) DO UPDATE SET last_success_at = excluded.last_success_at
            WHERE last_success_at IS NULL OR last_success_at < excluded.last_success_at
            """,
            (AUTO_WATCH_UNIT, invocation_id, _timestamp(completed_at)),
        )


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(_SCHEMA)
        yield db


def record_missing_event_alerts(
    path: Path,
    *,
    observed_at: datetime,
    returned: set[str],
    missing: dict[str, datetime | None],
) -> None:
    with _connect(path) as db, db:
        db.executemany(
            "DELETE FROM missing_event_alert WHERE event_id = ?",
            ((event_id,) for event_id in returned),
        )
        games: dict[str, str | None] = {}
        for event_id, last_success in missing.items():
            added = db.execute(
                "INSERT INTO missing_event_alert VALUES (?) ON CONFLICT DO NOTHING",
                (event_id,),
            )
            if added.rowcount:
                games[event_id] = _timestamp(last_success) if last_success else None
        if games:
            key = json.dumps([_timestamp(observed_at), sorted(games)])
            _enqueue(
                db,
                kind="missing_events",
                outage_id=None,
                occurred_at=observed_at,
                data={"games": games},
                key=f"observation:missing:{key}",
            )


def _legacy_alert_episode(
    db: sqlite3.Connection, directory: Path, key: str
) -> str | None:
    row = db.execute(
        "SELECT episode FROM legacy_alert_state WHERE alert_key = ?", (key,)
    ).fetchone()
    if row is not None:
        return row["episode"]
    episode = read_confirmed_alert_episode(key, directory)
    db.execute("INSERT INTO legacy_alert_state VALUES (?, ?)", (key, episode))
    return episode


def record_observation_alert(
    path: Path,
    *,
    legacy_directory: Path,
    key: str,
    kind: str,
    observed_at: datetime,
    data: dict[str, object],
    episode: str | datetime = "sent",
) -> None:
    with _connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        legacy_episode = _legacy_alert_episode(db, legacy_directory, key)
        if isinstance(episode, datetime):
            if legacy_episode is not None:
                try:
                    legacy_episode = _timestamp(datetime.fromisoformat(legacy_episode))
                except ValueError:
                    legacy_episode = None
            episode = _timestamp(episode)
        if legacy_episode != episode:
            _enqueue(
                db,
                kind=kind,
                outage_id=None,
                occurred_at=observed_at,
                data=data,
                key=f"observation:{key}:{episode}",
            )


def record_match_alert_status(
    path: Path,
    *,
    legacy_directory: Path,
    event_id: str,
    status: int,
    observed_at: datetime,
    alertable: bool,
) -> None:
    status_text = str(status)
    with _connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        stored = db.execute(
            "SELECT status, generation, registered FROM match_alert_status WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if stored is None:
            generation = 1
            registered = (
                _legacy_alert_episode(db, legacy_directory, f"match:{event_id}:status")
                == status_text
            )
        elif stored["status"] == status_text:
            if stored["registered"] or not alertable:
                return
            generation = stored["generation"]
            registered = False
        else:
            generation = stored["generation"] + 1
            registered = False

        if alertable and not registered:
            _enqueue(
                db,
                kind="match_status",
                outage_id=None,
                occurred_at=observed_at,
                data={"event_id": event_id, "status": status_text},
                key=f"observation:match-status:{event_id}:{generation}",
            )
            registered = True
        db.execute(
            """
            INSERT INTO match_alert_status VALUES (?, ?, ?, ?)
            ON CONFLICT (event_id) DO UPDATE SET status = excluded.status,
                generation = excluded.generation, registered = excluded.registered
            """,
            (event_id, status_text, generation, registered),
        )


def record_event_view_health(
    path: Path,
    *,
    legacy_directory: Path,
    observed_at: datetime,
    failure: str | None,
    consecutive_cycles: int,
) -> None:
    with _connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if (
            _legacy_alert_episode(db, legacy_directory, _REPEATED_FAILURE_LEGACY_KEY)
            == "sent"
        ):
            db.execute(
                """
                INSERT INTO event_view_outage (legacy_sent)
                SELECT 1 WHERE NOT EXISTS (
                    SELECT 1 FROM event_view_outage WHERE legacy_sent = 1
                )
                ON CONFLICT DO NOTHING
                """
            )
        if failure is None:
            db.execute(
                "UPDATE event_view_outage SET recovered_at = ? WHERE recovered_at IS NULL",
                (_timestamp(observed_at),),
            )
            return
        outage = db.execute(
            """
            INSERT INTO event_view_outage (recovered_at) VALUES (NULL)
            ON CONFLICT DO NOTHING RETURNING id
            """
        ).fetchone()
        if outage is not None:
            _enqueue(
                db,
                kind="event_view_failures",
                outage_id=None,
                occurred_at=observed_at,
                data={
                    "endpoint": EVENT_VIEW_ENDPOINT,
                    "failure": failure,
                    "consecutive_cycles": consecutive_cycles,
                },
                key=f"observation:event-view-failures:{outage['id']}",
            )


def _reconcile_event_view_recoveries(db: sqlite3.Connection) -> None:
    """발송 확인과 복구 기록을 함께 보고 같은 장애의 복구를 처리합니다."""
    outages = db.execute(
        """
        SELECT outage.id, outage.recovered_at, outage.legacy_sent,
               warning.id AS warning_id, warning.sent_at
        FROM event_view_outage AS outage
        LEFT JOIN health_alert AS warning
          ON warning.alert_key = 'observation:event-view-failures:' || outage.id
        WHERE outage.recovered_at IS NOT NULL AND outage.reconciled = 0
        """
    ).fetchall()
    for outage in outages:
        if outage["sent_at"] is None and not outage["legacy_sent"]:
            db.execute(
                "UPDATE health_alert SET cancelled_at = ? WHERE id = ?",
                (outage["recovered_at"], outage["warning_id"]),
            )
        else:
            _enqueue(
                db,
                kind="event_view_recovered",
                outage_id=None,
                occurred_at=datetime.fromisoformat(outage["recovered_at"]),
                data={"endpoint": EVENT_VIEW_ENDPOINT},
                key=f"observation:event-view-recovered:{outage['id']}",
            )
        db.execute(
            "UPDATE event_view_outage SET reconciled = 1 WHERE id = ?", (outage["id"],)
        )


def observe_service_health(
    path: Path,
    service: AutoWatchService,
    *,
    heartbeat: AutoWatchHeartbeat | None,
    now: datetime,
    reminder_interval_minutes: int,
) -> None:
    with _connect(path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _observe_failure(db, service)
        _observe_recovery(db, service, now)
        _observe_processing_delay(db, service, heartbeat, now)
        _observe_reminder(db, service, now, reminder_interval_minutes)


def _observe_failure(db: sqlite3.Connection, service: AutoWatchService) -> None:
    failure = service.failure
    invocation_id = service.invocation_id
    if failure is None or invocation_id is None:
        return
    observation = db.execute(
        """
        SELECT stop_cause, endpoint, http_status, outage_id FROM invocation
        WHERE unit = ? AND invocation_id = ?
        """,
        (AUTO_WATCH_UNIT, invocation_id),
    ).fetchone()
    if observation is not None and observation["outage_id"] is not None:
        return

    data = {
        "result": failure.result,
        "exit_code": failure.exit_code,
        "signal": failure.signal,
        "stop_reason": _stop_label(
            observation["stop_cause"],
            observation["endpoint"],
            observation["http_status"],
        )
        if observation
        else None,
    }
    stopped_at = _timestamp(failure.stopped_at)
    current = _open_outage(db)
    if current is None:
        outage_id = db.execute(
            """
            INSERT INTO outage (
                unit, first_invocation, opened_at, latest_invocation,
                latest_failure_at, latest_failure_data, state
            )
            VALUES (?, ?, ?, ?, ?, ?, 'failed') RETURNING id
            """,
            (
                AUTO_WATCH_UNIT,
                invocation_id,
                stopped_at,
                invocation_id,
                stopped_at,
                json.dumps(data),
            ),
        ).fetchone()["id"]
        _enqueue(
            db,
            kind="interrupted",
            outage_id=outage_id,
            occurred_at=failure.stopped_at,
            data=data,
            key=f"interrupted:{outage_id}",
        )
    else:
        outage_id = current["id"]
        db.execute(
            """
            UPDATE outage SET latest_invocation = ?, latest_failure_at = ?, latest_failure_data = ?
            WHERE id = ? AND latest_failure_at <= ?
            """,
            (invocation_id, stopped_at, json.dumps(data), outage_id, stopped_at),
        )
    db.execute(
        """
        INSERT INTO invocation (unit, invocation_id, outage_id) VALUES (?, ?, ?)
        ON CONFLICT (unit, invocation_id) DO UPDATE SET outage_id = excluded.outage_id
        """,
        (AUTO_WATCH_UNIT, invocation_id, outage_id),
    )


def _open_outage(db: sqlite3.Connection) -> sqlite3.Row | None:
    return db.execute(
        "SELECT * FROM outage WHERE unit = ? AND closed_at IS NULL", (AUTO_WATCH_UNIT,)
    ).fetchone()


def _observe_reminder(
    db: sqlite3.Connection,
    service: AutoWatchService,
    now: datetime,
    interval_minutes: int,
) -> None:
    outage = _open_outage(db)
    if outage is None:
        return
    outage_id = outage["id"]
    db.execute(
        "UPDATE outage SET state = ? WHERE id = ? AND state != ?",
        (service.state, outage_id, service.state),
    )
    previous = db.execute(
        """
        SELECT id, sent_at FROM health_alert
        WHERE outage_id = ? AND kind IN ('interrupted', 'reminder') AND sent_at IS NOT NULL
        ORDER BY sent_at DESC, id DESC LIMIT 1
        """,
        (outage_id,),
    ).fetchone()
    if previous is None:
        return
    since_confirmed = now - datetime.fromisoformat(previous["sent_at"])
    if since_confirmed.total_seconds() < interval_minutes * 60:
        return

    _enqueue(
        db,
        kind="reminder",
        outage_id=outage_id,
        occurred_at=now,
        data={
            "state": service.state,
            "elapsed_minutes": int(
                (now - datetime.fromisoformat(outage["opened_at"])).total_seconds()
                // 60
            ),
            "latest_failure_at": outage["latest_failure_at"],
            **json.loads(outage["latest_failure_data"]),
        },
        key=f"reminder:{outage_id}:{previous['id']}",
    )


def _observe_recovery(
    db: sqlite3.Connection, service: AutoWatchService, now: datetime
) -> None:
    if service.state != "running":
        return
    recorded_at = db.execute(
        "SELECT last_success_at FROM invocation WHERE unit = ? AND invocation_id = ?",
        (AUTO_WATCH_UNIT, service.invocation_id),
    ).fetchone()
    if recorded_at is None or recorded_at["last_success_at"] is None:
        return
    success = recorded_at["last_success_at"]
    if success > _timestamp(now):
        return
    recovered = db.execute(
        """
        UPDATE outage SET closed_at = ?
        WHERE unit = ? AND closed_at IS NULL AND latest_failure_at < ? AND latest_invocation != ?
        RETURNING id
        """,
        (success, AUTO_WATCH_UNIT, success, service.invocation_id),
    ).fetchall()
    for outage in recovered:
        outage_id = outage["id"]
        db.execute(
            """
            UPDATE health_alert SET cancelled_at = ?
            WHERE outage_id = ? AND kind IN ('interrupted', 'reminder') AND sent_at IS NULL
                AND cancelled_at IS NULL
            """,
            (_timestamp(now), outage_id),
        )
        delivered = db.execute(
            "SELECT 1 FROM health_alert WHERE outage_id = ? AND sent_at IS NOT NULL",
            (outage_id,),
        ).fetchone()
        if delivered is not None:
            _enqueue(
                db,
                kind="recovered",
                outage_id=outage_id,
                occurred_at=datetime.fromisoformat(success),
                data={},
                key=f"recovered:{outage_id}",
            )


def _observe_processing_delay(
    db: sqlite3.Connection,
    service: AutoWatchService,
    heartbeat: AutoWatchHeartbeat | None,
    now: datetime,
) -> None:
    delay = db.execute(
        "SELECT * FROM processing_delay WHERE unit = ? AND closed_at IS NULL",
        (AUTO_WATCH_UNIT,),
    ).fetchone()
    if delay is not None and (
        service.state != "running" or delay["invocation_id"] != service.invocation_id
    ):
        _close_processing_delay(db, delay["id"], now=now)
        delay = None

    invocation_id = service.invocation_id
    if (
        service.state != "running"
        or invocation_id is None
        or heartbeat is None
        or heartbeat.status != "running"
        or heartbeat.invocation_id != invocation_id
        or heartbeat.last_cycle_at > now
    ):
        return

    age = (now - heartbeat.last_cycle_at).total_seconds()
    last_cycle = _timestamp(heartbeat.last_cycle_at)
    if age > heartbeat_stale_after_seconds(heartbeat.interval_seconds):
        if delay is not None:
            return
        delay_id = db.execute(
            """
            INSERT INTO processing_delay (unit, invocation_id, last_cycle_at)
            VALUES (?, ?, ?) RETURNING id
            """,
            (AUTO_WATCH_UNIT, invocation_id, last_cycle),
        ).fetchone()["id"]
        _enqueue(
            db,
            kind="delayed",
            outage_id=None,
            occurred_at=now,
            data={"last_cycle": last_cycle},
            key=f"delayed:{delay_id}",
        )
    elif delay is not None and last_cycle > delay["last_cycle_at"]:
        delay_id = delay["id"]
        if _close_processing_delay(db, delay_id, now=now):
            _enqueue(
                db,
                kind="resumed",
                outage_id=None,
                occurred_at=now,
                data={"last_cycle": last_cycle},
                key=f"resumed:{delay_id}",
            )


def _close_processing_delay(
    db: sqlite3.Connection, delay_id: int, *, now: datetime
) -> bool:
    closed_at = _timestamp(now)
    db.execute(
        "UPDATE processing_delay SET closed_at = ? WHERE id = ?", (closed_at, delay_id)
    )
    alert = db.execute(
        """
        UPDATE health_alert SET cancelled_at = CASE WHEN sent_at IS NULL THEN ? END
        WHERE alert_key = ? RETURNING sent_at
        """,
        (closed_at, f"delayed:{delay_id}"),
    ).fetchone()
    return alert is not None and alert["sent_at"] is not None


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _enqueue(
    db: sqlite3.Connection,
    *,
    kind: str,
    outage_id: int | None,
    occurred_at: datetime,
    data: dict[str, object],
    key: str,
) -> None:
    db.execute(
        """
        INSERT INTO health_alert (kind, outage_id, occurred_at, data, alert_key)
        VALUES (?, ?, ?, ?, ?) ON CONFLICT (alert_key) DO NOTHING
        """,
        (kind, outage_id, _timestamp(occurred_at), json.dumps(data), key),
    )


def send_service_health_alerts(
    path: Path,
    *,
    sender: DiscordSender,
    clock: Callable[[], datetime],
    report_failure: Callable[[], None],
) -> int:
    """발송 잠금을 잡은 점검에서만 호출하며, 전송 전후의 DB 쓰기를 분리합니다."""
    with _connect(path) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            _reconcile_event_view_recoveries(db)
        pending = db.execute(
            """
            SELECT id, kind, occurred_at, data FROM health_alert
            WHERE sent_at IS NULL AND cancelled_at IS NULL
                AND (next_retry_at IS NULL OR next_retry_at <= ?)
            ORDER BY id
            """,
            (_timestamp(clock()),),
        ).fetchall()
        sent_count = 0
        for alert in pending:
            is_event_view_warning = alert["kind"] == "event_view_failures"
            if is_event_view_warning:
                # 앞선 메시지를 보내는 동안 이 장애의 복구가 기록됐을 수 있습니다.
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    _reconcile_event_view_recoveries(db)
                    cancelled = db.execute(
                        "SELECT cancelled_at FROM health_alert WHERE id = ?",
                        (alert["id"],),
                    ).fetchone()["cancelled_at"]
                if cancelled is not None:
                    continue
            try:
                message = _TEMPLATES.get_template(f"{alert['kind']}.jinja").render(
                    occurred_at=alert_time(
                        datetime.fromisoformat(alert["occurred_at"])
                    ),
                    **json.loads(alert["data"]),
                )
                title, description = message.split("\n", 1)
                message_id = sender(title, description.rstrip())
            except Exception:  # noqa: BLE001 - 한 메시지의 오류가 다른 발송을 막지 않도록 합니다.
                report_failure()
                message_id = None
            finished_at = clock()
            sent_at = _timestamp(finished_at) if message_id is not None else None
            retry_at = (
                _timestamp(finished_at + _RETRY_DELAY) if message_id is None else None
            )
            with db:
                db.execute(
                    """
                    UPDATE health_alert SET
                        sent_at = ?, message_id = ?, last_attempt_at = ?, next_retry_at = ?,
                        attempt_count = attempt_count + 1
                    WHERE id = ?
                    """,
                    (
                        sent_at,
                        message_id,
                        _timestamp(finished_at),
                        retry_at,
                        alert["id"],
                    ),
                )
                if is_event_view_warning:
                    _reconcile_event_view_recoveries(db)
            sent_count += message_id is not None
        return sent_count
