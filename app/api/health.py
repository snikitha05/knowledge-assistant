"""Liveness (/health) and readiness (/ready) endpoints."""

import asyncio

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.core import checks
from app.core.config import Settings, get_settings
from app.core.logging import get_logger

router = APIRouter(tags=["health"])
log = get_logger(__name__)


@router.get("/health")
async def health() -> dict:
    return {"status": "ok"}


async def _run_check(name: str, settings: Settings) -> tuple[str, dict]:
    try:
        await asyncio.wait_for(
            checks.CHECKS[name](settings), timeout=settings.ready_check_timeout_seconds
        )
        return name, {"status": "ok"}
    except TimeoutError:
        error = f"timed out after {settings.ready_check_timeout_seconds}s"
    except Exception as exc:  # noqa: BLE001 - report any failure as "error"
        error = f"{type(exc).__name__}: {exc}"[:300]
    log.warning("dependency_unhealthy", dependency=name, error=error)
    return name, {"status": "error", "error": error}


@router.get("/ready")
async def ready(settings: Settings = Depends(get_settings)) -> JSONResponse:
    results = dict(await asyncio.gather(*(_run_check(n, settings) for n in checks.CHECKS)))
    healthy = all(r["status"] == "ok" for r in results.values())
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ok" if healthy else "error", "checks": results},
    )
