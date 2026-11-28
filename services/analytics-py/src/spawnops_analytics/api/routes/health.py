"""Liveness endpoint (no database round-trip, so scale-from-zero probes stay cheap).

``/healthz`` is kept for backward compatibility. On public Cloud Run URLs the Google Front End
answers ``/healthz`` with its own 404 before the request reaches the container, so ``/health``
is the externally reachable alias served by the same handler.
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness and readiness check (public alias of /healthz)")
@router.get("/healthz", summary="Liveness and readiness check")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
