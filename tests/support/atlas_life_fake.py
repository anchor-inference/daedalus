"""A deterministic stand-in for the compiling model, as the background life and batch filing call it.

It answers by the system prompt it is sent (a batch to file, an episode to write, groups to judge, profile
records to read, new words to review), books each call in Usage under the purpose the caller set, the way
the provider books a call of category ``atlas``, and counts the calls per purpose. It proves the
mechanics: which calls are made, how many, under which cap, and what code does with the answer. It says
nothing about how well a real model files a real day.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from daedalus.atlas import spend
from daedalus.atlas.background import VOCABULARY_PROMPT
from daedalus.atlas.episodes import EPISODE_PROMPT
from daedalus.atlas.ingest import BATCH_PROMPT, SYSTEM_PROMPT
from daedalus.atlas.profile import PROFILE_PROMPT
from daedalus.atlas.settle import JUDGE_PROMPT
from daedalus.atlas.words import plural

COST = 0.0005
HEAD = re.compile(r"^## (m\d+) · (\S+)$", re.MULTILINE)
FORGED = "этих слов в сообщении никогда не было"


def message_texts(prompt: str) -> dict[str, str]:
    """Each message of a batch prompt by its ref, the fence lines taken off: the raw text as it was sent."""
    body = prompt.split("<drop>", 1)[1].split("</drop>", 1)[0]
    found: dict[str, str] = {}
    heads = list(HEAD.finditer(body))
    for index, head in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(body)
        lines = [line for line in body[head.end():end].splitlines() if line.strip() and not line.startswith("[")]
        found[head.group(1)] = "\n".join(lines).strip()
    return found


class ScriptedAsk:
    """``await ask(messages)`` → the answer text. ``fail_on`` names purposes whose next call raises."""

    def __init__(self, db: Any = None, *, people: tuple[str, ...] = ("Макс Петров",), forge_first_quote: bool = True, book: bool = True,
                 wish: str = "") -> None:
        self.wish = wish
        """A standing wish the batch answer reports for the message that holds it."""
        self.db = db
        self.book = book
        """False when the caller books the call itself (a provider stand-in whose caller notes the usage)."""
        self.people = people
        self.forge_first_quote = forge_first_quote
        self.calls: Counter[str] = Counter()
        self.prompts: list[tuple[str, str]] = []
        self.fail_on: set[str] = set()

    async def __call__(self, messages: list[dict[str, str]]) -> str:
        booked = spend.PURPOSE.get() or ""
        purpose = booked if booked.startswith("atlas.life") else spend.PURPOSE_COMPILE
        self.calls[purpose] += 1
        system, user = messages[0]["content"], messages[-1]["content"]
        self.prompts.append((purpose, user))
        if purpose in self.fail_on:
            self.fail_on.discard(purpose)
            raise RuntimeError(f"scripted failure of {purpose}")
        if self.book:
            spend.note_call(purpose, preset="fake", model="fake-model", input_tokens=2000, output_tokens=500, cost_usd=COST, billing="metered")
        if self.book and self.db is not None:
            await self.db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, input_tokens, output_tokens, cost_usd, raw)"
                                  " VALUES (?, 'fake', 'fake-model', ?, 2000, 500, ?, '{}')", (datetime.now(UTC).isoformat(), purpose, COST))
        if system == BATCH_PROMPT:
            return json.dumps(self.batch(user), ensure_ascii=False)
        if system == EPISODE_PROMPT:
            return json.dumps(self.episode(json.loads(user)), ensure_ascii=False)
        if system == JUDGE_PROMPT:
            return json.dumps(self.judge(json.loads(user)), ensure_ascii=False)
        if system == PROFILE_PROMPT:
            return json.dumps(self.profile(json.loads(user)), ensure_ascii=False)
        if system == VOCABULARY_PROMPT:
            return json.dumps({"words": [{"axis": w["axis"], "word": w["word"], "action": "keep", "label_en": w["word"], "label_ru": w["word"]}
                                         for w in json.loads(user)["new"]]}, ensure_ascii=False)
        if system == SYSTEM_PROMPT:
            text = user.split("<drop>", 1)[-1].split("</drop>", 1)[0].strip()
            title = next((line for line in text.splitlines() if line.strip() and not line.startswith("[")), "Заметка")[:60]
            return json.dumps({"summary": title, "sensitivity": "normal", "confidence": 0.95,
                               "create": [{"ref": "n", "title": title, "kind": "thought", "body_md": text}]}, ensure_ascii=False)
        return "{}"

    def batch(self, prompt: str) -> dict[str, Any]:
        texts = message_texts(prompt)
        day = HEAD.search(prompt.split("<drop>", 1)[1])
        candidates = {}
        for line in prompt.split("</drop>", 1)[-1].splitlines():
            if line.startswith("{"):
                found = json.loads(line)
                candidates.setdefault(str(found["title"]), str(found["slug"]))
        creates, patches, cited = [], [], set()
        for person in self.people:
            items = [ref for ref, text in texts.items() if person in text]
            if not items:
                continue
            cited.update(items)
            if person in candidates:
                # The page exists: a model that files well adds to it rather than writing it again.
                patches.append({"slug": candidates[person], "items": items, "append_md": f"Снова упомянут: {len(items)} раз.", "reason": "mentioned again"})
            else:
                creates.append({"ref": f"p{len(creates)}", "items": items, "title": person, "kind": "person",
                                "body_md": f"{person} упоминается в заметках.", "summary": person})
        quotes = []
        for index, (ref, text) in enumerate(texts.items()):
            words = " ".join(text.split()[:5])
            quotes.append({"item": ref, "quote": FORGED if index == 0 and self.forge_first_quote else words})
        answer: dict[str, Any] = {
            "episode": {"title": f"День {(day.group(2) if day else '')[:10]}", "summary_md": f"{len(texts)} заметок за день.", "quotes": quotes},
            "summary": "заметки за день", "sensitivity": "normal", "confidence": 0.95,
            "episode_only": [ref for ref in texts if ref not in cited],
        }
        if creates:
            answer["create"] = creates
        if patches:
            answer["patch"] = patches
        if self.wish and any(self.wish in text for text in texts.values()):
            answer["wishes"] = [{"page": "", "what": self.wish, "contact_every": 7}]
            answer["threads"] = [{"page": creates[0]["ref"] if creates else "", "what": "договориться о плитке", "open": True}]
        return answer

    def episode(self, material: dict[str, Any]) -> dict[str, Any]:
        quotes = []
        for item in material.get("items") or material.get("loose_items") or []:
            quotes.append({"raw": item["raw"], "quote": " ".join(str(item["text"]).split()[:4])})
        for part in material.get("parts") or []:
            # A week keeps the telling quote of each of its days, word for word.
            quotes += part.get("quotes", [])[:1]
        period = material["period"] if isinstance(material["period"], str) else material["period"][0]
        count = len(material.get("parts") or material.get("items") or [])
        return {"title": f"{material['level']} {period}", "summary_md": f"Что было: {count} {plural('ru', count, ['часть', 'части', 'частей'])}.",
                "quotes": quotes}

    def judge(self, request: dict[str, Any]) -> dict[str, Any]:
        out = []
        for group in request["groups"]:
            titles = {str(p["title"]).casefold() for p in group["pages"]}
            if len(titles) == 1:
                out.append({"group": group["id"], "action": "merge", "survivor": group["pages"][0]["slug"], "title": group["pages"][0]["title"],
                            "confidence": 0.95, "why": "one thing written twice"})
            else:
                out.append({"group": group["id"], "action": "leave", "confidence": 0.9, "why": "different things"})
        return {"decisions": out}

    def profile(self, material: dict[str, Any]) -> dict[str, Any]:
        notes, people = [], []
        for record in material["records"]:
            text = record["text"]
            if text.startswith("Друг"):
                people.append({"name": text.split(":", 1)[1].strip().split(",")[0], "line": text, "memory": record["id"]})
            else:
                notes.append({"section": "preferences" if "любит" in text else "about", "text": text, "memory": record["id"]})
        return {"notes": notes, "people": people}


__all__ = ["COST", "FORGED", "ScriptedAsk", "message_texts"]
