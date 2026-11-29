"""File tools: read, write, edit, find, search."""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
import shlex
import unicodedata
from pathlib import Path
from typing import Any

from protocore.contracts.tool_roles import ToolArgumentSlot, ToolRole, ToolRoleMap
from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.host.filesystem import FileTooLarge, LocalFS, NotRegularFile
from daedalus.host.guest_turns import WROTE_KEY
from daedalus.host.nested_rules import rules_note
from daedalus.host.services import PathOutsideProject
from daedalus.processes import end_tree
from daedalus.stores.control import ControlConflict, ControlDenied
from daedalus.tools import search_hint
from daedalus.tools._common import (
    FRAME_CHARS,
    call_id,
    clip,
    error,
    ok,
    output_limit,
    refuse_protected,
    services_for,
    tool_config,
)
from daedalus.tools.shell import shell_argv, shell_environment

logger = logging.getLogger(__name__)

_MAX_LINE_CHARS = 2000


_LINE_BREAK = re.compile(r"\r\n|\r|\n")


def split_lines(text: str, *, keepends: bool = False) -> list[str]:
    """The file's lines, broken only at CRLF, CR and LF, the way an editor and ``grep -n`` count them.

    ``str.splitlines`` also breaks at U+2028, U+0085, form feed and a few more; one such character in
    a file shifted every later line number Read printed, so an Edit aimed at "line 40" missed.
    """
    lines: list[str] = []
    start = 0
    for match in _LINE_BREAK.finditer(text):
        lines.append(text[start : match.end() if keepends else match.start()])
        start = match.end()
    if start < len(text):
        lines.append(text[start:])
    return lines


def dominant_newline(text: str) -> str:
    """The line ending most of the file uses; LF for a file with none, or on a tie."""
    crlf = text.count("\r\n")
    counts = {"\n": text.count("\n") - crlf, "\r\n": crlf, "\r": text.count("\r") - crlf}
    best = max(counts, key=lambda ending: (counts[ending], ending == "\n"))
    return best if counts[best] else "\n"


def with_newline(text: str, ending: str) -> str:
    """``text`` with every line break spelled ``ending``; untouched when that is LF.

    A model writes LF whatever the file holds. Left alone for LF so a deliberate CR in new text for
    an LF file still lands as written.
    """
    if ending == "\n":
        return text
    return _LINE_BREAK.sub(ending, text)


def edit_keeping_newlines(text: str, old: str, new: str, *, replace_all: bool = False) -> tuple[str, int, str]:
    """:func:`apply_edit` on the file as it is, with ``old`` and ``new`` spelled in its line ending.

    In a mixed file the text the model means may sit in the minority ending, so the spelling it sent
    is tried as well before the loose matches.
    """
    ending = dominant_newline(text)
    if ending == "\n":
        return apply_edit(text, old, new, replace_all=replace_all)
    native_old, native_new = with_newline(old, ending), with_newline(new, ending)
    if native_old in text or old not in text:
        return apply_edit(text, native_old, native_new, replace_all=replace_all)
    return apply_edit(text, old, new, replace_all=replace_all)


def _resolve_path(context: ToolContext, services: Any, path: str | None, action: str) -> tuple[Path | None, ToolResult | None]:
    candidate = Path(path or ".").expanduser()
    if not candidate.is_absolute():
        candidate = services.workspace_dir / candidate
    if refusal := refuse_protected(context, services, candidate, action):
        return None, refusal
    try:
        # A writer is held to the folders the session may write, so a folder marked read-only is
        # refused to Write and Edit while Read, Find and Search still see it.
        return services.resolve(path, write=action in ("written", "edited")), None
    except PathOutsideProject as exc:
        return None, error(context, str(exc))


async def _as_spelled(fs: Any, target: Path) -> Path:
    """The path as the disk spells it, when it differs from the model's only in Unicode normal form.

    A file uploaded from macOS keeps its name decomposed (NFD: "и" and a combining breve for "й"),
    while a model always writes the composed form. Find listed such a file and Read answered "no such
    file", so a member worked round it through Exec and the host never saw the input opened.
    """
    if await fs.exists(target):
        return target
    for form in ("NFC", "NFD"):
        other = Path(unicodedata.normalize(form, str(target)))
        if other != target and await fs.exists(other):
            return other
    return target


