"""The preflight of a researcher's experiment manifest: what would leave its experiments unchecked.

The host's check of an experiment only starts after every researcher has finished, and in one long run
nineteen of thirty experiment records ended "not checked" for faults the researcher could have mended in
a minute: a helper script nobody declared, a summary file left out, a path that did not exist. This
module finds those faults while the researcher is still there to fix them.

It imports nothing but the standard library on purpose. The host copies this very file into every
task's folder as ``check_experiments.py``, so a researcher can run the same check from its own
sandbox, where the host's package is not installed, and the two can never disagree. Reading is
injected: the host passes its own reader that never follows a link, the copy uses a plain one.
"""
from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST = "output/experiments.json"
CHECKER_NAME = "check_experiments.py"
SCRIPT_SUFFIXES = {".py", ".r", ".jl", ".ipynb", ".sh", ".js", ".m", ".do", ".sas"}
RESULT_SUFFIXES = {".json", ".jsonl", ".csv", ".tsv", ".npy", ".npz", ".parquet", ".pkl", ".feather"}
# The largest file the host's check reads; a larger one is refused there and reported here.
FILE_BYTES = 64 << 20
OPERATIONS = ("count", "sum", "mean", "median", "min", "max", "std", "variance", "pstd", "pvariance")
# Past this many problems the list stops helping: the researcher fixes the kind, not every instance.
SHOWN = 40


def path_problem(value: Any) -> str:
    """Why a declared path cannot be used, or "" when it can: relative to the task folder, without
    ``..``, a leading slash or a backslash. The host refuses the same paths when it checks."""
    if not isinstance(value, str) or not 0 < len(value) <= 240 or "\x00" in value or "\\" in value:
        return "invalid path"
    if value.startswith("/") or any(part in ("", ".", "..") for part in value.split("/")):
        return f"path escapes the task folder: {value}"
    return ""


def declared_files(entry: dict) -> list[str]:
    """Every file one experiment names: its script, inputs, raw outputs and the files its figures come from."""
    inputs = entry.get("inputs")
    names = [entry.get("script"), *(inputs if isinstance(inputs, list) else [])]
    names += [o.get("file") for o in entry.get("outputs") or [] if isinstance(o, dict)]
    for spec in [*(entry.get("aggregates") or []), *(entry.get("tests") or [])]:
        if isinstance(spec, dict):
            names.append(spec.get("source"))
            if isinstance(spec.get("reported"), dict):
                names.append(spec["reported"].get("file"))
    return list(dict.fromkeys(name for name in names if isinstance(name, str) and name))


