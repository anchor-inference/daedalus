"""The independent check of researchers' experiments: rerun, recompute, verdict, resume.

The reruns here run a real interpreter on small fixtures. The sandbox itself is replaced by an empty
prefix, so the suite runs wherever it runs; the one test that needs the real sandbox to deny the
network is skipped where no sandbox can be made.
"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from daedalus.research import experiments
from daedalus.research.archive import documents
from daedalus.research.models import ExperimentCheck, Limits, ResearchRun, ResearchTask, Stop
from daedalus.tools import shell

RID = "run1"

SIMULATION = '''import json, random, sys
seeds = int(sys.argv[1]) if len(sys.argv) > 1 else 4
runs = []
for mode in ("A", "B"):
    for rate in (1, 2, 3):
        for seed in range(seeds):
            rng = random.Random(f"{mode}-{rate}-{seed}")
            runs.append({"mode": mode, "rate": rate, "seed": seed, "survivors": rate * 10 + rng.randint(0, 5)})
json.dump({"runs": runs}, open("output/runs.json", "w"))
def mean(xs): return sum(xs) / len(xs)
summary = {m: {"mean": mean([r["survivors"] for r in runs if r["mode"] == m]), "n": sum(r["mode"] == m for r in runs)} for m in ("A", "B")}
json.dump(summary, open("output/summary.json", "w"))
'''


def declaration(**extra) -> dict:
    entry = {
        "name": "ecosystem", "script": "scripts/sim.py", "args": ["4"], "seconds": 1,
        "subset_args": ["2"], "seed_field": "seed",
        "outputs": [{"file": "output/runs.json", "path": "runs", "rows": 24, "key": ["mode", "rate", "seed"]}],
        "aggregates": [
            {"name": f"mean {mode}", "source": "output/runs.json", "path": "runs", "where": {"mode": mode},
             "field": "survivors", "op": "mean", "reported": {"file": "output/summary.json", "key": f"{mode}.mean"}}
            for mode in ("A", "B")
        ] + [{"name": "runs A", "source": "output/runs.json", "path": "runs", "where": {"mode": "A"}, "op": "count",
              "reported": {"file": "output/summary.json", "key": "A.n"}}],
        "tests": [{"name": "ks_2samp", "field": "survivors", "groups": "mode", "source": "output/runs.json"}],
        "conclusions": ["Mode B keeps more survivors"],
    }
    entry.update(extra)
    return entry


def task_folder(root: Path, task: str = "Q1") -> Path:
    folder = root / "research" / RID / task
    for name in ("scripts", "output", "data"):
        (folder / name).mkdir(parents=True, exist_ok=True)
    return folder


def simulated(root: Path, entry: dict | None = None, task: str = "Q1") -> Path:
    """A task folder as a researcher leaves it: the script, its outputs from a real run, the manifest."""
    folder = task_folder(root, task)
    (folder / "scripts" / "sim.py").write_text(SIMULATION)
    subprocess.run([sys.executable, "scripts/sim.py", "4"], cwd=folder, check=True)
    (folder / "output" / "experiments.json").write_text(json.dumps({"experiments": [entry or declaration()]}))
    return folder


class FakeEngine:
    """What the stage needs of the research engine: the run, a reviewer model, saves and a pool."""

    def __init__(self, root: Path, run: ResearchRun, judge=None, reserve=(0, 0.0)):
        self.run, self.saves, self.events, self.asked = run, 0, [], []
        self.reserve = reserve
        state = SimpleNamespace(workspace=str(root))

        async def get_state(_):
            return state

        self.app = SimpleNamespace(manager=SimpleNamespace(get_state=get_state))
        self.judge = judge or (lambda data: {"methodology": "sound", "issues": [], "unsupported": []})

    async def ask(self, role, **data):
        assert role == "checker"
        self.asked.append(data)
        result = self.judge(data)
        if isinstance(result, Exception):
            raise result
        return result

    def writing_reserve(self):
        return self.reserve

    async def save(self):
        self.saves += 1

    def record(self, action, target=""):
        self.events.append((action, target))

    async def parallel(self, items, width, work):
        for item in items:
            await work(item)


def make_run(*tasks: str, seconds: int = 900) -> ResearchRun:
    run = ResearchRun(id=RID, session="s", topic="t", preset="p", limits=Limits(), tasks=[ResearchTask(id=t, question=f"q{t}") for t in tasks or ("Q1",)])
    run.limits.seconds = seconds
    return run


@pytest.fixture
def unsandboxed(monkeypatch):
    """Reruns with no sandbox around them: the fixtures are the suite's own and touch nothing."""
    async def prefix(work):
        return [], "test: no sandbox"
    monkeypatch.setattr(experiments, "sandbox_prefix", prefix)


