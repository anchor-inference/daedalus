"""The prompt's line about what is installed comes from what the commands really find."""

from __future__ import annotations

import pytest

from daedalus.host import environment_facts as facts


@pytest.fixture(autouse=True)
def _fresh() -> None:
    facts.environment_facts.cache_clear()
    yield
    facts.environment_facts.cache_clear()


def test_the_line_names_what_is_installed_and_what_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    present = {"pdftotext", "soffice", "python3"}
    monkeypatch.setattr(facts.shutil, "which", lambda name, path=None: f"/bin/{name}" if name in present else None)
    monkeypatch.setattr(facts, "_libraries", lambda python: ["python-docx", "openpyxl"])
    line = facts.environment_facts()
    assert line.startswith("- Installed for your commands: pdftotext, soffice; Python libraries python-docx, openpyxl.")
    assert "Not installed: " in line and "pdfinfo" in line and "pymupdf" in line and "python-docx," not in line.split("Not installed")[1]
    assert "pdftotext reads a text PDF" in line
    # The library is here: no virtual environment for it in the session folder (a 368 MB one was left once).
    assert "do not `uv init`, `uv add` or make a virtual environment" in line


def test_with_poppler_the_line_says_pages_can_be_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    present = {"pdftotext", "pdftoppm", "python3"}
    monkeypatch.setattr(facts.shutil, "which", lambda name, path=None: f"/bin/{name}" if name in present else None)
    monkeypatch.setattr(facts, "_libraries", lambda python: [])
    line = facts.environment_facts()
    assert "DocView reads a PDF by pages and shows a page to you as a picture" in line and "ImageView shows you" in line
    assert "uv init" not in line, "with no library to point at, the line does not forbid installing one"

def test_it_is_probed_once_so_the_prompt_stays_the_same_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str | None] = []
    monkeypatch.setattr(facts.shutil, "which", lambda name, path=None: "/bin/python3" if name == "python3" else None)
    monkeypatch.setattr(facts, "_libraries", lambda python: asked.append(python) or ["numpy"])
    assert facts.environment_facts() == facts.environment_facts()
    assert asked == ["/bin/python3"]
    assert "pdftotext reads" not in facts.environment_facts()


def test_the_probe_asks_the_real_interpreter() -> None:
    import sys

    assert facts._libraries(sys.executable) == [p for m, p in facts.LIBRARIES.items() if __import__("importlib").util.find_spec(m)]
    assert facts._libraries("/nonexistent/python3") == []
