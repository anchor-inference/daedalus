"""Long recordings and meeting notes: the words in pieces with their progress, tidied when asked, a note by a
model with the transcript folded away, the job on the disk so a reload or a restart finds it, and the note
saved into the conversation's Notes."""

from __future__ import annotations

import asyncio
import io
import json
import math
import struct
import wave
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from protocore.contracts.types import Message, MessageRole, TextBlock

from daedalus.config import AsrConfig, Settings
from daedalus.extensions import meetings
from daedalus.extensions.api import build_app
from daedalus.host.session_runner import SessionManager
from daedalus.speech import tidy
from daedalus.speech.service import SpeechError, Transcriber
from daedalus.stores.calendar import CalendarStore
from daedalus.stores.database import Database
from daedalus.stores.notes import scopes_for_session, store_for
from daedalus.transport.telegram.front import TelegramFront
from tests.support.models import DEFAULT_PRESET, model_config

NOTES = {
    "title": "Release sync", "summary": "We agreed to ship on Friday.", "decisions": ["Ship on Friday"],
    "actions": [{"task": "Write the changelog", "owner": "Anna", "due": "Thursday"}, "Run the full suite"],
    "questions": ["Who tells the users?"],
}


def recording(seconds: float, rate: int = 16000) -> bytes:
    """A mono 16-bit WAV of a quiet tone, so the cutter finds no pause and overlaps its pieces."""
    frames = b"".join(struct.pack("<h", int(800 * math.sin(i / 7))) for i in range(int(seconds * rate)))
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(frames)
    return out.getvalue()


class NotesProvider:
    endpoint = SimpleNamespace(id="local")

    def __init__(self) -> None:
        self.requests: list[Any] = []

    async def complete_text(self, request: Any) -> Any:
        self.requests.append(request)
        return SimpleNamespace(message=Message(role=MessageRole.assistant, content_blocks=[TextBlock(text="Here they are:\n" + json.dumps(NOTES))]))


def test_the_notes_are_read_from_the_models_answer_and_written_as_one_markdown_note() -> None:
    notes = meetings.parse_notes("```json\n" + json.dumps(NOTES) + "\n```")
    assert notes["title"] == "Release sync"
    assert notes["actions"] == [{"task": "Write the changelog", "owner": "Anna", "due": "Thursday"}, {"task": "Run the full suite", "owner": "", "due": ""}]
    assert notes["questions"] == ["Who tells the users?"]
    assert meetings.parse_notes('{"summary": "only this", "decisions": "not a list"}')["decisions"] == []
    with pytest.raises(ValueError):
        meetings.parse_notes("no notes today")
    text = meetings.notes_markdown(notes, "we said many things", day="2026-12-08", seconds=2400)
    assert text.startswith("# Release sync\n\n_2026-12-08 · 40 min_")
    assert "## Decisions\n\n- Ship on Friday" in text
    assert "- [ ] Write the changelog — Anna · Thursday" in text and "- [ ] Run the full suite\n" in text, "action items are a checklist"
    assert "## Open questions\n\n- Who tells the users?" in text
    assert text.index("## Summary") < text.index("<details>") and text.rstrip().endswith("</details>"), "the transcript is folded away at the end"
    assert "<summary>Transcript</summary>\n\nwe said many things" in text
    # The note's own words follow the transcript's language, and an empty section is left out.
    russian = meetings.notes_markdown({"title": "", "summary": "Договорились.", "decisions": [], "actions": [], "questions": []},
                                      "мы договорились выпустить релиз", language=meetings.language_of("мы договорились выпустить релиз"))
    assert russian.startswith("# Заметки о встрече") and "## Кратко" in russian and "<summary>Расшифровка</summary>" in russian
    assert "## Решения" not in russian and meetings.language_of("we agreed") == "en"


def test_a_transcript_past_a_notes_ceiling_keeps_its_start_and_end() -> None:
    long = "start " + "word " * 60_000 + " end"
    text = meetings.notes_markdown({"title": "Long"}, long)
    assert len(text) < meetings.BODY_MAX and "start" in text and text.rstrip().endswith("end\n\n</details>".rstrip()), text[-60:]


async def test_the_action_items_become_one_entry_with_a_checklist(db: Database) -> None:
    body = meetings.calendar_body(meetings.parse_notes(json.dumps(NOTES)), date(2026, 10, 20))
    event = await CalendarStore(db, lambda: "").create(body)
    assert event["all_day"] and event["title"] == "Action items: Release sync"
    checklist = next(block for block in event["blocks"] if block["kind"] == "checklist")
    assert [item["text"] for item in checklist["items"]] == ["Write the changelog — Anna · Thursday", "Run the full suite"]


