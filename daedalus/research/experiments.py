"""Independent checks of the experiments researchers ran: rerun, recompute, judge the method.

A researcher's simulation used to reach the report on its own word. An outside review recomputed
840 aggregates of one by hand and found what nobody had looked at: a Kolmogorov-Smirnov test on
discrete data, and the same seeds behind the modes it compared. This stage takes that look at
every experiment a task declares in ``output/experiments.json``.

The researcher's folder is never run in or written to. Each check copies the declared script, the
scripts beside it and the declared inputs into a fresh folder, ``research/<run>/checks/<id>/``, and
reruns the script there in the guest sandbox of :mod:`daedalus.tools.shell`: no network, no project,
no credentials, bounded time, memory and writes. The host recomputes the reported figures from the
original raw outputs and from the rerun's, and a reviewer model judges the method. Python, not the
model, sets the verdict.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import signal
import stat
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean, median, pstdev, pvariance, stdev, variance
from typing import Any

from daedalus.host.filesystem import open_file
from daedalus.processes import shell_exited
from daedalus.tools import shell

from .archive import directory
from .models import AggregateCheck, ExperimentCheck, ResearchRun, Stop
from .preflight import FILE_BYTES, MANIFEST, declared_files, helpers, path_problem, problems, undeclared_files

logger = logging.getLogger(__name__)

# The exact shape matters: in one run more than half the experiment records ended "not checked"
# because the manifest left out a helper script or a summary file, or named a path that was not there.
CONTRACT = """When you run computational work (a simulation, a model fit, a statistical test, a benchmark),
declare it in output/experiments.json so the host can rerun and recompute it on its own. Every path is
relative to your task folder (scripts/sim.py, never an absolute path or ..). Every script in the folder
and every result file under output/ must be named in the manifest: as an experiment's script, input,
output or reported file, or under "helpers" when it computes nothing to check (a text extractor, a
plotting script, a table compiled from sources). Anything left out is reported as not checked.
Schema (one object per experiment; args are strings):
{"experiments":[{"name":"short name","script":"scripts/x.py","args":["4"],"inputs":["data/..."],
"seconds":expected runtime,"subset_args":[...] for a short deterministic subset when the full run is long,
"perturb":{"args":[...]},"outputs":[{"file":"output/runs.json","path":"runs","rows":expected row count,
"key":["mode","seed"]}],"aggregates":[{"name","source":"output/runs.json","path":"runs","where":{"mode":"A"},
"field","op":"count|sum|mean|median|min|max|std|variance|pstd|pvariance","units","reported":number or
{"file":"output/summary.json","key":"a.b"},"tolerance":relative,"rerun_tolerance":relative for stochastic runs}],
"seed_field":"seed","seeds":[...],"tests":[{"name","field","groups","paired":boolean,"source"}],
"assumptions":[...],"conclusions":[...]}],"helpers":["scripts/extract_text.py","output/table.csv"]}
Example: {"experiments":[{"name":"survival by mode","script":"scripts/sim.py","args":["100"],"seconds":20,
"outputs":[{"file":"output/runs.json","path":"runs","rows":600,"key":["mode","seed"]}],
"aggregates":[{"name":"mean A","source":"output/runs.json","path":"runs","where":{"mode":"A"},
"field":"survivors","op":"mean","reported":{"file":"output/summary.json","key":"A.mean"}}],
"conclusions":["Mode B keeps more survivors"]}],"helpers":["scripts/fetch_text.py"]}
The script writes its raw outputs to the declared paths, takes its seeds from its arguments or inputs,
needs no network and installs nothing. Before you reply, run `python <your task folder>/check_experiments.py`
(the host put it there) and fix every problem it prints; the host runs the same check when you reply."""

CHECKER = """Independently assess one computational experiment a researcher ran. Derive the expected
design from the script and the declaration: dimensions, units, sample counts, independence of
observations, seeds shared across compared groups, whether each statistical test suits its data
(for example a Kolmogorov-Smirnov test on discrete or tied values, or an independent-samples test
on paired runs), multiple comparisons and uncertainty. host holds what the host measured and
recomputed itself; trust its numbers over the declaration. A rerun proves repeatability, not that
the model represents reality. Return {methodology:"sound"|"concerns"|"invalid",issues:[string],
unsupported:[string]} where unsupported lists declared conclusions the experiment cannot carry."""

# All the files one check copies (one file's bound is the preflight's FILE_BYTES). A large simulation's
# raw output is tens of megabytes; past these the check is refused rather than the host's memory spent on it.
SNAPSHOT_BYTES = 256 << 20
SNAPSHOT_FILES = 2000
SCRIPT_CHARACTERS = 40_000
# The design review's starting bounds: five minutes a rerun, about a tenth of the research time
# target for all of them, and few at once, because each holds up to BOX_LIMITS of memory.
RERUN_SECONDS = 300
CHECK_SHARE = 0.1
PARALLEL = 2
# A guest command's defaults are sized for npm and pytest. A rerun gets less: several share the
# machine, and an unbounded experiment once took the whole server down.
BOX_LIMITS = {"memory": 2 << 30, "layer_bytes": 512 << 20, "processes": 256}
# Without the guest box there is no cgroup, so the bound is per process.
ADDRESS_SPACE = 4 << 30
OUTPUT_TAIL = 4000
TOLERANCE = 1e-6

OPERATIONS = {
    "sum": math.fsum, "mean": fmean, "median": median, "min": min, "max": max,
    "std": stdev, "variance": variance, "pstd": pstdev, "pvariance": pvariance,
}


class Refused(ValueError):
    """A declared path the check will not read: outside the folder, a link, not a regular file, too large."""


class Unavailable(RuntimeError):
    """No sandbox can hold a rerun here. The check fails closed: the script does not run at all."""


@dataclass
class Found:
    key: str
    task: str
    name: str = ""
    entry: dict | None = None
    files: list[str] = field(default_factory=list)
    digest: str = ""
    problem: str = ""


@dataclass
class Outcome:
    code: int | None = None
    timed_out: bool = False
    seconds: float = 0.0
    stdout: str = ""
    stderr: str = ""
    error: str = ""


def clean_path(value: Any) -> str:
    """A declared path as plain relative parts. One that could leave the task's folder is refused here,
    and every read still walks it a component at a time without following a link."""
    if problem := path_problem(value):
        raise Refused(problem)
    return value


def read_file(root_fd: int, path: str, limit: int = FILE_BYTES, *, bytes_wanted: bool = True) -> bytes:
    """A declared file's bytes, walked without following a link and refused when it has a second name.
    With ``bytes_wanted`` false it only proves the file would be read, and returns nothing."""
    parts = clean_path(path).split("/")
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                raise
            except OSError as exc:
                raise Refused(f"{path}: not a plain folder on the way") from exc
            os.close(fd)
            fd = child
        try:
            handle = open_file(parts[-1], os.O_RDONLY, dir_fd=fd, nofollow=True, nonblock=True)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise Refused(f"{path}: a link or unreadable") from exc
        with os.fdopen(handle, "rb") as stream:
            info = os.fstat(stream.fileno())
            # A hard link is a second name for a file anywhere on the disk: only the folder's own files.
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Refused(f"{path}: not a regular file of its own")
            if info.st_size > limit:
                raise Refused(f"{path}: larger than {limit >> 20} MiB")
            return stream.read(limit) if bytes_wanted else b""
    finally:
        os.close(fd)


def listing(root_fd: int) -> list[str]:
    """Every file name in a task's folder. Links are listed as names and never read."""
    names: list[str] = []
    for folder, _, files, _ in os.fwalk(".", dir_fd=root_fd, follow_symlinks=False):
        base = folder[2:] if folder.startswith("./") else ""
        names.extend(f"{base}/{name}" if base else name for name in files)
        if len(names) > 20_000:
            break
    return sorted(names)


