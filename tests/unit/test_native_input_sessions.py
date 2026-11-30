"""Every kind of agent shows a picture to its OWN model: a quick agent, a subagent, a side question, a
session started the way a staff member is, and a session with no run in this process (after a restart).

The leader runs on a model that takes no images and each helper on one that does, so a helper that read
its leader's model (or found no model at all) would describe the picture instead of seeing it: the case
of a main model that hands the checking of rendered pages to a helper.
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from protocore.contracts.tools import ToolContext
from protocore.contracts.types import MessageRole, ToolResultBlock

from daedalus.config import Settings
from daedalus.extensions import subagents as subagents_module
from daedalus.extensions.subagents import Subagents
from daedalus.host.session_runner import SessionManager
from daedalus.host.staff_daedalus import DaedalusStaffRuntime
from daedalus.staff_runtime import StartRequest
from daedalus.stores.database import Database
from daedalus.stores.projects import FolderSpec
from daedalus.tools import vision
from tests.support.models import FALLBACK_PRESET, model_config
from tests.support.pdfs import scanned_pdf
from tests.unit.test_session_runner import ScriptedProvider


class SeeingProvider(ScriptedProvider):
    """A model whose preset has its Images switch on."""

    def accepts_images(self, model: str) -> bool:
        return True


def _png() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (200, 120), (30, 140, 90)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
async def world(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(subagents_module, "QUICK_POLL_SECONDS", 0.01)
    blind = ScriptedProvider([])
    seeing = SeeingProvider([])
    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    # The helpers' preset takes images; the leader's (the default) does not.
    manager.providers.rungs_for = lambda config, preset_id=None: (  # type: ignore[method-assign]
        [(seeing, "seeing-model")] if preset_id == FALLBACK_PRESET else [(blind, "scripted-model")])
    manager.quick_models = lambda metadata, session_id=None: [FALLBACK_PRESET]  # type: ignore[method-assign]
    app = SimpleNamespace(settings=settings, config=manager.config, db=db, manager=manager, front=None, extensions={})
    subs = Subagents(app)  # type: ignore[arg-type]
    app.extensions["subagents"] = subs
    manager.service_hooks["subagents"] = subs.service
    try:
        yield SimpleNamespace(manager=manager, subs=subs, blind=blind, seeing=seeing)
    finally:
        await manager.close()


async def _leader(world: Any) -> tuple[str, Path]:
    leader = await world.manager.create_session("lead")
    picture = Path(leader.services.workspace_dir) / "page-01.png"
    picture.write_bytes(_png())
    return leader.session.id, picture


async def _finished(manager: SessionManager, session_id: str, start: Any) -> None:
    done = asyncio.Event()

    async def on_finished(sid: str, run_id: str, status: str) -> None:
        if sid == session_id:
            done.set()

    manager.on_finished(on_finished)
    await start()
    await asyncio.wait_for(done.wait(), timeout=30)


def _shown(provider: ScriptedProvider) -> list[ToolResultBlock]:
    """The ImageView results the provider received, in the request after the call."""
    return [b for request in provider.requests for m in request.messages if m.role is MessageRole.tool
            for b in m.content_blocks if isinstance(b, ToolResultBlock) and "the picture follows" in b.content]


async def test_a_quick_agent_on_a_seeing_model_sees_though_its_leader_does_not(world: Any) -> None:
    lid, picture = await _leader(world)
    world.blind.script = [{"tool": "QuickAgent", "args": {"task": "check the page"}}, {"text": "checked"}]
    world.seeing.script = [{"tool": "ImageView", "args": {"path": str(picture)}}, {"text": "the page is fine"}]
    await _finished(world.manager, lid, lambda: world.manager.submit(lid, "check page 1"))
    shown = _shown(world.seeing)
    assert len(shown) == 1 and len(shown[0].images) == 1, [r.messages[-1] for r in world.seeing.requests]


async def test_a_subagent_on_a_seeing_model_sees(world: Any) -> None:
    lid, picture = await _leader(world)
    world.seeing.script = [{"tool": "ImageView", "args": {"path": str(picture)}}, {"text": "the page is fine"}]
    child = (await world.subs.spawn(leader_id=lid, task="check the page", model=FALLBACK_PRESET))["session_id"]
    for _ in range(300):
        state = await world.manager.get_state(child)
        if not world.seeing.script and state is not None and not state.running:
            break
        await asyncio.sleep(0.05)
    shown = _shown(world.seeing)
    assert len(shown) == 1 and len(shown[0].images) == 1


async def test_a_session_started_as_staff_is_started_sees_with_its_own_model(world: Any) -> None:
    """The staff adapter creates a session and submits its first message (``host.staff_daedalus``), so
    its run builds its own engine from its own model like any session."""
    state = await world.manager.create_session("staff member")
    await world.manager.set_model(state.session.id, preset=FALLBACK_PRESET)
    picture = Path(state.services.workspace_dir) / "page-01.png"
    picture.write_bytes(_png())
    world.seeing.script = [{"tool": "ImageView", "args": {"path": "page-01.png"}}, {"text": "fine"}]
    await _finished(world.manager, state.session.id, lambda: world.manager.submit(state.session.id, "look", origin="staff"))
    assert len(_shown(world.seeing)) == 1


async def test_the_staff_adapter_itself_starts_a_member_that_sees_with_its_own_model(world: Any, tmp_path: Path) -> None:
    """The test above starts a session the way the adapter does; this one goes through the adapter
    (``DaedalusStaffRuntime.start``) with a real project, folder and member, the model named for the member,
    and a picture and a PDF page in the folder. The member's ImageView and DocView answer with pictures,
    read by its own model, though the installation's default model takes none."""

    manager = world.manager
    folder = tmp_path / "bakery"
    folder.mkdir()
    (folder / "page-01.png").write_bytes(_png())
    (folder / "scan.pdf").write_bytes(scanned_pdf(2))
    project = await manager.projects.create("Bakery", [FolderSpec(str(folder))])
    member = await manager.staff.hire(project.id, name="Ada", model=FALLBACK_PRESET, isolation="shared")
    world.seeing.script = [
        {"tool": "ImageView", "args": {"path": "page-01.png"}},
        {"tool": "DocView", "args": {"path": "scan.pdf", "pages": "1", "mode": "native"}},
        {"text": "both look right"},
    ]
    request = StartRequest(
        staff=member, project=project, folder=project.folders[0], cwd=folder, worktree=None, task=None,
        first_message="check the page and the scan", brief_text="You check pages.", staff_session_id="st-1",
        env=manager.projects.local_env, model=FALLBACK_PRESET, effort="", agent="", permission_level="all",
        permission_mode="", team_url="", team_token="",
    )
    started: dict[str, Any] = {}

    async def start() -> None:
        started["value"] = await DaedalusStaffRuntime(manager).start(request)

    done = asyncio.Event()

    async def on_finished(sid: str, run_id: str, status: str) -> None:
        if sid == started.get("value", SimpleNamespace(session_id="")).session_id:
            done.set()

    manager.on_finished(on_finished)
    await start()
    await asyncio.wait_for(done.wait(), timeout=60)
    results = [b for r in world.seeing.requests for m in r.messages if m.role is MessageRole.tool
               for b in m.content_blocks if isinstance(b, ToolResultBlock)]
    pictures = {b.tool_call_id: len(b.images) for b in results}
    assert len(pictures) == 2 and all(count >= 1 for count in pictures.values()), [b.content[:200] for b in results]
    assert not world.blind.requests, "the member never ran on the default model"


