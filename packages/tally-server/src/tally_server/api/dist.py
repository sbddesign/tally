"""Serve the client installer and release artifacts from $TALLY_DIST_DIR.

Unauthenticated on purpose: the installer is how a new person on the tailnet
gets the agent, and it contains no secrets (the token is typed in). Reachability
is the tailnet boundary. Files are published with `make publish` (see the
Makefile); nothing here is part of the server's own build.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, PlainTextResponse

from ..context import AppContext, instance_ctx
from ..errors import ApiError

router = APIRouter(tags=["dist"])

MANIFEST = "manifest.json"
INSTALLER = "install.sh"


def _dist_file(c: AppContext, name: str) -> Path:
    root = c.settings.dist_dir.resolve()
    if "/" in name or name.startswith(".") or not name:
        raise ApiError("not_found", "no such file", 404)
    path = (root / name).resolve()
    if path.parent != root or not path.is_file():
        raise ApiError(
            "not_found",
            f"{name} is not published on this server (publish client artifacts to {c.settings.dist_dir} with `make publish`)",
            404,
        )
    return path


@router.get("/install.sh", response_class=PlainTextResponse)
def install_script(mcp: bool = False, c: AppContext = Depends(instance_ctx)):
    if mcp:
        release = json.loads(_dist_file(c, MANIFEST).read_text(encoding="utf-8"))
        if "mcp-stdio-v1" not in release.get("capabilities", []):
            # A server upgrade does not replace the separately published client artifacts.
            raise ApiError(
                "client_upgrade_required",
                "The published client predates MCP support. Ask the operator to run make publish from the current checkout, then retry this install command.",
                409,
            )
    path = _dist_file(c, INSTALLER)
    return PlainTextResponse(
        path.read_text(encoding="utf-8"), media_type="text/x-shellscript", headers={"Cache-Control": "no-store"}
    )


@router.get("/dist/manifest.json")
def manifest(c: AppContext = Depends(instance_ctx)):
    path = _dist_file(c, MANIFEST)
    json.loads(path.read_text(encoding="utf-8"))  # refuse to serve a broken manifest
    return FileResponse(path, media_type="application/json")  # raw file: keeps the human-readable layout


@router.get("/dist/{name}")
def artifact(name: str, c: AppContext = Depends(instance_ctx)):
    path = _dist_file(c, name)
    return FileResponse(path, filename=name, media_type="application/octet-stream")