async def folder_rules(context: ToolContext, services: Any, target: Path, *, folder: bool = False) -> str:
    """The rules files of the folders on the way to ``target`` that this run has not seen yet, for the
    head of the result (see :mod:`daedalus.host.nested_rules`), or nothing."""
    if not tool_config(context).nested_rules:
        return ""
    manager = services.extra.get("manager")
    live_state = getattr(manager, "live_state", None)
    state = live_state(context.session_id) if live_state is not None and context.session_id else None
    if state is not None and state.metadata.get(WROTE_KEY):
        return ""  # a guest could have written them (see SessionManager._workspace_note)
    redactor = getattr(manager, "redactor", None)
    try:
        return await rules_note(services, target, folder=folder, redact=redactor.redact if redactor is not None else None)
    except Exception:  # noqa: BLE001 — the tool did its work; rules that cannot be read must not turn it into an error
        logger.warning("could not read the folder rules for %s", target, exc_info=True)
        return ""


@search_hint(
    "read open view show file contents cat lines config source "
    "прочитать прочитай открыть открой показать покажи содержимое файла конфиг глянуть глянь"
)
@tool(
    name="Read",
    description=(
        "Read a text file. Returns numbered lines. Use offset (1-based line) and limit to page "
        "through large files. Relative paths resolve against the session workspace. Not for PDF or Office "
        "files: DocView reads a PDF; convert an Office file to PDF with Exec (soffice) first."
    ),
)
async def read_file(
    context: ToolContext, path: str, offset: int = 1, limit: int = 400
) -> ToolResult:
    services = services_for(context)
    if path.startswith("att:"):
        from daedalus.stores.files import FileRefused  # Lazy: attachment reads alone need the file store.
        from daedalus.tools.vision import VisionUnavailable, kept_body  # Lazy: text reads avoid vision imports.

        manager = services.extra.get("manager")
        if manager is None:
            return error(context, "kept files are unavailable in this session")
        owner = await manager.db.fetchone("SELECT project_id FROM sessions WHERE id=?", (services.session_id,))
        if owner is None or not owner["project_id"]:
            return error(context, "this session has no project file scope")
        try:
            stored = await manager.files.in_scope(path, owner["project_id"])
            data = await manager.files.read(stored)
            body = await kept_body(manager, data, stored, offset=offset, limit=limit, session_id=services.session_id)
        except (FileRefused, VisionUnavailable, OSError, ValueError) as exc:
            return error(context, str(exc))
        return ok(context, f"{stored.handle} {stored.name} ({stored.mime}, {stored.size} bytes):\n{body}")
    fs = services.fs
    target, refusal = _resolve_path(context, services, path, "read")
    if refusal is not None:
        return refusal
    assert target is not None
    if services.exec_backend is not None and _is_skill_file(services, target):
        # The skills are on this machine whatever machine the session's files are on: Skill printed this
        # path, and asked of the operator's host it named nothing.
        fs = LocalFS()
    target = await _as_spelled(fs, target)
    if not await fs.exists(target):
        return error(context, f"no such file: {target}")
    if await fs.is_dir(target):
        entries = await fs.listdir(target)
        return ok(context, f"{target} is a directory with {len(entries)} entries:\n" + "\n".join(entries[:500]))
    if (named := _document_refusal(target)) is not None:
        # By the name, before any byte is decoded: a PDF written without compressed streams is plain
        # ASCII and read as text, its page operators handed to the model as if they were the words.
        return error(context, named)
    budget = output_limit(context)
    start = max(offset, 1) - 1
    rules = await folder_rules(context, services, target)
    room = max(budget - FRAME_CHARS - len(rules), FRAME_CHARS)
    try:
        # Streamed: only the window is decoded and held, so a multi-gigabyte log costs what the window
        # costs, and a pipe or a device is refused before it is opened (see open_regular).
        window = await fs.read_window(target, start=start, max_lines=max(1, limit), max_chars=room, line_chars=_MAX_LINE_CHARS)
    except NotRegularFile as exc:
        return error(context, f"{exc}. Read opens regular files only; use Exec if you mean to read from it, with a timeout.")
    except UnicodeDecodeError:
        return error(context, _binary_refusal(target, await fs.size(target)))
    except FileNotFoundError:
        return error(context, f"no such file: {target}")
    except OSError as exc:
        return error(context, f"could not read {target}: {exc}")
    shown = window.lines
    total = window.total_lines
    if not shown and start > 0:
        known = f"{total} lines" if total is not None else f"{window.size} bytes"
        return ok(context, rules + f"[{target} has {known}; offset={offset} is past its end]", total_lines=total)
    numbered = "\n".join(f"{start + i + 1:>6}\t{line}" for i, line in enumerate(shown))
    end = start + len(shown)
    whole = start == 0 and not window.more and not window.cut
    header = ""
    if not whole and (window.size > budget or window.cut):
        # The model asked for a file it cannot be shown whole. Say so before the lines, not after: a
        # slice read as the whole file is how a wrong answer gets written confidently.
        if total == 1 and window.cut:
            header = (
                f"[{target}: {window.size} bytes on a single line — one call shows at most "
                f"{_MAX_LINE_CHARS} characters of it; use Exec with cut/sed, or Grep, for the rest]\n"
            )
        else:
            lines_known = f"{total} lines" if total is not None else "too large to count its lines"
            header = f"[{target}: {window.size} bytes, {lines_known} — showing lines {start + 1}-{end} of them]\n"
    footer = ""
    if window.cut and not (total == 1 and header):
        named = ", ".join(str(start + i + 1) for i in window.cut[:8]) + (" and more" if len(window.cut) > 8 else "")
        which = f"line {named} ran past {_MAX_LINE_CHARS} characters and was" if len(window.cut) == 1 else f"lines {named} ran past {_MAX_LINE_CHARS} characters and were"
        footer += f"\n[{which} cut to that; use Exec with cut/sed, or Grep, for the rest]"
    if window.more:
        remaining = f"{total - end} more lines" if total is not None else "more lines follow"
        footer += f"\n[{remaining}; continue with offset={end + 1}]"
    body = clip(numbered, room)
    return ok(context, rules + header + body + footer, total_lines=total)


