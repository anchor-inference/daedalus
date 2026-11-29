"""Looking saved messages up before filing, on a real host: an import from today of four messages that the
signed-in fake account holds in Saved Messages:

- a message that is only a link: the page is about the linked article (its title) and cites the kept copy;
- a post forwarded from a public channel: its continuation (the next post of the series) reaches the compiler;
- a forward from a person and one from a channel with no public name: nothing is asked of Telegram about
  either (the one public name is the only name resolved);
- a bare phone number: no page of its own, only the day's episode;

and the counter shows the range's count ("4 of 4"), never the whole chat, and the dry run lists what it read.

The compiling model is the run's scripted provider, answering this part's batch from what the prompt holds:
it proves what the host shows the model and what it does with the answer, not how well a real model files.
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from tests.browser.atlas_e2e_parts.base import open_app
from tests.support import fake_telegram

ARTICLE = """<html><head><title>Атлас: как вести личную вики</title><meta name="description" content="Статья о личной вики"></head>
<body><article><h1>Личная вики</h1><p>Сохраняйте исходники, а страницы пусть пишет модель.</p></article></body></html>"""
HEAD = re.compile(r"^## (m\d+) · ", re.MULTILINE)


class Article(httpx.AsyncBaseTransport):
    """The linked article, on this machine: the fetcher's guard ran on the public name as for a real site."""

    def __init__(self) -> None:
        self.hits: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.hits.append(f"{request.headers.get('host')}{request.url.path}")
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=ARTICLE.encode())


def segments(prompt: str) -> dict[str, str]:
    body = prompt.split("<drop>", 1)[-1].split("</drop>", 1)[0]
    heads = list(HEAD.finditer(body))
    return {h.group(1): body[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(body)] for i, h in enumerate(heads)}