async def checked(root: Path, run: ResearchRun, **kwargs) -> list[ExperimentCheck]:
    engine = FakeEngine(root, run, **kwargs)
    await experiments.check_all(engine)
    return run.experiment_checks


async def test_a_correct_experiment_reproduces(tmp_path, unsandboxed):
    simulated(tmp_path)
    [check] = await checked(tmp_path, run := make_run())
    assert check.reproduction == "reproduced", check.reason
    assert check.discrepancies == []
    assert all(a.agrees for a in check.aggregates) and {a.name for a in check.aggregates} == {"mean A", "mean B", "runs A"}
    assert all(a.rerun == a.original for a in check.aggregates)
    # The rerun ran in its own folder, and the researcher's outputs were never handed to it.
    assert (tmp_path / "research" / RID / "checks" / check.id / "output" / "runs.json").exists()
    assert check.seconds > 0 and "inputs sha256" in check.environment
    # Integer counts compared under a KS test are tied: reproduced, yet the method is in doubt.
    assert any("continuous" in issue for issue in check.issues)
    assert any("share" in issue and "seeds" in issue for issue in check.issues)
    assert check.methodology == "concerns" and check.verdict == "qualified"
    assert run.stage == "checking"
    assert "[X1] Q1 ecosystem: qualified" in documents(run)["experiments.txt"]


async def test_a_sound_method_with_a_paired_test_reproduces(tmp_path, unsandboxed):
    simulated(tmp_path, declaration(tests=[{"name": "wilcoxon", "field": "survivors", "groups": "mode", "paired": True}]))
    [check] = await checked(tmp_path, make_run())
    assert check.issues == [] and check.verdict == "reproduced"


async def test_a_manipulated_summary_fails(tmp_path, unsandboxed):
    folder = simulated(tmp_path)
    summary = json.loads((folder / "output" / "summary.json").read_text())
    summary["B"]["mean"] += 3
    (folder / "output" / "summary.json").write_text(json.dumps(summary))
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "failed" and check.reproduction == "failed"
    [wrong] = [a for a in check.aggregates if a.name == "mean B"]
    assert wrong.agrees is False
    assert any(d.startswith("mean B: reported") for d in check.discrepancies)


async def test_missing_rows_fail(tmp_path, unsandboxed):
    folder = simulated(tmp_path)
    data = json.loads((folder / "output" / "runs.json").read_text())
    data["runs"] = data["runs"][:-3] + data["runs"][:1]
    (folder / "output" / "runs.json").write_text(json.dumps(data))
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "failed"
    assert any("22 rows where the design has 24" in d for d in check.discrepancies)
    assert any("repeat a key" in d for d in check.discrepancies)


async def test_a_missing_raw_output_fails(tmp_path, unsandboxed):
    folder = simulated(tmp_path)
    (folder / "output" / "runs.json").unlink()
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "failed" and any("missing" in d for d in check.discrepancies)


async def test_a_script_that_needs_the_network_is_inconclusive(tmp_path, unsandboxed):
    folder = simulated(tmp_path)
    # What a fetch inside the sandbox meets: no route anywhere. Modelled without a socket, since the
    # suite may not open one.
    (folder / "scripts" / "sim.py").write_text("raise OSError(101, 'Network is unreachable')\n")
    [check] = await checked(tmp_path, make_run())
    assert check.reproduction == "inconclusive" and check.verdict == "inconclusive"
    assert "Network is unreachable" in check.reason
    # The researcher's own figures were still recomputed from the raw outputs.
    assert all(a.agrees for a in check.aggregates)


async def test_a_script_past_its_time_is_stopped_and_inconclusive(tmp_path, unsandboxed, monkeypatch):
    monkeypatch.setattr(experiments, "RERUN_SECONDS", 1)
    folder = simulated(tmp_path)
    (folder / "scripts" / "sim.py").write_text("import time\ntime.sleep(60)\n")
    began = asyncio.get_running_loop().time()
    [check] = await checked(tmp_path, make_run())
    assert asyncio.get_running_loop().time() - began < 20
    assert check.verdict == "inconclusive" and "limit" in check.reason


async def test_a_missing_dependency_is_inconclusive(tmp_path, unsandboxed):
    folder = simulated(tmp_path)
    (folder / "scripts" / "sim.py").write_text("import a_package_nobody_installed\n")
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "inconclusive" and "ModuleNotFoundError" in check.reason


async def test_a_long_run_is_checked_on_its_declared_subset(tmp_path, unsandboxed):
    simulated(tmp_path, declaration(seconds=10_000))
    [check] = await checked(tmp_path, make_run())
    assert check.reproduction == "partial" and check.discrepancies == []
    assert check.verdict == "qualified"


