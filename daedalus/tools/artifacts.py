"""The agent's side of artifacts: create, list, read, write and edit the artifacts of its chat and the
chat's project, and upload a picture or a font to one.

The operator may be changing the same artifact in the app while the agent writes, so every write names
the version the agent last read. The store takes it on top of anything newer when the two touched
different files, and refuses it, naming the files, only when one the write touches changed meanwhile.
The answer then says which files to read again; nothing else the agent wrote is lost, because nothing
was written.

``ArtifactCreate`` hands back the type's guide, the text of its skill: the format an artboard follows
is specific enough that an agent writing from memory gets it wrong, and the first write is where that
costs the most.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.artifacts import types as artifact_types
from daedalus.stores.artifacts import (
    FILE_MAX_BYTES,
    ArtifactError,
    ArtifactStore,
    Conflict,
    EditFailed,
    NotFound,
    Written,
    check_path,
    store_for,
)
from daedalus.stores.notes import Scope
from daedalus.tools import search_hint, tool_group
from daedalus.tools._common import error, ok, refuse_protected, services_for

READ_LIMIT = 400
REPO_SKILLS = Path(__file__).resolve().parents[2] / "skills"


def _store(context: ToolContext) -> ArtifactStore:
    return store_for(services_for(context).extra["manager"])


def link(artifact: dict[str, Any]) -> str:
    return f"[{artifact['title']}]({artifact['link']})"


async def _scopes(store: ArtifactStore, context: ToolContext) -> tuple[Scope, Scope | None]:
    return await store.scopes_of_chat(context.session_id)


async def _visible(store: ArtifactStore, context: ToolContext, artifact_id: str) -> dict[str, Any]:
    """An artifact of this chat or of its project; any other is reported as missing, not as forbidden."""
    found = await store.get(artifact_id)
    chat, project = await _scopes(store, context)
    if found is None:
        raise NotFound(artifact_id)
    scope = Scope("chat", found["session_id"]) if found["session_id"] else Scope("project", found["project_id"])
    if scope not in (chat, project):
        raise NotFound(artifact_id)
    return found


def _skills_dir(context: ToolContext) -> Path:
    settings = getattr(services_for(context).extra.get("manager"), "settings", None)
    found = getattr(settings, "skills_dir", None)
    return Path(found) if found is not None and Path(found).is_dir() else REPO_SKILLS


def _failure(context: ToolContext, exc: Exception, base_version: int | None = None) -> ToolResult:
    if isinstance(exc, NotFound):
        return error(context, "no such artifact, version or file in this chat or its project; ArtifactList shows the ids, ArtifactRead the files")
    if isinstance(exc, Conflict):
        return error(
            context,
            f"refused: {', '.join(exc.files)} changed after version {base_version} (the operator or another writer); the live version is "
            f"{exc.live_version}. ArtifactRead those files at the live version, redo your change on what is there now, and write again "
            f"with base_version={exc.live_version}. Nothing of this call was saved.",
        )
    if isinstance(exc, EditFailed):
        why = "is not in the file" if exc.reason == "not_found" else "occurs more than once; include more of the text around it so it is unique"
        return error(context, f"edit {exc.index}: the old text {why}. No edit of this call was applied.")
    return error(context, str(exc))


def _written(artifact: dict[str, Any], written: Written) -> str:
    n = written.version["n"]
    if not written.changed:
        head = f"nothing changed: the files are already so; the live version stays {n}"
    else:
        shown = ", ".join(written.paths[:20]) + (f" and {len(written.paths) - 20} more" if len(written.paths) > 20 else "")
        head = f"saved version {n} of {artifact['id']} ({shown})"
    lines = [f"{head}; link {link(artifact)}"]
    if written.warnings:
        lines.append("warnings (the version is saved; fix them with another write):")
        lines.extend(f"- {warning}" for warning in written.warnings)
    return "\n".join(lines)


@tool_group("artifacts")
@search_hint(
    "create artifact page design mockup prototype artboard landing screen html document создать артефакт страницу дизайн макет "
    "прототип экран артборд лендинг"
)
@tool(
    name="ArtifactCreate",
    description=(
        "Create an artifact the operator opens in the app: type page (an HTML page with its files, index.html first) or design "
        "(a canvas of artboards: canvas.json plus one HTML file per artboard). scope: chat (default) or project, for one every chat "
        "of the project should see. Returns the id, the link and the type's guide: read the guide before the first ArtifactWrite, "
        "which starts from base_version 0."
    ),
)
async def artifact_create(context: ToolContext, type: str, title: str, scope: str = "chat") -> ToolResult:
    store = _store(context)
    try:
        if type not in artifact_types.TYPES:
            raise ArtifactError(f"type is one of {', '.join(artifact_types.TYPES)}")
        if scope not in ("chat", "project"):
            raise ArtifactError("scope is chat or project")
        chat, project = await _scopes(store, context)
        if scope == "project" and project is None:
            raise ArtifactError("this chat is in no project, so its artifacts are the chat's own")
        made = await store.create(type, title, project if scope == "project" and project else chat, author="agent")
    except (ArtifactError, NotFound) as exc:
        return _failure(context, exc)
    guide = artifact_types.guide(type, _skills_dir(context))
    text = (
        f"created {type} artifact {made['id']} {json.dumps(made['title'], ensure_ascii=False)} in this {scope}, at version 0 (no files yet). "
        f"Link the operator to it as {link(made)}. Write its files with ArtifactWrite(id={made['id']!r}, base_version=0, files={{…}})."
    )
    if guide:
        text += f"\n\nThe {type} guide follows; write to it.\n\n{guide}"
    return ok(context, text, artifact_id=made["id"], link=made["link"])


@tool_group("artifacts")
@search_hint("list artifacts pages designs mockups which artifacts список артефактов какие есть макеты дизайны страницы прототипы покажи")
@tool(name="ArtifactList", description="List the artifacts of this chat and of its project: id, type, title, scope, live version, last change, link.")
async def artifact_list(context: ToolContext) -> ToolResult:
    store = _store(context)
    try:
        items = await store.list(session_id=context.session_id)
    except NotFound as exc:
        return _failure(context, exc)
    if not items:
        return ok(context, "no artifacts in this chat or its project yet; ArtifactCreate makes one")
    lines = [
        f"- {item['id']} {item['type']} {json.dumps(item['title'], ensure_ascii=False)} · {'chat' if item['session_id'] else 'project'}"
        f" · v{item['version']} · {item['updated_at'][:16]} · {link(item)}"
        for item in items
    ]
    return ok(context, "\n".join(lines))


@tool_group("artifacts")
@search_hint("read artifact files version source html canvas.json прочитать артефакт файлы версия исходник посмотреть код макета открыть")
@tool(
    name="ArtifactRead",
    description=(
        "Read an artifact: its live version (or version=n), every file with its size and the uploaded assets. With paths, also "
        "those files' text as numbered lines; offset (1-based line) and limit page through a long file. Read before you write: "
        "the version shown is the base_version of your next write."
    ),
)
async def artifact_read(
    context: ToolContext, id: str, paths: list[str] | None = None, version: int | None = None, offset: int = 1, limit: int = READ_LIMIT,
) -> ToolResult:
    store = _store(context)
    try:
        artifact = await _visible(store, context, id)
        shown = await store.version(id, version)
        assets = await store.assets(id)
    except NotFound as exc:
        return _failure(context, exc)
    live = artifact["version"]
    which = f"version {shown['n']}" + (" (live)" if shown["n"] == live else f" (the live one is {live})")
    lines = [f"{artifact['type']} artifact {id} {json.dumps(artifact['title'], ensure_ascii=False)}, {which}; link {link(artifact)}"]
    if shown["files"]:
        lines.append("files:")
        lines.extend(f"  {file['path']}  {file['size']} bytes  {file['content_type']}" for file in shown["files"])
    else:
        lines.append("no files yet")
    if assets:
        lines.append("assets (served at the artifact root as _blob/<id>):")
        lines.extend(f"  {asset['url']}  {asset['name']}  {asset['content_type']}  {asset['size']} bytes" for asset in assets)
    start = max(offset, 1) - 1
    count = max(1, min(limit, 2000))
    for path in paths or []:
        try:
            found = await store.read(id, path, shown["n"])
        except NotFound:
            found = None
        if found is None:
            lines.append(f"\n{path}: no such file in version {shown['n']}")
            continue
        data, content_type = found
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            lines.append(f"\n{path}: {content_type}, {len(data)} bytes of binary data; not shown")
            continue
        all_lines = text.split("\n")
        window = all_lines[start:start + count]
        header = f"\n{path} ({len(all_lines)} lines"
        header += f", showing {start + 1}-{start + len(window)})" if start or start + count < len(all_lines) else ")"
        lines.append(header + ":")
        lines.append("\n".join(f"{start + i + 1:>6}\t{line}" for i, line in enumerate(window)))
        if start + count < len(all_lines):
            lines.append(f"[{len(all_lines) - start - count} more lines; offset={start + count + 1} reads on]")
    return ok(context, "\n".join(lines), artifact_id=id, link=artifact["link"], version=shown["n"])


@tool_group("artifacts")
@search_hint("write artifact files save publish html page artboard записать артефакт сохранить файлы опубликовать страницу артборд новую версию")
@tool(
    name="ArtifactWrite",
    description=(
        "Write files of an artifact as one new version. files: {path: text} puts a file whole, {path: null} removes it; "
        "from_workspace: {path: workspace_path} copies a file of your workspace in (any bytes, e.g. a built bundle). "
        "base_version: the version you last read (0 for a new artifact). The write lands on top of newer changes to other files; "
        "it is refused, naming the files, only when a file it touches changed after base_version. Paths: letters, digits, . _ - "
        "and /, no leading dot. Answers the new version and any warnings about the type's format."
    ),
)
async def artifact_write(
    context: ToolContext, id: str, base_version: int, files: dict[str, str | None] | None = None,
    from_workspace: dict[str, str] | None = None, label: str | None = None,
) -> ToolResult:
    store = _store(context)
    try:
        artifact = await _visible(store, context, id)
        patch: dict[str, bytes | None] = {path: (None if text is None else str(text).encode("utf-8")) for path, text in (files or {}).items()}
        if from_workspace:
            services = services_for(context)
            for path, source in from_workspace.items():
                if path in patch:
                    raise ArtifactError(f"{path} is in both files and from_workspace; give it once")
                check_path(path)
                target = services.resolve(source)
                if refusal := refuse_protected(context, services, target, "copied"):
                    return refusal
                if not await services.fs.is_file(target):
                    raise ArtifactError(f"{source}: no such file in the workspace")
                data = await services.fs.read_bytes(target, limit=FILE_MAX_BYTES + 1)
                patch[path] = data
        if not patch:
            raise ArtifactError("nothing to write: give files or from_workspace")
        written = await store.publish_files(id, int(base_version), patch, author="agent", session_id=context.session_id, label=label)
    except (ArtifactError, Conflict, NotFound) as exc:
        return _failure(context, exc, base_version)
    except (OSError, ValueError) as exc:
        return error(context, f"cannot copy from the workspace: {exc}")
    return ok(context, _written(artifact, written), artifact_id=id, link=artifact["link"], version=written.version["n"])


@tool_group("artifacts")
@search_hint("edit artifact replace text change file fix artboard изменить артефакт заменить текст поправить файл артборд исправить правка")
@tool(
    name="ArtifactEdit",
    description=(
        "Change one text file of an artifact by replacement, as a new version. edits: [{old, new}], applied in order; each old must "
        "occur exactly once in the text as the edits before it left it, or nothing is applied. base_version: the version you last "
        "read; refused only when this file changed after it."
    ),
)
async def artifact_edit(context: ToolContext, id: str, base_version: int, path: str, edits: list[dict[str, Any]]) -> ToolResult:
    store = _store(context)
    try:
        artifact = await _visible(store, context, id)
        if not all(isinstance(item, dict) for item in edits or []):
            raise ArtifactError("every edit is an object {old, new}")
        written = await store.edit(id, int(base_version), path, edits, author="agent", session_id=context.session_id)
    except (ArtifactError, Conflict, EditFailed, NotFound) as exc:
        return _failure(context, exc, base_version)
    return ok(context, _written(artifact, written), artifact_id=id, link=artifact["link"], version=written.version["n"])


@tool_group("artifacts")
@search_hint("upload image picture font logo asset to artifact загрузить картинку изображение шрифт логотип в артефакт иконку фото файл")
@tool(
    name="ArtifactUpload",
    description=(
        "Upload a picture or a font from your workspace to an artifact. It is kept beside the artifact (not in a version) and served "
        "at _blob/<id> relative to the artifact's root: <img src=\"_blob/<id>\"> in a file at the top, ../_blob/<id> one folder down."
    ),
)
async def artifact_upload(context: ToolContext, id: str, workspace_path: str) -> ToolResult:
    store = _store(context)
    services = services_for(context)
    try:
        artifact = await _visible(store, context, id)
        target = services.resolve(workspace_path)
        if refusal := refuse_protected(context, services, target, "uploaded"):
            return refusal
        if not await services.fs.is_file(target):
            raise ArtifactError(f"{workspace_path}: no such file in the workspace")
        data = await services.fs.read_bytes(target, limit=FILE_MAX_BYTES + 1)
        asset = await store.add_asset(id, data, Path(str(target)).name)
    except (ArtifactError, NotFound) as exc:
        return _failure(context, exc)
    except (OSError, ValueError) as exc:
        return error(context, f"cannot upload that file: {exc}")
    return ok(
        context,
        f"uploaded {asset['name']} ({asset['content_type']}, {asset['size']} bytes) to {id}: use it as {asset['url']} from the artifact root; link {link(artifact)}",
        artifact_id=id, asset_id=asset["id"], url=asset["url"],
    )


TOOLS = [artifact_create, artifact_list, artifact_read, artifact_write, artifact_edit, artifact_upload]

__all__ = ["TOOLS", "link"]