def discover(root: Path, run: ResearchRun) -> list[Found]:
    """The experiments each task declared, and one entry per task for the scripts and results nobody
    declared. Blocking: call it through ``asyncio.to_thread``."""
    found: list[Found] = []
    for task in run.tasks:
        try:
            with directory(root, "research", run.id, task.id, create=False) as fd:
                found.extend(task_experiments(fd, task.id))
        except (FileNotFoundError, NotADirectoryError, ValueError):
            continue
    return found


def manifest_problems(root: Path, run_id: str, task: str) -> list[str]:
    """What in a task's folder would leave its experiments unchecked, each with its fix; empty when it is
    ready or the folder is gone. Read as the check reads it, never following a link. Blocking."""
    try:
        with directory(root, "research", run_id, task, create=False) as fd:
            return problems(listing(fd), lambda name: read_file(fd, name, bytes_wanted=name == MANIFEST))
    except (FileNotFoundError, NotADirectoryError):
        return []


def task_experiments(fd: int, task: str) -> list[Found]:
    found: list[Found] = []
    names = listing(fd)
    entries: list = []
    problem = ""
    document: Any = None
    try:
        document = json.loads(read_file(fd, MANIFEST, 1 << 20))
        entries = document.get("experiments") if isinstance(document, dict) else document
        if not isinstance(entries, list):
            entries, problem = [], "the manifest holds no list of experiments"
    except FileNotFoundError:
        pass
    except (Refused, ValueError) as exc:
        problem = f"the manifest could not be read: {exc}"
    declared: set[str] = {MANIFEST}
    listed = helpers(document)
    # Helpers are declared files that compute nothing to check; they are named, never rerun.
    if isinstance(listed, list):
        declared.update(name for name in listed if isinstance(name, str))
    for index, entry in enumerate(entries[:50]):
        item = Found(key=f"{task}:{index + 1}", task=task)
        if not isinstance(entry, dict):
            item.problem = "the declaration is not an object"
            found.append(item)
            continue
        item.entry, item.name = entry, str(entry.get("name") or "")[:200]
        digest = hashlib.sha256(json.dumps(entry, sort_keys=True, ensure_ascii=False).encode())
        try:
            if not isinstance(entry.get("script"), str):
                raise Refused("no script declared")
            item.files = [clean_path(name) for name in declared_files(entry)]
            for name in item.files:
                declared.add(name)
                try:
                    digest.update(name.encode() + b"\x00" + hashlib.sha256(read_file(fd, name)).digest())
                except FileNotFoundError:
                    digest.update(name.encode() + b"\x00missing")
                except Refused:
                    # A link among the files is the check's finding, made when it reads them, and
                    # not a reason to leave the whole experiment unchecked.
                    digest.update(name.encode() + b"\x00refused")
        except Refused as exc:
            item.problem = str(exc)
        item.digest = digest.hexdigest()
        found.append(item)
    scripts, results = undeclared_files(names, declared)
    if scripts or problem or results:
        files = scripts + results
        found.append(Found(key=f"{task}:undeclared", task=task, files=files, problem=problem,
                           digest=hashlib.sha256("\n".join([problem, *files]).encode()).hexdigest()))
    return found


