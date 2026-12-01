"""The Atlas API (``/api/atlas/*``), answered the way the host answers it, and kept between requests.

A personal wiki with the shape of a real one rather than four tidy rows: three hundred pages over the
ten kinds and twelve clusters, long Russian titles beside English ones, nine hundred explained edges,
sixty raw items whose bytes are real (pictures that decode, a voice note that plays, PDFs that open),
forty drops in every state — one waiting for an answer, one failed, several still being compiled —
twenty-five hygiene findings and pages with several revisions whose diffs are real diffs.

A drop posted here is compiled by the clock rather than by events (a stub cannot push events, see
``api_stub.event_stream_hello``): each read of it advances its trace, so the page that polls it sees
the trace grow and the drop settle, the way the host's events make it settle. A drop whose text asks
about a date stops on a question, as the host's ingest does when it finds a deadline.

Every field name is the store's (``daedalus/stores/atlas.py``) and every route is the contract the
app reads; a check that needs its own data builds an ``AtlasStub`` and changes it.
"""

from __future__ import annotations

import base64
import copy
import difflib
import email
import hashlib
import io
import json
import random
import re
import struct
import zipfile
import zlib
from datetime import UTC, date, datetime, timedelta
from email.policy import default as default_policy
from urllib.parse import parse_qs

KINDS = ("thought", "image", "link", "file", "concept", "decision", "quote", "event", "person", "project")
RELATIONS = ("supports", "contradicts", "mentions", "inspired_by", "part_of", "recommended_by", "derived_from", "uses", "supersedes")
COLOURS = ("violet", "teal", "blue", "rose", "amber", "green", "orange", "slate")

CLUSTERS = [
    ("c-ai", "AI-архитектура и память агентов", "violet", "Паттерны LLM Wiki, память, графы знаний и всё, что относится к устройству агентов."),
    ("c-travel", "Путешествия и места", "teal", "Поездки, рестораны, маршруты и билеты."),
    ("c-projects", "Проекты и идеи", "blue", "Рабочие и личные проекты, их решения и задачи."),
    ("c-people", "Люди и контакты", "rose", "Кто есть кто: знакомые, коллеги, что советовали."),
    ("c-health", "Личное · здоровье и документы", "amber", "ДМС, анализы, паспорта, налоги. Только внутри режима."),
    ("c-reading", "Книги, статьи и лекции", "green", "Прочитанное и отложенное, с цитатами."),
    ("c-home", "Дом, ремонт и покупки", "orange", "Ремонт кухни, техника, чеки и гарантии."),
    ("c-finance", "Финансы и подписки", "slate", "Бюджет, подписки, инвестиции."),
    ("c-music", "Music & listening notes", "violet", "Albums, playlists and the gear notes."),
    ("c-sport", "Спорт и восстановление", "teal", "Бег, зал, сон и питание."),
    ("c-lang", "Языки и учёба", "blue", "Японский, курсы, карточки."),
    ("c-daedalus", "Daedalus: развитие и баги", "rose", "Заметки о самом Daedalus: что сломалось, что придумать."),
]

# Titles per kind: long Russian ones on purpose, with the odd English one, because those are what
# break a row that was laid out for "Note 1".
TITLES = {
    "thought": ["Мысль о том, что дроп без подписи должен сам находить своё место в базе знаний", "Если ночной линтер находит противоречие, лучше спросить утром, чем молча выбрать",
                "Идея: голосовые заметки на прогулке превращать в черновики статей", "Почему мне проще кинуть скриншот, чем записать мысль словами",
                "Random thought: the graph should explain itself, not just draw lines", "Надо разобраться, почему откладываю ремонт балкона уже третий год"],
    "image": ["Скриншот переписки с Алексом про рамэн-бар в Сибуе", "Фото доски после созвона по архитектуре Атласа", "Чек из «Леруа Мерлен» на плитку для кухни",
              "Screenshot: Karpathy gist about the LLM wiki pattern", "Визитка архитектора с выставки в Гостином дворе", "Фото страницы из книги «Как устроена память»"],
    "link": ["Graphify — детерминированные AST-графы для кодовых баз", "Статья о spaced repetition и том, почему карточки работают", "GitHub: obsidian-git и синхронизация хранилища",
             "Long read: How Notion built its block model", "Тред в Telegram-канале про локальные модели распознавания речи", "Видео-лекция про графовые базы данных на YouTube"],
    "file": ["Полис ДМС на 2027 год с перечнем клиник и сроком действия", "Договор аренды квартиры с приложением и актом приёма-передачи", "Результаты анализов крови от октября",
             "Presentation: quarterly plan for the side project", "Инструкция к посудомоечной машине Bosch Serie 6", "Налоговая декларация 3-НДФЛ за прошлый год"],
    "concept": ["Паттерн LLM Wiki: сырые исходники отдельно, скомпилированная вики отдельно", "Каждое ребро графа объяснено: поле why как обязательное", "Инкрементальная компиляция знаний вместо RAG с нуля",
                "Spaced Serendipity", "Принцип разделения труда между человеком и агентом-архивариусом", "Иммутабельный raw-слой и дедупликация по SHA-256"],
    "decision": ["Решение: Markdown + SQLite вместо чистой векторной базы ради совместимости с Obsidian", "Решили не брать абонемент в зал до весны, бегать на улице",
                 "Выбрали плитку 60×60 вместо мозаики на фартук", "Decision: keep the Telegram session read-only at the code level", "Отказались от подписки на третий стриминговый сервис"],
    "quote": ["«Obsidian is the IDE; the LLM is the programmer; the wiki is the codebase.»", "«Память — это не склад, а процесс пересборки»", "«Сначала сделай, чтобы работало, потом — чтобы было красиво»",
              "“The map is not the territory, but a good map changes how you walk it”", "Цитата из лекции: «граф без объяснений — это просто красивые линии»"],
    "event": ["Поездка в Токио весной 2027 года: билеты, рамэн и список мест", "Проверить билеты в Токио до 15 января", "Созвон с архитектором по ремонту кухни в четверг",
              "Конференция по локальным моделям в Белграде", "Дедлайн подачи налоговой декларации", "День рождения мамы — заказать цветы заранее"],
    "person": ["Алекс К. — советует рестораны и знает всё про японские поезда", "Марина, архитектор с выставки, делает кухни под ключ", "Доктор Петрова из клиники по ДМС",
               "Kenji — host from the Tokyo meetup", "Сергей из бегового клуба, готовится к марафону", "Андрей Карпатый (по его статьям про LLM Wiki)"],
    "project": ["Daedalus Atlas — личная вики и граф знаний внутри Daedalus", "Ремонт кухни: от замеров до установки техники", "Японский язык до уровня N4 к поездке",
                "Side project: offline-first notes sync", "Порядок в документах: сканы, сроки, напоминания", "Марафон осенью: план тренировок"],
}

SLUGGED = {
    "Паттерн LLM Wiki: сырые исходники отдельно, скомпилированная вики отдельно": "llm-wiki-pattern",
    "Поездка в Токио весной 2027 года: билеты, рамэн и список мест": "tokyo-trip-2027",
    "Алекс К. — советует рестораны и знает всё про японские поезда": "alex-k",
    "Daedalus Atlas — личная вики и граф знаний внутри Daedalus": "daedalus-atlas-spec",
    "Полис ДМС на 2027 год с перечнем клиник и сроком действия": "dms-policy-2027",
    "Graphify — детерминированные AST-графы для кодовых баз": "graphify",
}

WHY = {
    "supports": "подтверждает тот же вывод другим источником",
    "contradicts": "называет другую дату, чем более ранняя заметка",
    "mentions": "упоминается в тексте прямо по имени",
    "inspired_by": "идея появилась после чтения этого материала",
    "part_of": "входит в этот проект как одна из задач",
    "recommended_by": "это посоветовал человек в переписке",
    "derived_from": "собрано из этого исходника",
    "uses": "опирается на этот подход в реализации",
    "supersedes": "заменяет более раннее решение",
}

PDF_BYTES = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
    b"4 0 obj<</Length 44>>stream\nBT /F1 18 Tf 30 120 Td (Atlas document) Tj ET\nendstream endobj\n"
    b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
)

# One second of a tone as Ogg Opus, so the player has something that really plays and seeks.
OGG_BYTES = base64.b64decode(
    "T2dnUwACAAAAAAAAAADRBrz9AAAAAGNRXgcBE09wdXNIZWFkAQE4AYC7AAAAAABPZ2dTAAAAAAAAAAAAANEGvP0BAAAAr6DuugE+"
    "T3B1c1RhZ3MNAAAATGF2ZjYwLjE2LjEwMAEAAAAdAAAAZW5jb2Rlcj1MYXZjNjAuMzEuMTAyIGxpYm9wdXNPZ2dTAACAuwAAAAAA"
    "ANEGvP0CAAAAp7pZujINFg8QEBEQDxAPERAREBEQDhAPDg4PDQwPDA8ODw0LDgsNDg0ODA4NDA0LDA0PDAsODQiDbYLQHP3qSf4B"
    "P8AIpxqlq/ryRdNu5zt1esUQ7swv0LzgCKE40Hcyqmb2hFSc8N5oCKE40HcrKhl5daFlQTz3lgihONB3L0eNZh1NI5K/LoAIoUzA"
    "PermmYzz1v7Mjh1SIAihONB3Mqpb8L0Iu7OA5zkIoTjQdy9Hhx4RTzTp4uAIoTjQdy9HeV7QnDo8p7VYCKE40Hcyql6UYWT2itps"
    "CKFIA0bVUnNh1Uh0dtfHAooIoTjQdzKqVkffFc+dZoMUCKEvEORd+8G/7xtet5e3OvwIoTjQdzKqVz8obDL0gUI5CKE40Hcyql5S"
    "t1qxecK3doAIoUgDRtVSfVs4ntdLlSWUCKE4zvwGRj22cSpXA4AIoTjQdzKqW+stzm8LIoc8CKE40Hcyqla9XaihJMJoCKE40Hcy"
    "ql6P9gbomcAIoUgDRtVSXFiwuUgHEAihUX2NGnXWBenuGp824AihONB3MqpeTa9L/PAIoouEr3qyfsDyKLAIooEu/AIzGDbFOfde"
    "gdgIoouEseWzIO1uCMAIoouEsbsCkIazPpDf1JwIoouEseWzIO2DVrcE8Aiii4Sx5bMg7W49hGQ0QAiigS78AjMYNsU58qAIOpRF"
    "njEwaULfsAg6kQainmgRgd+LH0nACDqURZ4xOKr1nc4IOpRFnjEwvuWJE9eCCDqURZ4vMaewLpd9BkAIOpRFni8cdexha+rkCDqR"
    "BqKeaBXNgo8vgQgIOpRFnjE4qPg1q4gIOpRFnjEwwrmG3FmnwAg6lEWeLzF0WXLTh+gIOpRFni8lprm2AsAIOpEGop5nPo4Ig8Hg"
    "CDqURZ4xPM7ai+AIOpRFnjEwR4HPHWwIOpRFni8xReu+l1vcCDqURZ4vG/0mW0EHb56ACDqRBqKedb+8J+faCDqURZ4xOJtflKwI"
    "OpRFnjEwxy4pEZDW8wg6lEWeLzFzc56QpEZPZ2dTAAS4vAAAAAAAANEGvP0DAAAACpfHtAEPCAY6fkI3rwSqvFrLDYuc"
)


