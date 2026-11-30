"""Console de supervision : grand workflow global (ADR-019).

- GET /ui                 : page (statique, aucune donnée) ;
- GET /ui/static/*        : JavaScript/CSS servis localement (aucun CDN) ;
- GET /ui/api/topology    : blocs, connexions, statuts réels      (jeton Bearer)
- GET /ui/api/missions    : missions récentes                     (jeton Bearer)
- GET /ui/api/missions/{id}/trace : événements réels d'exécution  (jeton Bearer)
- POST /supervision/heartbeat : signal des scripts (sauvegarde, test de restauration).
CSP stricte : scripts et styles du même domaine uniquement.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .topology import ApiObserver, TopologyService
from .trace import build_trace

STATIC = Path(__file__).parent / "static"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class HeartbeatIn(BaseModel):
    component: str = Field(pattern="^(backup|restore_test)$")
    ok: bool
    detail: str = Field(default="", max_length=500)


def mount_ui(app: FastAPI, c: Any, auth: Callable[..., Any]) -> TopologyService:
    observer = ApiObserver()
    topo = TopologyService(c, app.state, observer)

    @app.middleware("http")
    async def observe(request: Request, call_next):  # noqa: ANN001
        response = await call_next(request)
        try:
            observer.record(request.url.path, request.client.host if request.client else None)
        except Exception:  # noqa: BLE001 - l'observation ne doit jamais casser l'API
            pass
        if request.url.path.startswith("/ui"):
            response.headers["Content-Security-Policy"] = CSP
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/ui", include_in_schema=False)
    @app.get("/ui/", include_in_schema=False)
    def ui_index() -> FileResponse:
        return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")

    @app.get("/ui/static/{name}", include_in_schema=False)
    def ui_static(name: str) -> FileResponse:
        allowed = {"app.js": "text/javascript; charset=utf-8", "app.css": "text/css; charset=utf-8",
                   "favicon.svg": "image/svg+xml"}
        if name not in allowed:
            raise HTTPException(404, "introuvable")
        return FileResponse(STATIC / name, media_type=allowed[name])

    @app.get("/ui/api/topology")
    def ui_topology(force: bool = False, actor=Depends(auth)) -> dict[str, Any]:
        return topo.topology(force=force)

    @app.get("/ui/api/missions")
    def ui_missions(limit: int = 30, actor=Depends(auth)) -> list[dict[str, Any]]:
        out = []
        for m in c.manager.list_missions(min(max(limit, 1), 100)):
            out.append({"id": m["id"], "title": m["title"], "status": m["status"], "mode": m["mode"],
                        "created_at": m["created_at"].isoformat() if m["created_at"] else None,
                        "usage": m.get("usage") or {}})
        return out

    @app.get("/ui/api/missions/{mission_id}/trace")
    def ui_trace(mission_id: str, actor=Depends(auth)) -> dict[str, Any]:
        t = build_trace(c, mission_id)
        if t is None:
            raise HTTPException(404, "mission introuvable")
        return t

    @app.post("/supervision/heartbeat")
    def heartbeat(body: HeartbeatIn, actor=Depends(auth)) -> dict[str, bool]:
        at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        c.db.set_state(f"heartbeat.{body.component}", {"ok": body.ok, "detail": body.detail, "at": at})
        c.audit.record(actor.label, "supervision.heartbeat",
                       {"component": body.component, "ok": body.ok, "detail": body.detail[:200]})
        return {"recorded": True}

    return topo
