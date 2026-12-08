import os
import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

AUTO_WATCH_UNIT = "scorenow-auto-watch.service"
_PROPERTIES = (
    "LoadState",
    "ActiveState",
    "SubState",
    "InvocationID",
    "Result",
    "ExecMainCode",
    "ExecMainStatus",
    "ExecMainExitTimestamp",
    "InactiveEnterTimestamp",
)
_FAILURE_RESULTS = frozenset(
    {
        "resources",
        "protocol",
        "timeout",
        "exit-code",
        "signal",
        "core-dump",
        "watchdog",
        "start-limit-hit",
        "oom-kill",
    }
)


@dataclass(frozen=True)
class ServiceFailure:
    stopped_at: datetime
    result: str | None
    exit_code: int | None
    signal: int | None


@dataclass(frozen=True)
class AutoWatchService:
    invocation_id: str | None
    state: Literal["running", "failed", "other"]
    failure: ServiceFailure | None = None


def parse_invocation_id(value: str) -> str | None:
    if re.fullmatch(r"[0-9a-f]{32}", value) and value != "0" * 32:
        return value
    return None


def read_auto_watch_service() -> AutoWatchService:
    """운영 점검 계정에서 Auto-watch 유닛의 현재 실행을 조회합니다."""
    try:
        result = subprocess.run(
            [
                "systemctl",
                "show",
                AUTO_WATCH_UNIT,
                "--no-pager",
                "--all",
                "--timestamp=utc",
                "--property=" + ",".join(_PROPERTIES),
            ],
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
            capture_output=True,
            encoding="utf-8",
            timeout=5,
            check=True,
        )
    except OSError, subprocess.SubprocessError, UnicodeError:
        raise ValueError("systemd 서비스 상태를 조회하지 못했습니다.") from None

    properties = dict(
        line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
    )
    active = properties.get("ActiveState")
    if properties.get("LoadState") != "loaded" or not active:
        raise ValueError("systemd 서비스 상태를 확인할 수 없습니다.")

    invocation_id = parse_invocation_id(properties.get("InvocationID", ""))
    if active == "failed":
        stopped_at = _timestamp(properties.get("ExecMainExitTimestamp", ""))
        if stopped_at is None:
            stopped_at = _timestamp(properties.get("InactiveEnterTimestamp", ""))
        if invocation_id is None or stopped_at is None:
            raise ValueError(
                "systemd 실패 실행의 ID 또는 종료 시각을 확인할 수 없습니다."
            )
        status = properties.get("ExecMainStatus", "")
        number = int(status) if re.fullmatch(r"[0-9]{1,3}", status) else None
        code = properties.get("ExecMainCode")
        service_result = properties.get("Result")
        failure = ServiceFailure(
            stopped_at,
            service_result if service_result in _FAILURE_RESULTS else None,
            number if code == "1" else None,
            number if code in ("2", "3") else None,
        )
        return AutoWatchService(invocation_id, "failed", failure)
    if active == "active" and properties.get("SubState") == "running":
        if invocation_id is None:
            raise ValueError("systemd에서 실행 중인 서비스의 ID를 확인할 수 없습니다.")
        return AutoWatchService(invocation_id, "running")
    return AutoWatchService(invocation_id, "other")


def _timestamp(value: str) -> datetime | None:
    try:
        return datetime.strptime(
            value.split(" ", 1)[1], "%Y-%m-%d %H:%M:%S UTC"
        ).replace(tzinfo=UTC)
    except IndexError, ValueError:
        return None