def _is_skill_file(services: Any, target: Path) -> bool:
    manager = services.extra.get("manager")
    skills = getattr(getattr(manager, "settings", None), "skills_dir", None)
    if skills is None:
        return False
    try:
        return Path(target).resolve().is_relative_to(Path(skills).resolve())
    except OSError:
        return False


_PICTURES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_OFFICE = frozenset({".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp", ".rtf"})


def _document_refusal(target: Path) -> str | None:
    """What reads a PDF, an Office file or a picture instead of Read, or ``None`` for any other file."""
    suffix = target.suffix.lower()
    if suffix == ".pdf":
        return (f"{target} is a PDF: read it with DocView, which gives its text by pages (pages='1-5') and shows a "
                "page to you as a picture (mode='native'), a scan above all")
    if suffix in _PICTURES:
        return f"{target} is a picture: look at it with ImageView, which shows it to you"
    if suffix in _OFFICE:
        return (f"{target} is an Office file: convert it with Exec `soffice --headless --convert-to pdf --outdir <dir> {target}` "
                "and read the PDF with DocView, or read it in Python with python-docx, openpyxl or python-pptx")
    return None


def _binary_refusal(target: Path, size: int) -> str:
    # The document formats are named with the command that reads each: told only "binary", an agent
    # given a PDF went looking for a library to install when a converter was already there.
    return (
        f"{target} is binary ({size} bytes) and would be unreadable as text. A PDF: DocView, which reads it by pages "
        "as text and shows a page as a picture; a .docx, .xlsx or .pptx: python-docx, openpyxl or python-pptx, or "
        "`soffice --headless --convert-to pdf` and then DocView; an image: ImageView; anything else: Exec with "
        "file/xxd/strings. The environment line of your instructions says which of these are installed."
    )