def run(host: Any, browser: Any, word: Any) -> None:
    prompts: list[str] = []

    def answer(text: str, _request: Any) -> str:
        prompts.append(text)
        create = []
        for ref, segment in segments(text).items():
            read = re.search(r"^- read: (.+?)(?: \(\+\d+ continuing posts\))? <", segment, re.MULTILINE)
            if read:
                create.append({"ref": f"new{len(create) + 1}", "items": [ref], "title": read.group(1).strip(), "kind": "topic",
                               "body_md": f"Источник: {read.group(1).strip()}."})
            elif re.search(r"\+7[\d ]{9,}", segment):
                # What the model wrote on the operator's first import: a page for a bare number.
                create.append({"ref": f"new{len(create) + 1}", "items": [ref], "title": "Contact +7 700 123 45 67", "kind": "contact", "body_md": "Номер."})
        return json.dumps({"episode": {"title": "Сохранённые ссылки и пересылки", "summary_md": "Сохранил статью, пост из канала и номер.", "quotes": []},
                           "summary": "день", "sensitivity": "normal", "confidence": 0.9, "create": create}, ensure_ascii=False)

    service = host.app.extensions["atlas"]
    fetcher = service.ingest.extractors.pages
    before_client = fetcher.client
    article = Article()
    fetcher.client = httpx.AsyncClient(transport=article, follow_redirects=False)
    host.model.answers["atlas.compile"] = answer
    try:
        status = host.api.get("/api/atlas/telegram/status").json()
        assert status.get("logged_in"), "the Telegram part signs the fake account in first; run with ONLY=telegram,enrich"
        reading = [client for client, made in host.telegram.made if not made["receive_updates"]][-1]
        now = datetime.now(UTC).replace(microsecond=0)
        e = reading.entities
        top = max(m.id for m in reading.chats[fake_telegram.ME_ID])
        reading.chats[fake_telegram.ME_ID] += [
            fake_telegram.FakeMessage(fake_telegram.ME_ID, top + 1, now, text="https://wiki.example.org/personal-wiki"),
            fake_telegram.FakeMessage(fake_telegram.ME_ID, top + 2, now, text="Как мы выбили у облака $23k вместо $2k. Серия первая: заявка и отказ",
                                      fwd_from=fake_telegram.Forward(channel_post=501), forward=fake_telegram.ForwardInfo(chat=e[fake_telegram.PUBLIC_CHANNEL_ID])),
            fake_telegram.FakeMessage(fake_telegram.ME_ID, top + 3, now, text="закрытый пост", fwd_from=fake_telegram.Forward(channel_post=70),
                                      forward=fake_telegram.ForwardInfo(chat=e[fake_telegram.PRIVATE_CHANNEL_ID])),
            fake_telegram.FakeMessage(fake_telegram.ME_ID, top + 4, now, text="привет, это Мария", fwd_from=fake_telegram.Forward(from_name="Мария"),
                                      forward=fake_telegram.ForwardInfo(sender=e[fake_telegram.PERSON_ID])),
            fake_telegram.FakeMessage(fake_telegram.ME_ID, top + 5, now, text="+7 700 123 45 67"),
        ]
        reading.requests.clear()
        today = now.date().isoformat()
        estimate = host.api.get(f"/api/atlas/telegram/import/estimate?chat_id=saved&since_date={today}").json()
        assert estimate["messages"] == 5 and estimate["known"], estimate
        job = host.api.post("/api/atlas/telegram/import", json={"chat_id": "saved", "since_date": today}).json()["job"]
        assert job["total_estimated"] == 5 and job["total_known"], job
        end = time.monotonic() + 120
        while time.monotonic() < end:
            current = host.api.get(f"/api/atlas/telegram/import/{job['id']}").json()["job"]
            drops = [d for d in host.call(lambda app: app.extensions["atlas"].store.list_drops(limit=50)) if (d["trace"][0] or {}).get("import") == job["id"]]
            if current["status"] == "done" and len(drops) == 5 and all(d["status"] == "done" for d in drops):
                break
            time.sleep(1)
        assert current["status"] == "done" and current["total_estimated"] == current["processed_count"] == 5, current
        assert prompts, "the day was never compiled"
        # The day this part imported; other parts may leave drops of their own that compile while it runs.
        mine = [p for p in prompts if "Серия первая: заявка и отказ" in p]
        assert mine, f"this import's day was never compiled ({len(prompts)} other compile calls)"
        prompt = mine[-1]
        lines = [line for line in prompt.splitlines() if re.match(r"^- (read|refused|failed|login):", line)]
        if not lines:
            enricher = service.ingest.enricher
            atlas = host.app.config.atlas
            trace = [d["trace"] for d in drops][:2]
            print(f"    enrich DEBUG: enricher={enricher is not None} enrich={atlas.enrich} channels={atlas.enrich_public_channels}"
                  f" service-is-current={service is host.app.extensions['atlas']} traces={json.dumps(trace, ensure_ascii=False)[:1500]}"
                  f" prompt={prompt[:1500]!r}")
        assert "Серия вторая: ручной аудит" in prompt and "Серия третья" in prompt, f"the forward's continuation reached the compiler: {lines}"
        assert "Совсем другой пост" not in prompt
        sent = [r.__name__ for r in reading.requests]
        assert sent.count("ResolveUsernameRequest") == 1, f"only the public channel's name is resolved: {sent}"
        looked = re.findall(r"^- (?:read|refused|failed|login): .*?<(https?://[^>]+)>", prompt, re.MULTILINE)
        assert looked and all("wiki.example.org" in u or "t.me/startup_inside" in u for u in looked), f"only the link and the public post were looked up: {looked}"
        assert "wiki.example.org/personal-wiki" in article.hits

        def pages(app: Any) -> Any:
            return app.extensions["atlas"].store.db.fetchall(
                "SELECT title, raw_refs_json FROM atlas_nodes WHERE role = '' AND deleted_at IS NULL AND created_at >= ?", (now.isoformat(),))

        made = {row["title"]: json.loads(row["raw_refs_json"]) for row in host.call(pages)}
        assert "Атлас: как вести личную вики" in made, f"the page is about the linked article: {sorted(made)}"
        assert any(ref.endswith("source.md") for ref in made["Атлас: как вести личную вики"]), "the page cites the kept copy of the article"
        assert not any("+7" in title for title in made), f"a bare phone number got a page: {sorted(made)}"
        # The counter says the range's count, not the chat's thousands.
        context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page = context.new_page()
        open_app(page, host, "/atlas/sources/telegram")
        line = page.locator(f".atlas-tg-past li[data-job='{job['id']}'] .atlas-tg-past-m, .atlas-tg-job[data-job='{job['id']}'] .atlas-tg-jobline").first
        line.wait_for(timeout=20000)
        text = line.inner_text()
        assert word("5 of 5", "5 из 5") in text, text
        context.close()
        # A page filed before the lookups, holding only an address: "Look the link up" on the page itself reads it
        # and the page is patched from the article (one call, booked as atlas.enrich).
        def patch_from_source(text: str, _request: Any) -> str:
            slug = re.search(r'"slug": "([^"]+)"', text.split("</drop>", 1)[-1]).group(1)  # type: ignore[union-attr]
            return json.dumps({"summary": "статья о личной вики", "sensitivity": "normal", "confidence": 0.9,
                               "patch": [{"slug": slug, "append_md": "О чём: Атлас: как вести личную вики.", "reason": "ссылка прочитана"}]},
                              ensure_ascii=False)

        host.model.answers["atlas.enrich"] = patch_from_source
        old = host.api.post("/api/atlas/nodes", json={"title": "Ссылка без слов", "kind": "link", "body_md": "https://wiki.example.org/personal-wiki"}).json()
        old = old.get("node", old)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page = context.new_page()
        open_app(page, host, f"/atlas/memory/pages/{quote(old['slug'])}")
        page.locator("[data-action='page-look-up']").click()
        page.wait_for_function("() => (document.querySelector('.atlas-article')?.textContent || '').includes('как вести личную вики')", timeout=20000)
        context.close()
        dry = host.api.post(f"/api/atlas/import/{job['id']}/dry-run", json={}).json()
        looked = [(f["status"], f["url"]) for f in dry.get("looked_up", [])]
        assert ("read", "https://wiki.example.org/personal-wiki") in looked and ("read", "https://t.me/startup_inside/501") in looked, looked
        print(f"    enrich: {len(made)} pages, {len(looked)} looked up in the dry run, telegram requests {sorted(set(sent))}")
    finally:
        host.model.answers.pop("atlas.compile", None)
        host.model.answers.pop("atlas.enrich", None)
        fetcher.client = before_client
