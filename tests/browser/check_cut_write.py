"""A Write cut by the reply cap, end to end: a real host, a scripted model, a real browser.

The model starts a file with one Write and runs into the output limit in the middle of an escape in its
body. While the model is held before its next call, the page must already show the step as cut off at
the limit, and the file on disk must hold the part that arrived; the model is then shown how much
landed and continues with AppendFile, and at the end the file is whole and the page shows the parts.

    CHROMIUM=... .venv/bin/python tests/browser/check_cut_write.py
    LANG_UI=ru SHOTS=/some/dir .venv/bin/python tests/browser/check_cut_write.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from playwright.sync_api import expect, sync_playwright
from protocore.contracts.llm import ProviderDelta, ProviderDeltaKind

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.browser.check_session_share import CHROMIUM, LANG, SHOTS, Host, word  # noqa: E402
from tests.unit.test_cut_write import CuttingProvider  # noqa: E402

HEAD = 'import json\n\nROWS = [\n    {"name": "bread", "price": 3},\n'
"""What the cut call managed to write: its body ends in a half-written escape, where the parser used to lose all of it."""
CUT = json.dumps({"path": "build.py", "content": HEAD})[:-2] + '\\'
REST = '    {"name": "coffee", "price": 2},\n]\nprint(json.dumps(ROWS))\n'


class HeldModel(CuttingProvider):
    """The script, with one step that waits until the check lets it go, so the page and the disk can be
    looked at between the cut and the call that continues it. Requests without the file tools (a title)
    get a short answer and leave the script alone."""

    def __init__(self) -> None:
        super().__init__([])
        self.held = threading.Event()
        self.go = threading.Event()
        self.after_cut: Any = None
        """The request the held step answers: what the model was shown right after the cut."""

    async def stream_with_tools(self, request: Any) -> AsyncIterator[ProviderDelta]:  # type: ignore[override]
        if not any(tool.name == "Write" for tool in request.tools):
            yield ProviderDelta(kind=ProviderDeltaKind.text, content="Build script")
            yield ProviderDelta(kind=ProviderDeltaKind.usage, usage={"input_tokens": 1, "output_tokens": 1, "cache_read_tokens": 0})
            yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason="stop")
            return
        if self.script and self.script[0].get("hold"):
            del self.script[0]["hold"]
            self.after_cut = request
            self.held.set()
            await asyncio.to_thread(self.go.wait, 120)
        async for delta in super().stream_with_tools(request):
            yield delta


def shot(page: Any, name: str) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"cut-write-{name}-{LANG}.png"))


def main() -> None:
    host = Host()
    model = HeldModel()
    host.provider = model  # type: ignore[assignment]
    with host as (base, token), sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        operator = playwright.request.new_context(base_url=base, extra_http_headers={"x-daedalus-token": token})

        def api(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
            response = operator.fetch(path, method=method, data=body)
            assert response.ok, f"{method} {path}: {response.status} {response.text()}"
            return response.json()

        session = api("POST", "/api/sessions", {"title": word("Build script", "Скрипт сборки")})["id"]
        model.script = [
            {"tool": "Write", "cut": CUT},
            {"hold": True, "tool": "AppendFile", "args": {"path": "build.py", "content": REST}},
            {"tool": "FinalizeFile", "args": {"path": "build.py"}},
            {"text": word("The build script is written.", "Скрипт сборки записан.")},
        ]
        page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
        page.goto(f"{base}/app/agents/{session}?token={token}&lang={LANG}")
        expect(page.locator(".composer")).to_be_visible(timeout=15000)
        api("POST", f"/api/sessions/{session}/messages", {"text": "write build.py"})

        # Between the cut and the next call: the page says the step was cut off, and the part is on disk.
        assert model.held.wait(60), "the model was never asked again after the cut"
        assert host.app is not None and host.app.manager is not None
        state = host.app.manager.live_state(session)
        assert state is not None
        target = host.app.manager.work_dir(state) / "build.py"
        assert target.read_text() == HEAD, repr(target.read_text())
        # On the folded line of the live turn, without opening it, and on the step itself once opened.
        folded = page.locator(".thinking-head [data-cut]")
        expect(folded.first).to_be_visible(timeout=30000)
        expect(folded.first).to_contain_text(word("Cut off at the output limit", "Обрезано лимитом ответа"))
        page.locator(".thinking-head").last.click()
        expect(page.locator(".act[data-cut], .act .act-cut").first).to_be_visible(timeout=10000)
        told = json.dumps([m.model_dump(mode="json") for m in model.after_cut.messages], ensure_ascii=False)
        assert f"{len(HEAD.encode())} bytes, 4 lines" in told and "AppendFile" in told and "2048 tokens" in told, told[-2000:]
        shot(page, "cut")

        # The continuation appends, the file is sealed, and the file is whole.
        model.go.set()
        for _ in range(300):
            if not model.script and api("GET", f"/api/sessions/{session}")["status"] == "idle":
                break
            time.sleep(0.1)
        else:
            raise AssertionError("the run did not finish")
        assert target.read_text() == HEAD + REST, repr(target.read_text())
        # The finished turn folds its steps away; its line still says a write was cut, and the steps say what followed.
        expect(page.locator(".thinking-head [data-cut]").first).to_be_visible(timeout=15000)
        if page.locator(".act .verb", has_text=word("Finished file", "Завершил файл")).count() == 0:
            page.locator(".thinking-head").last.click()
        group = page.locator(".act.head", has_text=word("Cut off at the output limit", "Обрезано лимитом ответа"))
        if group.count():
            group.first.click()
        expect(page.locator(".act .verb", has_text=word("Finished file", "Завершил файл")).first).to_be_visible(timeout=15000)
        shot(page, "done")
        print(f"ok: a cut Write is saved, shown cut off, continued by appending and finished whole ({LANG})")
        browser.close()


if __name__ == "__main__":
    os.environ.setdefault("LANG_UI", LANG)
    main()