def lookup(value: Any, key: str) -> Any:
    for part in (p for p in key.split(".") if p):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def number(value: Any) -> Any:
    if isinstance(value, str) and re.fullmatch(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*", value):
        return float(value)
    return value


def rows_of(blob: bytes, name: str, path: str = "") -> list:
    """The records of a raw output: a JSON list (or the one under ``path``), JSON lines, CSV or TSV."""
    suffix = Path(name).suffix.lower()
    text = blob.decode("utf-8-sig")
    if suffix in (".csv", ".tsv"):
        reader = csv.DictReader(io.StringIO(text), delimiter="\t" if suffix == ".tsv" else ",")
        return [{k: number(v) for k, v in row.items()} for row in reader]
    if suffix == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    data = lookup(json.loads(text), path)
    if not isinstance(data, list):
        raise ValueError(f"{name}: no list of records at '{path}'")
    return data


def selected(rows: list, where: Any) -> list:
    if not isinstance(where, dict) or not where:
        return rows
    return [row for row in rows if isinstance(row, dict) and all(number(row.get(k)) == number(v) for k, v in where.items())]


def numbers(rows: list, column: Any) -> list[float]:
    values = [lookup(row, column) if isinstance(row, dict) and isinstance(column, str) else row for row in rows]
    return [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)]


def aggregate(rows: list, spec: dict) -> float:
    picked = selected(rows, spec.get("where"))
    operation = spec.get("op")
    if operation == "count":
        return float(len(picked))
    if operation not in OPERATIONS:
        raise ValueError(f"unknown operation {operation!r}")
    values = numbers(picked, spec.get("field"))
    if not values:
        raise ValueError("no numeric values")
    return float(OPERATIONS[operation](values))


def close(left: float, right: float, tolerance: float) -> bool:
    return abs(left - right) <= tolerance * max(1.0, abs(right))


def tolerance_of(spec: dict, key: str, default: float) -> float:
    value = spec.get(key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) and 0 <= value < 1e6 else default


def key_of(row: dict, key: list) -> tuple:
    return tuple(json.dumps(lookup(row, str(k)), sort_keys=True) for k in key)


class Files:
    """The raw outputs of one folder, parsed once, read without following a link."""

    def __init__(self, fd: int):
        self.fd, self.cache = fd, {}

    def rows(self, name: str, path: str = "") -> list:
        if (name, path) not in self.cache:
            self.cache[(name, path)] = rows_of(read_file(self.fd, name), name, path)
        return self.cache[(name, path)]

    def json(self, name: str) -> Any:
        if (name, None) not in self.cache:
            self.cache[(name, None)] = json.loads(read_file(self.fd, name).decode("utf-8-sig"))
        return self.cache[(name, None)]


def reported_value(spec: dict, files: Files) -> tuple[float | None, str]:
    """The figure the researcher reported, and why there is none: "" when it was simply not declared."""
    reported = spec.get("reported")
    if isinstance(reported, int | float) and not isinstance(reported, bool):
        return float(reported), ""
    if not isinstance(reported, dict) or not isinstance(reported.get("file"), str):
        return None, ""
    try:
        value = lookup(files.json(reported["file"]), str(reported.get("key") or ""))
    except FileNotFoundError:
        return None, f"the reported file {reported['file']} is missing"
    except (Refused, ValueError) as exc:
        return None, f"the reported value is unreadable: {exc}"
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value), ""
    return None, f"no number at {reported['file']} {reported.get('key')}"


def audit_rows(entry: dict, files: Files) -> list[str]:
    """Missing raw outputs, row counts against the declared design, and rows that repeat a key."""
    discrepancies: list[str] = []
    for output in entry.get("outputs") or []:
        if not isinstance(output, dict) or not isinstance(output.get("file"), str):
            continue
        name = output["file"]
        try:
            rows = files.rows(name, str(output.get("path") or ""))
        except FileNotFoundError:
            discrepancies.append(f"{name}: the declared raw output is missing")
            continue
        except (Refused, ValueError) as exc:
            discrepancies.append(f"{name}: {exc}")
            continue
        expected = output.get("rows")
        if isinstance(expected, int) and len(rows) != expected:
            discrepancies.append(f"{name}: {len(rows)} rows where the design has {expected}")
        key = output.get("key")
        if isinstance(key, list) and key:
            seen = [key_of(row, key) for row in rows if isinstance(row, dict)]
            if duplicates := len(seen) - len(set(seen)):
                discrepancies.append(f"{name}: {duplicates} rows repeat a key {key}")
    return discrepancies


