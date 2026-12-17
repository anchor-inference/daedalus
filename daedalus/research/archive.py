"""Materialize every research checkpoint inside the run's own workspace directory."""
import json
import os
import re
import secrets
from contextlib import contextmanager
from pathlib import Path

from daedalus.host.filesystem import open_file

from .models import ResearchRun


def documents(run: ResearchRun) -> dict[str, str]:
    lines = [run.topic, "", f"{run.status} · {run.stage}", ""]
    if refusals := run.refusals():
        lines.extend(["Unsupported claims: " + ", ".join(f"{key} {count}" for key, count in refusals.items()), ""])
    sources = []
    for source in run.sources.values():
        sources.extend([f"[{source.id}] {source.title}", source.url, ""])
    pending, _ = run.source_index()
    for key, url in pending.items():
        sources.extend([f"[{key}] Discovered", url, ""])
    for task in run.tasks:
        lines.extend([f"{task.id} · {task.status} · {task.question}", ""])
        if task.report:
            lines.extend([task.report, ""])
        for finding in run.findings:
            if finding.task != task.id:
                continue
            lines.extend([finding.summary, ""])
            for claim in finding.claims:
                lines.append(f"[{claim.id} · {' · '.join(filter(None, (claim.verdict, claim.refusal)))}] {claim.text}")
                for key in claim.evidence:
                    evidence = run.evidence.get(key)
                    if evidence:
                        source = run.sources.get(evidence.source)
                        # What the reader of the archive needs to weigh the quote: how much of
                        # the work was read, and whether the paper carries a correction.
                        standing = f" ({source.full_text}{', corrected' if source.notice == 'corrected' else ''})" if source else ""
                        lines.append(f"  [{evidence.source}{standing}] {evidence.quote}")
                if claim.reason:
                    lines.append("  " + claim.reason)
                lines.append("")
    if run.gaps:
        lines.extend(["Open questions", *run.gaps, ""])
    snapshot = run.model_dump(mode="json", include={
        "topic", "stage", "status", "reason", "tasks", "sources", "evidence", "findings", "gaps", "synthesis", "unaudited_draft", "rejections",
    })
    files = {"findings.txt": "\n".join(lines), "sources.txt": "\n".join(sources),
             "research.json": json.dumps(snapshot, ensure_ascii=False, indent=2)}
    if run.synthesis:
        files["draft.txt"] = run.synthesis
    elif run.unaudited_draft:
        # Kept so the writing is not lost, and headed so nobody mistakes it for a checked answer.
        reasons = [f"- {x.by}: {x.revision}" + "".join(f"\n  {i.kind}: {i.detail or i.quote}" for i in x.issues)
                   for x in run.rejections]
        files["draft.txt"] = "\n".join(["UNAUDITED DRAFT. The audit did not accept this text; do not cite it as verified.",
                                         "Why it was refused:", *reasons, "", run.unaudited_draft])
    return files


REPORT = "report.md"
# What the host reads back from a report the leader wrote: far above any report, below what
# would let a runaway file fill the checkpoint.
REPORT_BYTES = 16 * 1024 * 1024


@contextmanager
def directory(root: Path, *parts: str, create: bool = True):
    # A helper can change its folder while a snapshot is being saved. Pin each directory
    # and replace file entries without following links into the rest of the project.
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in parts):
        raise ValueError("Invalid research identifier")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_report(root: Path, run_id: str) -> str:
    """The report the leader wrote to ``research/<id>/report.md``, or "" when there is none."""
    try:
        with directory(root, "research", run_id, create=False) as fd:
            handle = open_file(REPORT, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(handle, "rb") as stream:
                return stream.read(REPORT_BYTES).decode("utf-8", errors="replace").strip()
    except (FileNotFoundError, NotADirectoryError):
        return ""


def archive(root: Path, run: ResearchRun) -> None:
    with directory(root, "research", run.id) as fd:
        files = documents(run)
        # The report is the leader's file. The host writes it only when the leader answered in
        # chat alone, so the full answer is still a file beside the checkpoints.
        if run.answer:
            try:
                os.stat(REPORT, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                files[REPORT] = run.answer
        for name, text in files.items():
            tmp = ".snapshot-" + secrets.token_hex(12)
            handle = open_file(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(tmp, dir_fd=fd)
                except FileNotFoundError:
                    pass
        os.fsync(fd)
