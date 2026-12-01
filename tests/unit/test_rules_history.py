"""A saved copy of an earlier default of the working rules is told apart from rules of the operator's own.

The default moved on (the answer shapes left it) while a saved copy kept an "Output:" paragraph from before
any block was drawn. Settings now says so and offers the new default; these tests hold how a copy is found
(every line of one earlier default, in order, with lines of his own allowed around them) and that what is
offered keeps the lines he added.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
from pathlib import Path

import pytest

from daedalus.host import rules_history
from daedalus.host.prompts import DEFAULT_RULES
from daedalus.host.rules_history import OLD_DEFAULTS, line_key, stale_copy

ROOT = Path(__file__).resolve().parents[2]
OLD = """Working rules:
- Act first.
- Verify results by running them.

Output:
- Chat replies are Markdown: headings, lists, tables.
"""


@pytest.fixture
def one_old_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules_history, "OLD_DEFAULTS", (tuple(line_key(line) for line in OLD.splitlines() if line.strip()),))


def test_an_exact_copy_is_stale_and_taking_the_new_default_is_the_default(one_old_default: None) -> None:
    found = stale_copy(OLD)
    assert found is not None
    assert found["proposed"].strip() == DEFAULT_RULES.strip()
    assert found["diff"].startswith("--- Current working rules") and "-- Chat replies are Markdown: headings, lists, tables." in found["diff"]


def test_a_copy_with_lines_of_his_own_keeps_them_after_the_new_default(one_old_default: None) -> None:
    mine = "<rules>\n" + OLD.replace("   ", "\t") + "\nPython:\n- Use uv for everything.\n</rules>\n"
    found = stale_copy(mine)
    assert found is not None
    assert found["proposed"].startswith(DEFAULT_RULES.strip())
    assert found["proposed"].rstrip().endswith("<rules>\nPython:\n- Use uv for everything.\n</rules>")


def test_rules_of_his_own_and_the_current_default_are_left_alone(one_old_default: None) -> None:
    assert stale_copy("") is None
    assert stale_copy(DEFAULT_RULES) is None
    assert stale_copy(DEFAULT_RULES + "\n" + OLD) is None  # the current default is in it: not a stale copy
    assert stale_copy("Working rules:\n- Act first.\n- Something else entirely.\n") is None
    # One line of the old default rewritten: his own text now.
    assert stale_copy(OLD.replace("Verify results by running them.", "Verify by hand.")) is None


def test_the_current_default_is_never_among_the_old_ones() -> None:
    current = tuple(line_key(line) for line in DEFAULT_RULES.splitlines() if line.strip())
    assert current not in OLD_DEFAULTS


@pytest.mark.skipif(shutil.which("git") is None or not (ROOT / ".git").exists(), reason="no history to compare with")
def test_every_earlier_default_in_the_history_is_known() -> None:
    """When DEFAULT_RULES changes, the text it replaces must be added to OLD_DEFAULTS, or a copy of it is never found."""
    log = subprocess.run(["git", "log", "--format=%H", "--", "daedalus/host/prompts.py"], capture_output=True, text=True, cwd=ROOT, check=False)
    if log.returncode != 0 or not log.stdout.strip():
        pytest.skip("no history of prompts.py here")
    current = tuple(line_key(line) for line in DEFAULT_RULES.splitlines() if line.strip())
    missing = []
    for commit in log.stdout.split():
        source = subprocess.run(["git", "show", f"{commit}:daedalus/host/prompts.py"], capture_output=True, text=True, cwd=ROOT, check=False).stdout
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "DEFAULT_RULES":
                keys = tuple(line_key(line) for line in ast.literal_eval(node.value).splitlines() if line.strip())
                if keys != current and keys not in OLD_DEFAULTS:
                    missing.append(commit[:8])
    assert not missing, f"earlier defaults not in OLD_DEFAULTS: {missing}"


def test_settings_say_when_the_saved_rules_are_a_stale_copy(tmp_path: Path, one_old_default: None) -> None:
    from fastapi.testclient import TestClient

    from daedalus.extensions.api import build_app
    from tests.unit.test_components import HEAD, FakeApp

    app = FakeApp(tmp_path, native=True)
    with TestClient(build_app(app, "tok")) as client:
        assert client.get("/api/settings", headers=HEAD).json()["prompt"]["stale_default"] is None
        app.config.prompt.rules = OLD
        stale = client.get("/api/settings", headers=HEAD).json()["prompt"]["stale_default"]
        assert stale["proposed"].strip() == DEFAULT_RULES.strip() and stale["diff"]
        # Nothing is rewritten by being looked at.
        assert app.config.prompt.rules == OLD
