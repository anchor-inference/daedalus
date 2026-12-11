"""A public link to an artifact: made, read and revoked by the operator, and read by anyone who holds it.

``/api/artifacts/{id}/share`` is the operator's: ``POST`` makes the link (or changes which version an
existing one shows, keeping its address), ``GET`` answers the link in force or null, ``DELETE``
revokes it. Sharing again after a revoke mints a new token: an address once revoked never works again.

The public side lives on the app's own host, because that is the address the operator hands on, and
asks for no credential, because the token is one:

- ``/share/<token>/`` is the viewer shell, the app's ``share.html`` build: a page full-window, a design
  as a read-only canvas. It is the app's own code and runs as such;
- ``/share/<token>/meta`` is what the shell draws from: title, type, version, files, the assets and,
  for a design, the canvas;
- ``/share/<token>/a/<path>`` is the artifact's files at the shared version, its assets under
  ``_blob/`` and the runtime as ``support.js``.

The files are the agent's HTML on the app's origin, so every answer under ``a/`` carries the door's
policy (``daedalus.artifacts.serving.policy``) with its ``sandbox``: the page runs with an opaque
origin, reads no cookie and no storage of the app's, and its requests to the API arrive as a stranger's,
which the cookie guard refuses. The policy names this link's ``a/`` prefix as the only place the page
loads from, and the app's own origin as the only one that may frame it. Nothing here is indexed.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from daedalus.artifacts import canvas, serving
from daedalus.extensions.api_artifacts import HOST, _mime, refused
from daedalus.extensions.api_services_door import SCOPE_KEY
from daedalus.stores.artifacts import ArtifactError, NotFound, store_for

if TYPE_CHECKING:
    from daedalus.app import Application

PREFIX = "/share/"
SHELL = "share.html"
"""The viewer shell's file in the app's build (``miniapp/dist``); its scripts and styles sit in the
build's ``assets`` and load from ``/app/assets/``, as the app's own do."""
NOT_SHARED = "this link does not exist or has been turned off"
PUBLIC_HEADERS = {"X-Robots-Tag": "noindex, nofollow, noarchive", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
"""On every public answer. No referrer, so the token in the address does not travel to a site the page
links to."""


class ShareBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int | None = Field(default=None, ge=1)
    """The version the link shows; null follows the live version."""


def _gone() -> Response:
    return Response(NOT_SHARED, status_code=404, media_type="text/plain; charset=utf-8", headers={**PUBLIC_HEADERS, "Cache-Control": "no-store"})


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def store() -> Any:
        return store_for(app.manager)

    def shell_file() -> Path:
        return app.settings.bot_repo_dir / "miniapp" / "dist" / SHELL

    @api.post("/api/artifacts/{artifact_id}/share")
    async def artifact_share(artifact_id: str, body: ShareBody | None = None, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await store().share(artifact_id, body.version if body is not None else None)
        except (ArtifactError, NotFound) as exc:
            raise refused(exc) from exc

    @api.get("/api/artifacts/{artifact_id}/share")
    async def artifact_share_get(artifact_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any] | None:
        try:
            return await store().shared_link(artifact_id)
        except NotFound as exc:
            raise refused(exc) from exc

    @api.delete("/api/artifacts/{artifact_id}/share")
    async def artifact_unshare(artifact_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, bool]:
        try:
            return {"revoked": await store().revoke_share(artifact_id)}
        except NotFound as exc:
            raise refused(exc) from exc

    # The public side. Not on the services door: the link is the app's address, and the door serves
    # other things under its own rules.

    @api.get("/share/{token}")
    async def share_root(token: str, request: Request) -> Response:
        if request.scope.get(SCOPE_KEY):
            raise HTTPException(404, "not here")
        return RedirectResponse(f"{PREFIX}{token}/", headers=PUBLIC_HEADERS)

    @api.get("/share/{token}/")
    async def share_shell(token: str, request: Request) -> Response:
        if request.scope.get(SCOPE_KEY):
            raise HTTPException(404, "not here")
        if await store().by_share(token) is None:
            return _gone()
        try:
            html = shell_file().read_bytes()
        except OSError:
            return Response(
                "the shared view is not built on this installation (miniapp/dist/share.html is missing); run npm run build in miniapp",
                status_code=503, media_type="text/plain; charset=utf-8", headers={**PUBLIC_HEADERS, "Cache-Control": "no-store"},
            )
        return Response(html, media_type="text/html; charset=utf-8", headers={
            **PUBLIC_HEADERS, "Cache-Control": "no-store", "Content-Security-Policy": "frame-ancestors 'self'",
        })

    @api.get("/share/{token}/meta")
    async def share_meta(token: str, request: Request) -> Response:
        if request.scope.get(SCOPE_KEY):
            raise HTTPException(404, "not here")
        found = await store().by_share(token)
        if found is None:
            return _gone()
        artifact, n, _pinned = found
        try:
            version = await store().version(artifact["id"], n)
        except NotFound:
            return _gone()
        index = None
        if artifact["type"] == "design" and any(file["path"] == canvas.INDEX for file in version["files"]):
            read = await store().read(artifact["id"], canvas.INDEX, n)
            try:
                index = canvas.load(read[0]) if read is not None else None
            except (canvas.CanvasError, UnicodeDecodeError):
                index = None
        assets = await store().assets(artifact["id"])
        body = {
            "title": artifact["title"], "type": artifact["type"], "version": n,
            "files": [{"path": file["path"], "size": file["size"], "content_type": file["content_type"]} for file in version["files"]],
            "assets": [{"id": asset["id"], "name": asset["name"], "content_type": asset["content_type"], "url": asset["url"]} for asset in assets],
            "canvas": index,
            "base": f"{PREFIX}{token}/a/",
        }
        return JSONResponse(body, headers={**PUBLIC_HEADERS, "Cache-Control": "no-store"})

    @api.api_route("/share/{token}/a/{path:path}", methods=["GET", "HEAD"])
    async def share_file(token: str, path: str, request: Request) -> Response:
        if request.scope.get(SCOPE_KEY):
            raise HTTPException(404, "not here")
        found = await store().by_share(token)
        if found is None:
            return _gone()
        artifact, n, pinned = found
        host = request.headers.get("host", "")
        if not HOST.fullmatch(host):
            return Response("bad host", status_code=400, media_type="text/plain")
        origin = f"{request.url.scheme}://{host}"
        own = f"{origin}{PREFIX}{token}/a/"
        headers = {
            **PUBLIC_HEADERS,
            "Content-Security-Policy": serving.policy(origin, own),
            # A pinned link's files never change; one that follows the live version is read fresh.
            "Cache-Control": "private, max-age=3600" if pinned else "no-store",
            "Access-Control-Allow-Origin": "*",
            "Cross-Origin-Resource-Policy": "cross-origin",
        }
        if path == "" or path.endswith("/"):
            path += "index.html"
        name = path.rsplit("/", 1)[-1]
        served: tuple[bytes, str] | None
        if name == serving.RUNTIME_NAME:
            served = serving.runtime(), "text/javascript"
        elif path.startswith("_blob/"):
            served = await store().asset(artifact["id"], path.removeprefix("_blob/"))
        else:
            try:
                served = await store().read(artifact["id"], path, n)
            except NotFound:
                served = None
        if served is None:
            return Response("not found", status_code=404, media_type="text/plain", headers=headers)
        data, content_type = served
        if content_type == "text/html" and b"support.js" not in data:
            # As at the door: a page that does not load the runtime gets it first, so the viewer hears
            # that it is ready; one that names it is left byte for byte as written.
            data = serving.place_first(data, f'<script src="{PREFIX}{token}/a/{serving.RUNTIME_NAME}"></script>'.encode())
        return Response(b"" if request.method == "HEAD" else data, media_type=_mime(content_type), headers=headers)


__all__ = ["PREFIX", "SHELL", "register"]
