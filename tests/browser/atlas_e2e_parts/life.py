"""The background life on a real host: an import of sixty saved messages over three weeks of October filed in
at most six compile calls into day episodes, rolled up into three week episodes and one month episode with
exact quotes, at most fifteen pages; the import's digest in the journal; "think now" twice, the second making
no model call at all; the life's cap below its spend giving ``capped`` with no call; a settle merge undone
from the journal, both pages back.

The model is the run's scripted provider; this part wraps its answer for the calls batch filing and the
background jobs make (``tests/support/atlas_life_fake.py``), and books them in Usage as the provider would.
That proves the mechanics on the real host; no real model judges a real batch here.

    CHROMIUM=... .venv/bin/python tests/browser/atlas_e2e_parts/life.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from protocore.contracts.llm import LLMResponse, LLMResponseUsage  # noqa: E402
from protocore.contracts.types import Message, MessageRole, StopReason, TextBlock  # noqa: E402

from tests.support.atlas_life_fake import ScriptedAsk  # noqa: E402

DAYS = [date(2026, 10, 6), date(2026, 10, 8), date(2026, 10, 13), date(2026, 10, 15), date(2026, 10, 20), date(2026, 10, 22)]
LIFE_PURPOSES = ("atlas.life.episode", "atlas.life.rollup", "atlas.life.settle", "atlas.life.map", "atlas.life.profile", "atlas.life.vocab")
"""The background calls this part answers; any other goes to the run's provider as it is."""
COST = (2000 * 0.1 + 500 * 0.1) / 1_000_000
"""What the run's fake endpoint charges a call: its table's $0.10 per million each way."""


def messages() -> list[tuple[datetime, str]]:
    out = []
    for index, day in enumerate(DAYS):
        for n in range(10):
            when = datetime(day.year, day.month, day.day, 8 + n, 30, tzinfo=UTC)
            if n == 2:
                text = f"Созвон с Макс Петров про ремонт кухни, день {index + 1}: выбрали плитку и сроки"
            elif n == 6:
                text = f"https://example.org/sourdough-{index}-{n} a long read about starters, keep for the weekend"
            else:
                text = f"Мысль {index}-{n}: проверить счётчик воды и купить лампу в коридор до пятницы"
            out.append((when, text))
    return out


class Wrapped:
    """The run's provider with the background life's answers in front of it; every call counted by purpose."""

    def __init__(self, host: Any) -> None:
        self.host = host
        self.model = host.model
        self.original = host.model.complete_text
        self.fake = ScriptedAsk(None, book=False)
        self.calls: Counter[str] = Counter()

    async def complete_text(self, request: Any) -> LLMResponse:
        purpose = getattr(request.observability, "call_purpose", "") if request.observability else ""
        if purpose.startswith("atlas."):
            self.calls[purpose] += 1
        texts = [{"role": m.role.value if hasattr(m.role, "value") else str(m.role),
                  "content": "".join(b.text for b in m.content_blocks if isinstance(b, TextBlock))} for m in request.messages]
        system = texts[0]["content"] if texts else ""
        mine = purpose in LIFE_PURPOSES or (purpose == "atlas.compile" and system.startswith("You keep the operator's personal wiki and its chronicle"))
        if not mine or purpose in self.model.answers:
            # Another part's scripted answers (the brief's, the suggestions') stay theirs.
            return await self.original(request)
        reply = await self.fake(texts)
        db = self.model.db
        if db is not None:
            await db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, input_tokens, output_tokens, cost_usd, raw)"
                             " VALUES (?, 'fake', 'fake-model', ?, 2000, 500, ?, '{}')", (datetime.now(UTC).isoformat(timespec="microseconds"), purpose, COST))
        usage = LLMResponseUsage(input_tokens=2000, output_tokens=500, response_cost_usd=COST)
        return LLMResponse(message=Message(role=MessageRole.assistant, content_blocks=[TextBlock(text=reply)]), stop_reason=StopReason.end_turn, usage=usage)

    def total(self) -> int:
        return sum(self.calls.values())


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, f"{response.request.method} {response.request.url}: {response.status_code} {response.text[:400]}"
    return response.json()


def wait(check: Any, what: str, timeout: float = 120.0) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.5)
    raise AssertionError(f"timed out waiting for {what}")


def service_of(app: Any) -> Any:
    return app.extensions["atlas"]


def quiet(host: Any) -> bool:
    """No background run going and none waiting to start."""
    runs = ok(host.api.get("/api/atlas/runs?limit=100"))
    return runs["running"] is None and not any(r["status"] == "running" for r in runs["runs"]) and not host.call(lambda app: _busy(app))


async def _busy(app: Any) -> bool:
    return bool(service_of(app).life.running)