def method_issues(entry: dict, files: Files) -> list[str]:
    """What the host can tell about the statistics without a model: ties under a test that assumes
    continuous data, and seeds shared between groups that an independent test compares."""
    issues: list[str] = []
    outputs = [o for o in entry.get("outputs") or [] if isinstance(o, dict) and isinstance(o.get("file"), str)]
    seed_field = entry.get("seed_field")
    for test in entry.get("tests") or []:
        if not isinstance(test, dict):
            continue
        name = str(test.get("name") or "test")[:100]
        source = test.get("source") if isinstance(test.get("source"), str) else outputs[0]["file"] if outputs else None
        if source is None:
            continue
        path = str(test.get("path") or next((o.get("path") or "" for o in outputs if o["file"] == source), ""))
        try:
            rows = files.rows(source, path)
        except (FileNotFoundError, Refused, ValueError):
            continue
        column = test.get("field")
        if re.search(r"\bks\b|kolmogorov|ks_?2samp|kstest", name, re.IGNORECASE) and isinstance(column, str):
            values = numbers(rows, column)
            if values and (ties := len(values) - len(set(values))):
                discrete = " and every value is an integer" if all(v.is_integer() for v in values) else ""
                issues.append(f"{name} assumes continuous data, but {ties} of {len(values)} values of '{column}' "
                              f"are tied{discrete}; its p-values are not exact here")
        groups = test.get("groups")
        if isinstance(groups, str) and isinstance(seed_field, str) and not test.get("paired"):
            seeds: dict[str, set] = {}
            for row in rows:
                if isinstance(row, dict):
                    seeds.setdefault(json.dumps(lookup(row, groups)), set()).add(json.dumps(lookup(row, seed_field)))
            if len(seeds) > 1 and (shared := set.intersection(*seeds.values())):
                issues.append(f"{name} treats the groups of '{groups}' as independent, but they share {len(shared)} "
                              "seeds: the samples are paired, not independent")
    return issues


def recompute(entry: dict, original: Files, rerun: Files | None) -> tuple[list[AggregateCheck], list[str], list[str]]:
    """Every declared aggregate from the original raw outputs and, after a full rerun, from the rerun's.
    Returns the aggregates, the discrepancies, and what the rerun did not produce."""
    checks: list[AggregateCheck] = []
    discrepancies: list[str] = []
    absent: list[str] = []
    for spec in entry.get("aggregates") or []:
        if not isinstance(spec, dict) or not isinstance(spec.get("source"), str):
            continue
        item = AggregateCheck(name=str(spec.get("name") or spec.get("field") or spec.get("op"))[:200])
        tolerance = tolerance_of(spec, "tolerance", TOLERANCE)
        path = str(spec.get("path") or "")
        item.reported, missing = reported_value(spec, original)
        if missing:
            discrepancies.append(f"{item.name}: {missing}")
        notes = []
        try:
            item.original = aggregate(original.rows(spec["source"], path), spec)
        except FileNotFoundError:
            discrepancies.append(f"{item.name}: the raw output {spec['source']} is missing")
        except (Refused, ValueError, TypeError, ArithmeticError) as exc:
            discrepancies.append(f"{item.name}: not computable from the raw output: {exc}")
        if rerun is not None:
            try:
                item.rerun = aggregate(rerun.rows(spec["source"], path), spec)
            except (FileNotFoundError, Refused, ValueError, TypeError, ArithmeticError) as exc:
                absent.append(f"{item.name}: not computable from the rerun: {type(exc).__name__}")
        agreement = []
        if item.reported is not None and item.original is not None:
            agreement.append(close(item.original, item.reported, tolerance))
            if not agreement[-1]:
                discrepancies.append(f"{item.name}: reported {item.reported:g}, the raw output gives {item.original:g}")
        target = item.reported if item.reported is not None else item.original
        if item.rerun is not None and target is not None:
            agreement.append(close(item.rerun, target, tolerance_of(spec, "rerun_tolerance", tolerance)))
            if not agreement[-1]:
                discrepancies.append(f"{item.name}: reported {target:g}, the rerun gives {item.rerun:g}")
        if item.reported is None and not missing:
            notes.append("no reported value declared")
        item.agrees = all(agreement) if agreement else None
        item.note = "; ".join(notes)
        checks.append(item)
    return checks, discrepancies, absent


def rows_agree(entry: dict, original: Files, rerun: Files) -> tuple[int, list[str]]:
    """A subset rerun against the original: every rerun row, matched by its declared key, must equal the
    original's row field by field. Returns how many rows were compared, and the differences."""
    compared, discrepancies = 0, []
    for output in entry.get("outputs") or []:
        key = output.get("key") if isinstance(output, dict) else None
        if not isinstance(key, list) or not key or not isinstance(output.get("file"), str):
            continue
        path = str(output.get("path") or "")
        try:
            before = {key_of(r, key): r for r in original.rows(output["file"], path) if isinstance(r, dict)}
            after = [r for r in rerun.rows(output["file"], path) if isinstance(r, dict)]
        except (FileNotFoundError, Refused, ValueError) as exc:
            discrepancies.append(f"{output['file']}: the subset is not comparable: {exc}")
            continue
        tolerance = tolerance_of(output, "rerun_tolerance", TOLERANCE)
        for row in after:
            mark = key_of(row, key)
            if mark not in before:
                discrepancies.append(f"{output['file']}: the rerun made a row the original lacks: {mark}")
                continue
            compared += 1
            for name, value in row.items():
                old = before[mark].get(name)
                numeric = all(isinstance(v, int | float) and not isinstance(v, bool) for v in (value, old))
                if (not close(float(value), float(old), tolerance)) if numeric else value != old:
                    discrepancies.append(f"{output['file']} {mark} {name}: original {old!r}, rerun {value!r}")
    return compared, discrepancies[:200]


