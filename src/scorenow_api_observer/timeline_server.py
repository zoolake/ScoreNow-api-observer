import json
import sqlite3
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import cast
from urllib.parse import parse_qs, unquote, urlsplit

from jinja2 import Environment, PackageLoader, select_autoescape

from scorenow_api_observer.timeline_viewer import (
    InvalidTimelineIdError,
    SnapshotNotFoundError,
    load_event_list,
    load_snapshot_view,
    load_timeline_view,
)

TIMELINE_HOST = "127.0.0.1"
DEFAULT_TIMELINE_PORT = 8765


class TimelineHTTPServer(ThreadingHTTPServer):
    assets: dict[str, tuple[str, bytes]]


class TimelineRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        server = cast(TimelineHTTPServer, self.server)
        # SSH 터널의 로컬 포트가 VM의 뷰어 포트와 다를 수 있습니다.
        host = self.headers.get("Host", "").partition(":")[0].lower()
        if host not in {TIMELINE_HOST, "localhost"}:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "접속 주소를 확인해 주세요."}
            )
            return
        try:
            url = urlsplit(self.path)
        except ValueError:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "요청 주소가 올바르지 않습니다."}
            )
            return
        asset = server.assets.get(url.path)
        if asset is not None:
            self._send(HTTPStatus.OK, *asset)
            return

        parts = url.path.split("/")
        try:
            if url.path == "/api/events":
                dates = parse_qs(url.query, keep_blank_values=True).get("date")
                requested_date = None
                if dates is not None:
                    try:
                        (date_value,) = dates
                        requested_date = date.fromisoformat(date_value)
                        if requested_date.isoformat() != date_value:
                            raise ValueError
                    except ValueError:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"error": "날짜를 YYYY-MM-DD 형식으로 입력해 주세요."},
                        )
                        return
                try:
                    payload = load_event_list(requested_date)
                except sqlite3.Error, OSError, ValueError, TypeError, OverflowError:
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE, {"error": "경기 목록 조회 실패"}
                    )
                    return
            elif (
                len(parts) == 5
                and parts[1:3] == ["api", "events"]
                and parts[4] == "timeline"
            ):
                payload = load_timeline_view(unquote(parts[3]))
            elif (
                len(parts) == 6
                and parts[1:3] == ["api", "events"]
                and parts[4] == "snapshots"
            ):
                payload = load_snapshot_view(unquote(parts[3]), unquote(parts[5]))
            else:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "요청한 페이지를 찾을 수 없습니다."}
                )
                return
        except InvalidTimelineIdError as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except SnapshotNotFoundError as error:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(error)})
        except (OSError, ValueError, KeyError, TypeError) as error:
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(error)})
        else:
            self._send_json(HTTPStatus.OK, payload)

    def log_message(self, format: str, *args: object) -> None:
        """요청 주소나 전달된 입력을 로그에 남기지 않습니다."""

    def _send_json(self, status: HTTPStatus, payload: object) -> None:
        self._send(status, "application/json", json.dumps(payload).encode("utf-8"))

    def _send(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)


def create_timeline_server(port: int) -> TimelineHTTPServer:
    environment = Environment(
        loader=PackageLoader("scorenow_api_observer", "web"),
        autoescape=select_autoescape(("html",)),
    )
    html = environment.get_template("timeline.html").render().encode("utf-8")
    resources = files("scorenow_api_observer").joinpath("web")
    assets = {
        "/": ("text/html", html),
        "/timeline.css": ("text/css", resources.joinpath("timeline.css").read_bytes()),
        "/timeline.js": (
            "text/javascript",
            resources.joinpath("timeline.js").read_bytes(),
        ),
    }
    server = TimelineHTTPServer((TIMELINE_HOST, port), TimelineRequestHandler)
    server.assets = assets
    return server
