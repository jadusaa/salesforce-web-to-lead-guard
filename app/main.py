"""FastAPI app: /sync, /schema, /intake, /hold-queue, /reports/weekly, /form."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from . import db
from .config import Settings
from .intake import handle_intake
from .picklist_sync import load_latest, run_sync
from .reports import build_weekly_report, write_weekly_report
from .salesforce_client import SalesforceClient, SalesforceError

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db.init_db(settings.db_path)
    app = FastAPI(title="Salesforce Web-to-Lead Picklist Sync & Validation Gateway",
                  version="1.0.0")
    app.state.settings = settings
    app.state.client = SalesforceClient(settings)

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {"status": "ok", "service": "salesforce-web-to-lead-guard",
                "transport": settings.sf_transport}

    @app.get("/form")
    def form() -> FileResponse:
        return FileResponse(STATIC_DIR / "form.html")

    @app.get("/schema")
    def schema() -> JSONResponse:
        version, data = load_latest(settings)
        if data is None:
            return JSONResponse({"error": "schema_not_synced"}, status_code=404)
        return JSONResponse(data)

    @app.post("/sync")
    def sync() -> JSONResponse:
        try:
            out = run_sync(app.state.client, settings)
        except SalesforceError as exc:
            return JSONResponse({"status": "error", "error": str(exc),
                                 "retryable": exc.retryable}, status_code=502)
        return JSONResponse(out)

    @app.post("/intake")
    async def intake(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"status": "error", "error": "invalid JSON body"}, status_code=400)
        header_key = request.headers.get("Idempotency-Key")
        code, body = handle_intake(settings, app.state.client, payload, header_key=header_key)
        return JSONResponse(body, status_code=code)

    @app.get("/hold-queue")
    def hold_queue(reason: Optional[str] = Query(default=None),
                   status: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        items = db.list_holds(settings.db_path, reason=reason, status=status)
        return {"count": len(items), "items": items}

    @app.get("/reports/weekly")
    def weekly_report() -> Dict[str, Any]:
        return build_weekly_report(settings)

    @app.post("/reports/weekly/export")
    def weekly_report_export() -> Dict[str, Any]:
        path = write_weekly_report(settings)
        return {"written": str(path), "report": json.loads(Path(path).read_text())}

    return app


app = create_app()