def snapshot(source_fd: int, entry: dict, work: Path) -> str:
    """Copy the scripts and the declared inputs into a fresh folder, never the declared outputs or the
    reported figures: the rerun must make its own. Returns a digest of what was copied."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    script = clean_path(entry["script"])
    inputs = [clean_path(x) for x in entry.get("inputs") or [] if isinstance(x, str)]
    expected = {clean_path(name) for name in declared_files(entry)} - {script, *inputs}
    folder = script.rsplit("/", 1)[0] + "/" if "/" in script else ""
    # Python files beside the script: one that imports its own helper failed when it was copied alone.
    helpers = [n for n in listing(source_fd) if folder and n.startswith(folder) and n.endswith(".py")]
    total, digest = 0, hashlib.sha256()
    names = list(dict.fromkeys([script, *inputs, *helpers]))
    if len(names) > SNAPSHOT_FILES:
        raise Refused("the experiment has more files than a check copies")
    for name in names:
        if name in expected or name == MANIFEST:
            continue
        try:
            blob = read_file(source_fd, name)
        except FileNotFoundError:
            raise Refused(f"{name}: declared but missing") from None
        except Refused:
            if name in (script, *inputs):
                raise
            continue
        total += len(blob)
        if total > SNAPSHOT_BYTES:
            raise Refused("the experiment's files exceed what a check copies")
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        digest.update(name.encode() + b"\x00" + hashlib.sha256(blob).digest())
    for name in [*expected, "output/", "data/"]:
        (work / name).parent.mkdir(parents=True, exist_ok=True)
    return digest.hexdigest()


def interpreter() -> tuple[list[str], list[Path]]:
    """The host's own Python, and what a sandbox must show of it. A virtual environment's ``python`` is a
    link into its base installation, which may sit behind another link one folder up: on the host
    measured, ``/opt/uv-python/cpython-3.12-…`` pointed at ``cpython-3.12.13-…``, and binding the base
    alone left ``execvp`` with no such file."""
    base = Path(sys.base_prefix)
    readable = [base.resolve(), *([base.parent] if len(base.parts) > 2 else [])]
    return [sys.executable, "-s", "-E"], readable


async def sandbox_prefix(work: Path) -> tuple[list[str], str]:
    """The command prefix of a rerun in ``work``, and how it is held. Raises :class:`Unavailable` when
    no sandbox can be made here: a rerun outside one would have the network and the whole disk."""
    bwrap = shell.bwrap_path()
    _, readable = interpreter()
    if bwrap and await asyncio.to_thread(shell.guest_limits_status) == "ok":
        prefix = shell.guest_box_argv(bwrap, writable=[work], readable=readable, limits=BOX_LIMITS)
        kind = "guest box: no network, memory and processes bounded by a cgroup, capped writes"
    elif bwrap and (status := await asyncio.to_thread(shell.guest_sandbox_status)) == "ok":
        prefix = [shutil.which("prlimit") or "/usr/bin/prlimit", f"--as={ADDRESS_SPACE}",
                  *shell.guest_sandbox_argv(bwrap, writable=[work], readable=readable)]
        kind = "bubblewrap: no network, address space and processor time bounded per process, no cgroup"
    else:
        raise Unavailable(status if bwrap else "no bubblewrap")
    return [*prefix, "--chdir", str(work)], kind


async def execute(argv: list[str], cwd: Path, seconds: float) -> Outcome:
    """Run ``argv`` for at most ``seconds``. A timeout or a cancellation kills its whole process group,
    and only the tail of each stream is kept, so a script that prints without end costs no memory."""
    began = time.monotonic()
    outcome = Outcome()
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True, env=dict(shell.GUEST_ENVIRONMENT))
    except OSError as exc:
        outcome.error = f"could not start: {exc}"
        return outcome

    async def tail(stream) -> str:
        kept = b""
        while chunk := await stream.read(65536):
            kept = (kept + chunk)[-OUTPUT_TAIL * 4:]
        return kept.decode("utf-8", "replace")[-OUTPUT_TAIL:]

    def kill():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    readers = asyncio.ensure_future(asyncio.gather(tail(process.stdout), tail(process.stderr)))
    try:
        async with asyncio.timeout(seconds):
            outcome.stdout, outcome.stderr = await asyncio.shield(readers)
            outcome.code = await process.wait()
    except TimeoutError:
        outcome.timed_out = True
        kill()
        # A script that left its process group still holds the pipes, and ``process.wait()`` waits
        # for them as well as for the process.
        await shell_exited(process)
        readers.cancel()
    except asyncio.CancelledError:
        kill()
        readers.cancel()
        raise
    outcome.seconds = time.monotonic() - began
    return outcome


def settle(check: ExperimentCheck, reproduction: str, judged: dict | None):
    """The verdict from the two separate findings. The model's word on the method counts only as far as
    the host's own findings allow: it can raise a concern, never clear one the host found."""
    methodology = judged.get("methodology") if judged else None
    if methodology not in ("sound", "concerns", "invalid"):
        methodology = "concerns" if check.issues else "unassessed"
    elif methodology == "sound" and check.issues:
        methodology = "concerns"
    check.reproduction, check.methodology = reproduction, methodology
    if reproduction == "failed" or methodology == "invalid":
        check.verdict = "failed"
    elif reproduction == "reproduced" and methodology == "sound":
        check.verdict = "reproduced"
    elif reproduction in ("reproduced", "partial"):
        check.verdict = "qualified"
    else:
        check.verdict = "inconclusive"


