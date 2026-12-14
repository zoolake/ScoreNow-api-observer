import asyncio
from typing import Literal, NotRequired, TypedDict

import httpx

from scorenow_api_observer.timeline_viewer import SnapshotCapture

HTTP_PHASE_TIMEOUT_SECONDS = 5.0
TOTAL_TIMEOUT_SECONDS = 15.0


class ForwardingResult(TypedDict):
    outcome: Literal["applied", "skipped", "failed", "unknown"]
    reason: NotRequired[str]


async def forward_snapshot(
    url: httpx.URL, capture: SnapshotCapture
) -> ForwardingResult:
    try:
        async with (
            asyncio.timeout(TOTAL_TIMEOUT_SECONDS),
            httpx.AsyncClient(
                timeout=HTTP_PHASE_TIMEOUT_SECONDS,
                follow_redirects=False,
                trust_env=False,
            ) as client,
        ):
            response = await client.post(
                url,
                data={
                    "eventId": capture.event_id,
                    "snapshotId": capture.snapshot_id,
                    "capturedAt": capture.captured_at.isoformat(),
                },
                files={
                    "rawResponse": (
                        f"{capture.snapshot_id}.json",
                        capture.raw_response,
                        "application/json",
                    )
                },
            )
    except httpx.RequestError, TimeoutError:
        return {"outcome": "unknown"}
    return _receiver_result(response)


def _receiver_result(response: httpx.Response) -> ForwardingResult:
    status = response.status_code
    if 300 <= status < 400:
        return {
            "outcome": "failed",
            "reason": "수신 서버가 리다이렉트를 반환했습니다. 최초 수신 서버의 적용 여부 확인 불가",
        }
    if status != 200 and not 400 <= status < 500:
        return {"outcome": "unknown"}

    try:
        body = response.json()
    except ValueError, RecursionError:
        return {"outcome": "unknown"}
    if not isinstance(body, dict):
        return {"outcome": "unknown"}

    outcome = body.get("outcome")
    if status == 200 and outcome == "applied":
        return {"outcome": "applied"}
    reason = body.get("reason")
    if isinstance(reason, str) and reason.strip():
        if status == 200 and outcome == "skipped":
            return {"outcome": "skipped", "reason": reason.strip()}
        if 400 <= status < 500 and outcome == "rejected":
            return {"outcome": "failed", "reason": reason.strip()}
    return {"outcome": "unknown"}