@search_hint(
    "write create new file save overwrite put content "
    "записать запиши создать создай новый файл сохранить сохрани перезаписать перезапиши"
)
@tool(
    name="Write",
    description=(
        "Create or overwrite a text file with the given content. Parent directories are created. One reply has an "
        "output cap, and a call cut by it saves only what was written so far: write a file larger than about 20 KB "
        "in parts — Write the first part, AppendFile each next one, then FinalizeFile."
    ),
)
async def write_file(context: ToolContext, path: str, content: str) -> ToolResult:
    services = services_for(context)
    if call_id(context).startswith(SALVAGE_CALL_PREFIX):
        return await _save_cut_write(context, services, path, content)
    target, refusal = _resolve_path(context, services, path, "written")
    if refusal is not None:
        return refusal
    assert target is not None
    fs = services.fs
    try:
        # Overwriting a CRLF file keeps it CRLF; a new file is LF, as the model wrote it.
        if "\r" not in content and await fs.is_file(target):
            content = with_newline(content, dominant_newline(await fs.read_text(target)))
    except (OSError, ValueError):  # unreadable, not text, or too large to load: written as sent
        pass
    try:
        await fs.write_text(target, content)
    except (OSError, ControlConflict, ControlDenied) as exc:
        return error(context, f"could not write {target}: {exc}")
    return ok(context, await folder_rules(context, services, target) + f"wrote {len(content)} characters to {target}" + await diagnostics(services, target) + await board_note(context, services, target), path=str(target))


@search_hint(
    "edit change replace fix typo modify patch line update value version string several edits batch multiple replacements "
    "поменять поменяй заменить замени исправить исправь поправить поправь изменить измени опечатка правка обновить значение несколько правок"
)
@tool(
    name="Edit",
    description=(
        "Replace a substring in a text file. old_string must match once unless replace_all is true; an "
        "exact match is tried first, then one ignoring trailing whitespace, then one ignoring indentation "
        "(the file's indentation is kept). On a miss the error shows the closest lines. Several changes to "
        "one file: edits=[{old_string, new_string, replace_all?}, …] instead, applied in order, all or none."
    ),
)
async def edit_file(
    context: ToolContext, path: str, old_string: str | None = None, new_string: str | None = None, replace_all: bool = False,
    edits: list[dict[str, Any]] | None = None,
) -> ToolResult:
    """One replacement, or a batch of them that lands whole or not at all.

    The batch is this tool's and not a second one's: with ``Edit`` and ``MultiEdit`` side by side, models
    sent ``Edit(edits=[…])``, were told the argument was unknown, and failed twice more before they
    found the other name. One tool with both shapes has nothing to confuse."""
    if edits is not None and (old_string is not None or new_string is not None):
        return error(context, "pass either old_string and new_string, or edits, not both")
    if edits is None:
        if old_string is None or new_string is None:
            return error(context, "Edit needs old_string and new_string, or edits=[{old_string, new_string}, …]")
        edits = [{"old_string": old_string, "new_string": new_string, "replace_all": replace_all}]
        single = True
    else:
        single = False
        if not edits:
            return error(context, "edits is empty")
        if not all(isinstance(edit, dict) for edit in edits):
            return error(context, "each item of edits is an object {old_string, new_string, replace_all?}")
    services = services_for(context)
    target, refusal = _resolve_path(context, services, path, "edited")
    if refusal is not None:
        return refusal
    assert target is not None
    fs = services.fs
    target = await _as_spelled(fs, target)
    if not await fs.is_file(target):
        return error(context, f"no such file: {target}")
    try:
        text = await fs.read_text(target)
    except (OSError, ValueError) as exc:
        return error(context, _unreadable_for_edit(target, exc))
    total, how = 0, "exactly"
    for index, edit in enumerate(edits, 1):
        old, new = str(edit.get("old_string", "")), str(edit.get("new_string", ""))
        try:
            text, count, how = edit_keeping_newlines(text, old, new, replace_all=bool(edit.get("replace_all", False)))
        except EditMiss as miss:
            return error(context, str(miss) if single else f"edit {index} of {len(edits)} failed, file unchanged: {miss}")
        total += count
    try:
        await fs.write_text(target, text)
    except (OSError, ControlConflict, ControlDenied) as exc:
        return error(context, f"could not write {target}: {exc}")
    if single:
        said = f"edited {target}: {total} replacement(s)" + (f" (matched {how})" if how != "exactly" else "")
    else:
        said = f"edited {target}: {total} replacement(s) in {len(edits)} edits"
    return ok(context, await folder_rules(context, services, target) + said + await diagnostics(services, target) + await board_note(context, services, target), path=str(target))