def words(values: Any, limit: int = 20) -> list[str]:
    if not isinstance(values, list):
        return []
    return [" ".join(v.split())[:600] for v in values[:limit] if isinstance(v, str) and v.strip()]


def plain_arguments(values: Any) -> bool:
    return isinstance(values, list) and len(values) <= 200 and all(isinstance(a, str) and len(a) <= 400 and "\x00" not in a for a in values)


class Rerun:
    """One rerun of a declared script in a fresh folder, and the files it wrote."""

    def __init__(self, root: Path, run_id: str, name: str):
        self.root, self.run_id, self.name = root, run_id, name
        self.work = root / "research" / run_id / "checks" / name
        self.outcome: Outcome | None = None
        self.files: Files | None = None
        self.kind = self.environment = ""
        self._context = None

    async def run(self, source_fd: int, entry: dict, arguments: list[str], seconds: float) -> str:
        """Returns why the rerun did not produce files to compare, or ""."""
        # Made through descriptors that refuse a link, so a researcher's symlink named ``checks``
        # cannot send the copy, and the sandbox's writable bind, somewhere else.
        with directory(self.root, "research", self.run_id, "checks"):
            pass
        digest = await asyncio.to_thread(snapshot, source_fd, entry, self.work)
        prefix, self.kind = await sandbox_prefix(self.work)
        command, _ = interpreter()
        self.outcome = await execute([*prefix, *command, clean_path(entry["script"]), *arguments], self.work, seconds)
        self.environment = f"python {sys.version.split()[0]}; {self.kind}; inputs sha256 {digest[:16]}"
        if self.outcome.timed_out:
            return f"the rerun passed its {seconds:g} s limit and was stopped"
        if self.outcome.error or self.outcome.code:
            last = (self.outcome.stderr.strip().splitlines() or [self.outcome.error or ""])[-1][:300]
            return f"the rerun exited with {self.outcome.code}: {last}"
        self._context = directory(self.work.parent, self.work.name, create=False)
        self.files = Files(self._context.__enter__())
        return ""

    def close(self):
        if self._context is not None:
            self._context.__exit__(None, None, None)
            self._context = None


