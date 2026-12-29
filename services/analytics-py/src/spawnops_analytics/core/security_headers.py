"""Browser security headers sent with every analytics-py response.

API responses are JSON and load nothing, so their Content-Security-Policy denies everything. The
Swagger UI and ReDoc pages get their own policy, limited to the CDN assets that FastAPI's HTML uses.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Final

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_COMMON_HEADERS: Final = {
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
_LOCKDOWN: Final = "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

API_SECURITY_HEADERS: Final = {
    **_COMMON_HEADERS,
    "Content-Security-Policy": f"default-src 'none'; {_LOCKDOWN}",
}
# FastAPI starts Swagger UI from an inline script; both pages inject inline styles, and ReDoc runs
# its search in a blob worker.
DOCS_SECURITY_HEADERS: Final = {
    **_COMMON_HEADERS,
    "Content-Security-Policy": "; ".join(
        (
            "default-src 'none'",
            "script-src 'unsafe-inline' https://cdn.jsdelivr.net",
            "style-src 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com",
            "font-src https://fonts.gstatic.com",
            "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly",
            "connect-src 'self'",
            "worker-src blob:",
            _LOCKDOWN,
        )
    ),
}


class SecurityHeadersMiddleware:
    """Pure ASGI middleware adding the security headers of the requested path.

    Starlette builds the generic 500 response outside every installed middleware, so its handler
    must send ``API_SECURITY_HEADERS`` itself.
    """

    def __init__(self, app: ASGIApp, *, docs_paths: Collection[str | None]) -> None:
        self.app = app
        self.docs_paths = docs_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        extra = DOCS_SECURITY_HEADERS if scope["path"] in self.docs_paths else API_SECURITY_HEADERS

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(extra)
            await send(message)

        await self.app(scope, receive, send_with_headers)
