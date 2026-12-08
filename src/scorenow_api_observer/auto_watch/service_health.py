import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from jinja2 import Environment, PackageLoader, StrictUndefined

from scorenow_api_observer.auto_watch.alerts import (
    NON_RETRYABLE_AUTO_WATCH_STATUS_CODES,
    alert_time,
)
from scorenow_api_observer.auto_watch.heartbeat import (
    AutoWatchHeartbeat,
    heartbeat_stale_after_seconds,
)
from scorenow_api_observer.auto_watch.systemd import AUTO_WATCH_UNIT, AutoWatchService
from scorenow_api_observer.bets_api_client import EVENT_VIEW_ENDPOINT
from scorenow_api_observer.discord_webhook import DiscordSender

_RETRY_DELAY = timedelta(minutes=1)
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
    data: dict[str, str | int | None],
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
    path: Path, *, sender: DiscordSender, clock: Callable[[], datetime]
) -> int:
    """발송 잠금을 잡은 점검에서만 호출하며, 전송 전후의 DB 쓰기를 분리합니다."""
    with _connect(path) as db:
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
            message = _TEMPLATES.get_template(f"{alert['kind']}.jinja").render(
                occurred_at=alert_time(datetime.fromisoformat(alert["occurred_at"])),
                **json.loads(alert["data"]),
            )
            title, description = message.split("\n", 1)
            message_id = sender(title, description.rstrip())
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
            sent_count += message_id is not None
        return sent_count