def _unreadable_for_edit(target: Path, exc: Exception) -> str:
    """Why an edit could not load the file, with the way round it."""
    if isinstance(exc, FileTooLarge):
        return f"{exc}; an edit loads the whole file, so change a file this large with Exec (sed, a script) instead"
    if isinstance(exc, UnicodeDecodeError):
        return f"{target} is not UTF-8 text, so it cannot be edited as text; use Exec for it"
    return f"could not read {target}: {exc}"


class EditMiss(ValueError):
    """The old text is not in the file; the message shows the nearest lines so the next attempt can be exact."""


def _loose_hits(text: str, old: str) -> tuple[list[int], int, str]:
    """Line indices where ``old`` occurs ignoring trailing whitespace, then ignoring indentation: ``(hits, n_lines, how)``."""
    lines = split_lines(text, keepends=True)
    old_lines = split_lines(old)
    if not old_lines:
        raise EditMiss("old_string is empty")
    for how, norm in (("ignoring trailing whitespace", lambda x: x.rstrip()), ("ignoring indentation", lambda x: x.strip())):
        wanted = [norm(line) for line in old_lines]
        hits = [i for i in range(len(lines) - len(wanted) + 1) if [norm(line.rstrip("\r\n")) for line in lines[i : i + len(wanted)]] == wanted]
        if hits:
            return hits, len(wanted), how
    raise EditMiss("old_string not found in file" + nearest_window(text, old))


NEAREST_MAX_LINES = 40_000
"""Files longer than this get no "closest lines" hint: scoring windows of a huge file would stall the turn."""


def nearest_window(text: str, old: str, *, context_lines: int = 2) -> str:
    """The lines of the file that look most like ``old``, numbered, so the caller sees what is actually there.

    Bounded: candidate windows are the lines closest to ``old``'s first line (a cheap per-line ratio), and only
    the best few are scored as whole windows.
    """
    lines = split_lines(text)
    old_lines = split_lines(old) or [old]
    size = max(1, len(old_lines))
    if not lines or len(lines) > NEAREST_MAX_LINES:
        return ""
    first = old_lines[0].strip()
    matcher = difflib.SequenceMatcher(None, "", first)
    scored: list[tuple[float, int]] = []
    for i, line in enumerate(lines[: max(1, len(lines) - size + 1)]):
        matcher.set_seq1(line.strip())
        if matcher.real_quick_ratio() < 0.5 or matcher.quick_ratio() < 0.5:
            continue
        scored.append((matcher.quick_ratio(), i))
    scored.sort(reverse=True)
    best, best_at = 0.0, 0
    for _, i in scored[:12]:
        ratio = difflib.SequenceMatcher(None, "\n".join(lines[i : i + size]), old).ratio()
        if ratio > best:
            best, best_at = ratio, i
    if best < 0.3:
        return ""
    start = max(0, best_at - context_lines)
    end = min(len(lines), best_at + size + context_lines)
    shown = "\n".join(f"{n + 1:>6}\t{lines[n][:_MAX_LINE_CHARS]}" for n in range(start, end))
    return f". The closest lines ({best:.0%} similar):\n{shown}"


def _reindent(new: str, old: str, block: str) -> str:
    """The replacement carried to the indentation the file actually has at the matched block."""
    indent = block[: len(block) - len(block.lstrip())]
    old_indent = old[: len(old) - len(old.lstrip())]
    return "\n".join((indent + line[len(old_indent):]) if line.startswith(old_indent) and line.strip() else line for line in new.split("\n"))


