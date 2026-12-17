"""The preflight of a researcher's experiment manifest, the one follow-up turn it earns, and the
experiments section's honest tally."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from daedalus.host.subagent_models import Allowance
from daedalus.research import experiments, preflight
from daedalus.research.models import ExperimentCheck, Limits, ResearchRun
from daedalus.research.workspace import investigate, prepare
from tests.support.models import DEFAULT_PRESET
from tests.unit.test_research_experiments import RID, declaration, make_run, simulated, task_folder


def manifest(folder: Path, document) -> None:
    (folder / "output" / "experiments.json").write_text(json.dumps(document))


def found(root: Path, task: str = "Q1") -> list[str]:
    return experiments.manifest_problems(root, RID, task)


def test_a_complete_manifest_passes(tmp_path):
    simulated(tmp_path)
    assert found(tmp_path) == []


def test_undeclared_scripts_and_results_are_named_with_their_fix(tmp_path):
    folder = simulated(tmp_path)
    (folder / "scripts" / "extract_text.py").write_text("print('text')\n")
    (folder / "output" / "cue_matrix.csv").write_text("a,b\n1,2\n")
    problems = found(tmp_path)
    assert any(p.startswith("scripts/extract_text.py is not declared") and '"helpers"' in p for p in problems)
    assert any(p.startswith("output/cue_matrix.csv is not declared") for p in problems)
    # Listing them as helpers is the fix the message names, and it is enough.
    document = json.loads((folder / "output" / "experiments.json").read_text())
    manifest(folder, document | {"helpers": ["scripts/extract_text.py", "output/cue_matrix.csv"]})
    assert found(tmp_path) == []
    # The host's own check agrees: no "undeclared files" record is made for helpers.
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert [f.key for f in experiments.task_experiments(fd, "Q1")] == ["Q1:1"]
    finally:
        os.close(fd)


def test_missing_and_escaping_paths_are_reported(tmp_path):
    folder = simulated(tmp_path)
    manifest(folder, {"experiments": [declaration(inputs=["data/absent.csv", "../Q2/data/x.csv", "/etc/hosts"])]})
    problems = found(tmp_path)
    assert any("data/absent.csv does not exist" in p for p in problems)
    assert sum("escapes the task folder" in p for p in problems) == 2


def test_schema_faults_are_reported_with_the_shape_to_use(tmp_path):
    folder = simulated(tmp_path)
    entry = declaration(args=[4], seconds="fast")
    entry["aggregates"][0]["op"] = "average"
    del entry["name"]
    manifest(folder, {"experiments": [entry, "not an object"]})
    problems = found(tmp_path)
    assert any('"args" must be a list of strings' in p and 'write "4"' in p for p in problems)
    assert any('"seconds" must be a number' in p for p in problems)
    assert any('"op" is \'average\'' in p for p in problems)
    assert any('"name" is missing' in p for p in problems)
    assert any("experiments[1] is not an object" in p for p in problems)
    manifest(folder, {"runs": []})
    assert found(tmp_path) == ['output/experiments.json holds no list of experiments; write {"experiments": [...], "helpers": [...]}.']
    (folder / "output" / "experiments.json").write_text("{not json")
    assert "cannot be read" in found(tmp_path)[0]


def test_scripts_without_a_manifest_ask_for_one(tmp_path):
    folder = task_folder(tmp_path)
    (folder / "scripts" / "fit.py").write_text("print(1)\n")
    [problem] = found(tmp_path)
    assert "is missing, yet the folder holds scripts (scripts/fit.py)" in problem
    # A folder of reading alone has nothing to declare.
    (folder / "scripts" / "fit.py").unlink()
    (folder / "output" / "table.csv").write_text("a\n")
    assert found(tmp_path) == []


def test_a_file_with_a_second_name_is_reported(tmp_path):
    # The check refuses a file with a second name; the preflight says so before the researcher leaves.
    folder = simulated(tmp_path)
    os.link(folder / "scripts" / "sim.py", tmp_path / "elsewhere.py")
    assert any("scripts/sim.py cannot be read" in p and "not a regular file of its own" in p for p in found(tmp_path))


def test_the_researchers_copy_runs_the_same_check(tmp_path):
    prepare(tmp_path, RID, "Q1")
    folder = tmp_path / "research" / RID / "Q1"
    checker = folder / preflight.CHECKER_NAME
    assert checker.read_text() == Path(preflight.__file__).read_text()
    (folder / "scripts" / "fit.py").write_text("print(1)\n")
    manifest(folder, {"experiments": [], "helpers": ["scripts/missing.py"]})
    # Run from elsewhere, as a researcher whose working folder is the project root would.
    result = subprocess.run([sys.executable, "-I", str(checker)], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1
    assert "scripts/fit.py is not declared" in result.stdout and "scripts/missing.py does not exist" in result.stdout
    assert found(tmp_path) == [line[2:] for line in result.stdout.splitlines() if line.startswith("- ")]
    manifest(folder, {"experiments": [], "helpers": ["scripts/fit.py"]})
    result = subprocess.run([sys.executable, "-I", str(checker)], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.startswith("OK")
    # The checker itself is the host's file, never an undeclared script of the researcher's.
    assert found(tmp_path) == []


def test_the_instructions_spell_out_the_schema():
    for words in ('"helpers"', "relative to your task folder", "check_experiments.py", '"experiments":[{"name"'):
        assert words in experiments.CONTRACT


def test_the_appendix_states_the_real_counts():
    run = make_run("Q1")
    verdicts = ["reproduced", "qualified", "qualified", "failed", "inconclusive", "not_checked", "not_checked", "not_checked"]
    run.experiment_checks = [ExperimentCheck(id=f"X{n}", key=f"Q1:{n}", task="Q1", verdict=v) for n, v in enumerate(verdicts)]
    lines = experiments.summary_markdown(run)
    intro = lines[2]
    assert intro.startswith("The researchers recorded 8 computational experiments; the host took up 5 of them: "
                            "1 reproduced, 2 reproduced with qualifications, 1 failed, 1 inconclusive, 3 not checked.")
    assert "neither rerun nor recomputed" in intro
    run.experiment_checks = run.experiment_checks[:1]
    intro = experiments.summary_markdown(run)[2]
    assert "1 computational experiment; the host took up 1 of them:" in intro
    assert "neither rerun nor recomputed" not in intro


def researcher(tmp_path: Path, run: ResearchRun, *, attempt: int, answers: list[str]):
    """A fake researcher that is idle after a completed turn at every poll."""
    task = run.tasks[0]
    task.child, task.attempt = "child", attempt
    idle = SimpleNamespace(metadata={"subagent_of": "leader", "research_run": run.id}, workspace=tmp_path, services=None,
                           running=False, pending=False, task=None, run_id="turn", last_error_kind="")
    manager = SimpleNamespace(get_state=AsyncMock(return_value=idle), queued_input=AsyncMock(return_value=False),
                              stop=AsyncMock(), stop_task=AsyncMock(), jobs={}, unfinished_jobs=lambda _: False,
                              awaiting_outage_retry=lambda _: False, ended_asking=lambda *_: False,
                              runs=SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(status="completed"))),
                              submit=AsyncMock())
    agents = SimpleNamespace(allowance=AsyncMock(return_value=Allowance("all", (DEFAULT_PRESET,), True)),
                             answer=AsyncMock(side_effect=answers))
    return SimpleNamespace(manager=manager, extensions={"subagents": agents}), task


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr("daedalus.research.workspace.children_spend", AsyncMock())
    monkeypatch.setattr("daedalus.research.workspace.POLL_SECONDS", 0)


def research_run() -> ResearchRun:
    run = ResearchRun(id=RID, session="leader", topic="Topic", preset=DEFAULT_PRESET, limits=Limits())
    run.add("Question", [])
    return run


@pytest.mark.parametrize("attempt", [0, 1])
async def test_a_faulty_manifest_earns_exactly_one_follow_up_turn(tmp_path, quick, attempt):
    # attempt 1: the researcher had already answered before a restart; the preflight still runs.
    run = research_run()
    folder = simulated(tmp_path)
    (folder / "scripts" / "extract_text.py").write_text("print('text')\n")
    app, task = researcher(tmp_path, run, attempt=attempt, answers=["Report", "Fixed it, I think"])
    save = AsyncMock()
    assert await asyncio.wait_for(investigate(app, run, task, save), 5) == "Report"
    prompts = [call.args[1] for call in app.manager.submit.await_args_list]
    follow_ups = [p for p in prompts if "fix research/" in p]
    # Still broken after the follow-up: the run moves on rather than asking again.
    assert len(follow_ups) == 1
    assert "scripts/extract_text.py is not declared" in follow_ups[0]
    assert f"python research/{RID}/Q1/check_experiments.py" in follow_ups[0]
    assert len(prompts) == (2 if attempt == 0 else 1)
    assert task.held_answer == "Report"
    assert task.attempt == 1
    keys = [call.kwargs["client_message_id"] for call in app.manager.submit.await_args_list]
    assert keys[-1] == f"research:{RID}:Q1:1:manifest"


async def test_a_sound_manifest_moves_straight_on(tmp_path, quick):
    run = research_run()
    simulated(tmp_path)
    app, task = researcher(tmp_path, run, attempt=0, answers=["Report"])
    assert await asyncio.wait_for(investigate(app, run, task, AsyncMock()), 5) == "Report"
    assert app.manager.submit.await_count == 1
    assert task.held_answer is None


async def test_a_restart_during_the_follow_up_keeps_the_first_answer(tmp_path, quick):
    run = research_run()
    folder = simulated(tmp_path)
    (folder / "scripts" / "extract_text.py").write_text("print('text')\n")
    app, task = researcher(tmp_path, run, attempt=1, answers=["Manifest fixed"])
    task.held_answer = "Report"
    assert await asyncio.wait_for(investigate(app, run, task, AsyncMock()), 5) == "Report"
    app.manager.submit.assert_not_awaited()
    app.extensions["subagents"].answer.assert_not_awaited()


@pytest.mark.parametrize("ending", ["failed", "interrupted", "silent"])
async def test_a_follow_up_that_ends_badly_keeps_the_first_answer(tmp_path, quick, ending):
    # A failed or interrupted follow-up turn used to raise "Researcher stopped", which retried the
    # question as a fresh attempt and discarded the finished answer.
    run = research_run()
    folder = simulated(tmp_path)
    (folder / "scripts" / "extract_text.py").write_text("print('text')\n")
    app, task = researcher(tmp_path, run, attempt=0, answers=["Report", ""])
    idle = app.manager.get_state.return_value

    async def submit(*_, client_message_id, **__):
        if client_message_id.endswith(":manifest"):
            if ending == "failed":
                idle.last_error_kind = "provider"
            elif ending == "interrupted":
                app.manager.runs.get.return_value = SimpleNamespace(status="cancelled")

    app.manager.submit.side_effect = submit
    assert await asyncio.wait_for(investigate(app, run, task, AsyncMock()), 5) == "Report"
    assert task.held_answer == "Report" and task.attempt == 1


@pytest.mark.parametrize("ending", ["failed", "interrupted"])
async def test_a_restart_after_a_failed_follow_up_keeps_the_first_answer(tmp_path, quick, ending):
    run = research_run()
    folder = simulated(tmp_path)
    (folder / "scripts" / "extract_text.py").write_text("print('text')\n")
    app, task = researcher(tmp_path, run, attempt=1, answers=[])
    task.held_answer = "Report"
    if ending == "failed":
        app.manager.get_state.return_value.last_error_kind = "provider"
    else:
        app.manager.runs.get.return_value = SimpleNamespace(status="cancelled")
    assert await asyncio.wait_for(investigate(app, run, task, AsyncMock()), 5) == "Report"
    app.manager.submit.assert_not_awaited()
    assert task.attempt == 1 and task.held_answer == "Report"


async def test_a_follow_up_that_cannot_be_submitted_keeps_the_answer(tmp_path, quick):
    run = research_run()
    folder = simulated(tmp_path)
    (folder / "scripts" / "extract_text.py").write_text("print('text')\n")
    app, task = researcher(tmp_path, run, attempt=1, answers=["Report"])

    async def submit(*_, client_message_id, **__):
        raise RuntimeError("busy")

    app.manager.submit.side_effect = submit
    assert await asyncio.wait_for(investigate(app, run, task, AsyncMock()), 5) == "Report"