def is_script(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in SCRIPT_SUFFIXES and name != CHECKER_NAME


def undeclared_files(names: list[str], declared: set[str]) -> tuple[list[str], list[str]]:
    """The scripts and the results under ``output/`` no declaration names. Results count only in a
    folder that holds a script at all: a question answered from reading alone has nothing to rerun."""
    scripts = [n for n in names if is_script(n) and n not in declared]
    results = [n for n in names if n.startswith("output/") and PurePosixPath(n).suffix.lower() in RESULT_SUFFIXES
               and n not in declared]
    if not any(is_script(n) for n in names):
        results = []
    return scripts, results


def helpers(document: Any) -> list:
    """The files a manifest says are not experiments: text extractors, plotting, tables compiled from
    sources. They count as declared and are never rerun."""
    return (document.get("helpers") or []) if isinstance(document, dict) else []


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def entry_problems(where: str, entry: dict) -> list[str]:
    """Schema faults in one declaration, each with the change that removes it."""
    found: list[str] = []
    if not isinstance(entry.get("name"), str) or not entry.get("name"):
        found.append(f'{where}: "name" is missing; give the experiment a short name string.')
    if not isinstance(entry.get("script"), str) or not entry.get("script"):
        found.append(f'{where}: "script" is missing; set it to the script\'s relative path, such as "scripts/sim.py".')
    for key in ("args", "subset_args", "inputs", "seeds", "assumptions", "conclusions"):
        if key in entry and not _strings(entry[key]) and not (key == "seeds" and isinstance(entry[key], list)):
            hint = ' (arguments are strings, so write "4", not 4)' if key.endswith("args") else ""
            found.append(f'{where}: "{key}" must be a list of strings{hint}.')
    if "seconds" in entry and not _number(entry["seconds"]):
        found.append(f'{where}: "seconds" must be a number, the expected runtime in seconds.')
    if "perturb" in entry and not (isinstance(entry["perturb"], dict) and _strings(entry["perturb"].get("args"))):
        found.append(f'{where}: "perturb" must be {{"args": [strings]}}.')
    lists = {}
    for key in ("outputs", "aggregates", "tests"):
        lists[key] = entry.get(key) or []
        if not isinstance(lists[key], list):
            found.append(f'{where}: "{key}" must be a list of objects.')
            lists[key] = []
    for index, output in enumerate(lists["outputs"]):
        if not isinstance(output, dict) or not isinstance(output.get("file"), str):
            found.append(f'{where}: outputs[{index}] must be an object with "file", the relative path the script writes.')
    for index, spec in enumerate(lists["aggregates"]):
        label = f"{where}: aggregates[{index}]"
        if not isinstance(spec, dict):
            found.append(f"{label} must be an object.")
            continue
        if not isinstance(spec.get("source"), str):
            found.append(f'{label}: "source" is missing; name the raw output file the figure is computed from.')
        if spec.get("op") not in OPERATIONS:
            found.append(f'{label}: "op" is {spec.get("op")!r}; use one of {", ".join(OPERATIONS)}.')
        reported = spec.get("reported")
        if reported is not None and not _number(reported) and not (
                isinstance(reported, dict) and isinstance(reported.get("file"), str) and isinstance(reported.get("key"), str)):
            found.append(f'{label}: "reported" must be a number or {{"file": "output/summary.json", "key": "a.b"}}.')
    for index, spec in enumerate(lists["tests"]):
        if not isinstance(spec, dict) or not isinstance(spec.get("source"), str) or not isinstance(spec.get("field"), str):
            found.append(f'{where}: tests[{index}] must be an object with "name", "field", "groups" and "source".')
    return found


def problems(names: list[str], read: Callable[[str], bytes]) -> list[str]:
    """Everything in one task's folder that would leave an experiment unchecked, each with its fix;
    empty when the folder is ready. ``names`` are the folder's files as relative paths; ``read`` raises
    ``FileNotFoundError`` for a missing file and ``OSError`` or ``ValueError`` for one it refuses; only
    the manifest's bytes are used."""
    found: list[str] = []
    if MANIFEST not in names:
        scripts, _ = undeclared_files(names, set())
        if scripts:
            found.append(f"{MANIFEST} is missing, yet the folder holds scripts ({', '.join(scripts[:10])}). "
                         "Create it: declare each computational experiment under \"experiments\" and list "
                         "every other script and result under \"helpers\".")
        return found
    try:
        document = json.loads(read(MANIFEST))
    except FileNotFoundError:
        return [f"{MANIFEST} vanished while it was read; write it again."]
    except (OSError, ValueError) as exc:
        return [f"{MANIFEST} cannot be read ({exc}). Write it as a plain file of valid JSON, not a link or a copy shared with another file."]
    entries = document.get("experiments") if isinstance(document, dict) else document
    if not isinstance(entries, list):
        return [f'{MANIFEST} holds no list of experiments; write {{"experiments": [...], "helpers": [...]}}.']
    declared = {MANIFEST}
    listed = helpers(document)
    if not isinstance(listed, list):
        found.append(f'{MANIFEST}: "helpers" must be a list of relative paths.')
        listed = []
    files: list[tuple[str, Any]] = [(f"helpers[{index}]", name) for index, name in enumerate(listed)]
    for index, entry in enumerate(entries):
        where = f"experiments[{index}]"
        if not isinstance(entry, dict):
            found.append(f"{where} is not an object; each experiment is one JSON object.")
            continue
        if isinstance(entry.get("name"), str) and entry["name"]:
            where += f' "{entry["name"][:80]}"'
        found += entry_problems(where, entry)
        files += [(where, name) for name in declared_files(entry)]
    for where, name in files:
        if problem := path_problem(name):
            found.append(f"{where}: {problem}. Paths are relative to your task folder, like \"scripts/sim.py\" or \"output/runs.json\".")
            continue
        declared.add(name)
        try:
            read(name)
        except FileNotFoundError:
            found.append(f"{where}: {name} does not exist. Fix the path, or run the script so it writes the file.")
        except (OSError, ValueError) as exc:
            found.append(f"{where}: {name} cannot be read ({exc}). Make it a plain file inside your task folder, not a link.")
    scripts, results = undeclared_files(names, declared)
    for name in scripts:
        found.append(f"{name} is not declared. Name it as an experiment's \"script\", or list it under \"helpers\" when it computes nothing to check (a text extractor, a plot).")
    for name in results:
        found.append(f"{name} is not declared. Name it in an experiment's \"outputs\" or \"reported\", or list it under \"helpers\" when no experiment produced it.")
    if len(found) > SHOWN:
        found = found[:SHOWN] + [f"... and {len(found) - SHOWN} more of the same kinds."]
    return found


def _files(root: Path) -> list[str]:
    names: list[str] = []
    for folder, _, files in os.walk(root, followlinks=False):
        base = Path(folder).relative_to(root).as_posix()
        names += [name if base == "." else f"{base}/{name}" for name in files]
    return sorted(names)


def main(arguments: list[str]) -> int:
    """The researcher's own run: ``python check_experiments.py`` from anywhere checks the folder the file is in."""
    root = Path(arguments[0]) if arguments else Path(__file__).resolve().parent

    def read(name: str) -> bytes:
        info = os.lstat(root / name)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("a link, or not a regular file of its own")
        if info.st_size > FILE_BYTES:
            raise OSError(f"larger than {FILE_BYTES >> 20} MiB")
        return (root / name).read_bytes() if name == MANIFEST else b""

    found = problems(_files(root), read)
    for line in found:
        print("- " + line)
    print(f"{len(found)} problem(s) in {MANIFEST}" if found else f"OK: {MANIFEST} declares every script and result")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
