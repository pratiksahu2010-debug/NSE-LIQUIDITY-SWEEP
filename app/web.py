"""Small /ping keepalive and concise, diagnostic-first /health endpoint."""
from __future__ import annotations

import asyncio

import aiohttp
from aiohttp import web


def _error_item(message: str) -> dict[str, str]:
    """Convert an internal health message into a stable, compact diagnostic."""
    if message.startswith("missing environment variables:") or message.startswith("invalid universe"):
        return {"component": "configuration", "code": "CONFIGURATION_ERROR", "detail": message}
    if message.startswith("no NSE holiday calendar"):
        return {"component": "calendar", "code": "CALENDAR_UNAVAILABLE", "detail": message}
    if message.startswith("Angel One login:"):
        return {"component": "angel_one_auth", "code": "AUTHENTICATION_FAILED", "detail": message}
    if message.startswith("instrument master:") or message == "instrument mapping not initialized":
        return {"component": "instrument_mapping", "code": "INSTRUMENT_MASTER_ERROR", "detail": message}
    if message.startswith("unresolved symbols:"):
        return {"component": "instrument_mapping", "code": "UNRESOLVED_SYMBOLS", "detail": message}
    if message.startswith("history "):
        return {"component": "historical_data", "code": "HISTORY_ERROR", "detail": message}
    if message.startswith("active trade contract metadata missing"):
        return {"component": "trade_recovery", "code": "ACTIVE_CONTRACT_UNMONITORED", "detail": message}
    if message.startswith("unverified prior-session trades archived:"):
        return {"component": "trade_recovery", "code": "UNVERIFIED_PRIOR_SESSION_TRADES", "detail": message}
    if message.startswith("warm-up incomplete:"):
        return {"component": "historical_data", "code": "WARMUP_INCOMPLETE", "detail": message}
    if message.startswith("websocket "):
        return {"component": "websocket", "code": "FEED_NOT_HEALTHY", "detail": message}
    if message.startswith("no fresh ticks"):
        return {"component": "market_data", "code": "STALE_OR_MISSING_TICKS", "detail": message}
    if message.startswith("telegram:"):
        return {"component": "telegram", "code": "DELIVERY_ERROR", "detail": message}
    if message.startswith("worker restarts:"):
        return {"component": "workers", "code": "WORKER_RESTARTS", "detail": message}
    return {"component": "application", "code": "APPLICATION_ERROR", "detail": message}


def build_app(svc) -> web.Application:
    async def ping(_):
        return web.Response(status=204)

    async def symbols(_):
        return web.json_response(svc.symbol_status())

    async def health(_):
        errors = [_error_item(item) for item in svc.errors()]
        return web.json_response({
            "ok": not errors,
            "status": "healthy" if not errors else "degraded",
            "errors": errors,
        }, status=200 if not errors else 503)

    async def self_ping(_):
        async def loop():
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
                while True:
                    await asyncio.sleep(600)
                    try:
                        async with http.get(svc.cfg.render_external_url.rstrip("/") + "/ping"):
                            pass
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        pass

        task = asyncio.create_task(loop()) if svc.cfg.render_external_url else None
        yield
        if task:
            task.cancel()

    app = web.Application()
    app.cleanup_ctx.append(self_ping)
    app.add_routes([web.get("/ping", ping), web.get("/health", health),
                    web.get("/symbols", symbols), web.get("/", ping)])
    return app