def png(seed: int, width: int = 96, height: int = 64) -> bytes:
    """A small picture that decodes: two bands of colour from the seed, so thumbnails differ."""
    rng = random.Random(seed)
    top = bytes(rng.randrange(40, 220) for _ in range(3))
    bottom = bytes(rng.randrange(40, 220) for _ in range(3))
    rows = b"".join(b"\x00" + (top if y < height * 0.6 else bottom) * width for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def iso(at: datetime) -> str:
    return at.isoformat(timespec="milliseconds")


def _hex(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:24]


ATLAS_MODEL = {"preset": "deepseek.flash", "label": "DeepSeek V4 Flash", "model": "deepseek-flash", "provider": "deepseek", "billing": "metered",
               "usd_per_mtok": 0.28, "chosen_by": "translation", "effort": ""}
"""The compiling model the stub's host chose: the translator's, cheap and metered."""


def _ok(payload: object, status: int = 200) -> tuple[int, str, str | bytes]:
    return status, "application/json", json.dumps(payload, ensure_ascii=False)


def _err(status: int, detail: str) -> tuple[int, str, str | bytes]:
    return status, "application/json", json.dumps({"detail": detail}, ensure_ascii=False)


NODE_ROW_DROP = ("body_md", "frontmatter", "file_hash", "deleted_at")

HOST_STEPS = {
    "store": ("RawStore", "Kept in raw/"), "extract": ("MediaAnalyze", "Reading the drop"), "resolve": ("WikiSearch", "Looking for the pages it is about"),
    "compile": ("WikiCreate", "Writing the pages"), "link": ("GraphLink", "Writing pages and links"), "index": ("WikiPatch", "Done"),
    "clarify": ("BridgeCalendar", "A question for you"), "answered": ("", "Answered"), "retry": ("", "Tried again"), "failed": ("", "Failed"),
}
"""The trace as the host writes it (``api_atlas.STEP_VIEW``): one line per pipeline step, an English
sentence, no page named and no duration. The pages a drop made are in its ``nodes``, not its trace."""


def host_step(step: str, status: str, at: datetime) -> dict:
    tool, text = HOST_STEPS[step]
    return {"step": "clarify" if step == "answered" else step, "tool": tool, "status": status, "text": text, "slug": None, "at": iso(at), "ms": None}


class AtlasStub:
    """The whole Atlas API over one invented vault. ``now`` is fixed at construction so ages read the
    same in every picture of one run; drops posted later use the wall clock to move."""

    def __init__(self, *, pages: int = 300, edges: int = 900, seed: int = 11) -> None:
        self.rng = random.Random(seed)
        self.now = datetime.now(UTC).replace(microsecond=0)
        self.clusters = [{"id": cid, "name": name, "color_token": colour, "summary": summary, "node_count": 0, "updated_at": iso(self.now - timedelta(hours=3))}
                         for cid, name, colour, summary in CLUSTERS]
        self.raws: dict[str, dict] = {}
        self.raw_bytes: dict[str, bytes] = {}
        self.nodes: dict[str, dict] = {}
        self.revisions: dict[str, list[dict]] = {}
        self.edges: dict[str, dict] = {}
        self.drops: dict[str, dict] = {}
        self.lint: dict[str, dict] = {}
        self.schema = SCHEMA_MD
        self.chat_session = ""
        self.chat_messages: dict[str, list[dict]] = {}
        self.chat_actions = {}
        self.telegram = TelegramStub(self.now)
        self.lint_run = {"running": False, "started_at": None, "checked": 0, "total": 0, "last_finished_at": iso(self.now - timedelta(hours=19, minutes=12)), "last_trigger": "nightly"}
        self.reindexed = 0
        self.writes: list[tuple[str, str, object]] = []
        """Every write the app made, as (method, path, body): a check reads its clicks back here."""
        self._build_raws()
        self._build_nodes(pages)
        self._build_edges(edges)
        self._build_drops()
        self._build_lint()
        self._count_clusters()
        self._mutes: list[dict] = []
        self._episodes()

    # -- fixtures --------------------------------------------------------------------------------

    def _raw(self, name: str, mime: str, data: bytes, *, source_kind: str, source_ref: str, text: str, at: datetime) -> dict:
        rid = _hex(f"raw:{name}:{len(self.raws)}")
        day = at.strftime("%Y-%m-%d")
        item = {
            "id": rid, "sha256": hashlib.sha256(data + rid.encode()).hexdigest(), "source_kind": source_kind, "source_ref": source_ref,
            "path": f"raw/{day}/{rid}-{name}", "mime": mime, "size": len(data), "extracted_text": text, "ocr_json": {"confidence": 0.94} if mime.startswith("image/") else {},
            "status": "done", "created_at": iso(at), "deduplicated": False, "name": name, "url": f"/api/atlas/raw/{rid}",
        }
        self.raws[rid] = item
        self.raw_bytes[rid] = data
        return item

    def _build_raws(self) -> None:
        rng = self.rng
        for i in range(24):
            at = self.now - timedelta(hours=rng.randrange(1, 24 * 60))
            self._raw(f"screenshot-{i + 1:02d}.png", "image/png", png(i), source_kind=rng.choice(["drop", "tg"]), source_ref=f"tg:saved:{4800 + i}" if i % 2 else "",
                      text="Obsidian is the IDE; the LLM is the programmer; the wiki is the codebase." if i == 0 else f"Текст, распознанный на картинке номер {i + 1}: адрес, дата и пара строк переписки.", at=at)
        for i in range(14):
            at = self.now - timedelta(hours=rng.randrange(1, 24 * 40))
            self._raw(f"voice-{1600 + i}.ogg", "audio/ogg", OGG_BYTES, source_kind="voice", source_ref="",
                      text="Слушай, Алекс вчера посоветовал рамэн-бар Afuri в Сибуе и сказал, что билеты в Токио на весну лучше брать до 15 января. Не забыть глянуть." if i == 0 else f"Голосовая заметка {i + 1}: про ремонт, про бег и про то, что надо позвонить в клинику.", at=at)
        for i in range(10):
            at = self.now - timedelta(days=rng.randrange(1, 300))
            name = ["dms-policy-2027.pdf", "lease-agreement.pdf", "blood-test-october.pdf", "quarterly-plan.pdf", "bosch-serie-6-manual.pdf"][i % 5].replace(".pdf", f"-{i // 5 + 1}.pdf" if i >= 5 else ".pdf")
            self._raw(name, "application/pdf", PDF_BYTES, source_kind=rng.choice(["drop", "tg", "file"]), source_ref="", text=f"Документ {name}: страниц 3, найдены даты и номер полиса.", at=at)
        for i in range(12):
            at = self.now - timedelta(days=rng.randrange(1, 120))
            url = ["https://gist.github.com/karpathy/442a6bf", "https://github.com/graphify-labs/graphify", "https://example.org/spaced-repetition", "https://youtube.com/watch?v=graph-db"][i % 4]
            body = f"# Копия страницы\n\n{url}\n\nЧистый Markdown статьи, сохранённый WebClip.\n".encode()
            self._raw(f"clip-{i + 1:02d}.md", "text/markdown", body, source_kind="web", source_ref=url, text=body.decode()[:400], at=at)

    def _slug(self, title: str, kind: str, index: int) -> str:
        return SLUGGED.get(title) or f"{kind}-{index:03d}"

    def _build_nodes(self, count: int) -> None:
        rng = self.rng
        raws_by_mime: dict[str, list[str]] = {"image": [], "audio": [], "application": [], "text": []}
        for rid, raw in self.raws.items():
            raws_by_mime[raw["mime"].split("/")[0]].append(rid)
        titles: list[tuple[str, str]] = []
        for i in range(count):
            kind = KINDS[i % len(KINDS)]
            pool = TITLES[kind]
            base = pool[(i // len(KINDS)) % len(pool)]
            # The first round keeps each title as written; later rounds add what makes a real page's
            # title differ from its neighbour's, the way a real vault grows.
            title = base if i < len(KINDS) * len(pool) and (i // len(KINDS)) < len(pool) else f"{base} — часть {i // (len(KINDS) * len(pool)) + 2}, заметка {i}"
            titles.append((kind, title))
        for i, (kind, title) in enumerate(titles):
            slug = self._slug(title, kind, i)
            if slug in self.nodes:
                slug = f"{kind}-{i:03d}"
            cluster = self._cluster_for(kind, title, i)
            sensitive = cluster == "c-health" or kind == "file" and i % 7 == 3
            sensitivity = "sensitive" if sensitive else ("private" if i % 11 == 5 else "normal")
            refs: list[str] = []
            if kind == "image":
                refs = [raws_by_mime["image"][i % len(raws_by_mime["image"])]]
            elif kind == "file":
                refs = [raws_by_mime["application"][i % len(raws_by_mime["application"])]]
            elif kind == "link":
                refs = [raws_by_mime["text"][i % len(raws_by_mime["text"])]]
            elif kind in ("thought", "event") and i % 3 == 0:
                refs = [raws_by_mime["audio"][i % len(raws_by_mime["audio"])]]
            if slug == "llm-wiki-pattern":
                refs = [raws_by_mime["image"][0], raws_by_mime["text"][0]]
            if slug == "tokyo-trip-2027":
                refs = [raws_by_mime["audio"][0], raws_by_mime["image"][3]]
            updated = self.now - timedelta(minutes=2 if slug == "llm-wiki-pattern" else 18 if slug == "tokyo-trip-2027" else rng.randrange(30, 60 * 24 * 90))
            version = 7 if slug == "llm-wiki-pattern" else 4 if slug == "tokyo-trip-2027" else 1 + rng.randrange(0, 5)
            aliases = {"llm-wiki-pattern": ["Karpathy Wiki", "Compiled KB"], "tokyo-trip-2027": ["Токио", "Япония 2027"], "alex-k": ["Алекс", "Alex K."]}.get(slug, [] if i % 4 else [title.split(" ")[0]])
            node = {
                "id": _hex(f"node:{slug}"), "slug": slug, "kind": kind, "title": title,
                "summary": self._summary(kind, title), "body_md": "", "aliases": aliases,
                "frontmatter": {"source": "telegram" if i % 5 == 0 else "drop"}, "raw_refs": refs, "cluster_id": cluster,
                "sensitivity": sensitivity, "confidence": round(0.62 + (i * 37 % 38) / 100, 2), "version": version,
                "file_hash": _hex(f"hash:{slug}:{version}"), "created_at": iso(updated - timedelta(days=rng.randrange(0, 200))), "updated_at": iso(updated), "deleted_at": None,
            }
            self.nodes[slug] = node
        slugs = list(self.nodes)
        for i, slug in enumerate(slugs):
            node = self.nodes[slug]
            node["body_md"] = self._body(node, [self.nodes[slugs[(i * 7 + k * 13 + 1) % len(slugs)]] for k in range(3)])
            self.revisions[slug] = self._history(node)
        tokyo = self.nodes.get("tokyo-trip-2027")
        if tokyo:
            tokyo["body_md"] = TOKYO_BODY
        wiki = self.nodes.get("llm-wiki-pattern")
        if wiki:
            wiki["body_md"] = WIKI_BODY
            self.revisions["llm-wiki-pattern"] = self._history(wiki)

    def _cluster_for(self, kind: str, title: str, i: int) -> str | None:
        lowered = title.lower()
        if kind == "person" and "доктор" not in lowered:
            return "c-people"
        for words, cid in ((("дмс", "анализ", "налог", "паспорт", "доктор", "декларац"), "c-health"), (("токио", "япон", "рамэн", "kenji", "белград"), "c-travel"),
                           (("ремонт", "плитк", "кухн", "посудомо", "балкон", "архитектор"), "c-home"), (("llm", "граф", "rag", "память", "wiki", "агент", "graph"), "c-ai"),
                           (("daedalus", "атлас"), "c-daedalus"), (("книг", "статья", "лекци", "long read", "цитата"), "c-reading"), (("бег", "марафон", "зал"), "c-sport"),
                           (("подписк", "бюджет", "стриминг"), "c-finance"), (("японский", "курс", "n4"), "c-lang")):
            if any(w in lowered for w in words):
                return cid
        if kind == "person":
            return "c-people"
        if i % 17 == 0:
            return None
        return CLUSTERS[(i * 5) % len(CLUSTERS)][0] if i % 3 else "c-projects"

    def _summary(self, kind: str, title: str) -> str:
        return {
            "person": "Карточка человека: где познакомились, о чём договаривались и что советовал.",
            "event": "Дата, место и что нужно сделать заранее; связано с календарём.",
            "decision": "Что выбрали, из каких вариантов и почему — чтобы не забыть контекст.",
            "quote": "Точная цитата с источником и тем, к чему она относится.",
            "file": "Документ с извлечёнными датами, номерами и сроками действия.",
            "image": "Картинка без подписи: распознанный текст и описание того, что на ней.",
            "link": "Сохранённая страница: тезисы и локальная копия текста.",
            "concept": "Синтетическая страница, собранная из нескольких источников.",
            "project": "Хаб проекта: мысли, ссылки, решения и задачи.",
        }.get(kind, "Короткая мысль, записанная как есть, с автотегами.") + ("" if len(title) < 60 else " Заголовок длинный, как у настоящей заметки.")

    def _body(self, node: dict, links: list[dict]) -> str:
        link_lines = "\n".join(f"- [[{n['title']}]] — {WHY[RELATIONS[i % len(RELATIONS)]]}." for i, n in enumerate(links))
        return (f"## Суть\n\n{node['summary']} Эта страница собрана Архивариусом из {max(1, len(node['raw_refs']))} исходников и "
                f"обновлялась {node['version']} раз.\n\n## Связанное\n\n{link_lines}\n- [[Страница, которой ещё нет]] — упомянута, но не создана.\n\n"
                "## Заметки\n\n1. Первое наблюдение, записанное со слов.\n2. Второе — с датой и местом.\n\n> Цитата из исходника, сохранённая дословно.\n")

    def _history(self, node: dict) -> list[dict]:
        """Revisions newest first, each holding the text before it, so a diff and an Undo are real."""
        out: list[dict] = []
        body = node["body_md"]
        for version in range(node["version"], 1, -1):
            previous = body.replace("\n## Заметки", f"\n## Заметки (версия {version - 1})", 1)
            if version % 2 == 0:
                previous = previous.replace("2. Второе — с датой и местом.\n", "")
            diff = "".join(difflib.unified_diff(previous.splitlines(keepends=True), body.splitlines(keepends=True), f"a/{node['slug']}.md", f"b/{node['slug']}.md", n=2))
            at = datetime.fromisoformat(node["updated_at"]) - timedelta(hours=(node["version"] - version) * 30)
            raw_id = node["raw_refs"][0] if node["raw_refs"] and version == node["version"] else None
            out.append({
                "id": _hex(f"rev:{node['slug']}:{version}"), "node_slug": node["slug"], "version": version, "diff_unified": diff, "prev_body_md": previous,
                "prev_title": node["title"], "prev_summary": node["summary"], "prev_aliases": node["aliases"], "prev_frontmatter": node["frontmatter"], "prev_sensitivity": node["sensitivity"],
                "actor": "agent" if version % 3 else "operator", "reason": "дополнено из голосовой заметки" if version % 3 else "поправлено вручную",
                "raw_id": raw_id, "created_at": iso(at),
            })
            body = previous
        return out

    def _build_edges(self, count: int) -> None:
        rng = self.rng
        slugs = list(self.nodes)
        named = [("llm-wiki-pattern", "daedalus-atlas-spec", "inspired_by", "Атлас построен по этому паттерну"), ("graphify", "llm-wiki-pattern", "supports", "детерминированный граф дополняет вики"),
                 ("tokyo-trip-2027", "alex-k", "recommended_by", "Алекс посоветовал Afuri в голосовой заметке"), ("daedalus-atlas-spec", "llm-wiki-pattern", "uses", "режим использует компиляцию вместо RAG")]
        for a, b, rel, why in named:
            if a in self.nodes and b in self.nodes:
                self._edge(a, b, rel, why)
        attempts = 0
        position = {slug: i for i, slug in enumerate(slugs)}
        while len(self.edges) < count and attempts < count * 4:
            attempts += 1
            a = slugs[rng.randrange(len(slugs))]
            # Clustered rather than uniform: most links stay inside a cluster, as a real graph's do.
            at = position[a]
            same = [s for s in slugs[max(0, at - 40): at + 40] if self.nodes[s]["cluster_id"] == self.nodes[a]["cluster_id"] and s != a]
            b = rng.choice(same) if same and rng.random() < 0.7 else slugs[rng.randrange(len(slugs))]
            if a == b:
                continue
            rel = RELATIONS[rng.randrange(len(RELATIONS))]
            self._edge(a, b, rel, f"{WHY[rel][0].upper()}{WHY[rel][1:]}: «{self.nodes[b]['title'][:48]}»")

    def _edge(self, a: str, b: str, relation: str, why: str, raw_id: str | None = None) -> dict:
        eid = _hex(f"edge:{a}:{b}:{relation}")
        edge = {"id": eid, "from_slug": a, "to_slug": b, "relation": relation, "why": why, "confidence": 0.9, "raw_id": raw_id, "created_at": iso(self.now - timedelta(hours=len(self.edges) % 500))}
        self.edges[eid] = edge
        return edge

    def _build_drops(self) -> None:
        rng = self.rng
        images = [r for r in self.raws.values() if r["mime"].startswith("image/")]
        audio = [r for r in self.raws.values() if r["mime"].startswith("audio/")]
        pdfs = [r for r in self.raws.values() if r["mime"] == "application/pdf"]
        slugs = list(self.nodes)
        texts = ["https://github.com/graphify-labs/graphify — посмотреть, как они строят граф", "Решили: на фартук плитка 60×60, мозаику не берём, дорого и долго класть",
                 "Сергей сказал, что к марафону надо начинать длинные пробежки с января", "«Память — это не склад, а процесс пересборки» — из лекции во вторник",
                 "Купить фильтр для посудомойки, модель в инструкции", "Идея для Атласа: показывать забытые заметки к активным проектам", "",
                 "Kenji recommended a jazz bar in Shimokitazawa, open after midnight"]
        for i in range(40):
            at = self.now - timedelta(minutes=3 + i * 47 + rng.randrange(0, 30))
            did = _hex(f"drop:{i}")
            if i == 1:
                status = "needs_clarification"
            elif i in (0, 2, 3):
                status = "processing"
            elif i in (4, 5):
                status = "queued"
            elif i in (6, 19):
                status = "failed"
            elif i in (11, 23):
                status = "needs_clarification"
            else:
                status = "done"
            raws: list[dict] = []
            text = texts[i % len(texts)]
            if i % 5 == 0:
                raws = [images[i % len(images)]]
            elif i % 5 == 1:
                raws = [audio[i % len(audio)]]
            elif i % 5 == 2 and i % 2 == 0:
                raws = [images[(i + 1) % len(images)], images[(i + 2) % len(images)], pdfs[i % len(pdfs)]]
            elif i % 5 == 3:
                raws = [pdfs[i % len(pdfs)]]
            if i == 1:
                raws = [audio[0]]
                text = ""
            if i == 0:
                raws = [images[0]]
                text = ""
            made = [slugs[(i * 11 + k) % len(slugs)] for k in range(1 + i % 3)]
            if i == 1:
                made = ["tokyo-trip-2027", "patched:alex-k"]
            if i == 0:
                made = ["patched:llm-wiki-pattern"]
            for raw in raws:
                raw["source_ref"] = raw["source_ref"] or f"drop:{did}"
            names = ["store", *(["extract"] if raws or "http" in text else []), "resolve", "compile", "link", "index"]
            trace = [host_step(name, "done", at + timedelta(seconds=k)) for k, name in enumerate(names)]
            clarification = None
            error = ""
            step = "done"
            if status == "processing":
                cut = 2 + i
                trace = trace[:cut]
                trace[-1]["status"] = "running"
                trace[-1]["ms"] = None
                step = trace[-1]["step"]
                made = made if any(t["step"] == "compile" for t in trace[:-1]) else []
            elif status == "queued":
                trace, made, step = [], [], "queued"
            elif status == "failed":
                trace = trace[:2] + [host_step("failed", "failed", at + timedelta(seconds=2))]
                made, step, error = [], "extract", "the file could not be decoded (truncated PNG stream)"
            elif status == "needs_clarification":
                trace = [*trace[:-1], host_step("clarify", "running", at + timedelta(seconds=len(trace)))]
                step = "clarify"
                question = ("Создать напоминание в календаре Daedalus на 10 января («Проверить билеты в Токио»)?" if i == 1
                            else "Это та же Марина, что и архитектор с выставки, или другой человек?" if i == 11 else "В заметке две даты дедлайна — какая верная?")
                # The host's option ids and English labels: calendar/wiki/discard when a date was found,
                # apply/discard otherwise; the app says them in the reader's language by id.
                options = ([{"id": "calendar", "label": "Add to the calendar"}, {"id": "wiki", "label": "Only the wiki"}, {"id": "discard", "label": "Discard"}] if i == 1
                           else [{"id": "apply", "label": "Apply"}, {"id": "discard", "label": "Discard"}])
                clarification = {"question": question, "options": options, "free_text": True, "default": options[0]["id"], "context": {"date": "2027-01-10"} if i == 1 else {}, "answered": None}
            self.drops[did] = {
                "id": did, "raw_id": raws[0]["id"] if raws else None, "author_input": text, "status": status, "step": step, "trace": trace,
                "clarification": clarification, "created_nodes": made, "error": error, "created_at": iso(at), "updated_at": iso(at + timedelta(seconds=len(trace))),
                "_raws": [r["id"] for r in raws], "_posted": None,
            }

    def _build_lint(self) -> None:
        slugs = [s for s in self.nodes]
        kinds = ["conflict"] * 6 + ["orphan"] * 8 + ["duplicate"] * 6 + ["stale"] * 5
        for i, kind in enumerate(kinds):
            a = slugs[(i * 13 + 2) % len(slugs)]
            b = slugs[(i * 29 + 5) % len(slugs)] if kind in ("conflict", "duplicate") else None
            if i == 0:
                a, b = "tokyo-trip-2027", "alex-k"
            payload = {"conflict": {"claim_a": "Поездка весной 2027", "claim_b": "Поездка осенью 2026", "field": "date", "raw_a": None, "raw_b": None},
                       "orphan": {"suggested": [{"slug": slugs[(i + 40) % len(slugs)], "relation": "supports", "why": "та же тема другими словами"}]},
                       "duplicate": {"similarity": 0.91, "shared_aliases": ["Марина"]},
                       "stale": {"fact": "Полис действует до 31 декабря", "as_of": "2025-12-31", "reason": "срок прошёл"}}[kind]
            lid = _hex(f"lint:{i}")
            self.lint[lid] = {"id": lid, "kind": kind, "primary_slug": a, "secondary_slug": b, "payload": payload, "status": "open",
                              "created_at": iso(self.now - timedelta(hours=i * 5)), "resolved_at": None}

    def _count_clusters(self) -> None:
        for cluster in self.clusters:
            cluster["node_count"] = sum(1 for n in self.live() if n["cluster_id"] == cluster["id"])
        self.clusters.sort(key=lambda c: (-c["node_count"], c["name"]))

    # -- views -----------------------------------------------------------------------------------

    def live(self) -> list[dict]:
        return [n for n in self.nodes.values() if not n["deleted_at"]]

    @staticmethod
    def row(node: dict) -> dict:
        return {k: v for k, v in node.items() if k not in NODE_ROW_DROP}

    @staticmethod
    def lite(node: dict) -> dict:
        return {"slug": node["slug"], "title": node["title"], "kind": node["kind"], "sensitivity": node["sensitivity"]}

    def raw_row(self, raw: dict) -> dict:
        out = {k: v for k, v in raw.items() if k != "ocr_json"}
        out["extracted_text"] = raw["extracted_text"][:400]
        return out

    def drop_view(self, drop: dict) -> dict:
        self._advance(drop)
        out = {k: v for k, v in drop.items() if not k.startswith("_")}
        out["raws"] = [self.raw_row(self.raws[r]) for r in drop["_raws"] if r in self.raws]
        # As the host: a drop kept without being read says why from its last "kept" step, else null.
        out["unread"] = drop.get("_unread") if drop.get("step") == "kept" else None
        nodes = []
        for entry in drop["created_nodes"]:
            action = "patched" if entry.startswith("patched:") else "created"
            slug = entry.removeprefix("patched:")
            node = self.nodes.get(slug)
            if node is None or node["deleted_at"]:
                nodes.append({"slug": slug, "title": node["title"] if node else slug, "kind": node["kind"] if node else "thought", "action": action, "version": 0, "deleted": True})
            else:
                nodes.append({"slug": slug, "title": node["title"], "kind": node["kind"], "action": action, "version": node["version"]})
        out["nodes"] = nodes
        # As the host: the model that read a finished drop and what it cost, summed from its calls.
        out["spend"] = ({"preset": "deepseek.flash", "model": "deepseek-flash", "billing": "metered", "calls": 1, "input_tokens": 3120,
                         "output_tokens": 540, "cost_usd": 0.0011, "vision": None} if drop["status"] == "done" and drop["created_nodes"] else None)
        out["imported"] = False
        return out

    compile_held: bool = False

    def compile_view(self, job: str = "") -> dict:
        """As the host's ``AtlasService.compile_view``: the models, today's spend, the queue and the pause."""
        drops = list(self.drops.values())
        waiting = sum(1 for d in drops if d["status"] == "queued")
        model = ATLAS_MODEL
        done = sum(1 for d in drops if d["status"] == "done" and d["created_nodes"])
        view = {"compiler": model, "vision": {**model, "chosen_by": "vision"},
                "today": {"usd": round(0.0011 * done, 4), "tokens": 3660 * done, "calls": done, "unpriced": 0},
                "caps": {"usd_per_day": 1.0, "usd_per_import": 3.0, "confirm_import_usd": 0.5},
                "queue": {"waiting": waiting, "compiling": 0, "concurrency": 2, "eta_seconds": waiting * 10 if waiting else None},
                "measured": {"usd_per_drop": 0.0011, "tokens_per_drop": 3660, "measured": True, "drops_per_minute": 6.0},
                "paused": {"reason": "operator"} if self.compile_held else None}
        if job:
            view["import"] = {"job": job, "drops": 0, "compiled": 0, "waiting": 0, "usd": 0.0, "tokens": 0}
        return view

    def _advance(self, drop: dict) -> None:
        """A drop posted in this run compiles by the clock: a step every 0.7 s after a short queue."""
        posted = drop.get("_posted")
        if posted is None or drop["status"] in ("done", "failed", "needs_clarification"):
            return
        elapsed = (datetime.now(UTC) - posted).total_seconds()
        plan = drop["_plan"]
        reached = int(max(0.0, elapsed - 0.4) / 0.7)
        if elapsed < 0.4:
            return
        drop["status"] = "processing"
        shown = plan[: min(reached + 1, len(plan))]
        trace = copy.deepcopy(shown)
        for entry in trace[:-1]:
            entry["status"] = "done"
        finished = reached >= len(plan)
        trace[-1]["status"] = "done" if finished else "running"
        drop["trace"] = trace
        drop["step"] = trace[-1]["step"]
        drop["updated_at"] = iso(datetime.now(UTC))
        drop["created_nodes"] = drop["_made"] if any(t["step"] == "compile" and t["status"] == "done" for t in trace) else []
        if finished:
            if drop["_ask"] and drop["clarification"] is None:
                drop["status"] = "needs_clarification"
                drop["step"] = "clarify"
                drop["clarification"] = {"question": "Найдена дата — создать напоминание в календаре Daedalus?", "options": [{"id": "calendar", "label": "Add to the calendar"}, {"id": "wiki", "label": "Only the wiki"}, {"id": "discard", "label": "Discard"}],
                                         "free_text": True, "default": "calendar", "context": {}, "answered": None}
                drop["trace"].append(host_step("clarify", "running", datetime.now(UTC)))
            else:
                drop["status"] = "done"
                drop["step"] = "done"

    def status(self) -> dict:
        drops = [self.drop_view(d) for d in self.drops.values()]
        compiling = sum(1 for d in drops if d["status"] in ("queued", "processing"))
        asking = sum(1 for d in drops if d["status"] == "needs_clarification")
        # As the host: only a real question needs the operator; a conflict is an entry of the journal.
        needs = asking
        kinds = {k: 0 for k in KINDS}
        for n in self.live():
            kinds[n["kind"]] += 1
        state = "needs_you" if needs else "compiling" if compiling else "idle"
        recent = sorted(self.live(), key=lambda n: n["updated_at"], reverse=True)[:8]
        return {
            "counts": {"nodes": len(self.live()), "edges": len(self.live_edges()), "raws": len(self.raws), "drops_open": compiling + asking, "needs_you": needs,
                       "lint_open": sum(1 for i in self.lint.values() if i["status"] == "open"), "clusters": len(self.clusters)},
            "kinds": kinds,
            "archivist": {"state": state, "compiling": compiling, "needs_you": needs, "detail": ""},
            "clusters": self.clusters[:12],
            "recent": [{**self.lite(n), "updated_at": n["updated_at"]} for n in recent],
            "sources": {"telegram": "active", "calendar": "ok"},
            "compile": self.compile_view(),
        }

    def live_edges(self) -> list[dict]:
        live = {n["slug"] for n in self.live()}
        return [e for e in self.edges.values() if e["from_slug"] in live and e["to_slug"] in live]

    # -- the routes ------------------------------------------------------------------------------

    empty = False
    blank = False
    helper_waiting = False
    offer_telegram = True
    """The brief's one-time offer to go to Telegram: a bot is connected and the operator has not answered."""
    chat_actions: dict[str, list[dict]]
    """What the Archivist offered under its latest answer, per conversation; pressed ones carry ``done``."""

    def answer(self, method: str, path: str, query: str, body: object) -> tuple[int, str, str | bytes] | None:
        """``(status, content type, body)`` for an Atlas route, or ``None`` for one this does not own
        (the Telegram routes are another stub's)."""
        method = method.upper()
        if not path.startswith("/api/atlas"):
            return None
        q = {k: v for k, v in parse_qs(query).items()}
        one = {k: v[-1] for k, v in q.items()}
        parts = path.split("/")[3:]
        if method != "GET":
            self.writes.append((method, path, body if not isinstance(body, dict) or "multipart" not in body else {"multipart": True}))
        if parts[:1] == ["telegram"]:
            return self.telegram.answer(method, parts[1:], one, body)
        head = parts[0] if parts else ""
        # ``empty``: the stream of a first evening, with nothing dropped yet, which the drops page's first
        # screen is checked against (check_atlas_drops sets it on the shared stub for its own part).
        if self.empty and head == "drops" and len(parts) == 1 and method == "GET":
            return _ok({"items": [], "next": None})
        # ``blank``: an empty vault, nothing dropped, nothing filed: the mode's first screen at every place.
        if self.blank and method == "GET" and (head in ("drops", "nodes", "search", "lint") and len(parts) == 1):
            return _ok({"items": [], "next": None, "total": 0, "counts": {"conflict": 0, "orphan": 0, "duplicate": 0, "stale": 0}, "run": self.lint_run})
        if self.blank and head == "status" and method == "GET":
            view = self.status()
            view["counts"] = {k: 0 for k in view["counts"]}
            view.update(clusters=[], recent=[], kinds={k: 0 for k in KINDS}, archivist={"state": "idle", "compiling": 0, "needs_you": 0, "detail": ""})
            return _ok(view)
        if head == "status" and method == "GET":
            return _ok(self.status())
        if head == "compile":
            if parts[1:] == [] and method == "GET":
                return _ok(self.compile_view(one.get("job", "")))
            if parts[1:] == ["pause"] and method == "POST":
                self.compile_held = True
                return _ok(self.compile_view())
            if parts[1:] == ["continue"] and method == "POST":
                self.compile_held = False
                return _ok(self.compile_view())
            if parts[1:] == ["estimate"] and method == "GET":
                n = int(one.get("messages", "0") or 0)
                view = self.compile_view()
                return _ok({"messages": n, "compiler": view["compiler"], "usd": round(0.0011 * n, 4), "tokens": 3660 * n, "measured": True,
                            "usd_per_drop": 0.0011, "minutes": n // 6, "confirm": 0.0011 * n > 0.5, "threshold_usd": 0.5})
        if head == "drops":
            return self._drops(method, parts[1:], one, body)
        if head == "nodes" and parts[1:] == ["retitle"] and method == "POST":
            # As the host: pages titled by a stored file's path renamed to what the file is.
            changed = []
            for node in self.live():
                if re.match(r"^[0-9a-f]{24}-", node["title"]):
                    before = node["title"]
                    node["title"] = before.split("-", 1)[1]
                    changed.append({"slug": node["slug"], "before": before, "title": node["title"], "version": node["version"]})
            return _ok({"changed": changed})
        if head == "nodes" and len(parts) == 2 and method == "GET" and parts[1] in self.episode_pages:
            return _ok(self.episode_pages[parts[1]])
        if head == "nodes":
            return self._nodes(method, parts[1:], q, one, body)
        if head == "search" and method == "GET":
            return _ok(self.search(one.get("q", ""), q.get("kind"), int(one.get("limit", "12"))))
        if head == "links" and method == "GET":
            items = [{**self.lite(n), "aliases": n["aliases"]} for n in self.live()]
            return _ok({"items": items, "version": _hex(str(len(items)) + max(n["updated_at"] for n in self.live()))})
        if head == "files":
            return self._files(method, parts[1:], body)
        if head == "raw":
            return self._raw_route(method, parts[1:], one)
        if head == "graph" and method == "GET":
            answer = self.graph(one, q)
            return _ok(answer) if answer is not None else _err(404, f"No page {one.get('focus')}")
        if head == "clusters":
            if method == "GET":
                return _ok({"items": self.clusters})
            if parts[1:] == ["recompute"]:
                return _ok({"started": True}, 202)
        if head == "edges":
            if method == "POST" and isinstance(body, dict):
                if not str(body.get("why", "")).strip():
                    return _err(400, "An edge needs a why")
                return _ok(self._edge(body["from_slug"], body["to_slug"], body.get("relation", "mentions"), body["why"]), 201)
            if method == "DELETE" and len(parts) == 2:
                return _ok({"deleted": self.edges.pop(parts[1], None) is not None})
        if head == "lint":
            return self._lint(method, parts[1:], one, body)
        if head == "serendipity" and method == "GET":
            picks = [n for n in self.live() if n["kind"] in ("link", "concept")][:2]
            return _ok({"items": [{"node": self.row(n), "because": "4 месяца назад сохранено, а сегодня всплыло в дропе про граф", "related": self.lite(self.nodes["llm-wiki-pattern"])} for n in picks]})
        if head == "chat":
            if self.blank and parts[1:] == []:
                # The first evening: a conversation of its own, empty, made at the first opening.
                if method == "POST":
                    self.chat_messages.setdefault("a71a5a0000ff", [])
                view = {"session_id": "a71a5a0000ff" if "a71a5a0000ff" in self.chat_messages else "", "model": "opus", "model_name": "Claude Opus 5", "billing": "metered", "usd_in": 5.0, "usd_out": 25.0, "busy": False}
                return _ok(view)
            if parts[1:2] == ["actions"]:
                # As the host: what the Archivist offered under its latest answer (SuggestNext), and pressing one.
                offered = self.chat_actions.setdefault(one.get("session", ""), [
                    {"id": "a1", "kind": "calendar", "title": "Проверить билеты в Токио", "date": "2027-01-10", "page": "tokyo-trip-2027", "done": None},
                    {"id": "a2", "kind": "page", "title": "Итог про поездку", "done": None},
                ] if one.get("session") == "a71a5a000001" else [])
                if method == "GET":
                    return _ok({"actions": offered, "at": iso(datetime.now(UTC)) if offered else None})
                action = next((a for a in offered if a["id"] == (parts[2] if len(parts) > 2 else "")), None)
                if action is None or action["done"]:
                    return _err(409, "that action is no longer offered")
                action["done"] = {"event_id": "ev-stub"} if action["kind"] == "calendar" else {"slug": "itog-pro-poezdku"}
                return _ok({"action": action})
            if parts[1:] == ["replace"] and method == "POST":
                self.chat_session = _hex(f"chat:{len(self.writes)}")
                self.chat_messages[self.chat_session] = []
                return _ok({"session_id": self.chat_session})
            if method == "POST":
                if not self.chat_session:
                    self.chat_session = "a71a5a000001"
                    self.chat_messages[self.chat_session] = self.seed_chat()
                return _ok({"session_id": self.chat_session})
            if method == "GET":
                # As the host: the model that answers and its price per million tokens, shown in the chip.
                return _ok({"session_id": self.chat_session, "model": "opus", "model_name": "Claude Opus 5", "billing": "metered", "usd_in": 5.0, "usd_out": 25.0, "busy": False})
        assistant = self._assistant(method, head, parts[1:], one, body)
        if assistant is not None:
            return assistant
        if head == "export" and method == "GET":
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                for node in self.live():
                    if node["sensitivity"] != "sensitive" or one.get("include_sensitive") == "1":
                        archive.writestr(f"wiki/{node['slug']}.md", node["body_md"])
            return 200, "application/zip", buffer.getvalue()
        if head == "vault" and parts[1:] == ["reindex"] and method == "POST":
            self.reindexed += 1
            return _ok({"started": True}, 202)
        if head == "vault" and method == "GET":
            return _ok({"path": "/data/state/atlas", "pages": len(self.live()), "raws": len(self.raws), "bytes": sum(r["size"] for r in self.raws.values())})
        return _err(404, f"no such Atlas route: {method} {path}")

    # -- the assistant's day: Today, nudges, the journal and its runs, people, the timeline ------------

    def _page_ref(self, slug: str) -> dict:
        node = self.nodes[slug]
        return {"slug": slug, "title": node["title"], "sensitivity": node["sensitivity"], "role": "", "archived": False}

    def _people(self) -> list[dict]:
        people = [n for n in self.live() if n["kind"] == "person"]
        out = []
        for i, n in enumerate(sorted(people, key=lambda n: n["updated_at"], reverse=True)):
            out.append({"slug": n["slug"], "title": n["title"], "summary": n["summary"], "aliases": n["aliases"], "last_seen_at": n["updated_at"],
                        "mentions_30d": (i * 7) % 13, "open_threads": 1 if i % 4 == 0 else 0, "wish": "раз в месяц созваниваться" if i % 5 == 1 else None})
        return out

    def _episodes(self) -> list[dict]:
        """Three months of the operator's notes as the host seals them: a month episode over its weeks."""
        if self._sealed is not None:
            return self._sealed
        people = self._people()[:6]
        out: list[dict] = []
        months = [("2026-09", "Сентябрь: ремонт кухни начался, Марина прислала смету, купили плитку"),
                  ("2026-10", "Октябрь: решили про Токио весной, Алекс советовал рамэн, первые пробежки по выходным"),
                  ("2026-11", "Ноябрь: импорт Избранного, визовые документы, кухня почти готова")]
        for m, (month, summary) in enumerate(months):
            start = datetime.fromisoformat(f"{month}-01T00:00:00+00:00")
            weeks = []
            for w in range(4):
                week_from = start + timedelta(days=7 * w)
                slug = f"week-{month}-{w + 1}"
                weeks.append({"slug": slug, "title": f"Неделя {w + 1}, {month}", "level": "week", "period_from": week_from.date().isoformat(),
                              "period_to": (week_from + timedelta(days=6)).date().isoformat(), "summary": f"{summary.split(':')[0]}, неделя {w + 1}: {['созвоны и смета', 'закупки и доставка', 'заметки и ссылки', 'итоги и планы'][w]}",
                              "raw_count": 9 + 3 * w + m, "parent_slug": f"month-{month}", "children": [], "people": [{"slug": p["slug"], "title": p["title"]} for p in people[w:w + 2]]})
            out.append({"slug": f"month-{month}", "title": summary.split(":")[0], "level": "month", "period_from": start.date().isoformat(),
                        "period_to": (start + timedelta(days=29)).date().isoformat(), "summary": summary, "raw_count": sum(w["raw_count"] for w in weeks),
                        "parent_slug": None, "children": [w["slug"] for w in weeks], "people": [{"slug": p["slug"], "title": p["title"]} for p in people[:3]]})
            out.extend(weeks)
        # Each episode is a page of role ``episode`` on the host; read by its slug here, kept out of the wiki's
        # listings so the vault's counts stay what the other checks count.
        first = next(iter(self.nodes.values()))
        self.episode_pages = {e["slug"]: {**first, "id": _hex(e["slug"]), "slug": e["slug"], "title": e["title"], "kind": "event", "summary": e["summary"], "role": "episode",
                                          "body_md": f"## {e['title']}\n\n{e['summary']}.\n\n> Марина: смету пришлю к пятнице, плитка 30×60 серая\n\n> Алекс: в Сибуе обязательно Afuri",
                                          "aliases": [], "deleted_at": None, "sensitivity": "normal"} for e in out}
        self._sealed = out
        return out

    def _today(self) -> dict:
        trip = "tokyo-trip-2027" if "tokyo-trip-2027" in self.nodes else next(iter(self.nodes))
        llm = "llm-wiki-pattern" if "llm-wiki-pattern" in self.nodes else trip
        in2 = (self.now + timedelta(days=2)).date().isoformat()
        items = [
            {"section": "date", "on": in2, "what": "Проверить визу и билеты в Токио", "yearly": False, "page": self._page_ref(trip)},
            {"section": "event", "on": (self.now + timedelta(days=1)).date().isoformat(), "title": "Созвон с Мариной по кухне", "source": "calendar"},
            {"section": "reminder", "at": iso(self.now + timedelta(hours=3)), "text": "Забрать плитку из пункта выдачи", "page": None},
            {"section": "thread", "what": "Собрать всё про LLM-вики в одну страницу", "since": (self.now - timedelta(days=17)).date().isoformat(), "page": self._page_ref(llm)},
            {"section": "overnight", "counts": {"filed": 12, "linked": 5, "merged": 2}},
        ]
        brief = {"date": self.now.date().isoformat(), "items": items, "text_md": "", "prepared_at": iso(self.now - timedelta(hours=2)), "model": "", "cost_usd": 0.0,
                 "headline": "даты: 2 · напоминания: 1", "offer_telegram": self.offer_telegram}
        nudges = [n for n in self._nudges().values() if n["status"] in ("shown", "queued")][:3]
        entries = self._journal()[:3]
        muted = {m["subject"] for m in self._mutes}
        review = {"from": (self.now - timedelta(days=7)).date().isoformat(), "to": self.now.date().isoformat(), "at": iso(self.now - timedelta(days=1)),
                  "added": {"pages": 9, "episodes": 4, "drops": 31}, "settled": {"merged": 2, "linked": 5}, "pages": [self._page_ref(trip), self._page_ref(llm)],
                  "threads": [], "people": [],
                  "dismissed": [d for d in [{"kind": "synthesis", "n": 4}, {"kind": "person", "n": 2}] if f"kind:{d['kind']}" not in muted]}
        return {"brief": brief, "review": review, "nudges": nudges, "did": {"run_id": "run-night-1", "at": iso(self.now - timedelta(hours=6)), "summary": "Ночью свёл 12 страниц и связал 5",
                                                            "entries": [{"id": e["id"], "at": e["at"], "action": e["action"], "summary": e["summary"]} for e in entries]},
                "state": {"compiling": self.status()["archivist"]["compiling"], "unsettled": 7,
                          "spend": {"compile_today": 0.21, "life_24h": 0.04, "caps": {"compile": 1.0, "life": 0.25}}, "next_run_at": iso(self.now + timedelta(hours=9))}}

    def _nudges(self) -> dict:
        if self._nudge_rows is None:
            trip = "tokyo-trip-2027" if "tokyo-trip-2027" in self.nodes else next(iter(self.nodes))
            people = self._people()
            rows = [
                {"id": "n1", "kind": "date", "subject_key": f"date:{trip}", "title": "Послезавтра: проверить визу и билеты в Токио", "body": "До вылета меньше трёх месяцев, а виза ещё не оформлена.",
                 "pages": [self._page_ref(trip)], "action": {"type": "open", "link": f"/app/atlas/memory/pages/{trip}"}, "score": 1.4, "status": "shown",
                 "due_at": iso(self.now), "created_at": iso(self.now - timedelta(hours=2)), "sensitive": False},
                {"id": "n2", "kind": "synthesis", "subject_key": "synthesis:llm", "title": "Пять заметок про LLM-вики можно свести в одну страницу",
                 "body": "За две недели вы сохранили пять ссылок и две мысли об одном и том же.", "pages": [], "action": {"type": "collect", "title": "LLM-вики"},
                 "score": 1.1, "status": "shown", "due_at": iso(self.now), "created_at": iso(self.now - timedelta(hours=2)), "sensitive": False},
            ]
            if people:
                rows.append({"id": "n3", "kind": "person", "subject_key": f"person:{people[1]['slug'] if len(people) > 1 else people[0]['slug']}",
                             "title": f"Давно не общались: {people[1]['title'] if len(people) > 1 else people[0]['title']}", "body": "Вы хотели созваниваться раз в месяц, последний раз — шесть недель назад.",
                             "pages": [], "action": {"type": "ask"}, "score": 0.9, "status": "shown", "due_at": iso(self.now), "created_at": iso(self.now - timedelta(hours=2)), "sensitive": False})
            self._nudge_rows = {r["id"]: r for r in rows}
        return self._nudge_rows

    def _journal(self) -> list[dict]:
        if self._journal_rows is None:
            slugs = [n["slug"] for n in self.live()][:12]
            what = [("merged", "Свёл две страницы про рамэн в Сибуе в одну"), ("linked", "Связал «Ремонт кухни» со сметой Марины"), ("settled", "Уточнил, к чему относится заметка про плитку"),
                    ("sealed", "Записал эпизод недели: закупки и доставка"), ("moved", "Переложил «Виза в Японию» под «Поездка в Токио»"), ("archived", "Убрал в архив устаревший план на осень 2026")]
            self._journal_rows = [{"id": f"j{i + 1}", "run_id": "run-night-1" if i < 4 else "run-material-1", "at": iso(self.now - timedelta(hours=5 + i)), "actor": "assistant",
                                   "action": action, "summary": summary, "slugs": slugs[i:i + 2], "undone_at": None, "can_undo": True} for i, (action, summary) in enumerate(what)]
        return self._journal_rows

    def _runs(self) -> dict:
        runs = [{"id": "run-night-1", "wake": "night", "job": "settle", "started_at": iso(self.now - timedelta(hours=6)), "finished_at": iso(self.now - timedelta(hours=5, minutes=52)),
                 "status": "done", "calls": 4, "cost_usd": 0.031, "summary": "Ночной проход: свёл 12 страниц, связал 5, записал 2 эпизода"},
                {"id": "run-material-1", "wake": "material", "job": "episodes", "started_at": iso(self.now - timedelta(hours=11)), "finished_at": iso(self.now - timedelta(hours=10, minutes=58)),
                 "status": "done", "calls": 1, "cost_usd": 0.004, "summary": "Новое: разложил 9 заметок из Telegram"},
                {"id": "run-weekly-1", "wake": "weekly", "job": "review", "started_at": iso(self.now - timedelta(days=3)), "finished_at": iso(self.now - timedelta(days=3)),
                 "status": "idle", "calls": 0, "cost_usd": 0.0, "summary": ""}]
        return {"runs": runs, "next_run_at": iso(self.now + timedelta(hours=9)), "running": None, "spend_24h": {"usd": 0.035, "tokens": 41_000, "calls": 5, "unpriced": 0, "by_purpose": {"atlas.life.settle": {"usd": 0.031, "tokens": 36_000, "calls": 4}}}, "cap": {"usd": 0.25, "tokens": 400_000, "on": True}}

    _sealed: list[dict] | None = None
    _nudge_rows: dict | None = None
    _journal_rows: list[dict] | None = None

    def _assistant(self, method: str, head: str, rest: list[str], one: dict, body: object) -> tuple[int, str, str | bytes] | None:
        """Today, nudges, the journal and runs, people and the timeline, at the shapes the host serves."""
        sent = body if isinstance(body, dict) else {}
        if head == "today":
            if self.blank:
                return _ok({"brief": None, "nudges": [], "did": None, "state": {"compiling": 0, "unsettled": 0, "spend": {"compile_today": 0.0, "life_24h": 0.0, "caps": {"compile": 1.0, "life": 0.25}}, "next_run_at": None}})
            if not rest and method == "GET":
                return _ok(self._today())
            if rest == ["brief"] and method == "POST":
                return _ok({"brief": self._today()["brief"]})
            if rest == ["brief", "telegram"] and method == "POST":
                # As the host: answered once, either way, and never offered again.
                self.offer_telegram = False
                return _ok({"brief_telegram": bool(sent.get("on")), "offer_telegram": False})
        if head == "nudges":
            rows = self._nudges()
            if rest == ["mutes"] and method == "GET":
                return _ok({"mutes": self._mutes})
            if rest == ["mutes"] and method == "POST":
                # As the host: only a whole kind is muted here, from the weekly review's list.
                if not str(sent.get("subject") or "").startswith("kind:"):
                    return _err(422, "only a kind is muted here")
                self._mutes.append({"subject": str(sent["subject"]), "reason": str(sent.get("reason") or ""), "created_at": iso(datetime.now(UTC))})
                return _ok({"mutes": self._mutes}, 201)
            if rest[:1] == ["mutes"] and len(rest) == 2 and method == "DELETE":
                if not any(m["subject"] == rest[1] for m in self._mutes):
                    return _err(404, "no such mute")
                self._mutes = [m for m in self._mutes if m["subject"] != rest[1]]
                return _ok({"mutes": self._mutes})
            if not rest and method == "GET":
                return _ok({"nudges": [] if self.blank else [n for n in rows.values() if n["status"] == (one.get("status") or n["status"]) and n["status"] in ((one.get("status"),) if one.get("status") else ("shown", "queued"))]})
            if len(rest) == 2 and rest[1] == "act" and method == "POST":
                nudge = rows.get(rest[0])
                if nudge is None:
                    return _err(404, "no such nudge")
                if nudge["status"] not in ("shown", "queued"):
                    return _err(409, "already answered")
                choice = sent.get("choice")
                nudge["status"] = {"do": "done", "later": "later", "never": "never"}.get(str(choice), "shown")
                if choice == "never":
                    self._mutes.append({"subject": nudge["subject_key"], "reason": "never", "created_at": iso(datetime.now(UTC))})
                result = None
                if choice == "do":
                    kind = nudge["action"].get("type")
                    result = {"type": "opened", "link": nudge["action"].get("link")} if kind == "open" else {"type": "asked" if kind == "ask" else "collected", "link": "/app/atlas/chat", "session_id": self.chat_session}
                return _ok({"nudge": nudge, "resolution": nudge["status"], **({"result": result} if result else {})})
        if head == "journal":
            rows = [] if self.blank else self._journal()
            if not rest and method == "GET":
                picked = [r for r in rows if not one.get("run") or r["run_id"] == one["run"]]
                return _ok({"entries": picked, "next": None})
            if len(rest) == 2 and rest[1] == "undo" and method == "POST":
                entry = next((r for r in rows if r["id"] == rest[0]), None)
                if entry is None:
                    return _err(404, "no such entry")
                if entry["undone_at"]:
                    return _err(409, "already undone")
                entry["undone_at"] = iso(datetime.now(UTC))
                return _ok({"entry": entry, "reverted": entry["slugs"]})
        if head == "enrich" and not rest and method == "POST":
            # As the host: the link-only pages looked up again, each patched from what its link holds.
            return _ok({"pages": [{"slug": "llm-wiki-pattern", "looked_up": [], "patched": True}], "asked": 1})
        if head == "import" and len(rest) == 2 and rest[1] == "days" and method == "GET":
            return _ok({"job": rest[0], "days": [{"day": "2026-03-14", "messages": 23}, {"day": "2026-03-15", "messages": 9}]})
        if head == "import" and len(rest) == 2 and rest[1] == "dry-run" and method == "POST":
            # As the host: one day filed as a batch would be, written nowhere.
            day = str(sent.get("day") or "2026-03-14")
            messages = [{"ref": f"m{i}", "drop_id": f"d{i}", "at": f"{day}T0{i}:10:00+00:00", "text": text} for i, text in enumerate(
                ["Марина прислала смету на кухню", "Плитка 30×60 серая, Леруа", "Позвонить Алексу про Токио", "Ссылка: LLM wiki pattern"])]
            return _ok({"job": rest[0], "day": day, "days": 2, "of_day": 23, "dry_run": True, "messages": messages,
                        "episode": {"title": f"День {day}", "summary_md": "Кухня и планы на Токио", "quotes": [{"item": "m0", "quote": "смету на кухню"}]},
                        "pages": [{"action": "patch", "title": "Ремонт кухни", "slug": "remont-kuhni", "items": ["m0", "m1"]},
                                  {"action": "create", "title": "Плитка для кухни", "kind": "decision", "summary": "Серая 30×60", "items": ["m1"]}],
                        "episode_only": ["m2"], "edges": [], "dates": [], "threads": [], "wishes": [],
                        "looked_up": [{"item": "m3", "url": "https://example.org/llm-wiki", "kind": "web", "status": "read", "title": "LLM wiki pattern", "note": "",
                                       "continuation": 0, "chars": 4200, "raw_path": ""},
                                      {"item": "m2", "url": "https://www.threads.com/@someone", "kind": "social", "status": "login", "title": "",
                                       "note": "not readable without sign-in", "continuation": 0, "chars": 0, "raw_path": ""}],
                        "spend": {"preset": "deepseek.flash", "model": "deepseek-flash", "billing": "metered", "calls": 1, "input_tokens": 9000, "output_tokens": 900, "cost_usd": 0.0038, "vision": False}})
        if head == "runs" and method == "GET":
            return _ok({"runs": [], "next_run_at": None, "running": None, "spend_24h": {"usd": 0.0, "tokens": 0, "calls": 0, "unpriced": 0, "by_purpose": {}}, "cap": {"usd": 0.25, "tokens": 400_000, "on": True}} if self.blank else self._runs())
        if head == "life" and rest == ["run"] and method == "POST":
            return _ok({"run_id": "run-now"}, 202)
        if head == "people" and method == "GET":
            people = [] if self.blank else self._people()
            query = (one.get("query") or "").casefold()
            return _ok({"people": [p for p in people if not query or query in p["title"].casefold()], "next": None})
        if head == "timeline" and method == "GET":
            episodes = [] if self.blank else self._episodes()
            if one.get("person"):
                episodes = [e for e in episodes if any(p["slug"] == one["person"] for p in e["people"])]
            return _ok({"episodes": episodes})
        if head == "removals":
            return self._removals(method, rest, one, sent)
        if head == "sources" and not rest and method == "GET":
            return _ok(self._sources(one))
        if head == "vocabulary" and method == "GET":
            counts = self.status()["kinds"]
            return _ok({"kinds": [{"word": k, "label_ru": k, "label_en": k, "count": counts.get(k, 0), "canonical": None, "status": "active"} for k in KINDS],
                        "relations": [{"word": r, "label_ru": r, "label_en": r, "inverse": None, "count": 0} for r in RELATIONS]})
        return None

    def _sources(self, one: dict) -> dict:
        """Sources → All as the host lists it: every raw, what it is, where from, the pages citing it, read or not."""
        def group(raw: dict) -> str:
            mime = raw["mime"]
            return ("image" if mime.startswith("image/") else "voice" if mime.startswith("audio/") else "link" if raw.get("source_kind") == "web"
                    else "message" if mime.startswith("text/") else "document")

        def origin(raw: dict) -> dict:
            ref = str(raw.get("source_ref") or "")
            if ref.startswith("tg:"):
                return {"kind": "telegram", "where": ref.split(":")[1]}
            if ref.startswith("http"):
                return {"kind": "web", "where": ref.split("/")[2]}
            return {"kind": "drop", "where": ""}

        rows = [] if self.blank else sorted(self.raws.values(), key=lambda r: r["created_at"], reverse=True)
        needle = str(one.get("q") or "").casefold()
        found = [r for r in rows if not needle or needle in (r["name"] + r.get("source_ref", "") + r.get("extracted_text", "")).casefold()]
        groups: dict[str, int] = {}
        for raw in found:
            groups[group(raw)] = groups.get(group(raw), 0) + 1
        if one.get("group"):
            found = [r for r in found if group(r) == one["group"]]
        citing: dict[str, list[dict]] = {}
        for node in self.live():
            for ref in node.get("raw_refs") or []:
                citing.setdefault(str(ref), []).append({"slug": node["slug"], "title": node["title"]})
        items = [{"id": r["id"], "group": group(r), "name": (str(r.get("source_ref") or "") if group(r) == "link" and str(r.get("source_ref") or "").startswith("http")
                                                            else " ".join(str(r.get("extracted_text") or "").split())[:140] if group(r) == "message" else "") or r["name"], "mime": r["mime"], "size": r["size"], "at": r["created_at"], "origin": origin(r),
                  "state": "unread" if i % 7 == 3 else "set_aside" if i % 11 == 5 else "read",
                  "pages": (citing.get(r["id"]) or citing.get(r["path"]) or [])[:3],
                  "pages_total": len(citing.get(r["id"]) or citing.get(r["path"]) or [])} for i, r in enumerate(found)]
        if one.get("state"):
            items = [i for i in items if i["state"] == one["state"]]
        offset, limit = int(one.get("offset") or 0), int(one.get("limit") or 200)
        return {"items": items[offset:offset + limit], "total": len(items), "offset": offset, "groups": groups, "kept_out": {"lookup": 2, "import": 5}}

    def _removal_of(self, slugs: list[str], raws: list[str], *, rid: str, reason: str, suggested: str, by: str, session: str) -> dict:
        """A removal as the host's view draws it: the frozen pages, the sources by kind and size, what else it touches."""
        pages = []
        for slug in slugs:
            node = self.nodes.get(slug)
            if node is None:
                continue
            pages.append({"slug": slug, "title": node["title"], "kind": node["kind"], "role": node.get("role", ""), "level": "", "mine": slug == "tokyo-trip-2027",
                          "sensitivity": node["sensitivity"], "archived": False, "when": node["updated_at"][:10]})
        counts: dict[str, int] = {}
        for page in pages:
            counts[page["kind"]] = counts.get(page["kind"], 0) + 1
        sources = []
        for rid_ in raws:
            raw = self.raws.get(rid_)
            if raw is None:
                continue
            group = "image" if raw["mime"].startswith("image/") else "voice" if raw["mime"].startswith("audio/") else "link" if raw.get("source_kind") == "web" else "message" if raw["mime"].startswith("text/") else "document"
            sources.append({"id": rid_, "group": group, "size": raw["size"], "when": raw["created_at"][:10], "name": raw["name"]})
        raw_counts: dict[str, int] = {}
        for raw in sources:
            raw_counts[raw["group"]] = raw_counts.get(raw["group"], 0) + 1
        linked = [n for n in self.live() if n["slug"] not in slugs][:3]
        return {"id": rid, "status": "pending", "reason": reason, "suggested": suggested, "proposed_by": by, "session_id": session,
                "created_at": iso(self.now), "expires_at": iso(self.now + timedelta(days=3)), "result": {}, "pages": pages, "raws": sources,
                "counts": counts, "raw_counts": raw_counts, "bytes": sum(r["size"] for r in sources), "mine": sum(1 for p in pages if p["mine"]),
                "effects": {"links": [{"slug": n["slug"], "title": n["title"], "n": 1} for n in linked], "links_total": len(linked),
                            "episodes": [{"slug": "week-2026-10-2", "title": "Неделя 2, 2026-10", "n": 3}] if sources else [], "kept_sources": 2 if sources else 0}}

    def _strike_rows(self) -> dict[str, dict]:
        """A strike waiting on the same card: one mention out of three pages and a day, each line before and after."""
        if not hasattr(self, "strike_rows"):
            self.strike_rows: dict[str, dict] = {}
            if not self.blank:
                pages = [n for n in self.live() if n["sensitivity"] != "sensitive"][:3]
                rows = [{"slug": n["slug"], "title": n["title"], "kind": n["kind"], "role": "", "raws": [],
                         "before": ["- запись стрима: https://twitch.tv/videos/2210457 (смотрели вместе)"], "after": [""]} for n in pages]
                rows.append({"slug": "day-2026-10-08", "title": "8 октября", "kind": "episode", "role": "episode", "raws": ["r-stream"],
                             "before": ["Вечером смотрели стрим про кулинарию, днём купил лампу в коридор."], "after": ["Днём купил лампу в коридор."]})
                self.strike_rows["s1a2b3c4d5e6"] = {"id": "s1a2b3c4d5e6", "kind": "strike", "status": "pending", "what": "ссылка на стрим",
                                                    "session_id": self.chat_session or "a71a5a000001", "created_at": iso(self.now),
                                                    "expires_at": iso(self.now + timedelta(days=3)), "pages": rows, "messages": 1, "result": {}}
        return self.strike_rows

    def _removals(self, method: str, rest: list[str], one: dict, sent: dict) -> tuple[int, str, str | bytes]:
        """Removals as the host keeps them: the conversation's waiting card, the operator's own set, the one press."""
        if not hasattr(self, "removal_rows"):
            self.removal_rows: dict[str, dict] = {}
            if not self.blank:
                # The assistant's proposal waiting under its answer: links and thoughts of an import, with their sources.
                live = [n for n in self.live() if n["kind"] in ("link", "thought") and n["sensitivity"] != "sensitive"][:11] + [self.nodes["tokyo-trip-2027"]]
                raws = [r for r in self.raws][:9]
                self.removal_rows["rm-assistant"] = self._removal_of([n["slug"] for n in live], raws, rid="rm-assistant",
                                                                     reason="Вы просили убрать ссылки на стримы и случайные мысли из импорта Избранного",
                                                                     suggested="delete", by="assistant", session=self.chat_session or "a71a5a000001")
        if not rest and method == "GET":
            session = one.get("session") or ""
            seeded = self.removal_rows.get("rm-assistant")
            if seeded is not None and session:
                # The seeded proposal belongs to whichever conversation the stub is showing: a state that seeds its
                # own conversation (a rich answer) once left the card behind in the first one.
                seeded["session_id"] = session
            return _ok({"removals": [r for r in self.removal_rows.values() if r["session_id"] == session and r["status"] == "pending"],
                        "strikes": [r for r in self._strike_rows().values() if r["session_id"] == session and r["status"] == "pending"]})
        if not rest and method == "POST":
            rid = _hex(f"removal:{len(self.removal_rows)}")
            made = self._removal_of([str(s) for s in sent.get("slugs") or []], [str(r) for r in sent.get("raws") or []], rid=rid,
                                    reason=str(sent.get("reason") or ""), suggested=str(sent.get("suggested") or "archive"), by="operator", session="")
            self.removal_rows[rid] = made
            return _ok(made, 201)
        struck = self._strike_rows().get(rest[0]) if rest else None
        if struck is not None and rest[1:] == ["answer"] and method == "POST":
            if struck["status"] != "pending":
                return _err(409, "already answered")
            kept = set(sent.get("keep") or [])
            done = len([p for p in struck["pages"] if p["slug"] not in kept])
            if sent.get("action") == "strike":
                struck.update(status="done", pages=[], result={"action": "strike", "pages": done, "skipped": 0, "messages": struck["messages"]})
            else:
                struck.update(status="cancelled", pages=[], result={"action": "cancel"})
            return _ok(struck)
        found = self.removal_rows.get(rest[0]) if rest else None
        if found is None:
            return _err(404, "no such removal")
        if len(rest) == 1 and method == "GET":
            return _ok(found)
        if rest[1:] == ["answer"] and method == "POST":
            if found["status"] != "pending":
                return _err(409, "already answered")
            action = str(sent.get("action") or "cancel")
            kept = set(sent.get("keep") or [])
            pages = [p["slug"] for p in found["pages"] if p["slug"] not in kept]
            raws = [r["id"] for r in found["raws"] if r["id"] not in set(sent.get("keep_raws") or [])]
            if action == "cancel":
                found.update(status="cancelled", pages=[], raws=[])
                return _ok(found)
            for slug in pages:
                node = self.nodes.get(slug)
                if node is not None and action == "archive":
                    node["frontmatter"] = {**node["frontmatter"], "archived": iso(self.now)}
                elif node is not None:
                    node["deleted_at"] = iso(self.now)
            found.update(status="done", pages=[], raws=[], result={"action": action, "pages": len(pages), "raws": len(raws) if action == "delete" else 0})
            return _ok(found)
        return _err(405, "not a removal route")

    def _drops(self, method: str, rest: list[str], one: dict, body: object) -> tuple[int, str, str | bytes]:
        if not rest and method == "GET":
            items = sorted(self.drops.values(), key=lambda d: d["created_at"], reverse=True)
            if one.get("status"):
                items = [d for d in items if d["status"] == one["status"]]
            if one.get("before"):
                items = [d for d in items if d["created_at"] < one["before"]]
            limit = int(one.get("limit", "50"))
            page = items[:limit]
            return _ok({"items": [self.drop_view(d) for d in page], "next": page[-1]["created_at"] if len(items) > limit else None})
        if not rest and method == "POST":
            return self._post_drop(body)
        if rest == ["file-all"] and method == "POST":
            # As the host: every waiting drop filed as proposed, its question kept on the page as a doubt.
            filed = 0
            for drop in self.drops.values():
                if drop["status"] == "needs_clarification":
                    drop.update(status="done", step="done", clarification=None)
                    filed += 1
            return _ok({"filed": filed})
        if not rest:
            return _err(405, "method not allowed")
        drop = self.drops.get(rest[0])
        if drop is None:
            return _err(404, "Drop not found")
        if len(rest) == 1 and method == "GET":
            return _ok(self.drop_view(drop))
        action = rest[1] if len(rest) > 1 else ""
        if action == "clarify" and method == "POST":
            if drop["status"] != "needs_clarification":
                return _err(409, "This drop is not waiting for an answer")
            sent = body if isinstance(body, dict) else {}
            answered = {**drop["clarification"], "answered": {"option": sent.get("option"), "text": sent.get("text", ""), "at": iso(datetime.now(UTC))}}
            for entry in drop["trace"]:
                entry["status"] = "done"
            drop["trace"].append(host_step("answered", "done", datetime.now(UTC)))
            # The host's ingest clears the question once answered: `answered` is in this answer only,
            # and every later read of the drop has no clarification at all.
            drop["clarification"] = None
            drop["status"] = "done"
            drop["step"] = "done"
            drop["updated_at"] = iso(datetime.now(UTC))
            return _ok({**self.drop_view(drop), "clarification": answered})
        if action == "retry" and method == "POST":
            if drop["status"] != "failed":
                return _err(409, "Only a failed drop is retried")
            drop.update(status="queued", error="", step="queued")
            drop["trace"] = drop["trace"] + [host_step("retry", "done", datetime.now(UTC))]
            self._plan(drop, ask=False)
            return _ok(self.drop_view(drop))
        if action == "read-again" and method == "POST":
            if drop["status"] != "done" or drop.get("step") != "kept":
                return _err(409, "Only a drop kept unread is read again")
            drop.update(status="queued", error="", step="queued")
            drop["trace"] = drop["trace"] + [host_step("retry", "done", datetime.now(UTC))]
            self._plan(drop, ask=False)
            return _ok(self.drop_view(drop))
        if action == "undo" and method == "POST":
            if drop["status"] in ("processing", "queued"):
                return _err(409, "The drop is still being compiled")
            undone = []
            for entry in drop["created_nodes"]:
                slug = entry.removeprefix("patched:")
                node = self.nodes.get(slug)
                if node is None:
                    continue
                if entry.startswith("patched:"):
                    self._undo(node, None)
                    undone.append({"slug": slug, "action": "reverted", "version": node["version"]})
                else:
                    node["deleted_at"] = iso(datetime.now(UTC))
                    undone.append({"slug": slug, "action": "deleted", "version": node["version"]})
            drop["created_nodes"] = []
            drop["trace"] = drop["trace"] + [{"step": "undo", "tool": "", "status": "done", "text": "Изменения дропа отменены", "slug": None, "at": iso(datetime.now(UTC)), "ms": None}]
            self._count_clusters()
            return _ok({"drop": self.drop_view(drop), "undone": undone})
        return _err(404, "no such drop action")

    def _plan(self, drop: dict, *, ask: bool) -> None:
        text = drop["author_input"]
        raws = [self.raws[r] for r in drop["_raws"]]
        title = (text.strip().splitlines() or ["Новая заметка"])[0][:80] or (raws[0]["name"] if raws else "Новая заметка")
        slug = f"drop-{drop['id'][:8]}"
        kind = "image" if raws and raws[0]["mime"].startswith("image/") else "thought" if not raws or raws[0]["mime"].startswith("audio/") else "file"
        if slug not in self.nodes:
            self.nodes[slug] = {"id": _hex(slug), "slug": slug, "kind": kind, "title": title, "summary": "Только что скомпилировано из дропа.", "body_md": f"## Суть\n\n{text or title}\n",
                                "aliases": [], "frontmatter": {}, "raw_refs": [r["id"] for r in raws], "cluster_id": "c-projects", "sensitivity": "normal", "confidence": 0.88,
                                "version": 1, "file_hash": _hex(slug), "created_at": iso(datetime.now(UTC)), "updated_at": iso(datetime.now(UTC)), "deleted_at": None}
            self.revisions[slug] = []
        now = datetime.now(UTC)
        names = ["store", *(["extract"] if raws or "http" in text else []), "resolve", "compile", "link", "index"]
        drop["_plan"] = [host_step(name, "done", now) for name in names]
        drop["_made"] = [slug, "patched:llm-wiki-pattern"]
        drop["_ask"] = ask
        drop["_posted"] = now

    def _post_drop(self, body: object) -> tuple[int, str, str | bytes]:
        text, files, client_id = "", [], ""
        if isinstance(body, dict) and "multipart" in body:
            message = email.message_from_bytes(b"Content-Type: " + body["content_type"].encode() + b"\r\n\r\n" + body["multipart"], policy=default_policy)
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                # A browser sends form fields as UTF-8 without saying so; read them as that.
                if name == "text":
                    text = (part.get_payload(decode=True) or b"").decode("utf-8")
                elif name == "client_id":
                    client_id = (part.get_payload(decode=True) or b"").decode("utf-8")
                elif name == "files":
                    files.append((part.get_filename() or "capture", part.get_content_type(), part.get_payload(decode=True) or b""))
        elif isinstance(body, dict):
            text = str(body.get("text", ""))
        if not text.strip() and not files:
            return _err(400, "A drop needs text or a file")
        did = _hex(f"posted:{len(self.drops)}:{text}:{len(files)}")
        raws = []
        for name, mime, data in files:
            raws.append(self._raw(name, mime, data, source_kind="voice" if mime.startswith("audio/") else "drop", source_ref=f"drop:{did}", text="", at=datetime.now(UTC)))
        now = datetime.now(UTC)
        drop = {"id": did, "raw_id": raws[0]["id"] if raws else None, "author_input": text, "status": "queued", "step": "queued", "trace": [], "clarification": None,
                "created_nodes": [], "error": "", "created_at": iso(now), "updated_at": iso(now), "_raws": [r["id"] for r in raws]}
        self.drops[did] = drop
        # A date in the text stops the drop on a question, as the host's ingest asks before it books a reminder.
        self._plan(drop, ask=any(w in text.lower() for w in ("января", "до ", "deadline", "дедлайн")))
        return _ok({"drop": self.drop_view(drop), "client_id": client_id}, 201)

    def _undo(self, node: dict, revision_id: str | None) -> None:
        history = self.revisions.get(node["slug"], [])
        target = next((r for r in history if r["id"] == revision_id), history[0] if history else None)
        if target is None:
            return
        current = node["body_md"]
        node["body_md"] = target["prev_body_md"]
        node["version"] += 1
        node["updated_at"] = iso(datetime.now(UTC))
        diff = "".join(difflib.unified_diff(current.splitlines(keepends=True), node["body_md"].splitlines(keepends=True), f"a/{node['slug']}.md", f"b/{node['slug']}.md", n=2))
        history.insert(0, {**target, "id": _hex(f"undo:{node['slug']}:{node['version']}"), "version": node["version"], "diff_unified": diff, "prev_body_md": current,
                           "actor": "operator", "reason": f"undo to version {target['version'] - 1}", "created_at": node["updated_at"]})

    def _nodes(self, method: str, rest: list[str], q: dict, one: dict, body: object) -> tuple[int, str, str | bytes]:
        if not rest and method == "GET":
            # As the host: an archived page is listed only when the archived pages are asked for.
            wanted = one.get("archived") == "1"
            items = [n for n in self.live() if bool((n.get("frontmatter") or {}).get("archived")) == wanted]
            if q.get("kind"):
                items = [n for n in items if n["kind"] in q["kind"]]
            if one.get("cluster"):
                items = [n for n in items if (n["cluster_id"] or "none") == one["cluster"]]
            if one.get("sensitivity"):
                items = [n for n in items if n["sensitivity"] == one["sensitivity"]]
            if one.get("q"):
                needle = one["q"].lower().replace("ё", "е")
                items = [n for n in items if needle in n["title"].lower().replace("ё", "е") or any(needle in a.lower() for a in n["aliases"])]
            if one.get("since"):
                items = [n for n in items if n["updated_at"] >= one["since"]]
            items.sort(key=(lambda n: n["title"].lower()) if one.get("sort") == "title" else (lambda n: n["updated_at"]), reverse=one.get("sort") != "title")
            offset, limit = int(one.get("offset", "0")), int(one.get("limit", "200"))
            return _ok({"items": [self.row(n) for n in items[offset: offset + limit]], "total": len(items), "offset": offset, "limit": limit})
        if not rest and method == "POST":
            sent = body if isinstance(body, dict) else {}
            if not str(sent.get("title", "")).strip():
                return _err(400, "Node title must not be empty")
            slug = f"new-{len(self.nodes)}"
            now = iso(datetime.now(UTC))
            node = {"id": _hex(slug), "slug": slug, "kind": sent.get("kind", "thought"), "title": sent["title"].strip(), "summary": sent.get("summary", ""), "body_md": sent.get("body_md", ""),
                    "aliases": sent.get("aliases", []), "frontmatter": {}, "raw_refs": sent.get("raw_refs", []), "cluster_id": sent.get("cluster_id"), "sensitivity": sent.get("sensitivity", "normal"),
                    "confidence": 1.0, "version": 1, "file_hash": _hex(slug), "created_at": now, "updated_at": now, "deleted_at": None}
            self.nodes[slug] = node
            self.revisions[slug] = []
            self._count_clusters()
            return _ok(node, 201)
        if not rest:
            return _err(405, "method not allowed")
        node = self.nodes.get(rest[0])
        if node is None or node["deleted_at"] and not (len(rest) > 1 and rest[1] == "undo"):
            return _err(404, f"Atlas node not found: {rest[0]}")
        action = rest[1] if len(rest) > 1 else ""
        if not action and method == "GET":
            slug = node["slug"]
            back = [e for e in self.live_edges() if e["to_slug"] == slug]
            out = [e for e in self.live_edges() if e["from_slug"] == slug]
            others = {e["from_slug"] for e in back} | {e["to_slug"] for e in out}
            cluster = next((c for c in self.clusters if c["id"] == node["cluster_id"]), None)
            return _ok({"node": node, "backlinks": back, "outgoing": out, "neighbours": [self.lite(self.nodes[s]) for s in sorted(others)],
                        "raws": [self.raw_row(self.raws[r]) for r in node["raw_refs"] if r in self.raws], "cluster": cluster})
        if action == "preview" and method == "GET":
            excerpt = " ".join(line.strip("#>-* ") for line in node["body_md"].splitlines() if line.strip())[:280]
            return _ok({"slug": node["slug"], "title": node["title"], "kind": node["kind"], "summary": node["summary"], "cluster_id": node["cluster_id"],
                        "sensitivity": node["sensitivity"], "updated_at": node["updated_at"], "excerpt": excerpt})
        if not action and method == "PATCH":
            sent = body if isinstance(body, dict) else {}
            if sent.get("expected_version") is not None and sent["expected_version"] != node["version"]:
                return _err(409, f"The page changed meanwhile: version {node['version']}")
            previous = node["body_md"]
            for key in ("title", "kind", "body_md", "summary", "aliases", "cluster_id", "sensitivity", "confidence", "frontmatter"):
                if key in sent:
                    node[key] = sent[key]
            node["version"] += 1
            node["updated_at"] = iso(datetime.now(UTC))
            diff = "".join(difflib.unified_diff(previous.splitlines(keepends=True), node["body_md"].splitlines(keepends=True), f"a/{node['slug']}.md", f"b/{node['slug']}.md", n=2))
            self.revisions.setdefault(node["slug"], []).insert(0, {"id": _hex(f"rev:{node['slug']}:{node['version']}:op"), "node_slug": node["slug"], "version": node["version"], "diff_unified": diff,
                                                                    "prev_body_md": previous, "prev_title": node["title"], "prev_summary": node["summary"], "prev_aliases": node["aliases"], "prev_frontmatter": {},
                                                                    "prev_sensitivity": node["sensitivity"], "actor": "operator", "reason": sent.get("reason", "edited by the operator"), "raw_id": None, "created_at": node["updated_at"]})
            self._count_clusters()
            return _ok(node)
        if not action and method == "DELETE":
            node["deleted_at"] = iso(datetime.now(UTC))
            self._count_clusters()
            return _ok(node)
        if action == "enrich" and method == "POST":
            # As the host: the page's links read; with nothing readable the page stays as it was.
            return _ok({"slug": node["slug"], "looked_up": [{"url": "https://example.org/", "kind": "web", "status": "failed", "title": "",
                                                            "note": "the site answered HTTP 404", "continuation": 0, "chars": 0, "raw_path": ""}],
                        "patched": False})
        if action == "restore" and method == "POST":
            if not (node.get("frontmatter") or {}).get("archived"):
                return _err(409, "not archived")
            node["frontmatter"] = {k: v for k, v in node["frontmatter"].items() if k != "archived"}
            node["version"] += 1
            return _ok(node)
        if action == "undo" and method == "POST":
            if node["deleted_at"]:
                node["deleted_at"] = None
                self._count_clusters()
                return _ok(node)
            self._undo(node, (body or {}).get("revision_id") if isinstance(body, dict) else None)
            return _ok(node)
        if action == "revisions" and method == "GET":
            history = self.revisions.get(node["slug"], [])
            return _ok({"items": [{k: v for k, v in r.items() if k not in ("prev_body_md", "prev_frontmatter")} for r in history], "total": len(history)})
        if action == "merge" and method == "POST":
            target = self.nodes.get((body or {}).get("target", "") if isinstance(body, dict) else "")
            if target is None:
                return _err(404, "merge target not found")
            node["deleted_at"] = iso(datetime.now(UTC))
            target["aliases"] = list(dict.fromkeys(target["aliases"] + [node["title"]]))
            target["version"] += 1
            return _ok(target)
        return _err(404, "no such node action")

    def search(self, words: str, kinds: list[str] | None, limit: int) -> dict:
        needle = words.strip().lower().replace("ё", "е")
        if not needle:
            return {"items": [], "q": words}
        scored = []
        for node in self.live():
            if kinds and node["kind"] not in kinds:
                continue
            title = node["title"].lower().replace("ё", "е")
            hay = " ".join([title, " ".join(node["aliases"]).lower(), node["summary"].lower(), node["body_md"].lower()])
            terms = needle.split()
            if not all(t in hay for t in terms):
                continue
            # Higher is better, as the host's reciprocal-rank fusion scores are.
            score = 10.0 * sum(t in title for t in terms) + sum(hay.count(t) for t in terms) * 0.1
            at = hay.find(terms[0])
            start = max(0, at - 30)
            snippet = ("…" if start else "") + hay[start: at] + "[" + hay[at: at + len(terms[0])] + "]" + hay[at + len(terms[0]): at + 60] + "…"
            scored.append({**self.row(node), "score": round(score, 3), "snippet": snippet})
        scored.sort(key=lambda n: (-n["score"], n["updated_at"]))
        return {"items": scored[:limit], "q": words}

    def _files(self, method: str, rest: list[str], body: object) -> tuple[int, str, str | bytes]:
        name = rest[0] if rest else ""
        if name not in ("index.md", "log.md", "schema.md"):
            return _err(404, "no such vault file")
        if method == "PUT":
            if name != "schema.md":
                return _err(405, f"{name} is written by the assistant")
            self.schema = str((body or {}).get("body", "")) if isinstance(body, dict) else self.schema
        if name == "index.md":
            # The shape the host writes (``render_index_md``): the operator's language, the kinds by their labels.
            lines = ["# Оглавление Атласа", "", f"Страниц: {len(self.live())}, тем: {len(self.clusters)}", ""]
            for cluster in self.clusters:
                lines.append(f"## {cluster['name']}")
                lines.extend(f"- [[{n['slug']}|{n['title']}]] ({n['kind']})" for n in self.live() if n["cluster_id"] == cluster["id"])
                lines.append("")
            text = "\n".join(lines)
            return _ok({"name": name, "body": text, "updated_at": iso(self.now), "editable": False})
        if name == "log.md":
            entries = [f"- {iso(self.now - timedelta(minutes=i * 13))} · {['ingest', 'patch', 'link', 'lint'][i % 4]} · {list(self.nodes.values())[i % len(self.nodes)]['title']}" for i in range(400)]
            return _ok({"name": name, "body": "# Atlas Log\n\n" + "\n".join(entries), "updated_at": iso(self.now), "editable": False, "truncated": True})
        return _ok({"name": name, "body": self.schema, "updated_at": iso(self.now), "editable": True})

    def _raw_route(self, method: str, rest: list[str], one: dict) -> tuple[int, str, str | bytes]:
        if method != "GET":
            return _err(405, "method not allowed")
        if not rest:
            items = sorted(self.raws.values(), key=lambda r: r["created_at"], reverse=True)
            if one.get("source_kind"):
                items = [r for r in items if r["source_kind"] == one["source_kind"]]
            if one.get("mime"):
                group = one["mime"]
                items = [r for r in items if (group == "pdf" and r["mime"] == "application/pdf") or r["mime"].startswith(group + "/")]
            offset, limit = int(one.get("offset", "0")), int(one.get("limit", "60"))
            return _ok({"items": [self.raw_row(r) for r in items[offset: offset + limit]], "total": len(items), "offset": offset, "limit": limit})
        raw = self.raws.get(rest[0])
        if raw is None:
            return _err(404, "no such raw item")
        if len(rest) > 1 and rest[1] == "meta":
            citing = [self.lite(n) for n in self.live() if raw["id"] in n["raw_refs"]]
            return _ok({**raw, "nodes": citing})
        data = self.raw_bytes[raw["id"]]
        if one.get("variant") == "thumb":
            if raw["mime"].startswith("image/"):
                # As the host: a thumbnail is always a JPEG it made, whatever the original was.
                import io

                from PIL import Image

                with Image.open(io.BytesIO(data)) as picture:
                    picture.thumbnail((480, 480))
                    out = io.BytesIO()
                    picture.convert("RGB").save(out, "JPEG", quality=80)
                return 200, "image/jpeg", out.getvalue()
            return _err(404, "no thumbnail for this kind of file")
        return 200, raw["mime"], data

    def graph(self, one: dict, q: dict) -> dict | None:
        """The graph answer, or None for a neighbourhood of a page that does not exist (the host's 404)."""
        live = {n["slug"]: n for n in self.live()}
        edges = self.live_edges()
        if q.get("relation"):
            edges = [e for e in edges if e["relation"] in q["relation"]]
        degree: dict[str, int] = {}
        for e in edges:
            degree[e["from_slug"]] = degree.get(e["from_slug"], 0) + 1
            degree[e["to_slug"]] = degree.get(e["to_slug"], 0) + 1
        limit = min(int(one.get("limit", "1500")), 3000)
        focus = one.get("focus")
        if one.get("mode") == "neighbourhood" and focus:
            if focus not in live:
                return None
            keep = {focus}
            frontier = {focus}
            for _ in range(min(int(one.get("depth", "2")), 3)):
                frontier = {e["to_slug"] for e in edges if e["from_slug"] in frontier} | {e["from_slug"] for e in edges if e["to_slug"] in frontier}
                keep |= frontier
            chosen = [live[s] for s in keep if s in live][:limit]
        else:
            pool = [n for n in live.values() if (not one.get("cluster") or n["cluster_id"] == one["cluster"]) and (not q.get("kind") or n["kind"] in q["kind"])]
            pool.sort(key=lambda n: -degree.get(n["slug"], 0))
            chosen = pool[:limit]
        names = {n["slug"] for n in chosen}
        kept = [e for e in edges if e["from_slug"] in names and e["to_slug"] in names]
        return {"nodes": [{"slug": n["slug"], "title": n["title"], "kind": n["kind"], "cluster_id": n["cluster_id"], "sensitivity": n["sensitivity"], "degree": degree.get(n["slug"], 0), "updated_at": n["updated_at"]} for n in chosen],
                "edges": [{k: e[k] for k in ("id", "from_slug", "to_slug", "relation", "why", "confidence")} for e in kept],
                "clusters": self.clusters, "total_nodes": len(live), "total_edges": len(edges), "truncated": len(chosen) < len(live) and one.get("mode") != "neighbourhood", "focus": focus}

    def _lint_progress(self) -> dict:
        """The hygiene pass by the clock: a hundred and fifty pages a second, then one new finding."""
        run = self.lint_run
        if run["running"]:
            elapsed = (datetime.now(UTC) - run["started_at"]).total_seconds()
            run["checked"] = min(run["total"], int(elapsed * 150))
            if run["checked"] >= run["total"]:
                run.update(running=False, last_finished_at=iso(datetime.now(UTC)), last_trigger="manual")
                slug = next(s for s in self.nodes if self.nodes[s]["kind"] == "event" and not self.nodes[s]["deleted_at"])
                lid = _hex(f"lint:run:{len(self.lint)}")
                self.lint[lid] = {"id": lid, "kind": "stale", "primary_slug": slug, "secondary_slug": None, "payload": {"fact": "Запись к стоматологу на 3 октября", "as_of": "2026-10-03", "reason": "дата прошла"},
                                  "status": "open", "created_at": iso(datetime.now(UTC)), "resolved_at": None}
        return {k: (iso(v) if isinstance(v, datetime) else v) for k, v in run.items()}

    def _apply_lint(self, issue: dict, sent: dict) -> list[dict]:
        """What a decision does to the vault: a merge deletes the merged page into its target, a link adds
        the edge, a delete removes the orphan; the rest only close the finding."""
        action = sent.get("action")
        now = iso(datetime.now(UTC))
        if action == "merge" and issue["secondary_slug"]:
            target = sent.get("target") or issue["primary_slug"]
            source = issue["secondary_slug"] if target == issue["primary_slug"] else issue["primary_slug"]
            gone, kept = self.nodes[source], self.nodes[target]
            gone["deleted_at"] = now
            kept["aliases"] = [*kept["aliases"], gone["title"], *gone["aliases"]]
            kept["version"] += 1
            self._count_clusters()
            return [{"slug": target, "action": "merged", "version": kept["version"]}, {"slug": source, "action": "deleted", "version": gone["version"]}]
        if action == "link" and sent.get("target"):
            self._edge(issue["primary_slug"], sent["target"], sent.get("relation", "mentions"), sent.get("why", ""))
            return [{"slug": issue["primary_slug"], "action": "linked", "version": self.nodes[issue["primary_slug"]]["version"]}]
        if action == "delete":
            self.nodes[issue["primary_slug"]]["deleted_at"] = now
            self._count_clusters()
            return [{"slug": issue["primary_slug"], "action": "deleted", "version": self.nodes[issue["primary_slug"]]["version"]}]
        return []

    def helpers(self) -> list[dict]:
        """The Atlas conversation's helpers as the host's subagent list draws them."""
        now = datetime.now(UTC)

        def one(sid: str, name: str, brief: str, where: str, running: bool, report: dict | None, usd: float) -> dict:
            return {"session_id": sid, "name": name, "title": brief, "brief": brief, "status": "running" if running else "idle", "parked": None,
                    "reports_held": 0, "running": running, "model": "deepseek-flash", "provider": "deepseek", "effort": "medium", "kept": True,
                    "idle_start": False, "where": where, "created_at": iso(now - timedelta(minutes=9)), "last_activity_at": iso(now - timedelta(minutes=1)),
                    "run_started_at": iso(now - timedelta(minutes=3)) if running else None, "finished_at": None if running else iso(now - timedelta(minutes=6)),
                    "activity": {"tool": "Exec", "last_tool": "Read", "steps": 7} if running else None,
                    "usage": {"calls": 6, "input": 48000, "output": 3100, "cache_read": 30000, "usd": usd, "unpriced": 0},
                    "context": {"tokens": 21000, "window": 128000}, "report": report}

        first = one("a7f1e1000001", "Папка Downloads", "Разложи файлы папки Downloads по типам и скажи, что там было", "host", True, None, 0.012)
        if getattr(self, "helper_waiting", False):
            # The busiest state: the helper on his machine stopped on a command that waits for his approval.
            first.update(status="waiting", running=False, activity=None)
        return [
            first,
            one("a7f1e1000002", "Поезда Токио–Киото", "Сравни поезда Токио–Киото по времени и цене и сведи в таблицу", "container", False,
                {"at": iso(now - timedelta(minutes=6)), "cause": "completed", "summary": "Nozomi — 2 ч 15 мин, 14 170 ¥; Hikari — 2 ч 40 мин, 13 850 ¥.",
                 "delivered": True, "delivered_at": iso(now - timedelta(minutes=6))}, 0.006),
        ]

    def seed_chat(self) -> list[dict]:
        """The Archivist's conversation as the pictures show it: a question, three tool steps, an answer
        with wikilinks and a date that offers a calendar event."""
        out: list[dict] = []
        seq = 1
        at = self.now - timedelta(minutes=6)
        for role, content in CHAT_SEED:
            if role == "tools":
                calls = [{"id": f"tc{seq}{i}", "name": name, "arguments": args} for i, (name, args, _) in enumerate(content)]
                out.append({"role": "assistant", "seq": seq, "text": "", "thinking": "", "tool_calls": calls, "tool_results": [], "created_at": iso(at)})
                seq += 1
                out.append({"role": "tool", "seq": seq, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": f"tc{seq - 1}{i}", "content": result, "is_error": False} for i, (_, _, result) in enumerate(content)], "created_at": iso(at)})
            else:
                out.append({"role": role, "seq": seq, "text": content, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": iso(at)})
            seq += 1
            at += timedelta(seconds=20)
        return out

    def chat_post(self, sid: str, text: str) -> dict:
        """A message to the Archivist: it is kept, and a short answer that searched the wiki follows."""
        messages = self.chat_messages.setdefault(sid, [])
        seq = (messages[-1]["seq"] if messages else 0) + 1
        now = iso(datetime.now(UTC))
        messages.append({"role": "user", "seq": seq, "text": text, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": now})
        messages.append({"role": "assistant", "seq": seq + 1, "text": "", "thinking": "", "tool_calls": [{"id": f"tc{seq}", "name": "WikiSearch", "arguments": {"query": text[:40]}}], "tool_results": [], "created_at": now})
        messages.append({"role": "tool", "seq": seq + 2, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": f"tc{seq}", "content": "3 страницы", "is_error": False}], "created_at": now})
        messages.append({"role": "assistant", "seq": seq + 3, "text": "Нашёл три страницы, главная — [[Паттерн LLM Wiki: сырые исходники отдельно, скомпилированная вики отдельно]]. План: 1. перечитать, 2. связать с [[graphify|Graphify]].", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": now})
        return {"accepted": True, "seq": seq}

    def _lint(self, method: str, rest: list[str], one: dict, body: object) -> tuple[int, str, str | bytes]:
        if not rest and method == "GET":
            run = self._lint_progress()
            wanted = one.get("status", "open")
            items = [i for i in self.lint.values() if wanted == "all" or i["status"] == wanted]
            if one.get("kind"):
                items = [i for i in items if i["kind"] == one["kind"]]
            open_items = [i for i in self.lint.values() if i["status"] == "open"]
            counts = {"open": len(open_items), **{k: sum(1 for i in open_items if i["kind"] == k) for k in ("conflict", "orphan", "duplicate", "stale")}}
            def titled(issue: dict) -> dict:
                out = {**issue, "primary_title": self.nodes[issue["primary_slug"]]["title"], "secondary_title": self.nodes[issue["secondary_slug"]]["title"] if issue["secondary_slug"] else None}
                if issue["kind"] == "orphan":
                    out["payload"] = {"suggested": [{**x, "title": self.nodes[x["slug"]]["title"]} for x in issue["payload"]["suggested"]]}
                return out
            return _ok({"items": [titled(i) for i in items], "counts": counts, "run": run})
        if rest == ["run"] and method == "POST":
            self.lint_run.update(running=True, started_at=datetime.now(UTC), checked=0, total=len(self.live()))
            return _ok({"started": True}, 202)
        if len(rest) == 2 and rest[1] == "resolve" and method == "POST":
            issue = self.lint.get(rest[0])
            if issue is None:
                return _err(404, "Lint issue not found")
            sent = body if isinstance(body, dict) else {}
            changed = self._apply_lint(issue, sent)
            issue["status"] = sent.get("status", "resolved")
            issue["resolved_at"] = iso(datetime.now(UTC))
            return _ok({"issue": issue, "changed": changed})
        return _err(404, "no such lint route")


SCHEMA_MD = """# Схема Атласа

Правила, по которым Архивариус раскладывает дропы. Этот файл редактирует оператор.

## Виды страниц
- thought, image, link, file, concept, decision, quote, event, person, project

## Чувствительность
- Документы, анализы, полисы и всё про деньги — `sensitive`.
- Переписка с людьми — `private`.

## Кластеры
- Не больше пятнадцати; называть по-русски.
"""

WIKI_BODY = """## Ключевая идея

Классический RAG заново ищет и склеивает куски текста на каждый вопрос — знания не накапливаются. В паттерне **LLM Wiki** база разделена на два слоя:

- `raw/` — иммутабельные исходники (статьи, PDF, скриншоты, голосовые). Агент их читает, но никогда не меняет.
- `wiki/` — живые Markdown-страницы сущностей и концептов, которые агент поддерживает в актуальном состоянии, добавляет `[[wikilinks]]` и фиксирует противоречия.

## Применение в Daedalus

В нашем режиме [[Daedalus Atlas — личная вики и граф знаний внутри Daedalus|Daedalus Atlas]] мы соединяем этот паттерн с детерминированным графом из [[Graphify — детерминированные AST-графы для кодовых баз|Graphify]] и точкой входа «как Saved Messages в Telegram».

## Открытые вопросы

1. Как часто пересобирать кластеры, если дропов сотни в день?
2. Что делать с [[Страница, которой ещё нет]]?

> «Obsidian is the IDE; the LLM is the programmer; the wiki is the codebase.»

## Заметки

1. Первое наблюдение, записанное со слов.
2. Второе — с датой и местом.
"""

TOKYO_BODY = """## Суть

Поездка весной 2027 года. Билеты лучше брать **до 15 января** — так сказал [[Алекс К. — советует рестораны и знает всё про японские поезда|Алекс]].

## Места

- Рамэн-бар Afuri в Сибуе — посоветовал Алекс.
- Джаз-бар в Симокитадзаве — посоветовал [[Kenji — host from the Tokyo meetup|Kenji]].

## Заметки

1. Проверить JR Pass.
2. Второе — с датой и местом.
"""


CHAT_SEED = [
    ("user", "Что я сохранял про поездку в Токио и что из этого противоречит одно другому?"),
    ("tools", [("WikiSearch", {"query": "Токио поездка", "kinds": ["event", "decision"]}, "6 страниц: tokyo-trip-2027, alex-k, afuri-ramen …"),
               ("GraphNeighbors", {"slug": "tokyo-trip-2027", "depth": 2}, "11 страниц, 14 связей"),
               ("WikiRead", {"slug": "tokyo-trip-2027"}, "Поездка в Токио весной 2027: билеты, жильё, рамэн")]),
    ("assistant", "В базе шесть страниц про эту поездку. Главное:\n\n- [[tokyo-trip-2027|Поездка в Токио весной 2027]] — план на весну 2027; "
                  "билеты лучше брать до 15 января.\n- [[alex-k|Алекс К.]] посоветовал Afuri в Сибуе — это записано голосовой заметкой.\n"
                  "- Старая заметка говорит об осени 2026 (сезон момидзи): это **противоречие** с весенним планом, оно уже в Гигиене.\n\n"
                  "Если хотите, поставлю напоминание о билетах на 10 января и отмечу старую заметку как устаревшую."),
]

CHATS = [
    ("saved", "saved", "Saved Messages", ""), ("1000001", "private", "Алекс К.", "alexk"), ("1000002", "private", "Марина (дизайн-система)", "marina_ds"),
    ("1000003", "bot", "Daedalus bot", "daedalus_bot"), ("-4001", "group", "Семья", ""), ("-4002", "group", "Ремонт кухни — бригада и закупки", ""),
    ("-1001000000001", "channel", "Karpathy notes (unofficial)", "karpathy_notes"), ("-1001000000002", "channel", "Graphify — релизы и обсуждения", "graphify"),
    ("-1001000000003", "group", "Бег по выходным, Москва", "run_msk"), ("1000004", "private", "Клиника на Остоженке", ""),
]


def _qr_svg(seed: int) -> str:
    """A square of modules that looks like a QR code: the stub's stand-in for the host's segno SVG."""
    rng = random.Random(seed)
    size = 25
    cells = []
    for y in range(size):
        for x in range(size):
            finder = any(x0 <= x < x0 + 7 and y0 <= y < y0 + 7 for x0, y0 in ((0, 0), (size - 7, 0), (0, size - 7)))
            ring = finder and not any(x0 + 1 <= x < x0 + 6 and y0 + 1 <= y < y0 + 6 for x0, y0 in ((0, 0), (size - 7, 0), (0, size - 7)))
            core = finder and any(x0 + 2 <= x < x0 + 5 and y0 + 2 <= y < y0 + 5 for x0, y0 in ((0, 0), (size - 7, 0), (0, size - 7)))
            if ring or core or (not finder and rng.random() < 0.45):
                cells.append(f'<rect x="{x + 2}" y="{y + 2}" width="1" height="1"/>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size + 4} {size + 4}"><rect width="100%" height="100%" fill="#fff"/><g fill="#000">{"".join(cells)}</g></svg>'


def range_messages(since: date, today: date) -> int:
    """What the stub's Saved Messages hold from ``since`` to ``today`` inclusive: two messages a day."""
    return max(0, (today - since).days + 1) * 2


class TelegramStub:
    """The Telegram routes (``/api/atlas/telegram/*``) over a scripted account: the code is 12345, the
    cloud password is ``hunter2`` (two-step verification is on), a QR is "scanned" three seconds after
    it is shown. An import moves by the clock, about a hundred and fifty messages a second, and meets
    one flood wait of twelve seconds at the six hundredth message, as a real Saved Messages does."""

    CODE = "12345"
    PASSWORD = "hunter2"

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.logged_in = False
        self.login: dict = self._login("idle")
        self.qr_started: datetime | None = None
        self.policy = {"allowlist": ["-1001000000001"], "denylist": []}
        self.today: date | None = None
        """The day the page counts "three days back" from. The page counts in the browser's own calendar and this
        stub ran on UTC's: past midnight in a zone east of UTC the two days differ and the count was 4, not 6. A
        check sets it from the browser; left None it is this machine's local day."""
        self.jobs: list[dict] = []
        self.configured = True
        for i, (chat, title, kind, days, count) in enumerate([("saved", "Saved Messages", "tg_saved", 9, 1870), ("-1001000000001", "Karpathy notes (unofficial)", "tg_chat", 21, 312)]):
            at = iso(now - timedelta(days=days))
            self.jobs.append({"id": _hex(f"job:{i}"), "chat_id": chat, "chat_title": title, "source_kind": kind, "status": "done", "total_estimated": count, "processed_count": count,
                              "last_message_id": 90000 - i, "flood_wait_seconds": 0, "flood_wait_until": None, "include_media": True, "max_file_mb": 25, "since_date": None,
                              "total_known": True, "first_message_at": iso(now - timedelta(days=days + 30)), "last_message_at": iso(now - timedelta(days=days)),
                              "stats": {"messages": count, "drops": int(count * 0.8), "files": int(count * 0.2), "albums": 11, "skipped_large": 2, "skipped_self_destructing": 0, "skipped_service": 14, "skipped_empty": 3, "failed_media": 0},
                              "skipped": [], "error": "", "created_at": at, "updated_at": at})

    def _login(self, state: str, **extra: object) -> dict:
        return {"state": state, "method": None, "error": None, "updated_at": iso(datetime.now(UTC)), **extra}

    def account(self) -> dict:
        return {"id": "tgs1", "user_id": "777000123", "username": "operator", "display_name": "Оператор", "phone_masked": "+7•••••••34", "status": "active", "error": ""}

    def _advance_qr(self) -> None:
        if self.login["state"] == "qr_waiting" and self.qr_started and (datetime.now(UTC) - self.qr_started).total_seconds() > 3:
            self.login = self._login("password_required", method="qr", password_hint="кличка первой собаки")

    def chat_rows(self, query: str, kind: str) -> list[dict]:
        wanted = {"all": None, "saved": {"saved"}, "private": {"private", "bot"}, "groups": {"group"}, "channels": {"channel"}}.get(kind)
        out = []
        for i, (cid, ckind, title, user) in enumerate(CHATS):
            if wanted and ckind not in wanted:
                continue
            if query and query.lower() not in title.lower():
                continue
            policy = "denied" if cid in self.policy["denylist"] else "allowed" if cid in self.policy["allowlist"] else "default"
            readable = policy != "denied" and (ckind == "saved" or policy == "allowed")
            out.append({"id": cid, "title": title, "kind": ckind, "username": user, "unread_count": i % 4, "last_message_at": iso(self.now - timedelta(hours=i * 7 + 1)), "policy": policy, "readable": readable})
        return out

    def _job_view(self, job: dict) -> dict:
        """Moves a running job on by the clock, with one flood wait at the six hundredth message."""
        if job["status"] == "running":
            now = datetime.now(UTC)
            elapsed = (now - job["_since"]).total_seconds()
            moved = job["_base"] + int(elapsed * 150)
            if job["_base"] < 600 <= moved and not job["_waited"]:
                job["_waited"] = True
                job["_wait_from"] = job["_since"] + timedelta(seconds=(600 - job["_base"]) / 150)
            processed = moved
            if job.get("_wait_from"):
                wait_end = job["_wait_from"] + timedelta(seconds=12)
                if now < wait_end:
                    processed = 600
                    job["flood_wait_seconds"] = 12
                    job["flood_wait_until"] = iso(wait_end)
                else:
                    processed = 600 + int((now - wait_end).total_seconds() * 150) if job["_base"] < 600 else moved
                    job["flood_wait_seconds"] = 0
                    job["flood_wait_until"] = None
            job["processed_count"] = min(job["total_estimated"], processed)
            n = job["processed_count"]
            job["stats"] = {"messages": n, "drops": int(n * 0.78), "files": int(n * 0.21), "albums": n // 90, "skipped_large": n // 700, "skipped_self_destructing": 1 if n > 300 else 0, "skipped_service": n // 60, "skipped_empty": n // 400, "failed_media": 0}
            job["last_message_id"] = 91234 - n
            job["updated_at"] = iso(now)
            if n >= job["total_estimated"]:
                job["status"] = "done"
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def _freeze(self, job: dict) -> None:
        self._job_view(job)
        job["_base"] = job["processed_count"]

    def status(self) -> dict:
        self._advance_qr()
        running = next((j for j in self.jobs if j["status"] in ("running", "paused")), None)
        return {"configured": self.configured, "logged_in": self.logged_in, "account": self.account() if self.logged_in else None, "login": self.login, "policy": self.policy,
                "imports": {"running": self._job_view(running) if running else None, "recent": [self._job_view(j) for j in self.jobs[-5:]]}}

    @staticmethod
    def _fail(status: int, code: str, message: str, **extra: object) -> tuple[int, str, str | bytes]:
        return status, "application/json", json.dumps({"detail": {"code": code, "message": message, **extra}})

    def answer(self, method: str, rest: list[str], one: dict, body: object) -> tuple[int, str, str | bytes]:
        sent = body if isinstance(body, dict) else {}
        route = "/".join(rest)
        if route == "status" and method == "GET":
            return _ok(self.status())
        if route == "auth/state" and method == "GET":
            self._advance_qr()
            return _ok(self.login)
        if route == "auth/qr/start" and method == "POST":
            if self.logged_in:
                return self._fail(409, "already_logged_in", "Log out first")
            if self.login["state"] in ("code_sent", "password_required") and self.login.get("method") == "phone":
                return self._fail(409, "login_in_progress", "A phone login is under way")
            self.qr_started = datetime.now(UTC)
            self.login = self._login("qr_waiting", method="qr", qr_svg=_qr_svg(int(self.qr_started.timestamp())), expires_at=iso(self.qr_started + timedelta(seconds=30)))
            return _ok(self.login)
        if route == "auth/send-code" and method == "POST":
            phone = "".join(ch for ch in str(sent.get("phone", "")) if ch.isdigit())
            if len(phone) < 10:
                return self._fail(400, "phone_invalid", "The number is not a Telegram number")
            self.login = self._login("code_sent", method="phone", phone_masked=f"+{phone[0]}•••••••{phone[-2:]}", code_via="app")
            return _ok(self.login)
        if route == "auth/verify-code" and method == "POST":
            if self.login["state"] != "code_sent":
                return self._fail(409, "no_login_in_progress", "No code is awaited")
            if str(sent.get("code", "")) != self.CODE:
                return self._fail(400, "code_invalid", "Wrong code")
            self.login = self._login("password_required", method="phone", password_hint="кличка первой собаки")
            return _ok({"status": "2fa_required", "hint": "кличка первой собаки", "login": self.login})
        if route == "auth/verify-password" and method == "POST":
            self._advance_qr()
            if self.login["state"] != "password_required":
                return self._fail(409, "no_login_in_progress", "No password is awaited")
            if str(sent.get("password", "")) != self.PASSWORD:
                return self._fail(400, "password_invalid", "Wrong password")
            self.logged_in = True
            self.login = self._login("done", method=self.login.get("method"))
            return _ok({"status": "ok", "account": self.account(), "login": self.login})
        if route == "auth/cancel" and method == "POST":
            self.login = self._login("idle")
            return _ok(self.login)
        if route == "logout" and method == "POST":
            self.logged_in = False
            self.login = self._login("idle")
            return _ok({"logged_out": True, "telegram_confirmed": True})
        if not self.logged_in and (route.startswith("chats") or route.startswith("import")):
            return self._fail(409, "not_logged_in", "No account")
        if route == "chats" and method == "GET":
            return _ok({"chats": self.chat_rows(one.get("query", ""), one.get("kind", "all")), "policy": self.policy})
        if route == "chats/policy" and method == "PATCH":
            for entry in sent.get("chats", []):
                cid, policy = entry["chat_id"], entry["policy"]
                for name in ("allowlist", "denylist"):
                    if cid in self.policy[name]:
                        self.policy[name].remove(cid)
                if policy == "allowed":
                    self.policy["allowlist"].append(cid)
                elif policy == "denied":
                    self.policy["denylist"].append(cid)
            return _ok({"policy": self.policy})
        if route == "imports" and method == "GET":
            return _ok({"jobs": [self._job_view(j) for j in sorted(self.jobs, key=lambda j: j["updated_at"], reverse=True)]})
        if route == "import/estimate" and method == "GET":
            # As the host: the messages a new import would read (from ``since_date`` when one is chosen: about two
            # messages a day back to it, as the operator's Saved Messages run), and the compiling estimate for them.
            since = one.get("since_date") or ""
            n = 4200
            if since:
                n = range_messages(date.fromisoformat(since), self.today or date.today())
            return _ok({"messages": n, "known": True, "since_date": since or None, "compiler": ATLAS_MODEL, "usd": round(0.0011 * n, 4), "tokens": 3660 * n,
                        "measured": True, "usd_per_drop": 0.0011, "minutes": n // 6, "confirm": 0.0011 * n > 0.5, "threshold_usd": 0.5})
        if route == "import" and method == "POST":
            if any(j["status"] == "running" for j in self.jobs):
                return self._fail(409, "import_running", "An import is running")
            now = datetime.now(UTC)
            job = {"id": _hex(f"job:{len(self.jobs)}:{now.timestamp()}"), "chat_id": "saved", "chat_title": "Saved Messages", "source_kind": "tg_saved", "status": "running",
                   "total_estimated": 4200, "processed_count": 0, "last_message_id": 91234, "flood_wait_seconds": 0, "flood_wait_until": None,
                   "include_media": bool(sent.get("include_media", True)), "max_file_mb": int(sent.get("max_file_mb", 25)), "since_date": sent.get("since_date"),
                   "total_known": True, "first_message_at": None, "last_message_at": None,
                   "stats": {}, "skipped": [], "error": "", "created_at": iso(now), "updated_at": iso(now), "_since": now, "_base": 0, "_waited": False}
            self.jobs.append(job)
            return _ok({"job": self._job_view(job)}, 201)
        if rest[:1] == ["import"] and len(rest) >= 2:
            job = next((j for j in self.jobs if j["id"] == rest[1]), None)
            if job is None:
                return self._fail(404, "job_not_found", "No such job")
            action = rest[2] if len(rest) > 2 else ""
            if not action and method == "GET":
                return _ok({"job": self._job_view(job)})
            self._job_view(job)
            if job["status"] in ("done", "failed", "cancelled"):
                return self._fail(409, "job_finished", "The job is finished")
            if action == "pause":
                self._freeze(job)
                job["status"] = "paused"
                job["flood_wait_seconds"] = 0
                job["flood_wait_until"] = None
            elif action == "resume":
                job["status"] = "running"
                job["_since"] = datetime.now(UTC)
                job["_base"] = job["processed_count"]
            elif action == "cancel":
                self._freeze(job)
                job["status"] = "cancelled"
            return _ok({"job": self._job_view(job)})
        return _err(404, f"no such Telegram route: {method} {route}")
