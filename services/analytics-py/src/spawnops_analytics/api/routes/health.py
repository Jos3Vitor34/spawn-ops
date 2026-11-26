"""Liveness endpoint (no database round-trip, so scale-from-zero probes stay cheap)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/healthz", summary="Liveness and readiness check")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