async def test_a_session_without_a_run_in_this_process_reads_the_model_it_would_run_on(world: Any) -> None:
    """After a restart a session's state is loaded without a run, so no first rung was recorded; the
    tool asks which model the session would run on, rather than describing every picture."""
    state = await world.manager.create_session("restarted")
    (Path(state.services.workspace_dir) / "page-01.png").write_bytes(_png())
    assert state.computer_sight is None
    context = ToolContext(session_id=state.session.id, tenant_id="t", run_id="r", metadata={"tool_call_id": "c1"})
    await world.manager.set_model(state.session.id, preset=FALLBACK_PRESET)
    seen = await vision.image_view().invoke(context, {"path": "page-01.png"})
    assert len(seen.images) == 1, seen.content
    await world.manager.set_model(state.session.id, clear=True)
    described = await vision.session_sees(world.manager, state.session.id)
    assert described == (False, "the session's model scripted-model is not marked as taking images")



async def test_a_side_question_runs_on_its_chats_model_and_is_offered_no_picture_tools(world: Any) -> None:
    """A side question runs on its chat's model (``prompt_coach.inherit_model``) and may only Read, Find
    and Search (``BTW_TOOLS``): it opens no picture itself; the pictures of the history it was lent ride
    as they did in the chat."""
    from daedalus.host import btw

    lid, _picture = await _leader(world)
    await world.manager.set_model(lid, preset=FALLBACK_PRESET)
    state = await world.manager.get_state(lid)
    if state is None or state.project is None:
        pytest.skip("a session here has no project, and a side question needs one")
    world.seeing.script = [{"text": "it is green"}]
    opened: dict[str, Any] = {}

    async def start() -> None:
        opened.update(await btw.open_btw(world.manager, lid, "what colour is page 1?"))

    done = asyncio.Event()

    async def on_finished(sid: str, run_id: str, status: str) -> None:
        if sid == opened.get("session_id"):
            done.set()

    world.manager.on_finished(on_finished)
    await start()
    await asyncio.wait_for(done.wait(), timeout=30)
    request = world.seeing.requests[-1]
    offered = {tool.name for tool in request.tools or ()}
    assert "ImageView" not in offered and "DocView" not in offered and "Read" in offered