async def check_one(engine, root: Path, found: Found, check: ExperimentCheck, allowance: dict) -> None:
    """Check one declared experiment into ``check``. An outage, a timeout or a missing dependency ends it
    as inconclusive; only a cancellation leaves this function by raising."""
    run: ResearchRun = engine.run
    entry = found.entry or {}
    check.conclusions = words(entry.get("conclusions"))
    if found.problem:
        check.verdict, check.reproduction, check.methodology = "not_checked", "not_run", "unassessed"
        check.reason = f"refused: {found.problem}"
        return
    check.script = entry["script"]
    reasons: list[str] = []
    reproduction = "not_run"
    runs: list[Rerun] = []
    with directory(root, "research", run.id, found.task, create=False) as fd:
        original = Files(fd)
        try:
            script = read_file(fd, entry["script"], 1 << 20).decode("utf-8", "replace")
        except (FileNotFoundError, Refused) as exc:
            check.verdict, check.reproduction, check.methodology = "not_checked", "not_run", "unassessed"
            check.reason = f"the declared script cannot be read: {exc}"
            return
        # Parsing tens of megabytes of raw output is work for a thread, not the event loop.
        discrepancies = await asyncio.to_thread(audit_rows, entry, original)
        check.issues = await asyncio.to_thread(method_issues, entry, original)
        declared = entry.get("seconds") if isinstance(entry.get("seconds"), int | float) else 0
        left = allowance["seconds"] - allowance["spent"]
        arguments, subset = entry.get("args") or [], False
        if not check.script.endswith(".py"):
            reasons.append("only Python scripts are rerun")
        elif declared > min(RERUN_SECONDS, left):
            if entry.get("subset_args"):
                arguments, subset = entry["subset_args"], True
            else:
                reasons.append(f"a full run takes {declared:g} s and no shorter subset was declared")
        if not reasons and run.finishing:
            reasons.append("the operator asked to wrap up")
        if not reasons and left < 5:
            reasons.append("the time for checking is spent")
        # The report is what the checks are for: a check never starts on the budget held back for
        # writing it. The checker's own calls hold the same reserve inside ``ask``.
        tokens, usd = engine.writing_reserve()
        if not reasons and (over := run.used.over(run.limits, usd, tokens)):
            reasons.append(f"the run's {over} limit is reached, after what the report needs")
        if not reasons and not plain_arguments(arguments):
            reasons.append("the arguments are not a list of strings")
        try:
            rerun = None
            if not reasons:
                rerun = Rerun(root, run.id, check.id)
                runs.append(rerun)
                try:
                    if failure := await rerun.run(fd, entry, arguments, min(RERUN_SECONDS, left)):
                        reproduction = "inconclusive"
                        reasons.append(failure)
                except Refused as exc:
                    reasons.append(f"refused: {exc}")
                except Unavailable as exc:
                    reasons.append(f"no sandbox can hold the rerun here, so it did not run: {exc}")
                except OSError as exc:
                    reproduction = "inconclusive"
                    reasons.append(f"the rerun could not be prepared: {exc}")
                if rerun.outcome is not None:
                    allowance["spent"] += rerun.outcome.seconds
                    check.seconds += rerun.outcome.seconds
                    check.environment = rerun.environment
            files = rerun.files if rerun is not None and not subset else None
            check.aggregates, more, absent = await asyncio.to_thread(recompute, entry, original, files)
            discrepancies += more
            if rerun is not None and rerun.files is not None:
                if subset:
                    compared, differences = await asyncio.to_thread(rows_agree, entry, original, rerun.files)
                    discrepancies += differences
                    reproduction = "partial" if compared else "inconclusive"
                    if not compared:
                        reasons.append("the subset rerun made no rows to match against the original")
                else:
                    discrepancies += [f"rerun: {d}" for d in await asyncio.to_thread(audit_rows, entry, rerun.files)]
                    reproduction = "inconclusive" if absent else "reproduced"
                    reasons += absent
                    if not check.aggregates and not entry.get("outputs"):
                        reproduction = "inconclusive"
                        reasons.append("nothing was declared to compare")
            # A figure that does not follow from the researcher's own raw output is a failure whatever
            # became of the rerun: it needs no rerun to be wrong.
            if discrepancies:
                reproduction = "failed"
            perturbation = entry.get("perturb")
            if (reproduction == "reproduced" and isinstance(perturbation, dict) and plain_arguments(perturbation.get("args"))
                    and not run.finishing and (left := allowance["seconds"] - allowance["spent"]) >= 5):
                varied = Rerun(root, run.id, f"{check.id}-perturbed")
                runs.append(varied)
                try:
                    failure = await varied.run(fd, entry, perturbation["args"], min(RERUN_SECONDS, left))
                except (Refused, Unavailable, OSError) as exc:
                    failure = str(exc)
                if varied.outcome is not None:
                    allowance["spent"] += varied.outcome.seconds
                    check.seconds += varied.outcome.seconds
                values = {}
                if varied.files is not None:
                    values = {a.name: a.rerun for a in (await asyncio.to_thread(recompute, entry, original, varied.files))[0]}
                check.perturbations.append(dict(args=perturbation["args"], failure=failure, aggregates=values))
        finally:
            for item in runs:
                item.close()
    check.discrepancies = discrepancies[:200]
    outcome = runs[0].outcome if runs else None
    judged = None
    try:
        judged = await engine.ask("checker", declaration=entry, script=script[:SCRIPT_CHARACTERS], host=dict(
            reproduction=reproduction, aggregates=[a.model_dump(exclude_defaults=True) for a in check.aggregates[:200]],
            discrepancies=check.discrepancies[:100], issues=check.issues, sandbox=runs[0].kind if runs else "",
            rerun=None if outcome is None else dict(exit=outcome.code, timed_out=outcome.timed_out,
                                                    seconds=round(outcome.seconds, 1), stderr=outcome.stderr[-2000:]),
            perturbations=check.perturbations, not_run=reasons))
        check.issues = list(dict.fromkeys([*check.issues, *words(judged.get("issues"))]))
        check.unsupported = words(judged.get("unsupported"))
    except Stop as exc:
        reasons.append(f"the method was not assessed: {exc}")
    settle(check, reproduction, judged)
    check.reason = "; ".join(reasons)


def undeclared(check: ExperimentCheck, found: Found):
    check.files = found.files[:200]
    check.verdict, check.reproduction, check.methodology = "not_checked", "not_run", "unassessed"
    check.reason = found.problem or "scripts or results not declared in output/experiments.json"


