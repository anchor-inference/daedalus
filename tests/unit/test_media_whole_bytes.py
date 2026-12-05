"""An attached file is stored whole or refused, and one stored short says so instead of playing 0:00.

On native Windows the attach step read through a text-mode descriptor: the read stopped at the first
Ctrl-Z byte and folded CRLF, while the row kept the size ``fstat`` gave. A WAV was stored as 1294 of
its 403244 bytes and a zip as 26, and the app served those with a correct type and a working range.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import httpx
import pytest
from protocore.contracts.types import Message, MessageRole, TextBlock

from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions.api import build_app
from daedalus.host.session_runner import SessionManager
from daedalus.host.transcript_view import message_view
from daedalus.stores.blobs import FileBlobStore
from daedalus.stores.database import Database, _damaged_media
from daedalus.stores.media import MEDIA_TENANT, MediaStore

# The bytes a text-mode read mangles: CRLF pairs, a lone CR, and Ctrl-Z early, as in a zip's header
# (0x1A at offset 26 for a 26-character first name) and a PNG's (its seventh byte).
AWKWARD = b"PK\x03\x04" + b"\x00" * 22 + b"\x1a\x00" + b"line one\r\nline two\r\n\rlone\n" + bytes(range(256)) * 8 + b"\x1a\r\n\x1a"


def test_a_file_with_ctrl_z_and_crlf_is_stored_byte_for_byte(db: Database, tmp_path) -> None:
    """The behaviour itself. Linux has no text mode, so this passes here either way; it is the test the
    native Windows job runs, where the old open stored the first 26 bytes."""
    media = MediaStore(db, FileBlobStore(tmp_path / "blobs"))
    source = tmp_path / "bundle.bin"
    source.write_bytes(AWKWARD)
    admitted = media._admit(source, "", "", "file")
    assert admitted["byte_size"] == len(AWKWARD)
    assert media.blobs.path_of(MEDIA_TENANT, admitted["blob_ref"]).read_bytes() == AWKWARD


def test_a_short_read_is_refused_rather_than_stored_under_the_full_size(db: Database, tmp_path, monkeypatch) -> None:
    media = MediaStore(db, FileBlobStore(tmp_path / "blobs"))
    source = tmp_path / "bundle.bin"
    source.write_bytes(AWKWARD)
    real = os.read
    descriptors: set[int] = set()
    import daedalus.stores.media as module

    opened = module.open_file

    def remember(*args, **kwargs):  # type: ignore[no-untyped-def]
        fd = opened(*args, **kwargs)
        descriptors.add(fd)
        return fd

    def text_mode(fd: int, size: int) -> bytes:
        # What the C runtime's text mode does to a read: end of file at Ctrl-Z, CRLF folded to LF.
        data = real(fd, size)
        if fd not in descriptors:
            return data
        cut = data.split(b"\x1a", 1)
        if len(cut) > 1:
            os.lseek(fd, 0, os.SEEK_END)
        return cut[0].replace(b"\r\n", b"\n")

    monkeypatch.setattr(module, "open_file", remember)
    monkeypatch.setattr(os, "read", text_mode)
    with pytest.raises(ValueError, match="could not be read whole: 26 of its"):
        media._admit(source, "", "", "file")
    monkeypatch.undo()
    # Nothing is left behind: no blob, no half-written temporary.
    tenant = tmp_path / "blobs" / MEDIA_TENANT
    assert not tenant.exists() or not any(tenant.iterdir())


async def test_a_damaged_item_is_refused_marked_and_drawn_as_damaged(settings: Settings, db: Database, tmp_path) -> None:
    manager = SessionManager(settings, RuntimeConfig(), db=db)
    await manager.start()
    try:
        state = await manager.create_session("damaged media")
        source = tmp_path / "bundle.zip"
        source.write_bytes(AWKWARD)
        staged = await manager.media.stage(state.session.id, "run-1", [{"path": str(source), "alt": "", "caption": ""}], layout="single")
        answer = Message(role=MessageRole.assistant, content_blocks=[TextBlock(text=staged["markdown"])], metadata={"daedalus.run_id": "run-1"})
        await manager.sessions.append_transcript(state.session.id, [answer])
        item = message_view((await manager.sessions.list_transcript(state.session.id))[0])["media"][0]["items"][0]
        assert "damaged" not in item
        row = await manager.media.item(state.session.id, staged["id"], item["id"])
        assert row is not None
        blob = manager.blobs.path_of(MEDIA_TENANT, str(row["blob_ref"]))
        # The blob as the Windows install stored it: its first 26 bytes, under the row's full size.
        blob.write_bytes(AWKWARD[:26])

        application = SimpleNamespace(settings=settings, config=RuntimeConfig(), db=db, manager=manager, front=None, extensions={})
        app = build_app(application, "media-token")  # type: ignore[arg-type]
        base = f"/api/sessions/{state.session.id}/media/{staged['id']}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:  # type: ignore[arg-type]
            content = await client.get(f"{base}/{item['id']}/content", headers={"X-Daedalus-Token": "media-token"})
            assert content.status_code == 410 and "damaged" in content.json()["detail"]
            saved = await client.get(f"{base}/download", params={"path": f"{item['id']}/bundle.zip", "token": "media-token"})
            assert saved.status_code == 410

        for _ in range(2):  # the migration's step, run twice: the same marks
            async with db.transaction() as conn:
                await _damaged_media(db).step(conn)
        marked = await db.fetchone("SELECT damaged FROM media_items WHERE id = ?", (item["id"],))
        assert marked is not None and marked["damaged"] == 1
        stored = await db.fetchone("SELECT message, view FROM transcript WHERE session_id = ?", (state.session.id,))
        assert stored is not None and stored["view"] is None
        assert json.loads(stored["message"])["metadata"]["daedalus.media"][0]["items"][0]["damaged"] is True
        views = await manager.sessions.list_transcript_views(state.session.id)
        assert views[0]["media"][0]["items"][0]["damaged"] is True
        # A fork takes the mark with it: its views are built again from the rows.
        forked = await manager.media.clone_references(state.session.id, state.session.id, (await manager.sessions.list_transcript(state.session.id))[0])
        new_id = next(iter(forked.text.split("daedalus-media:")[1:]))[:36]
        async with db.transaction() as conn:
            from daedalus.stores.media import presentation_views

            assert (await presentation_views(conn, state.session.id, [new_id]))[0]["items"][0]["damaged"] is True
    finally:
        await manager.close()