def think_now(host: Any) -> list[dict[str, Any]]:
    """``POST /life/run night`` and wait for every run it started; returns them."""
    before = {r["id"] for r in ok(host.api.get("/api/atlas/runs?limit=500"))["runs"]}
    ok(host.api.post("/api/atlas/life/run", json={"wake": "night"}), 202)
    time.sleep(0.5)
    wait(lambda: quiet(host), "the night's runs to end", 180)
    return [r for r in ok(host.api.get("/api/atlas/runs?limit=500"))["runs"] if r["id"] not in before]


def settings(host: Any, **change: Any) -> None:
    current = ok(host.api.get("/api/settings"))
    ok(host.api.put("/api/settings", json={"atlas": {**current["atlas"], **change}, "base_revision": current["revision"]}))


async def _plant_pair(app: Any, title: str) -> list[str]:
    store = service_of(app).store
    slugs = []
    for body in ("Коллега, звонил про договор.", "Тот же человек, прислал счёт."):
        node = await store.create_node(title=title, kind="person", body_md=body, summary=title, frontmatter={"settled": False},
                                       actor="agent", reason="filed in doubt")
        slugs.append(node["slug"])
    return slugs


async def _import(app: Any) -> str:
    service = service_of(app)
    job = await service.store.create_import_job(session_id=None, source_kind="tg_saved", chat_id="424242", chat_title="Saved Messages", status="running")
    for index, (when, text) in enumerate(messages()):
        await service.submit_telegram(text, [], "tg", f"tg:424242:{index + 1}", when, job["id"])
    await service.store.update_import_job(job["id"], status="done")
    return str(job["id"])


async def _job_state(app: Any, job: str) -> dict[str, Any]:
    service = service_of(app)
    db = service.store.db
    drops = [d for d in await service.store.list_drops(limit=100_000) if (d["trace"] or [{}])[0].get("import") == job]
    raws = [d["raw_id"] for d in drops]
    marks = ",".join("?" for _ in raws) or "''"
    levels = {str(r["level"]): int(r["n"]) for r in await db.fetchall(
        f"SELECT level, count(DISTINCT episode_slug) n FROM atlas_episode_items WHERE raw_id IN ({marks}) GROUP BY level", tuple(raws))}
    quotes = await db.fetchall(f"SELECT i.level, i.quote, r.extracted_text FROM atlas_episode_items i JOIN atlas_raw_items r ON r.id = i.raw_id"
                               f" WHERE i.raw_id IN ({marks}) AND i.quote != ''", tuple(raws))
    pages = await service.import_pages(job)
    return {"drops": drops, "levels": levels, "quotes": [dict(q) for q in quotes], "pages": pages}


def run(host: Any, browser: Any, word: Any) -> None:
    """The part itself; ``browser`` and ``word`` are the harness's, unused here: every claim is on the host."""
    del browser, word
    wrapped = Wrapped(host)
    host.model.complete_text = wrapped.complete_text  # type: ignore[method-assign]
    try:
        _run(host, wrapped)
    finally:
        host.model.complete_text = wrapped.original  # type: ignore[method-assign]


