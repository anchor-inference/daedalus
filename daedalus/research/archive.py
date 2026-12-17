"""Materialize every research checkpoint inside the run's own workspace directory."""
import hashlib
import json
import logging
import os
import re
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path

from daedalus.host.filesystem import open_file

from . import theses
from .models import ResearchRun

logger = logging.getLogger(__name__)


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
        "topic", "stage", "status", "reason", "tasks", "sources", "evidence", "findings", "gaps", "sections", "summary",
        "experiment_checks",
    })
    files = {"findings.txt": "\n".join(lines), "sources.txt": "\n".join(sources),
             "research.json": json.dumps(snapshot, ensure_ascii=False, indent=2)}
    if run.experiment_checks:
        files["experiments.txt"] = experiments_text(run)
    if run.theses:
        files["theses.txt"] = theses.text(run)
    if draft := run.refused_draft():
        # Kept so the writing is not lost, and headed so nobody mistakes it for a checked answer.
        reasons = [f"- {x.section or 'Report'}, {x.by}: {x.revision}" + "".join(f"\n  {i.kind}: {i.detail or i.quote}" for i in x.issues)
                   for x in run.objections()]
        files["draft.txt"] = "\n".join(["UNAUDITED DRAFT. The audit did not accept these sections; do not cite them as verified.",
                                         "Why they were refused:", *reasons, "", draft])
    return files


def experiments_text(run: ResearchRun) -> str:
    """The independent checks of the researchers' experiments, one block per experiment."""
    lines = ["Independent experiment checks",
             "A rerun shows the result repeats under the recorded conditions, not that the model fits reality.", ""]
    for c in run.experiment_checks:
        lines.append(f"[{c.id}] {c.task} {c.name or c.script or 'undeclared files'}: {c.verdict or 'pending'}"
                     f" (reproduction {c.reproduction or '-'}, methodology {c.methodology or '-'})")
        if c.reason:
            lines.append(f"  {c.reason}")
        if c.environment:
            lines.append(f"  environment: {c.environment}; {c.seconds:.1f} s")
        for a in c.aggregates:
            values = ", ".join(f"{label} {value:g}" for label, value in
                               (("reported", a.reported), ("raw", a.original), ("rerun", a.rerun)) if value is not None)
            state = "agrees" if a.agrees else "differs" if a.agrees is False else "not compared"
            lines.append(f"  {a.name}: {values or 'no value'}; {state}" + (f" ({a.note})" if a.note else ""))
        lines += [f"  discrepancy: {d}" for d in c.discrepancies]
        lines += [f"  method: {i}" for i in c.issues]
        lines += [f"  not supported: {u}" for u in c.unsupported]
        lines += [f"  perturbed {p.get('args')}: {p.get('failure') or p.get('aggregates')}" for p in c.perturbations]
        lines += [f"  not checked: {f}" for f in c.files]
        lines.append("")
    return "\n".join(lines)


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
    """The report in ``research/<id>/report.md``, the engine's or the leader's, or "" when there is none."""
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
        # The engine's report is the canonical one and replaces whatever the file held. Without
        # it the report is the leader's file, and the host writes it only when the leader
        # answered in chat alone, so the full answer is still a file beside the checkpoints.
        if report := run.engine_report():
            files[REPORT] = report
        elif run.answer:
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
    # While researchers collect, every checkpoint archives, and the streamed claim checks save after
    # each source: sharing then walked the whole run folder again and again and hard-linked files in
    # the sources/ of researchers that may still be writing them. The first archive after collection
    # (or of a run that stopped mid-way) shares what they left.
    if run.status != "running" or run.stage not in ("planning", "collecting"):
        share_identical_files(root / "research" / run.id)


def share_identical_files(folder: Path) -> int:
    """Replace byte-identical files under a run folder with hard links to one copy; how many were replaced.

    Researchers work apart and often download the same paper, so a long run can hold hundreds of copies.
    Every path stays where its writer put it, so their links keep working; only the disk blocks are shared.
    Only each task's ``sources/`` is shared. Sharing the whole folder once linked a researcher's scripts
    and manifest to the copies the experiment check had made of them in ``checks/``, and the check, which
    refuses any file with a second name, then left eleven experiments unchecked.
    Never raises: a folder that cannot be shared is simply left as it is, because the archive is worth
    more than the saving.
    """
    try:
        return _share(folder)
    except Exception as exc:
        logger.warning("Research folder %s was not deduplicated (%s: %s)", folder.name, type(exc).__name__, exc)
        return 0


def _share(folder: Path) -> int:
    by_size: dict[int, list[Path]] = {}
    downloads = [task / "sources" for task in sorted(folder.iterdir()) if task.name != "checks" and not task.is_symlink()]
    for current, _dirs, names in (walk for place in downloads for walk in os.walk(place, followlinks=False)):
        for name in names:
            path = Path(current, name)
            try:
                info = path.lstat()
            except OSError:
                continue
            # lstat, not stat: a symlink must never be hashed or replaced, it may lead out of the folder.
            if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                by_size.setdefault(info.st_size, []).append(path)
    replaced = 0
    for paths in by_size.values():
        if len(paths) < 2:
            continue
        kept: dict[str, Path] = {}
        for path in paths:
            temporary = path.with_name(".dedupe-" + secrets.token_hex(8))
            try:
                first = kept.setdefault(_digest(path), path)
                if first is path:
                    continue
                one, other = first.lstat(), path.lstat()
                if (one.st_dev, one.st_ino) == (other.st_dev, other.st_ino):
                    continue
                os.link(first, temporary, follow_symlinks=False)
                os.replace(temporary, path)
                replaced += 1
            except OSError as exc:
                # Another filesystem, a read-only folder or a file that vanished: this copy stays as it is.
                logger.warning("Research file %s was not shared (%s)", path.name, exc)
            finally:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
    return replaced


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(1 << 20):
            sha.update(block)
    return sha.hexdigest()
