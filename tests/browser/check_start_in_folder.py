"""A session started in a folder of the machine from the start screen, on a real host.

A whole host runs in a thread (a native installation: the process is on the machine, so a folder of
the machine is browsed and kept without the terminal daemon) with a scripted model. The operator
opens the start screen's project picker, takes "New project…", chooses an existing folder by typing
its path, creates the project and sends a message. The check reads the host: one project with that
folder, and the session made in it. Then it asks for the same folder again, and the dialog offers the
project that has it, starting the chat there without making a second.

A Docker installation reaches the machine's folders through the terminal daemon, which this harness
does not run; the dialog sends the same request there with the folder's side named ``host``, which
tests/browser/check_nav_projects.py proves against the stub.

    CHROMIUM=... .venv/bin/python tests/browser/check_start_in_folder.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_native_input import Host  # noqa: E402

CHROMIUM = os.environ.get("CHROMIUM") or None


def main() -> None:
    host = Host()
    with host as (base, token), sync_playwright() as playwright:
        headers = {"x-daedalus-token": token}
        folder = Path(host.scratch.name) / "machine" / "thesis"
        folder.mkdir(parents=True)
        (folder / "notes.md").write_text("a folder the operator already has\n")
        host.provider.script = [{"text": "Working in the thesis folder."}]

        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
        page.goto(f"{base}/app/agents?token={token}&lang=en")
        chip = page.locator(".composer-project")
        chip.click(timeout=30000)
        page.locator(".project-menu [data-action='new-project']").click()
        sheet = page.locator(".sheet.np-sheet")
        page.locator("#project-name").fill("Thesis")
        sheet.locator(".np-card[data-place='existing']").click()
        sheet.locator(".fb-crumb-edit").click()
        sheet.locator("input.fb-crumbs").fill(str(folder))
        sheet.locator("input.fb-crumbs").press("Enter")
        expect(sheet.locator(f".fb-foot[data-chosen='{folder}']")).to_be_visible(timeout=15000)
        sheet.get_by_role("button", name="Create project").click()
        expect(sheet).to_have_count(0, timeout=15000)

        projects = [p for p in httpx.get(f"{base}/api/projects", headers=headers, timeout=10).json() if any(f["path"] == str(folder) for f in p["folders"])]
        assert len(projects) == 1, projects
        project = projects[0]
        expect(chip).to_have_attribute("data-project", project["id"], timeout=15000)
        print(f"start screen: the project made in {folder.name} is the one the chat starts in")

        field = page.locator(".start .composer-field")
        field.fill("Read notes.md")
        field.press("Enter")
        page.wait_for_url("**/app/agents/*", timeout=30000)
        session_id = page.url.split("/app/agents/", 1)[1].split("?", 1)[0].split("/", 1)[0]
        for _ in range(300):
            detail = httpx.get(f"{base}/api/sessions/{session_id}", headers=headers, timeout=10).json()
            if detail.get("status") == "idle" and not host.provider.script:
                break
            time.sleep(0.1)
        assert (detail.get("project") or {}).get("id") == project["id"], detail.get("project")
        assert detail.get("workspace") == str(folder), detail.get("workspace")
        print(f"session {session_id}: made in the project, working in {folder.name} itself")

        # The same folder again: the dialog offers the project that has it, and makes no second one.
        page.goto(f"{base}/app/agents?token={token}&lang=en")
        chip = page.locator(".composer-project")
        chip.click(timeout=30000)
        page.locator(".project-menu [data-action='new-project']").click()
        page.locator("#project-name").fill("Thesis again")
        sheet.locator(".np-card[data-place='existing']").click()
        sheet.locator(".fb-crumb-edit").click()
        sheet.locator("input.fb-crumbs").fill(str(folder))
        sheet.locator("input.fb-crumbs").press("Enter")
        sheet.get_by_role("button", name="Start the chat in that project").click(timeout=15000)
        expect(sheet).to_have_count(0)
        expect(chip).to_have_attribute("data-project", project["id"], timeout=15000)
        again = [p for p in httpx.get(f"{base}/api/projects", headers=headers, timeout=10).json() if any(f["path"] == str(folder) for f in p["folders"])]
        assert len(again) == 1, again
        if os.environ.get("SHOTS"):
            Path(os.environ["SHOTS"]).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(os.environ["SHOTS"]) / "start-in-folder.png"))
        print("the same folder again: the chat starts in the project that has it, and no second project is made")
        browser.close()


if __name__ == "__main__":
    main()