async def _service(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch, *, chunk: int = 60, cleanup: bool = False) -> tuple[meetings.MeetingService, SessionManager, list[Path], NotesProvider]:
    config = model_config(asr=AsrConfig(url="http://127.0.0.1:9", chunk_seconds=chunk, cleanup=cleanup, cleanup_preset=DEFAULT_PRESET))
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    heard: list[Path] = []

    async def transcribe(speech: Any, config: Any, manager: Any, path: Path) -> str:
        heard.append(path)
        assert path.exists()
        await asyncio.sleep(0)
        return f"part {len(heard)} said something"

    monkeypatch.setattr(meetings, "transcribe_recording", transcribe)
    provider = NotesProvider()
    manager.resolve_model = lambda overrides: ([(provider, "notes-model")], None)  # type: ignore[method-assign]
    app = SimpleNamespace(manager=manager, config=config, speech=SimpleNamespace(active=lambda: None, installed=lambda _: None), db=db, extensions={})
    return meetings.MeetingService(app), manager, heard, provider


async def _settled(job: meetings.MeetingJob) -> meetings.MeetingJob:
    for _ in range(500):
        if job.status not in meetings.UNDER_WAY:
            return job
        await asyncio.sleep(0.01)
    raise AssertionError(f"the job is still {job.status}")