async def check_all(engine) -> None:
    """The stage: find the experiments, keep every check whose files are unchanged since it was settled,
    and check the rest, a few at a time within the run's slots and its share of time for checking."""
    run: ResearchRun = engine.run
    leader = await engine.app.manager.get_state(run.session)
    if not leader or not getattr(leader, "workspace", None):
        return
    root = Path(leader.workspace)
    found = await asyncio.to_thread(discover, root, run)
    previous = {c.key: c for c in run.experiment_checks}
    numbers_used = {int(c.id[1:]) for c in run.experiment_checks if c.id[1:].isdigit()}
    checks, pending = [], []
    for item in found:
        old = previous.get(item.key)
        if old and old.digest == item.digest and old.verdict:
            checks.append(old)
            continue
        if old:
            label = old.id
        else:
            numbers_used.add(serial := max(numbers_used, default=0) + 1)
            label = f"X{serial}"
        check = ExperimentCheck(id=label, key=item.key, task=item.task, name=item.name, digest=item.digest)
        if item.entry is None and item.key.endswith(":undeclared"):
            undeclared(check, item)
        else:
            pending.append((item, check))
        checks.append(check)
    if not checks and not run.experiment_checks:
        return
    run.experiment_checks = checks
    if not pending:
        await engine.save()
        return
    run.stage = "checking"
    engine.record("checking")
    await engine.save()
    allowance = {"seconds": max(RERUN_SECONDS, run.limits.seconds * CHECK_SHARE),
                 "spent": sum(c.seconds for c in checks if c.verdict)}

    async def one(pair):
        item, check = pair
        try:
            await check_one(engine, root, item, check, allowance)
        except asyncio.CancelledError:
            # Unsettled, so a resume checks it again from the start.
            check.verdict = ""
            raise
        except Exception as exc:  # noqa: BLE001 — a check that breaks is inconclusive, never the run's failure
            logger.warning("Experiment check %s of research %s broke", check.id, run.id, exc_info=True)
            check.verdict = "inconclusive"
            check.reproduction = check.reproduction or "inconclusive"
            check.methodology = check.methodology or "unassessed"
            check.reason = f"the check broke: {type(exc).__name__}"
        engine.record("checked", check.id)
        await engine.save()

    await engine.parallel(pending, min(run.limits.parallel, PARALLEL), one)


EXPERIMENT_NOTE = ("Independent host checks of the researchers' own computational experiments for this section's "
                   "questions. Report a qualified, failed, inconclusive or not_checked experiment as such, keep "
                   "reproduction apart from methodological validity, and never present a researcher's simulation "
                   "as independent evidence.")


def experiments_for(run: ResearchRun, tasks: list[str]) -> list[dict]:
    """The verdicts of the experiments run for ``tasks``, as a section writer receives them; empty when
    those tasks ran none, so a section without experiments keeps the digest it had before."""
    return [dict(id=c.id, name=c.name or c.script or "undeclared files", verdict=c.verdict,
                 reproduction=c.reproduction, methodology=c.methodology, reason=c.reason,
                 discrepancies=c.discrepancies[:10], issues=c.issues[:10], unsupported=c.unsupported,
                 conclusions=c.conclusions, files=c.files[:20])
            for c in run.experiment_checks if c.task in tasks]


VERDICT_WORDS = {
    "reproduced": "reproduced: the host's rerun and recomputation agree with what was reported",
    "qualified": "reproduced with qualifications",
    "failed": "failed: the host's check contradicts what was reported",
    "inconclusive": "inconclusive: the host could not settle it",
    "not_checked": "not checked",
}


def summary_markdown(run: ResearchRun) -> list[str]:
    """The report's experiments section, written by the host from the verdicts alone: a model never
    phrases it, so a failed or inconclusive experiment cannot be softened into a finding."""
    if not run.experiment_checks:
        return []
    lines = ["## Experiments", "", intro(run), ""]
    questions = {t.id: " ".join(t.question.split()) for t in run.tasks}
    for c in run.experiment_checks:
        name = c.name or c.script or "undeclared files"
        line = f"- **{name}** ({questions.get(c.task, c.task)}): {VERDICT_WORDS.get(c.verdict, c.verdict or 'pending')}."
        if c.reason:
            line += f" {c.reason.rstrip('.')}."
        details = [*c.discrepancies[:3], *c.issues[:3], *(f"not supported by the data: {u}" for u in c.unsupported[:3])]
        if c.verdict != "reproduced" and details:
            line += " " + "; ".join(d.rstrip(".") for d in details) + "."
        lines.append(line)
    return lines + [""]


def intro(run: ResearchRun) -> str:
    """The section's first paragraph, with the real tally. It once said every experiment had been
    rerun and recomputed while nineteen of thirty had not been run at all."""
    checks = run.experiment_checks
    tally = {verdict: sum(c.verdict == verdict for c in checks) for verdict in VERDICT_WORDS}
    pending = len(checks) - sum(tally.values())
    rerun = tally["reproduced"] + tally["qualified"] + tally["failed"] + tally["inconclusive"]
    parts = [f"{tally['reproduced']} reproduced", f"{tally['qualified']} reproduced with qualifications",
             f"{tally['failed']} failed", f"{tally['inconclusive']} inconclusive",
             f"{tally['not_checked']} not checked"] + ([f"{pending} without a verdict"] if pending else [])
    text = (f"The researchers recorded {len(checks)} computational experiment{'s' if len(checks) != 1 else ''}; "
            f"the host took up {rerun} of them: " + ", ".join(parts) + ".")
    if tally["not_checked"]:
        text += (" An experiment not checked was neither rerun nor recomputed, because its script or results "
                 "were not declared or could not be read; its figures rest on the researcher alone.")
    return text + (" A reproduced result repeats under the recorded conditions; it does not show that the model "
                   "fits reality.")


def counts(run: ResearchRun) -> dict:
    checks = run.experiment_checks
    tally = {verdict: sum(c.verdict == verdict for c in checks)
             for verdict in ("reproduced", "qualified", "failed", "inconclusive", "not_checked")}
    return {"done": sum(bool(c.verdict) for c in checks), "total": len(checks), **{k: v for k, v in tally.items() if v}}
