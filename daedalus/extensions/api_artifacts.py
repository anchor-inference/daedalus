"""The artifact routes of the operator's app, and the door's answers under ``/a/<token>/``.

Every write through ``/api/artifacts`` is the operator's: the app is the only caller, and the agent
writes through its tools, which mark their versions as its own. The refusals the app acts on carry
their reason as fields beside ``detail``: ``{"error": "conflict", "live_version", "files"}`` (409)
when a file the write touches changed since its base version, ``{"error": "edit", "index",
"reason"}`` (422) when an edit's text is not found once.

``POST /api/artifacts/{id}/export`` answers the exported file itself as a download (see
``daedalus.artifacts.export``); a format that needs the headless Chromium where there is none is
refused 503 ``{"error": "no_browser"}`` with the reason, and html and zip still work there.

A file read through the API comes from the app's origin, so an active document (HTML, SVG, XML) is
answered under a sandbox policy that makes it inert there even when opened directly; the page runs
only at the door, on another origin, under ``/a/``. On the app's origin those paths do not exist.
"""

from __future__ import annotations

import base64
import binascii
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from daedalus import public_address
from daedalus.artifacts import bundle, render, serving
from daedalus.artifacts import export as artifact_export
from daedalus.extensions.api_services_door import SCOPE_KEY
from daedalus.extensions.artifact_headers import artifact_headers
from daedalus.stores.artifacts import (
    FILE_MAX_BYTES,
    FILES_MAX,
    ArtifactError,
    Conflict,
    EditFailed,
    NotFound,
    TooLarge,
    link_of,
    store_for,
)
from daedalus.stores.notes import Scope

if TYPE_CHECKING:
    from daedalus.app import Application

TEXT_TYPES = ("text/", "application/json", "image/svg+xml")
HOST = re.compile(r"[A-Za-z0-9.\-]+(?::\d{1,5})?|\[[0-9A-Fa-f:.]+\](?::\d{1,5})?")
EXPIRED = "this artifact address has expired or is not valid; the app fetches a new one"


class CreateBody(BaseModel):
    type: str = Field(max_length=40)
    title: str = Field(max_length=400)
    session_id: str | None = Field(default=None, max_length=80)
    project_id: str | None = Field(default=None, max_length=80)


class RenameBody(BaseModel):
    title: str = Field(max_length=400)


class PublishBody(BaseModel):
    base_version: int = Field(ge=0)
    files: dict[str, str | None] = Field(max_length=FILES_MAX)
    encoding: Literal["utf8", "base64"] = "utf8"
    label: str | None = Field(default=None, max_length=400)


class EditItem(BaseModel):
    old: str
    new: str


class EditBody(BaseModel):
    base_version: int = Field(ge=0)
    path: str = Field(max_length=400)
    edits: list[EditItem] = Field(min_length=1, max_length=200)


class RestoreBody(BaseModel):
    version: int = Field(ge=0)


class ExportBody(BaseModel):
    format: Literal["png", "pdf", "svg", "html", "zip"]
    version: int | None = Field(default=None, ge=1)
    paths: list[str] | None = Field(default=None, min_length=1, max_length=artifact_export.TARGETS_MAX)
    scale: float = Field(default=2.0, ge=1.0, le=2.0)
    paper: Literal["a4", "letter", "A4", "Letter"] | None = None
    whole_canvas: bool = False
    page: str | None = Field(default=None, max_length=200)
    select: list[str] | None = Field(default=None, max_length=200)
    theme: Literal["dark", "light"] = "dark"
    element: str | None = Field(default=None, max_length=200)


def refused(exc: Exception) -> Exception:
    """The answer for a refusal of the store, as an exception the route raises."""
    if isinstance(exc, NotFound):
        return HTTPException(404, "no such artifact, version or file")
    if isinstance(exc, Conflict):
        return Refusal(409, {"error": "conflict", "live_version": exc.live_version, "files": exc.files,
                             "detail": f"changed since your version: {', '.join(exc.files)}; read version {exc.live_version} and write again"})
    if isinstance(exc, EditFailed):
        words = "is not in the file" if exc.reason == "not_found" else "occurs more than once; include more of the text around it"
        return Refusal(422, {"error": "edit", "index": exc.index, "reason": exc.reason, "detail": f"edit {exc.index}: the old text {words}"})
    if isinstance(exc, TooLarge):
        return HTTPException(413, str(exc))
    return HTTPException(400, str(exc))