async def test_a_long_recording_is_heard_in_pieces_and_its_note_written_when_asked(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, heard, provider = await _service(settings, db, monkeypatch, chunk=60)
    try:
        state = await manager.create_session("s")
        audio = state.workspace / "inbox" / meetings.FOLDER / "abc.wav"
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(recording(150))
        job = await _settled(service.start(state.session.id, audio, name="standup.wav", keep=False, notes=False))
        assert job.status == "heard", job.error
        assert job.total == 3 and job.done == 3 and len(heard) == 3 and round(job.seconds) == 150
        assert "part 3 said something" in job.words and not provider.requests, "no notes were asked for, so no model was called"
        assert not audio.exists() and not any(path.exists() for path in heard), "the audio goes once its words are in"
        saved = json.loads((audio.parent / f"{job.id}.json").read_text(encoding="utf-8"))
        assert saved["status"] == "heard" and saved["transcript"] == job.transcript, "the job is on the disk, words and all"

        await _settled(service.write(job))
        assert job.status == "done" and job.notes["title"] == "Release sync"
        assert "# Release sync" in job.markdown and "part 1 said something" in job.markdown.split("<details>")[1]
        request = provider.requests[0]
        assert request.observability.call_purpose == meetings.PURPOSE and request.observability.call_category == "assist"
        assert "part 3 said something" in request.messages[1].content_blocks[0].text and "JSON" in request.messages[0].content_blocks[0].text
        assert request.extra.get("thinking_off") is True, "an empty effort does not think"
    finally:
        await manager.close()


async def test_with_cleanup_on_the_words_are_tidied_and_the_note_carries_the_tidy_ones(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, _, _ = await _service(settings, db, monkeypatch, cleanup=True)
    tidied: list[str] = []

    async def tidy_it(manager: Any, text: str, **kw: Any) -> tidy.Tidied:
        tidied.append(text)
        if kw.get("progress"):
            kw["progress"](1, 1)
        return tidy.Tidied("Part one said something tidy.", "Flash")

    monkeypatch.setattr(tidy, "tidy", tidy_it)
    try:
        state = await manager.create_session("s")
        audio = state.workspace / "inbox" / "note.wav"
        audio.write_bytes(recording(5))
        job = await _settled(service.start(state.session.id, audio, name="note.wav", keep=False, notes=True))
        assert job.status == "done", job.error
        assert tidied == ["part 1 said something"] and job.transcript == "part 1 said something"
        assert (job.tidied, job.tidied_by, job.words) == ("Part one said something tidy.", "Flash", "Part one said something tidy.")
        assert "Part one said something tidy." in job.markdown
    finally:
        await manager.close()


async def test_the_notes_go_to_the_model_chosen_for_them_with_its_effort(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, _, provider = await _service(settings, db, monkeypatch)
    service.app.config.assist.meeting_preset = DEFAULT_PRESET
    service.app.config.assist.meeting_effort = "medium"
    asked: list[dict[str, Any]] = []

    async def small_model(prompt: str, preset: str, **kw: Any) -> str:
        asked.append({"preset": preset, **kw})
        return json.dumps(NOTES)

    manager.small_model = small_model  # type: ignore[method-assign]
    try:
        notes = await service.write_notes("s", "we talked")
        assert notes["title"] == "Release sync" and not provider.requests
        assert asked[0]["preset"] == DEFAULT_PRESET and asked[0]["effort"] == "medium" and asked[0]["purpose"] == meetings.PURPOSE
    finally:
        await manager.close()


async def test_a_recording_asked_to_be_kept_stays_in_the_inbox(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, _, _ = await _service(settings, db, monkeypatch)
    try:
        state = await manager.create_session("s")
        audio = state.workspace / "inbox" / "note.wav"
        audio.write_bytes(recording(5))
        job = await _settled(service.start(state.session.id, audio, name="note.wav", keep=True))
        assert job.status == "done" and job.kept.startswith("inbox/meeting-") and (state.workspace / job.kept).exists()
    finally:
        await manager.close()


async def test_a_failure_is_the_jobs_and_the_audio_still_goes(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, _, _ = await _service(settings, db, monkeypatch)
    try:
        async def refuse(*_: Any) -> str:
            raise RuntimeError("the endpoint said no")

        monkeypatch.setattr(meetings, "transcribe_recording", refuse)
        state = await manager.create_session("s")
        audio = state.workspace / "inbox" / "note.wav"
        audio.write_bytes(recording(5))
        reported: list[str] = []

        async def on_done(job: meetings.MeetingJob) -> None:
            reported.append(job.status)

        job = await _settled(service.start(state.session.id, audio, name="note.wav", keep=False, on_done=on_done))
        assert job.status == "failed" and "the endpoint said no" in job.error and not audio.exists()
        await asyncio.sleep(0.01)
        assert reported == ["failed"]
        service.app.config.assist.meeting_max_seconds = 60
        long = state.workspace / "inbox" / "long.wav"
        long.write_bytes(recording(90))
        failed = await _settled(service.start(state.session.id, long, name="long.wav", keep=False))
        assert failed.status == "failed" and "assist.meeting_max_seconds" in failed.error
    finally:
        await manager.close()


async def test_a_recording_this_host_cannot_decode_is_refused_plainly_when_only_a_local_model_could_hear_it(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """What every composer meeting used to end in: the browser's WebM, a host without ffmpeg, a local model."""
    service, manager, _, _ = await _service(settings, db, monkeypatch)

    async def cannot(path: Path) -> tuple[bytes, int]:
        raise SpeechError("this recording is not a plain WAV and nothing here can decode it")

    monkeypatch.setattr(meetings, "decode_file", cannot)
    monkeypatch.setattr(meetings, "note_transcribers", lambda speech, config: [Transcriber("local", "gigaam-ru")])
    try:
        state = await manager.create_session("s")
        audio = state.workspace / "inbox" / "recording.webm"
        audio.write_bytes(b"\x1aE\xdf\xa3 not really webm")
        job = await _settled(service.start(state.session.id, audio, name="recording.webm", keep=False))
        assert job.status == "failed" and "nothing here can decode it" in job.error and ".webm" in job.error
        assert job.total == 0, "nothing was sent to the model to fail a second time"
    finally:
        await manager.close()


async def test_a_job_outlives_the_process_that_ran_it(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, _, _ = await _service(settings, db, monkeypatch)
    try:
        state = await manager.create_session("s")
        sid = state.session.id
        audio = state.workspace / "inbox" / "note.wav"
        audio.write_bytes(recording(5))
        job = await _settled(service.start(sid, audio, name="note.wav", keep=False, notes=False))
        # Another process: nothing in memory, the file on the disk.
        fresh = meetings.MeetingService(service.app)
        again = await fresh.get(job.id, sid)
        assert again.status == "heard" and again.transcript == job.transcript
        with pytest.raises(KeyError):
            await fresh.get(job.id, "another-session")
        with pytest.raises(KeyError):
            await fresh.get("../../../etc", sid)
        # One a restart cut off: with its words it can still have its notes; without, it is failed.
        folder = state.workspace / "inbox" / meetings.FOLDER
        cut = meetings.MeetingJob(id="0123456789ab", session_id=sid, name="x", status="writing", transcript="words")
        (folder / "0123456789ab.json").write_text(json.dumps(cut.view()), encoding="utf-8")
        early = meetings.MeetingJob(id="ba9876543210", session_id=sid, name="y", status="transcribing")
        (folder / "ba9876543210.json").write_text(json.dumps(early.view()), encoding="utf-8")
        restarted = meetings.MeetingService(service.app)
        resumed = await restarted.get("0123456789ab", sid)
        assert resumed.status == "heard" and "ask for them again" in resumed.error
        lost = await restarted.get("ba9876543210", sid)
        assert lost.status == "failed" and "send it again" in lost.error
    finally:
        await manager.close()


async def test_a_cancelled_job_stops_and_leaves_nothing_behind(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, _, _ = await _service(settings, db, monkeypatch)
    gate = asyncio.Event()

    async def slow(*_: Any) -> str:
        await gate.wait()
        return "never"

    monkeypatch.setattr(meetings, "transcribe_recording", slow)
    try:
        state = await manager.create_session("s")
        folder = state.workspace / "inbox" / meetings.FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        audio = folder / "upload-abc.wav"
        audio.write_bytes(recording(5))
        job = service.start(state.session.id, audio, name="note.wav", keep=False)
        for _ in range(100):
            if job.status == "transcribing" and (folder / f"{job.id}.json").exists():
                break
            await asyncio.sleep(0.01)
        await service.cancel(job)
        assert list(folder.iterdir()) == [], "neither the recording, its pieces nor the job remain"
        with pytest.raises(KeyError):
            await service.get(job.id, state.session.id)
    finally:
        await manager.close()


async def test_the_routes_follow_a_recording_to_a_note_in_the_chats_notes(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    service, manager, _, _ = await _service(settings, db, monkeypatch)
    try:
        state = await manager.create_session("s")
        sid = state.session.id
        app = SimpleNamespace(settings=settings, config=service.app.config, db=db, manager=manager, front=None, extensions={"meetings": service}, guard=None, speech=service.app.speech)
        service.app = app
        service.available = lambda: True  # type: ignore[method-assign]
        api = build_app(app, "tok")  # type: ignore[arg-type]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test", headers={"X-Daedalus-Token": "tok"}) as client:
            started = await client.post(f"/api/sessions/{sid}/meeting", files={"audio": ("call.wav", recording(5), "audio/wav")}, data={"notes": "false"})
            assert started.status_code == 200, started.text
            job_id = started.json()["id"]
            await _settled(await service.get(job_id, sid))
            view = (await client.get(f"/api/sessions/{sid}/meeting/{job_id}")).json()
            assert view["status"] == "heard" and view["transcript"] == "part 1 said something" and view["markdown"] == ""
            assert (await client.get(f"/api/sessions/other/meeting/{job_id}")).status_code == 404
            assert (await client.post(f"/api/sessions/{sid}/meeting/{job_id}/calendar", json={"day": "2026-10-20"})).status_code == 409, "no notes yet"

            writing = await client.post(f"/api/sessions/{sid}/meeting/{job_id}/notes")
            assert writing.status_code == 200 and writing.json()["status"] == "writing"
            await _settled(await service.get(job_id, sid))
            done = (await client.get(f"/api/sessions/{sid}/meeting/{job_id}")).json()
            assert done["status"] == "done" and done["markdown"].startswith("# Release sync")

            edited = done["markdown"].replace("We agreed", "We all agreed")
            saved = await client.post(f"/api/sessions/{sid}/meeting/{job_id}/note", json={"title": "Release sync, Monday", "body": edited})
            assert saved.status_code == 200, saved.text
            chat, _, _ = await scopes_for_session(db, sid)
            [note] = await store_for(manager).notes(chat)
            assert note["title"] == "Release sync, Monday" and "We all agreed" in note["body"] and note["id"] == saved.json()["id"]
            assert (await client.get(f"/api/sessions/{sid}/meeting/{job_id}")).json()["note_id"] == note["id"]

            assert (await client.post(f"/api/sessions/{sid}/meeting/{job_id}/calendar", json={"day": "20 Oct"})).status_code == 400
            added = (await client.post(f"/api/sessions/{sid}/meeting/{job_id}/calendar", json={"day": "2026-10-20"})).json()
            event = await CalendarStore(db, lambda: "").get(added["event_id"])
            assert event is not None and event["all_day"] and event["start_at"].startswith("2026-10-20")

            assert (await client.delete(f"/api/sessions/{sid}/meeting/{job_id}")).json() == {"cancelled": job_id}
            assert (await client.get(f"/api/sessions/{sid}/meeting/{job_id}")).status_code == 404
    finally:
        await manager.close()


def test_telegram_offers_notes_for_audio_files_and_long_voice_notes() -> None:
    front = SimpleNamespace(config=SimpleNamespace(asr=AsrConfig(max_seconds=600)))
    audio = SimpleNamespace(audio=SimpleNamespace(mime_type="audio/mpeg", duration=3600), document=None, voice=None)
    document = SimpleNamespace(audio=None, document=SimpleNamespace(mime_type="audio/x-m4a"), voice=None)
    short = SimpleNamespace(audio=None, document=None, voice=SimpleNamespace(duration=40))
    long = SimpleNamespace(audio=None, document=None, voice=SimpleNamespace(duration=1800))
    pdf = SimpleNamespace(audio=None, document=SimpleNamespace(mime_type="application/pdf"), voice=None)
    offered = [TelegramFront._meeting_audio(front, message) for message in (audio, document, short, long, pdf)]  # type: ignore[arg-type]
    assert offered == [True, True, False, True, False]
