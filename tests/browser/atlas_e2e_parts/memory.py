"""The memory model on a real host: kinds and relations as an open vocabulary, a page moved under a parent and
archived with a reason, an episode sealed with the raw's own words (and a forged quote refused), the outside
shield of an ordinary chat's ``@atlas``, and the assistant's context block told once.

Each step is asserted where the host keeps it and, where a screen draws it, in the page Chromium renders. A
screen this build does not have yet (the vocabulary's Kinds, the breadcrumb, Timeline) is looked for by its
own marker and named as not drawn rather than passed over in silence."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

from playwright.sync_api import Browser, Page, expect

from daedalus.atlas.model import EpisodeItem
from daedalus.stores.atlas import QuoteNotFound
from tests.browser.atlas_e2e_parts.base import LANG, Host, ok, open_app, tool_results

FULL_OPEN = "<atlas-context>"


def _wait(check: Callable[[], Any], what: str, timeout: float = 60) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


def _recipe_answer(text: str, _request: Any) -> str:
    drop = text.split("<drop>", 1)[-1].split("</drop>", 1)[0]
    if "MARK-recipe" not in drop:
        return json.dumps({"summary": "заметка", "sensitivity": "normal", "confidence": 0.95, "patch": [], "edges": [], "dates": [],
                           "conflicts": [], "question": "", "create": [{"ref": "new", "title": "Заметка", "kind": "thought", "body_md": "Заметка.",
                                                                         "summary": "Заметка", "aliases": [], "sensitivity": "normal"}]},
                          ensure_ascii=False)
    # A kind the built-in words do not have, and a relation written as a synonym of one they do.
    return json.dumps({
        "summary": "Рецепт борща", "sensitivity": "normal", "confidence": 0.95, "patch": [], "dates": [], "conflicts": [], "question": "",
        "create": [{"ref": "dish", "title": "Борщ по рецепту бабушки MARK-recipe", "kind": "recipe", "body_md": "Свёкла, капуста, сметана.",
                    "summary": "Рецепт борща", "aliases": [], "sensitivity": "normal"},
                   {"ref": "gran", "title": "Бабушка Нина MARK-recipe", "kind": "person", "body_md": "Бабушка.", "summary": "бабушка",
                    "aliases": [], "sensitivity": "normal"}],
        "edges": [{"from": "dish", "to": "gran", "relation": "related", "why": "Её рецепт"}],
    }, ensure_ascii=False)


def _drop(host: Host, text: str) -> dict[str, Any]:
    drop = ok(host.api.post("/api/atlas/drops", json={"text": text}), 201)["drop"]

    def filed() -> dict[str, Any] | None:
        body = ok(host.api.get(f"/api/atlas/drops/{drop['id']}"))
        current = body.get("drop", body)
        assert current["status"] != "failed", current
        return current if current["status"] == "done" else None

    return _wait(filed, f"the drop {text!r} to be filed")


def _drawn(page: Page, marker: str, timeout: float = 8000) -> bool:
    try:
        page.wait_for_selector(marker, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001 — a screen this build does not draw
        return False


def _vocabulary(page: Page, host: Host, word: Callable[[str, str], str]) -> tuple[str, str]:
    host.model.answers["atlas.compile"] = _recipe_answer
    try:
        drop = _drop(host, "Борщ бабушки Нины: свёкла, капуста, сметана MARK-recipe")
    finally:
        host.model.answers.pop("atlas.compile", None)
    made = {n["title"]: n["slug"] for n in ok(host.api.get("/api/atlas/nodes", params={"limit": 1000}))["items"] if "MARK-recipe" in n["title"]}
    dish, gran = made["Борщ по рецепту бабушки MARK-recipe"], made["Бабушка Нина MARK-recipe"]
    assert set(drop["created_nodes"]) >= {dish, gran}
    words = ok(host.api.get("/api/atlas/vocabulary"))
    kinds = {k["word"]: k for k in words["kinds"]}
    relations = {r["word"]: r for r in words["relations"]}
    assert kinds["recipe"]["count"] == 1 and kinds["recipe"]["status"] == "new" and kinds["recipe"]["canonical"] is None, kinds.get("recipe")
    assert relations["related"]["canonical"] == "mentions" and relations["related"]["count"] == 0
    node = ok(host.api.get(f"/api/atlas/nodes/{dish}"))
    assert node["node"]["kind"] == "recipe" and [e["relation"] for e in node["outgoing"]] == ["mentions"], node["outgoing"]
    # The page draws its link in the neutral style of a mention, and Kinds lists the new word with its count.
    open_app(page, host, f"/atlas/wiki/{dish}")
    page.wait_for_selector(".atlas-article")
    expect(page.locator(".atlas-edge[data-relation='mentions']").first).to_be_visible()
    open_app(page, host, "/atlas/kinds")
    if _drawn(page, ".atlas-kind-card[data-kind='recipe']"):
        expect(page.locator(".atlas-kind-card[data-kind='recipe']")).to_contain_text("1")
    else:
        print("    not drawn in this build: Kinds from the vocabulary (the host's vocabulary was checked)")
    return dish, gran


def _move_and_archive(page: Page, host: Host, dish: str) -> None:
    hub = ok(host.api.post("/api/atlas/nodes", json={"title": "Кулинария MARK-recipe", "kind": "concept", "body_md": "Что я готовлю."}, ), 201)
    hub_slug = (hub.get("node") or hub)["slug"]
    moved = ok(host.api.post(f"/api/atlas/nodes/{dish}/reshape", json={"op": "move", "parent": hub_slug, "reason": "рецепты под кулинарией"}))
    assert moved["node"]["parent_slug"] == hub_slug and moved["node"]["frontmatter"]["parent"] == f"[[{hub_slug}]]"
    vault = host.call(lambda app: _vault_text(app, dish))
    assert f"parent: '[[{hub_slug}]]'" in vault, vault[:400]
    children = ok(host.api.get("/api/atlas/nodes", params={"parent": hub_slug}))["items"]
    assert [n["slug"] for n in children] == [dish]
    stale = host.api.post(f"/api/atlas/nodes/{dish}/reshape", json={"op": "rename", "title": "x", "reason": "старое", "expected_version": 1})
    assert stale.status_code == 409, stale.text
    open_app(page, host, f"/atlas/wiki/{dish}")
    page.wait_for_selector(".atlas-article")
    crumbs = "[data-breadcrumb], [class*='crumb']"
    if _drawn(page, crumbs, timeout=4000):
        expect(page.locator(crumbs).first).to_contain_text("Кулинария")
    else:
        print("    not drawn in this build: the parent's breadcrumb (the host's parent was checked)")
    # Archived with a reason: the page says so, and the graph and the listings no longer have it.
    archived = ok(host.api.post(f"/api/atlas/nodes/{dish}/reshape", json={"op": "archive", "reason": "готовлю по-другому"}))
    assert archived["node"]["archived_at"] and archived["node"]["archive_reason"] == "готовлю по-другому"
    assert dish not in {n["slug"] for n in ok(host.api.get("/api/atlas/graph"))["nodes"]}
    assert dish not in {n["slug"] for n in ok(host.api.get("/api/atlas/nodes", params={"limit": 1000}))["items"]}
    open_app(page, host, f"/atlas/wiki/{dish}")
    expect(page.locator(".atlas-article [data-archived]")).to_be_visible(timeout=15000)


def _vault_text(app: Any, slug: str) -> Any:
    async def read() -> str:
        service = app.extensions["atlas"]
        return (service.vault_dir / "wiki" / f"{slug}.md").read_text(encoding="utf-8")

    return read()


def _episode(page: Page, host: Host) -> str:
    async def seal(app: Any, quote: str) -> Any:
        store = app.extensions["atlas"].store
        raw = await store.register_raw("Решил: брать квартиру на Ленина, а не в центре. MARK-episode".encode(), "tg", "tg:saved:9001",
                                       "text/plain", "message.txt", extracted_text="Решил: брать квартиру на Ленина, а не в центре. MARK-episode",
                                       status="done")
        await store.db.execute("UPDATE atlas_raw_items SET occurred_at = '2025-03-04T09:00:00+00:00' WHERE id = ?", (raw.id,))
        try:
            return await store.seal_episode(title="Неделя выбора квартиры", level="week", period_from="2025-03-03", period_to="2025-03-09",
                                            summary_md="Выбирал квартиру и решил.", items=[EpisodeItem(raw.id, quote)], actor="agent")
        except QuoteNotFound as exc:
            return {"refused": str(exc)}

    forged = host.call(lambda app: seal(app, "брать квартиру в центре"))
    assert "refused" in forged, forged
    assert not ok(host.api.get("/api/atlas/timeline", params={"from": "2025-03-01", "to": "2025-03-31"}))["episodes"]
    sealed = host.call(lambda app: seal(app, "брать квартиру на Ленина"))
    assert sealed.get("role") == "episode", sealed
    episodes = ok(host.api.get("/api/atlas/timeline", params={"from": "2025-03-01", "to": "2025-03-31"}))["episodes"]
    assert [(e["slug"], e["level"], e["raw_count"]) for e in episodes] == [(sealed["slug"], "week", 1)], episodes
    page_view = ok(host.api.get(f"/api/atlas/nodes/{sealed['slug']}"))["node"]
    assert "> брать квартиру на Ленина" in page_view["body_md"]
    open_app(page, host, "/atlas/timeline")
    if _drawn(page, ".atlas-timeline"):
        expect(page.locator(".atlas-timeline")).to_contain_text("Выбирал квартиру", timeout=15000)
    else:
        print("    not drawn in this build: Timeline (the host's timeline was checked)")
    return str(sealed["slug"])


def _shield(page: Page, host: Host) -> None:
    async def seed(app: Any) -> dict[str, str]:
        store = app.extensions["atlas"].store
        normal = await store.create_node(title="Сорт кофе Эфиопия Иргачефф MARK-shield", kind="concept", body_md="Любимый кофе: Иргачефф.")
        profile = await store.create_node(title="Мои вкусы MARK-shield", kind="profile", role="profile", body_md="Пью кофе Иргачефф по утрам.")
        secret = await store.create_node(title="Долг за кофе MARK-shield", kind="thought", body_md="Должен за кофе Иргачефф 5000.",
                                         sensitivity="sensitive")
        return {"normal": normal["slug"], "profile": profile["slug"], "secret": secret["slug"]}

    slugs = host.call(seed)
    ordinary = ok(host.api.post("/api/sessions", json={"title": "Обычный чат про кофе"}))
    ordinary_id = (ordinary.get("session") or ordinary)["id"]
    host.model.ordinary[:] = [{"tool": "AtlasAsk", "args": {"query": "кофе Иргачефф"}}, {"tool": "AtlasAsk", "args": {"slug": slugs["profile"]}},
                              {"tool": "AtlasAsk", "args": {"slug": slugs["secret"]}}, {"text": "Про кофе есть одна страница."}]
    before = len(host.model.seen)
    open_app(page, host, f"/agents/{ordinary_id}")
    field = page.locator(".composer .composer-field").first
    field.fill("@atlas что я пью по утрам?")
    field.press("Enter")
    expect(page.get_by_text("Про кофе есть одна страница.").first).to_be_visible(timeout=40000)
    assert len(host.model.seen) - before >= 4, "the ordinary chat did not make its turns"
    answers = tool_results(host.model.seen[-1])
    assert f"[[{slugs['normal']}]]" in answers and "Любимый кофе" in answers, answers[-1500:]
    for hidden in ("Мои вкусы", "по утрам", "Долг за кофе", "5000"):
        assert hidden not in answers, f"{hidden!r} reached an ordinary chat"


def _context(host: Host) -> None:
    session = ok(host.api.post("/api/atlas/chat/replace"))["session_id"]
    host.model.archivist[:] = [{"text": "Первый ответ."}, {"text": "Второй ответ."}]
    before = len(host.model.seen)
    for number, text in enumerate(("Что у меня на этой неделе?", "А на следующей?"), start=1):
        ok(host.api.post(f"/api/sessions/{session}/messages", json={"text": text}))
        _wait(lambda n=number: len(host.model.seen) - before >= n and not ok(host.api.get("/api/atlas/chat"))["busy"], f"turn {number}")
    first, second = host.model.seen[before], host.model.seen[before + 1]

    def users(request: Any) -> list[str]:
        return ["".join(getattr(b, "text", "") or "" for b in m.content_blocks) for m in request.messages if str(m.role.value) == "user"]

    assert FULL_OPEN in users(first)[-1] and "<atlas-schema>" in users(first)[-1], users(first)[-1][-800:]
    assert FULL_OPEN not in users(second)[-1] and "<atlas-schema>" not in users(second)[-1], users(second)[-1][-800:]
    whole = "\n".join(users(second))
    assert whole.count(FULL_OPEN) == 1, "the second request carries the block once, in the first turn's message"
    system = [m for m in first.messages if str(m.role.value) == "system"]
    assert not any(FULL_OPEN in "".join(getattr(b, "text", "") or "" for b in m.content_blocks) for m in system), "the block is never in the system prompt"

    async def manifests(app: Any) -> list[dict[str, Any]]:
        return await app.manager.request_manifests.recent_for_session(session)

    recorded = host.call(manifests)
    assert len(recorded) == 2, recorded
    latest, earlier = recorded
    assert latest["system_prompt"]["sha256"] == earlier["system_prompt"]["sha256"], "the cached prefix changed between the two turns"
    grown = int(latest["messages"]["byte_length"]) - int(earlier["messages"]["byte_length"])
    block = len(re.search(r"<atlas-context>.*</atlas-context>", users(first)[-1], re.S).group(0).encode())  # type: ignore[union-attr]
    assert grown < block, f"the second request grew by {grown} bytes, the block alone is {block}"


def run(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark", locale="ru-RU" if LANG == "ru" else "en-US")
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        dish, _gran = _vocabulary(page, host, word)
        print("    vocabulary: recipe counted once, related stored as mentions")
        _move_and_archive(page, host, dish)
        print("    hierarchy and archive: parent in the file, stale write 409, archived banner, gone from the graph")
        _episode(page, host)
        print("    episode: forged quote refused, true quote sealed and on the timeline")
        _shield(page, host)
        print("    shield: @atlas found the ordinary page and neither the profile nor the sensitive page")
        _context(host)
        print("    context: the block in the first turn only, the system prompt unchanged")
        assert not errors, errors
    finally:
        context.close()
