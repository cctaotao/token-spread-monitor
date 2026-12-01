"""Tegun 代币价差 & 异动监控 — FastAPI entrypoint."""

from __future__ import annotations

import asyncio
from pathlib import Path

from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import ConfigError, settings
from .scanner import scanner

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"

app = FastAPI(title="Tegun 代币价差 & 异动监控", version="1.0.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.on_event("startup")
async def _startup() -> None:
    scanner._task = asyncio.create_task(scanner.loop())


@app.on_event("shutdown")
async def _shutdown() -> None:
    task = scanner._task
    if task:
        task.cancel()


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
async def health() -> dict:
    snap = scanner.get_snapshot()
    return {
        "ok": True,
        "ready": bool(snap.get("ready")),
        "scanning": bool(snap.get("scanning")),
        "scanned_at": snap.get("scanned_at"),
    }


@app.get("/api/snapshot")
async def snapshot() -> JSONResponse:
    return JSONResponse(scanner.get_snapshot())


@app.post("/api/refresh")
@app.get("/api/refresh")
async def refresh() -> JSONResponse:
    if scanner.scanning:
        data = scanner.get_snapshot()
        data["message"] = "扫描正在进行中"
        return JSONResponse(data)
    # Kick a scan in the background so the UI can poll /api/snapshot.
    asyncio.create_task(scanner.scan())
    data = scanner.get_snapshot()
    data["scanning"] = True
    return JSONResponse(data)


@app.get("/api/scan")
async def scan_now(
    wait: bool = Query(True, description="If true, wait for a live scan to finish"),
) -> JSONResponse:
    if wait:
        # If a scan is already running, wait until it releases the lock / finishes.
        if scanner.scanning:
            for _ in range(120):
                await asyncio.sleep(0.5)
                if not scanner.scanning and scanner.snapshot.get("ready"):
                    break
        elif not scanner.snapshot.get("ready"):
            await scanner.scan()
        else:
            await scanner.scan()
    return JSONResponse(scanner.get_snapshot())


@app.get("/api/config")
async def get_config() -> JSONResponse:
    return JSONResponse(settings.payload())


@app.post("/api/config")
async def post_config(body: dict[str, Any]) -> JSONResponse:
    try:
        cfg, warnings = settings.update(body)
    except ConfigError as exc:
        payload = settings.payload()
        payload["ok"] = False
        payload["errors"] = exc.errors
        payload["message"] = "设置未保存：" + "；".join(exc.errors.values())
        return JSONResponse(payload, status_code=400)
    payload = settings.payload()
    payload["config"] = cfg
    payload["warnings"] = warnings
    payload["message"] = "设置已保存，将用于下一次扫描"
    return JSONResponse(payload)


@app.post("/api/config/reset")
async def reset_config() -> JSONResponse:
    cfg = settings.reset()
    payload = settings.payload()
    payload["config"] = cfg
    payload["message"] = "已恢复默认设置"
    return JSONResponse(payload)