def _run(host: Any, wrapped: Wrapped) -> None:
    settings(host, life=True, life_usd_per_day=0.25, usd_per_day=0, usd_per_import=0)
    pair = host.call(lambda app: _plant_pair(app, "Пётр Ковалёв"))
    wait(lambda: quiet(host), "the life to be quiet before the import", 120)
    start = Counter(wrapped.calls)
    job = host.call(lambda app: _import(app), timeout=60)
    state = wait(lambda: (s := host.call(lambda app: _job_state(app, job), timeout=60)) and len(s["drops"]) == 60
                 and all(d["status"] == "done" for d in s["drops"]) and s, "the sixty messages to be filed", 240)
    compiled = wrapped.calls["atlas.compile"] - start["atlas.compile"]
    assert compiled <= 6, f"sixty messages over six days took {compiled} compile calls"
    traces = [d["trace"][-1] for d in state["drops"]]
    assert all(t.get("episode") and t.get("filed_with") == 9 for t in traces), "each message's trace says what it was filed with and where"
    # The import's end wakes the life: consolidation, the roll-ups, the digest.
    host.call(lambda app: service_of(app).life.tick(datetime.now(UTC)))
    time.sleep(0.5)
    wait(lambda: quiet(host), "the import's wake to end", 180)
    state = host.call(lambda app: _job_state(app, job), timeout=60)
    assert state["levels"].get("day") == 6, state["levels"]
    runs = [(r["wake"], r["job"], r["status"], r["summary"][:120]) for r in ok(host.api.get("/api/atlas/runs?limit=40"))["runs"]]
    assert state["levels"].get("week") == 3 and state["levels"].get("month") == 1, f"three weeks and one month: {state['levels']}; runs {runs}"
    assert any(q["level"] in ("week", "month") for q in state["quotes"]), "the roll-ups quote"
    for quote in state["quotes"]:
        assert " ".join(quote["quote"].split()) in " ".join(quote["extracted_text"].split()), f"not the message's own words: {quote['quote']!r}"
    assert len(state["pages"]) <= 15, f"the import made {len(state['pages'])} pages"
    journal = ok(host.api.get("/api/atlas/journal?limit=200"))["entries"]
    said = "60 messages" if os.environ.get("LANG_UI", "ru") == "en" else "60 сообщений"
    digest = [e for e in journal if e["action"] == "digest" and said in e["summary"]]
    assert digest, f"no digest of the import in the journal: {[e['summary'] for e in journal][:5]}"
    # What the background says it did is a sentence in his language: no statistics line, no slug, no ISO title.
    for _wake, _job, _status, summary in runs:
        assert not re.search(r"open_count|vectors \d|\b(merged|episodes rolled up|import digests)\b", summary), f"an internal summary: {summary!r}"
    for entry in journal:
        assert not any(slug in entry["summary"] for slug in entry["slugs"] if "-" in slug), f"a slug in the journal: {entry['summary']!r}"
    # "Think now" twice: the first may work, the second finds nothing new and makes no call at all.
    think_now(host)
    journal = ok(host.api.get("/api/atlas/journal?limit=200"))["entries"]
    merge = next((e for e in journal if e["action"] == "merged" and set(pair) <= set(e["slugs"])), None)
    assert merge is not None and merge["can_undo"], f"the planted pair was not merged by the settle pass: {[e['summary'] for e in journal][:6]}"
    before = wrapped.total()
    second = think_now(host)
    assert wrapped.total() == before, f"the second night made {wrapped.total() - before} model calls: {[(r['job'], r['status']) for r in second]}"
    assert second and all(r["status"] in ("idle", "done") and r["calls"] == 0 for r in second), [(r["job"], r["status"], r["calls"]) for r in second]
    # The settle merge undone from the journal: both pages are back.
    undone = ok(host.api.post(f"/api/atlas/journal/{merge['id']}/undo"))
    assert set(pair) <= set(undone["reverted"]) and undone["entry"]["undone_at"]
    for slug in pair:
        ok(host.api.get(f"/api/atlas/nodes/{slug}"))
    assert host.api.post(f"/api/atlas/journal/{merge['id']}/undo").status_code == 409, "an entry is undone once"
    # The life's cap below what it spent: the next run with work to do is capped and makes no call.
    spent = ok(host.api.get("/api/atlas/runs"))["spend_24h"]["usd"]
    assert spent > 0, "the life's calls are booked under its own purposes"
    settings(host, life_usd_per_day=round(spent / 2, 6))
    host.call(lambda app: _plant_pair(app, "Анна Лебедева"))
    before = wrapped.total()
    capped = think_now(host)
    settle_runs = [r for r in capped if r["job"] == "settle"]
    assert settle_runs and settle_runs[0]["status"] == "capped" and settle_runs[0]["calls"] == 0, [(r["job"], r["status"]) for r in capped]
    assert wrapped.total() == before, "capped means no call"
    settings(host, life_usd_per_day=0.25)
    print(f"    life: {compiled} compile calls for 60 messages, levels {state['levels']}, {len(state['pages'])} pages, "
          f"life calls {sum(v for k, v in wrapped.calls.items() if k.startswith('atlas.life'))}, spent ${spent:.4f}")


def main() -> int:
    """This part alone on a fresh host, for working on it without the whole run."""
    import tempfile
    import threading
    from http.server import ThreadingHTTPServer

    from playwright.sync_api import sync_playwright

    from tests.browser import offline
    from tests.browser.atlas_e2e_parts import base as e2e
    from tests.support import fake_telegram

    offline.refuse_the_network()
    clip = ThreadingHTTPServer(("127.0.0.1", e2e.free_port()), e2e.Clip)
    threading.Thread(target=clip.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="atlas-life-") as scratch, sync_playwright() as playwright:
        root = Path(scratch)
        offline.seed_encoder(root / "state")
        browser = playwright.chromium.launch(executable_path=e2e.CHROMIUM, headless=True, args=["--no-sandbox"])
        host = e2e.Host(root, e2e.Model(), clip.server_address[1], fake_telegram.FakeFactory())
        with host:
            started = time.monotonic()
            run(host, browser, e2e.word)
            print(f"  life: ok ({time.monotonic() - started:.1f} s)")
        browser.close()
    clip.shutdown()
    offline.assert_offline("atlas_e2e_parts/life")
    print(json.dumps({"part": "life", "lang": e2e.LANG, "ok": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