def apply_edit(text: str, old: str, new: str, *, replace_all: bool = False) -> tuple[str, int, str]:
    """``(updated_text, replacements, how)``; ``how`` says which matching level found the text and, for a loose
    match, at which line."""
    count = text.count(old)
    if count:
        if count > 1 and not replace_all:
            raise EditMiss(f"old_string matches {count} times; make it unique or set replace_all")
        return (text.replace(old, new) if replace_all else text.replace(old, new, 1)), (count if replace_all else 1), "exactly"
    hits, n, how = _loose_hits(text, old)
    kept: list[int] = []
    for h in hits:  # overlapping windows would edit the same lines twice
        if not kept or h >= kept[-1] + n:
            kept.append(h)
    hits = kept
    if len(hits) > 1 and not replace_all:
        raise EditMiss(f"old_string matches {len(hits)} times when {how} (lines {', '.join(str(h + 1) for h in hits[:8])}); make it unique or set replace_all")
    lines = split_lines(text, keepends=True)
    chosen = hits if replace_all else hits[:1]
    for i in reversed(chosen):  # from the bottom, so earlier indices stay valid
        block = "".join(lines[i : i + n])
        ending = next((mark for mark in ("\r\n", "\n", "\r") if block.endswith(mark)), "")
        body = block[: len(block) - len(ending)] if ending else block
        replacement = _reindent(new, old, body) if how == "ignoring indentation" else new
        lines[i : i + n] = [replacement + ending]
    return "".join(lines), len(chosen), f"{how} at line {hits[0] + 1}" + (f" and {len(chosen) - 1} more" if len(chosen) > 1 else "")


async def board_note(context: ToolContext, services: Any, target: Path) -> str:
    """The edit board's line about other agents editing this file, appended to the result, or nothing.

    Only ever in this result: a note in the system prompt or an earlier message would break the
    cached prefix of every later request. A session driving another machine is left out, since its
    paths name that machine's files and would meet a local file of the same name by accident."""
    if services.exec_backend is not None:
        return ""
    manager = services.extra.get("manager")
    hook = manager.service_hooks.get("edit_board") if manager is not None else None
    if hook is None:
        return ""
    try:
        note = await hook(context.session_id, [str(target)])
    except Exception:  # noqa: BLE001 — the edit is written; a board that fails must not turn it into an error
        logger.warning("the edit board failed for %s", target, exc_info=True)
        return ""
    return f"\n{note}" if note else ""


_DIAGNOSABLE = {".py"}
DIAGNOSTICS_TIMEOUT = 20.0


async def diagnostics(services: Any, target: Path) -> str:
    """A syntax check of the file just written, appended to the tool result: the model sees a broken file at once.

    Python only for now (compile, then ruff when it is installed); nothing for other types. The check runs
    where the file lives — through the exec backend when the session drives another machine.
    """
    if target.suffix not in _DIAGNOSABLE:
        return ""
    quoted = shlex.quote(str(target))
    command = (
        f"python3 -c 'import ast, sys; ast.parse(open(sys.argv[1], encoding=\"utf-8\").read(), sys.argv[1])' {quoted}"
        f" && (command -v ruff >/dev/null 2>&1 && ruff check --output-format concise --no-cache {quoted} || true)"
    )
    try:
        if services.exec_backend is not None:
            outcome = await services.exec_backend.run(command, cwd=None, env=None, timeout=DIAGNOSTICS_TIMEOUT)
            code, out = outcome.exit_code, outcome.output
        else:
            proc = await asyncio.create_subprocess_exec(*shell_argv(command), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=shell_environment(services.session_id), start_new_session=True)
            try:
                raw, _ = await asyncio.wait_for(proc.communicate(), timeout=DIAGNOSTICS_TIMEOUT)
            except TimeoutError:
                try:
                    end_tree(proc.pid, hard=True)
                except ProcessLookupError:
                    pass
                await proc.wait()
                return ""
            code, out = proc.returncode or 0, raw.decode("utf-8", "replace")
    except (OSError, TimeoutError):
        return ""
    out = out.strip()
    if code != 0:
        return f"\n⚠ the file does not compile:\n{out[:1500]}"
    if out and "All checks passed" not in out:
        return f"\nlint:\n{out[:1500]}"
    return ""


@search_hint(
    "find files by name glob pattern where is locate path which files exist "
    "найти найди файлы имени маске где лежит где находится путь расположение"
)
@tool(
    name="Find",
    description="Find files by glob pattern (e.g. '**/*.py') under a directory (default: workspace).",
)
async def find_files(
    context: ToolContext, pattern: str = "**/*", path: str | None = None, limit: int = 500
) -> ToolResult:
    services = services_for(context)
    root, refusal = _resolve_path(context, services, path, "listed")
    if refusal is not None:
        return refusal
    assert root is not None
    if not await services.fs.is_dir(root):
        return error(context, f"not a directory: {root}")
    matches = await services.fs.find(root, pattern, limit)
    return ok(context, await folder_rules(context, services, root, folder=True) + ("\n".join(matches) or "(no matches)"), count=len(matches))