async def test_no_sandbox_means_no_rerun(tmp_path, monkeypatch):
    async def none(work):
        raise experiments.Unavailable("no bubblewrap")
    monkeypatch.setattr(experiments, "sandbox_prefix", none)
    simulated(tmp_path)
    [check] = await checked(tmp_path, make_run())
    assert check.reproduction == "not_run" and check.verdict == "inconclusive"
    assert "did not run" in check.reason
    assert not list((tmp_path / "research" / RID / "checks" / check.id / "output").iterdir())


@pytest.mark.parametrize("script", ["../Q2/scripts/sim.py", "/etc/passwd", "scripts/./sim.py"])
async def test_a_path_out_of_the_task_folder_is_refused(tmp_path, unsandboxed, script):
    simulated(tmp_path, declaration(script=script))
    check = next(c for c in await checked(tmp_path, make_run()) if c.key == "Q1:1")
    assert check.verdict == "not_checked" and check.reason.startswith("refused")
    assert not (tmp_path / "research" / RID / "checks").exists()


async def test_a_symlinked_input_is_refused(tmp_path, unsandboxed):
    secret = tmp_path / "secret.txt"
    secret.write_text("key")
    folder = simulated(tmp_path, declaration(inputs=["data/params.json"]))
    (folder / "data" / "params.json").symlink_to(secret)
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "inconclusive" and "refused" in check.reason
    assert not any(p.name == "params.json" for p in (tmp_path / "research" / RID / "checks").rglob("*"))


async def test_a_symlinked_summary_is_not_followed(tmp_path, unsandboxed):
    folder = simulated(tmp_path)
    real = tmp_path / "elsewhere.json"
    (folder / "output" / "summary.json").rename(real)
    (folder / "output" / "summary.json").symlink_to(real)
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "failed" and any("link" in d for d in check.discrepancies), check


async def test_a_symlinked_checks_folder_is_refused(tmp_path, unsandboxed):
    simulated(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "research" / RID / "checks").symlink_to(elsewhere)
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "inconclusive" and not list(elsewhere.iterdir())


async def test_undeclared_scripts_and_results_are_listed_as_not_checked(tmp_path, unsandboxed):
    simulated(tmp_path)
    folder = task_folder(tmp_path, "Q2")
    (folder / "scripts" / "model.py").write_text("print(1)\n")
    (folder / "output" / "fit.csv").write_text("a,b\n1,2\n")
    (simulated(tmp_path) / "scripts" / "extra.py").write_text("print(2)\n")
    checks = await checked(tmp_path, make_run("Q1", "Q2"))
    by_key = {c.key: c for c in checks}
    assert by_key["Q2:undeclared"].verdict == "not_checked"
    assert by_key["Q2:undeclared"].files == ["scripts/model.py", "output/fit.csv"]
    # A script beside a declared one but not named by it is still reported.
    assert by_key["Q1:undeclared"].files == ["scripts/extra.py"]
    assert by_key["Q1:1"].verdict == "qualified"
    text = documents(make_run().model_copy(update={"experiment_checks": checks}))["experiments.txt"]
    assert "not checked: scripts/model.py" in text


async def test_a_task_without_experiments_adds_nothing(tmp_path, unsandboxed):
    folder = task_folder(tmp_path)
    (folder / "notes").mkdir()
    (folder / "notes" / "a.md").write_text("notes")
    run = make_run()
    assert await checked(tmp_path, run) == [] and run.stage == "planning"
    assert experiments.experiments_for(run, ["Q1"]) == [] and experiments.summary_markdown(run) == []
    assert "experiments.txt" not in documents(run)


async def test_a_checker_outage_leaves_the_method_unassessed(tmp_path, unsandboxed):
    simulated(tmp_path, declaration(tests=[]))
    [check] = await checked(tmp_path, make_run(), judge=lambda data: Stop("checker_failed"))
    assert check.reproduction == "reproduced" and check.methodology == "unassessed"
    assert check.verdict == "qualified" and "checker_failed" in check.reason


async def test_the_model_cannot_clear_what_the_host_found_but_can_invalidate(tmp_path, unsandboxed):
    simulated(tmp_path)
    [check] = await checked(tmp_path, make_run())
    assert check.methodology == "concerns"
    simulated(tmp_path, declaration(tests=[]))
    [check] = await checked(tmp_path, make_run(), judge=lambda data: {"methodology": "invalid", "issues": ["units"],
                                                                     "unsupported": ["Mode B keeps more survivors"]})
    assert check.reproduction == "reproduced" and check.verdict == "failed"
    assert check.unsupported == ["Mode B keeps more survivors"]


async def test_a_perturbation_is_recorded(tmp_path, unsandboxed):
    simulated(tmp_path, declaration(tests=[], perturb={"args": ["3"]}))
    [check] = await checked(tmp_path, make_run())
    [varied] = check.perturbations
    assert varied["args"] == ["3"] and varied["aggregates"]["runs A"] == 9