class Refusal(Exception):
    """A refusal whose body is the fields themselves, not FastAPI's ``{"detail": …}`` wrapper."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        super().__init__(body.get("detail", ""))
        self.status = status
        self.body = body

    def response(self) -> JSONResponse:
        return JSONResponse(self.body, status_code=self.status)


def app_origin_of(value: str) -> str:
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HTTPException(400, "the app's origin is unknown")
    return f"{parts.scheme}://{parts.netloc.lower()}"


def _mime(content_type: str) -> str:
    return f"{content_type}; charset=utf-8" if content_type.startswith(TEXT_TYPES) or content_type == "text/javascript" else content_type


def _decoded(files: dict[str, str | None], encoding: str) -> dict[str, bytes | None]:
    out: dict[str, bytes | None] = {}
    for path, value in files.items():
        if value is None:
            out[path] = None
        elif encoding == "base64":
            try:
                out[path] = base64.b64decode(value, validate=True)
            except (binascii.Error, ValueError):
                raise HTTPException(400, f"{path}: not base64") from None
        else:
            out[path] = value.encode("utf-8")
    return out


def register(api: FastAPI, app: Application, auth: Callable[..., Any]) -> None:
    def store() -> Any:
        return store_for(app.manager)

    @api.exception_handler(Refusal)
    async def refusal_answer(_: Request, exc: Refusal) -> JSONResponse:
        return exc.response()

    @api.get("/api/artifacts")
    async def artifact_list(
        session_id: str | None = Query(default=None, max_length=80),
        project_id: str | None = Query(default=None, max_length=80),
        _: dict[str, Any] = Depends(auth),
    ) -> dict[str, Any]:
        try:
            return {"artifacts": await store().list(session_id=session_id, project_id=project_id)}
        except NotFound as exc:
            raise refused(exc) from exc

    @api.post("/api/artifacts")
    async def artifact_create(body: CreateBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        if bool(body.session_id) == bool(body.project_id):
            raise HTTPException(400, "an artifact belongs to a chat (session_id) or a project (project_id), one of the two")
        scope = Scope("chat", body.session_id) if body.session_id else Scope("project", str(body.project_id))
        try:
            return await store().create(body.type, body.title, scope, author="operator")
        except (ArtifactError, NotFound) as exc:
            raise refused(exc) from exc

    @api.get("/api/artifacts/{artifact_id}")
    async def artifact_get(artifact_id: str, version: int | None = Query(default=None, ge=0), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            found = await store().require(artifact_id)
            return {"artifact": found, "version": await store().version(artifact_id, version)}
        except NotFound as exc:
            raise refused(exc) from exc

    @api.patch("/api/artifacts/{artifact_id}")
    async def artifact_rename(artifact_id: str, body: RenameBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return await store().rename(artifact_id, body.title, author="operator")
        except (ArtifactError, NotFound) as exc:
            raise refused(exc) from exc

    @api.delete("/api/artifacts/{artifact_id}")
    async def artifact_delete(artifact_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, bool]:
        try:
            await store().delete(artifact_id, author="operator")
        except NotFound as exc:
            raise refused(exc) from exc
        return {"ok": True}

    @api.get("/api/artifacts/{artifact_id}/versions")
    async def artifact_versions(artifact_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            return {"versions": await store().versions(artifact_id)}
        except NotFound as exc:
            raise refused(exc) from exc

    @api.get("/api/artifacts/{artifact_id}/file/{path:path}")
    async def artifact_file(artifact_id: str, path: str, version: int | None = Query(default=None, ge=0), _: dict[str, Any] = Depends(auth)) -> Response:
        try:
            found = await store().read(artifact_id, path, version)
        except NotFound as exc:
            raise refused(exc) from exc
        if found is None:
            raise HTTPException(404, "no such file in that version")
        data, content_type = found
        headers = {**artifact_headers(content_type), "Cache-Control": "no-store" if version is None else "private, max-age=3600"}
        return Response(data, media_type=_mime(content_type), headers=headers)

    @api.post("/api/artifacts/{artifact_id}/publish")
    async def artifact_publish(artifact_id: str, body: PublishBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        files = _decoded(body.files, body.encoding)
        try:
            written = await store().publish_files(artifact_id, body.base_version, files, author="operator", label=body.label)
        except (ArtifactError, Conflict, NotFound) as exc:
            raise refused(exc) from exc
        return {"version": written.version, "warnings": written.warnings}

    @api.post("/api/artifacts/{artifact_id}/edit")
    async def artifact_edit(artifact_id: str, body: EditBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            written = await store().edit(artifact_id, body.base_version, body.path, [item.model_dump() for item in body.edits], author="operator")
        except (ArtifactError, Conflict, EditFailed, NotFound) as exc:
            raise refused(exc) from exc
        return {"version": written.version, "warnings": written.warnings}

    @api.post("/api/artifacts/{artifact_id}/restore")
    async def artifact_restore(artifact_id: str, body: RestoreBody, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            written = await store().restore(artifact_id, body.version, author="operator")
        except (ArtifactError, NotFound) as exc:
            raise refused(exc) from exc
        return {"version": written.version}

    @api.post("/api/artifacts/{artifact_id}/assets")
    async def artifact_asset(artifact_id: str, file: UploadFile = File(...), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        data = await file.read(FILE_MAX_BYTES + 1)
        try:
            return await store().add_asset(artifact_id, data, file.filename or "asset", file.content_type)
        except (ArtifactError, NotFound) as exc:
            raise refused(exc) from exc

    @api.get("/api/artifacts/{artifact_id}/assets")
    async def artifact_assets(artifact_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        try:
            await store().require(artifact_id)
            return {"assets": await store().assets(artifact_id)}
        except NotFound as exc:
            raise refused(exc) from exc

    @api.get("/api/artifacts/{artifact_id}/assets/{asset_id}")
    async def artifact_asset_bytes(artifact_id: str, asset_id: str, _: dict[str, Any] = Depends(auth)) -> Response:
        """An asset from the app's origin, for the app's own drawing (a picture on a canvas) and a
        download. Inert like a file read here: an SVG opened by itself runs nothing."""
        if await store().get(artifact_id) is None:
            raise HTTPException(404, "no such artifact")
        found = await store().asset(artifact_id, asset_id)
        if found is None:
            raise HTTPException(404, "no such asset")
        data, content_type = found
        return Response(data, media_type=_mime(content_type), headers={**artifact_headers(content_type), "Cache-Control": "private, max-age=3600"})

    @api.get("/api/canvas-links/{canvas_id}")
    async def canvas_link(canvas_id: str, _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """The artifact an old canvas became. Chat messages written before the canvases were converted
        carry ``/app/canvas/<id>`` links, and the app follows them here; nothing else of the old
        addresses is kept."""
        row = await app.manager.db.fetchone(
            "SELECT l.artifact_id FROM artifact_canvas_links l JOIN artifacts a ON a.id=l.artifact_id WHERE l.canvas_id=? AND a.deleted_at IS NULL", (canvas_id,),
        )
        if row is None:
            raise HTTPException(404, "no artifact was made from that canvas, or it was deleted")
        return {"id": row["artifact_id"], "link": link_of(str(row["artifact_id"]))}

    @api.post("/api/artifacts/{artifact_id}/export")
    async def artifact_export_file(artifact_id: str, body: ExportBody, _: dict[str, Any] = Depends(auth)) -> Response:
        """The artifact as a file to save: ``{format, version?, paths?, scale?, paper?, whole_canvas?,
        page?, select?, theme?, element?}``. ``select`` names artboards and canvas elements and is the canvas
        with only those, in the ``theme`` the app shows it in. ``element`` cuts a png or an svg of the
        one file in ``paths`` to one element of it. Answered as an attachment under a
        readable name; what the export could not carry along (a missing file, a scale lowered to
        fit) is in ``X-Export-Notes`` as a JSON list."""
        # A name in ``select`` is an artboard's path or an element's id; neither is longer than a file path.
        if any(len(name) > 260 for name in body.select or []):
            raise HTTPException(422, "select names artboards and elements, each at most 260 characters")
        request = artifact_export.Request(body.format, body.version, body.paths, body.scale, body.paper.lower() if body.paper else None,
                                          body.whole_canvas, body.page, select=body.select, theme=body.theme, element=body.element)
        try:
            made = await artifact_export.exporter_for(app.manager).export(artifact_id, request)
        except NotFound as exc:
            raise refused(exc) from exc
        except bundle.ExportError as exc:
            raise Refusal(400, {"error": "export", "detail": str(exc)}) from None
        except render.Unavailable as exc:
            raise Refusal(503, {"error": "no_browser", "detail": str(exc)}) from None
        except (render.RenderFailed, TimeoutError) as exc:
            raise Refusal(502, {"error": "render", "detail": str(exc) or "the render took too long"}) from None
        headers = {
            **artifact_headers(made.content_type),
            "Content-Disposition": bundle.content_disposition(made.filename, made.readable),
            "Cache-Control": "no-store",
            "X-Artifact-Version": str(made.version),
        }
        if made.notes:
            headers["X-Export-Notes"] = bundle.notes_header(made.notes)
        return Response(made.data, media_type=_mime(made.content_type), headers=headers)

    @api.get("/api/artifacts/{artifact_id}/frame")
    async def artifact_frame(artifact_id: str, request: Request, version: int | None = Query(default=None, ge=0), _: dict[str, Any] = Depends(auth)) -> dict[str, Any]:
        """A signed address on the services door. With no door (an https app whose services address
        is not set) there is no address at all: the page never runs on the app's own origin."""
        try:
            found = await store().require(artifact_id)
            if version is not None:
                await store().version(artifact_id, version)
        except NotFound as exc:
            raise refused(exc) from exc
        door = public_address.services_base(app.settings)
        if not door:
            raise Refusal(409, {"error": "needs_door", "detail": "this installation has no services address, so artifacts cannot be shown; set SERVICES_PUBLIC_URL"})
        parent = app_origin_of(request.headers.get("origin") or f"{request.url.scheme}://{request.headers.get('host', '')}")
        expires = int(time.time()) + serving.ADDRESS_HOURS * 3600
        token = await serving.signer_for(app.manager).sign(serving.Address(found["id"], version, expires, parent))
        return {"base": f"{door}{serving.PREFIX}{token}/", "expires_at": expires, "version": found["version"] if version is None else version}

    # The artifact itself, at the door. No auth: the signed address is the credential. On the app's
    # origin these paths do not exist, so an artifact never runs beside the operator's session.

    @api.get("/a/{token}")
    async def artifact_root(token: str, request: Request) -> Response:
        if not request.scope.get(SCOPE_KEY):
            raise HTTPException(404, "not here")
        return RedirectResponse(f"{serving.PREFIX}{token}/")

    @api.api_route("/a/{token}/{path:path}", methods=["GET", "HEAD"])
    async def artifact_served(token: str, path: str, request: Request) -> Response:
        if not request.scope.get(SCOPE_KEY):
            raise HTTPException(404, "not here")
        address = await serving.signer_for(app.manager).verify(token)
        artifact = await store().get(address.artifact_id) if address is not None else None
        if address is None or artifact is None:
            return Response(EXPIRED, status_code=410, media_type="text/plain", headers={"Cache-Control": "no-store"})
        host = request.headers.get("host", "")
        if not HOST.fullmatch(host):
            return Response("bad host", status_code=400, media_type="text/plain")
        own = f"{request.url.scheme}://{host}{serving.PREFIX}{token}/"
        headers = {
            "Content-Security-Policy": serving.policy(address.app_origin, own),
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store" if address.version is None else "private, max-age=3600",
            # The page's origin is opaque, so its own fetches and its fonts are cross-origin requests.
            "Access-Control-Allow-Origin": "*",
            "Cross-Origin-Resource-Policy": "cross-origin",
            "X-Robots-Tag": "noindex, nofollow",
        }
        if path == "" or path.endswith("/"):
            path += "index.html"
        name = path.rsplit("/", 1)[-1]
        found: tuple[bytes, str] | None
        if name == serving.RUNTIME_NAME:
            found = serving.runtime(), "text/javascript"
        elif path.startswith("_blob/"):
            found = await store().asset(artifact["id"], path.removeprefix("_blob/"))
        else:
            try:
                found = await store().read(artifact["id"], path, address.version)
            except NotFound:
                found = None
        if found is None:
            return Response("not found", status_code=404, media_type="text/plain", headers=headers)
        data, content_type = found
        if content_type == "text/html":
            data = serving.inject(data, token)
        return Response(b"" if request.method == "HEAD" else data, media_type=_mime(content_type), headers=headers)


__all__ = ["register"]