@search_hint(
    "grep ripgrep search code contents regex occurrences usages text inside files where implemented "
    "грепнуть грепни поиск по коду вхождения использования где используется искать ищи где реализовано"
)
@tool(
    name="Search",
    description=(
        "Search file contents with ripgrep (regex). Returns 'path:line: text' lines. "
        "Use glob to restrict file types, e.g. '*.py'."
    ),
)
async def search_files(
    context: ToolContext,
    pattern: str,
    path: str | None = None,
    glob: str | None = None,
    case_insensitive: bool = False,
    limit: int = 200,
) -> ToolResult:
    services = services_for(context)
    root, refusal = _resolve_path(context, services, path, "searched")
    if refusal is not None:
        return refusal
    assert root is not None
    code, text, err = await services.fs.search(root, pattern, glob=glob, case_insensitive=case_insensitive, limit=limit)
    if code == 1:
        return ok(context, "(no matches)", count=0)
    if code not in (0, 1):
        return error(context, err or f"search exited {code}")
    # ripgrep ends each match with LF; a matched line may itself hold a CR or U+2028.
    lines = [line for line in text.split("\n") if line][:limit]
    rel = [line.replace(str(root) + "/", "", 1) for line in lines]
    rules = await folder_rules(context, services, root, folder=await services.fs.is_dir(root))
    return ok(context, rules + clip("\n".join(rel), services.max_tool_output_chars), count=len(rel))


SALVAGE_CALL_PREFIX = "toolu-longfile-salvage-"
"""How the core names the write it makes of a call the reply cap cut: the part of ``content`` that arrived,
written to the same path. Only the id says it is that write and not one the model asked for."""

PART_CHARS = 20_000
"""The part size the hints ask for: well under any cap a writing model is given, small enough that a part
cut anyway costs little, and large enough that a long file is a handful of calls."""


def _output_cap(context: ToolContext, services: Any) -> int:
    manager = services.extra.get("manager")
    live_state = getattr(manager, "live_state", None)
    state = live_state(context.session_id) if live_state is not None and context.session_id else None
    return int(getattr(state, "output_cap", 0) or 0)


async def _save_cut_write(context: ToolContext, services: Any, path: str, content: str) -> ToolResult:
    """Save the part of a cut Write that arrived, and tell the model exactly what landed and how to go on.

    Before, a Write the reply cap cut was thrown away whole and the model was told to "continue from where
    it stopped" with nothing on disk to continue from: in one session four minutes of a build script were
    lost and written again as five files. The partial body goes to the path now, and the result names its
    size, its last line and the call that continues it, so the next call appends instead of starting over.
    No syntax check: a file cut in the middle fails one, and that failure would read as a mistake to fix.
    """
    target, refusal = _resolve_path(context, services, path, "written")
    if refusal is not None:
        return refusal
    assert target is not None
    try:
        await services.fs.write_text(target, content)
    except (OSError, ControlConflict, ControlDenied) as exc:
        return error(context, f"your Write to {target} was cut off by the output limit, and saving the part that arrived failed: {exc}. Write it again in parts of at most {PART_CHARS} characters.")
    size = len(content.encode("utf-8"))
    lines = len(split_lines(content))
    tail = split_lines(content)[-1] if content else ""
    cap = _output_cap(context, services)
    limit = f"the output limit of {cap} tokens per reply" if cap else "the output limit of one reply"
    return ok(
        context,
        f"CUT OFF: your Write to {target} ran into {limit}, so it is INCOMPLETE. The part that arrived is saved: "
        f"{size} bytes, {lines} lines, ending with:\n{tail[-200:]!r}\n"
        f"Do not Write this file again. Continue with AppendFile(path={str(target)!r}, content=<the rest, starting exactly "
        f"after that text>), in parts of at most {PART_CHARS} characters, and call FinalizeFile once it is complete.",
        path=str(target), cut_off=True, bytes_saved=size, lines_saved=lines,
    )