async def test_the_stage_resumes_without_repeating_settled_checks(tmp_path, unsandboxed, monkeypatch):
    simulated(tmp_path)
    simulated(tmp_path, task="Q2")
    run = make_run("Q1", "Q2")
    calls = []
    real = experiments.check_one

    async def interrupted(engine, root, found, check, allowance):
        calls.append(found.key)
        if found.key == "Q2:1" and len(calls) == 2:
            raise asyncio.CancelledError
        await real(engine, root, found, check, allowance)

    monkeypatch.setattr(experiments, "check_one", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await checked(tmp_path, run)
    first = {c.key: c for c in run.experiment_checks}
    assert first["Q1:1"].verdict and first["Q2:1"].verdict == ""
    run = ResearchRun.model_validate_json(run.model_dump_json())
    await checked(tmp_path, run)
    assert calls == ["Q1:1", "Q2:1", "Q2:1"]
    assert [c.id for c in run.experiment_checks] == ["X1", "X2"] and all(c.verdict for c in run.experiment_checks)
    # A changed script is checked again under its old reference.
    (tmp_path / "research" / RID / "Q1" / "scripts" / "sim.py").write_text(SIMULATION + "\n")
    await checked(tmp_path, run)
    assert calls[3:] == ["Q1:1"] and run.experiment_checks[0].id == "X1"


async def test_the_writer_and_the_progress_see_the_verdicts(tmp_path, unsandboxed):
    simulated(tmp_path)
    run = make_run()
    await checked(tmp_path, run)
    [check] = experiments.experiments_for(run, ["Q1"])
    assert check["verdict"] == "qualified" and experiments.experiments_for(run, ["Q2"]) == []
    assert "independent evidence" in experiments.EXPERIMENT_NOTE
    assert any("reproduced with qualifications" in line for line in experiments.summary_markdown(run))
    assert experiments.counts(run) == {"done": 1, "total": 1, "qualified": 1}


async def test_a_broken_check_is_inconclusive_and_the_run_goes_on(tmp_path, unsandboxed, monkeypatch):
    simulated(tmp_path)

    async def broken(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(experiments, "check_one", broken)
    [check] = await checked(tmp_path, make_run())
    assert check.verdict == "inconclusive" and "RuntimeError" in check.reason


async def test_the_engine_stage_never_fails_the_run(monkeypatch):
    from daedalus.research.engine import Engine

    async def broken(engine):
        raise RuntimeError("boom")
    monkeypatch.setattr("daedalus.research.engine.check_all", broken)
    engine = SimpleNamespace(run=make_run(), record=lambda *a: None)
    await Engine.check_experiments(engine)


@pytest.mark.skipif(shell.bwrap_path() is None or shell.guest_sandbox_status() != "ok", reason="no guest sandbox here")
async def test_the_real_sandbox_denies_the_network_and_bounds_writes(tmp_path):
    work = tmp_path / "research" / RID / "checks" / "X1"
    work.mkdir(parents=True)
    prefix, kind = await experiments.sandbox_prefix(work)
    assert "no network" in kind
    command, _ = experiments.interpreter()
    # A documentation address that routes nowhere: in the sandbox's own network namespace the
    # connection fails at once, before any packet could leave.
    escape = tmp_path / "escape"
    escape.mkdir()
    probe = ("import socket\ntry:\n    socket.create_connection(('192.0.2.1', 9), timeout=1)\n    print('open')\n"
             "except OSError as exc:\n    print('denied', exc.errno)\n"
             f"try:\n    open({str(escape / 'out')!r}, 'w').write('x')\nexcept OSError:\n    pass\n"
             "open('inside', 'w').write('x')\n")
    outcome = await experiments.execute([*prefix, *command, "-c", probe], work, 30)
    assert outcome.code == 0, outcome.stderr
    assert "denied" in outcome.stdout
    # Only the check's own folder is the host's: anything written elsewhere stays in the sandbox.
    assert (work / "inside").exists() and not (escape / "out").exists()


async def test_a_check_never_starts_on_the_reports_budget(tmp_path, unsandboxed):
    simulated(tmp_path)
    run = make_run()
    run.limits.tokens = 10_000
    run.used.tokens = 4_000
    # Six thousand tokens are left and the report needs seven: the check stays unrun.
    [check] = await checked(tmp_path, run, reserve=(7_000, 0.0))
    assert check.reproduction == "not_run" and "after what the report needs" in check.reason
    run = make_run()
    run.limits.tokens = 10_000
    run.used.tokens = 4_000
    [check] = await checked(tmp_path, run, reserve=(5_000, 0.0))
    assert check.reproduction == "reproduced"
