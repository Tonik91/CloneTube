"""Keep request errors and cache policy at the ASGI boundary."""

import logging
import re
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse


logger = logging.getLogger("uvicorn.error")


def request_id(scope) -> str:
    headers = Headers(scope=scope)
    values = headers.getlist("x-request-id")
    if len(values) == 1 and re.fullmatch(r"[a-f0-9]{32}", values[0]):
        return values[0]
    return uuid4().hex


def log_http_error(scope, status: int, code: str) -> None:
    route = getattr(scope.get("route"), "path", None) or "unmatched"
    logger.error("request_id=%s route=%s status=%d code=%s", request_id(scope), route, status, code)


class SafeHTTPResponses:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        private_api = scope["path"].startswith("/api/v1/")
        status = None

        async def send_response(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                if private_api:
                    MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        try:
            await self.app(scope, receive, send_response)
        except Exception:
            if status is not None:
                log_http_error(scope, status, "RESPONSE_INTERRUPTED")
                # The status is already on the wire. Abort the transfer with fixed diagnostics.
                raise RuntimeError("HTTP response interrupted") from None
            log_http_error(scope, 500, "INTERNAL_ERROR")
            response = PlainTextResponse("Internal Server Error", status_code=500)
            await response(scope, receive, send_response)