@search_hint(
    "append add to end continue file next part chunk large file write in parts "
    "дописать допиши добавить в конец продолжить файл следующая часть большой файл по частям"
)
@tool(
    name="AppendFile",
    description=(
        "Append text to the end of a file, exactly as given (no newline is added). Writes a large file in parts: "
        "Write the first part, AppendFile each next one, then FinalizeFile. Creates the file when it does not exist."
    ),
)
async def append_file(context: ToolContext, path: str, content: str) -> ToolResult:
    """The result is JSON on purpose: the core's large-file driver reads ``bytes_appended``, ``bytes_total``
    and ``line_count_total`` out of it to tell a file still growing from one the model stopped writing."""
    services = services_for(context)
    cut = call_id(context).startswith(SALVAGE_CALL_PREFIX)
    target, refusal = _resolve_path(context, services, path, "written")
    if refusal is not None:
        return refusal
    assert target is not None
    fs = services.fs
    target = await _as_spelled(fs, target)
    try:
        before = await fs.read_text(target) if await fs.is_file(target) else ""
    except (OSError, ValueError) as exc:
        return error(context, f"could not read {target} to append to it: {exc}")
    whole = before + content
    try:
        await fs.write_text(target, whole)
    except (OSError, ControlConflict, ControlDenied) as exc:
        return error(context, f"could not write {target}: {exc}")
    appended = len(content.encode("utf-8"))
    total = len(whole.encode("utf-8"))
    lines = len(split_lines(whole))
    if cut:
        cap = _output_cap(context, services)
        limit = f"the output limit of {cap} tokens per reply" if cap else "the output limit of one reply"
        next_step = (
            f"CUT OFF: this AppendFile ran into {limit}; the part that arrived is appended. The file now ends with "
            f"{split_lines(whole)[-1][-200:]!r}. Continue with AppendFile, starting exactly after that text, in parts of "
            f"at most {PART_CHARS} characters."
        )
    else:
        next_step = "AppendFile the next part, or FinalizeFile when the file is complete."
    payload = {"path": str(target), "bytes_appended": appended, "bytes_total": total, "line_count_total": lines, "next_step": next_step}
    return ok(context, json.dumps(payload, ensure_ascii=False), path=str(target), cut_off=cut)


@search_hint(
    "finalize finish seal close file written in parts check complete "
    "завершить заверши закрыть файл записанный по частям проверить"
)
@tool(
    name="FinalizeFile",
    description="Finish a file written in parts with Write and AppendFile: reports its size and checks its syntax.",
)
async def finalize_file(context: ToolContext, path: str) -> ToolResult:
    """The seal of the parts protocol. The checks that a whole Write runs at once wait for this call, since a
    file between parts is expected to be broken."""
    services = services_for(context)
    target, refusal = _resolve_path(context, services, path, "read")
    if refusal is not None:
        return refusal
    assert target is not None
    fs = services.fs
    target = await _as_spelled(fs, target)
    if not await fs.is_file(target):
        return error(context, f"no such file: {target}; Write its first part before FinalizeFile")
    try:
        text = await fs.read_text(target)
    except (OSError, ValueError) as exc:
        return error(context, f"could not read {target}: {exc}")
    size = len(text.encode("utf-8"))
    return ok(context, f"finalized {target}: {size} bytes, {len(split_lines(text))} lines" + await diagnostics(services, target) + await board_note(context, services, target), path=str(target))


FILE_TOOL_ROLES = ToolRoleMap.declare(
    {
        "Write": (ToolRole.writes_path,),
        "AppendFile": (ToolRole.appends_path,),
        "FinalizeFile": (ToolRole.finalizes_path,),
    },
    argument_aliases={ToolArgumentSlot.path: ("path",), ToolArgumentSlot.content: ("content",)},
)
"""What the file tools do, as the core asks it. Without a map the core's large-file handling had no tool to
watch: it logged that convergence was on and wired to nothing, a Write the reply cap cut was dropped instead
of saved, and the hint after it described a protocol whose tools did not exist. Only the three writers are
declared; the roles for reading, shell and fetching switch on core behaviour the host does not want (the
container is the boundary, and the host shows nested rules itself)."""


TOOLS = [read_file, write_file, append_file, finalize_file, edit_file, find_files, search_files]

__all__ = ["FILE_TOOL_ROLES", "TOOLS"]
