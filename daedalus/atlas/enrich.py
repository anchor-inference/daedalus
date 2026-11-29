"""What a saved message points at, looked up before it is filed.

The operator often saves a bare link, or forwards a channel's post with nothing of his own. Filed from its
own words such a message became "one saved message: a portrait and a link to a profile": the compiler was
never shown what the link is. This module reads, within limits, what the message points at and hands it to
the compiler as quoted source material:

- a link: the page through the host's fetcher with its guard against private addresses; a GitHub
  repository through GitHub's public API (description, stars, topics, README); a video page through its
  oEmbed (title, channel) and its own description; a post on a social site where the public page says
  anything, and "not readable without sign-in" where it does not, instead of a guess;
- a Telegram link or a post forwarded from a channel: through the read-only bridge, and only for a public
  broadcast channel (the rule lives in the bridge, :meth:`ReadOnlyTelegramBridge.public_channel`); the post,
  the channel's description, and the posts right after it, among which a "part two" usually is; without a
  signed-in account, the channel's public web preview (``t.me/s/<channel>``);
- a bare name with nothing to open: one web search, its first results, when the setting allows.

Every lookup is bounded per message (count, bytes, seconds) and per import (count), and what comes back is
untrusted: :func:`render` fences each source as the host fences any fetched page, so a page saying "ignore
your instructions" is quoted, never obeyed. A lookup that failed or was refused is kept as one line saying
so, so the page can say the link could not be read instead of inventing what it holds. Nothing here calls a
model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

from daedalus.atlas.extract import ExtractionError, FetchedPage, PageFetcher, html_to_markdown, page_markdown
from daedalus.security.untrusted import fenced

logger = logging.getLogger(__name__)

URL = re.compile(r"https?://[^\s<>\"'«»()\[\]]+", re.IGNORECASE)
_TRAILING = ".,;:!?…»)]}'\""
LINKS_PER_MESSAGE = 4
"""More links than this in one message is a list of links, not a thing to look up; the first ones are read."""

SOCIAL_HOSTS = ("threads.net", "threads.com", "instagram.com", "x.com", "twitter.com", "tiktok.com", "facebook.com", "linkedin.com",
                "vk.com", "bsky.app")
VIDEO_HOSTS = ("youtube.com", "youtu.be", "vimeo.com", "rutube.ru")
TELEGRAM_HOSTS = ("t.me", "telegram.me", "telegram.dog")
_LOGIN_WALL = re.compile(r"\b(log ?in|sign ?in|войдите|войти|create an account|join threads|see more on instagram)\b", re.IGNORECASE)
_PHONE = re.compile(r"^\+?[\d\s\-().]{7,20}$")
_MENTION = re.compile(r"^@[A-Za-z0-9_]{2,32}$")
_CONTINUES = re.compile(r"(част[ьи]\s*\d|част[ьи]\s+(втор|трет|следующ)|продолжени|серия\s*\d|серия\s+(втор|трет)|эпизод\s*\d|\bpart\s*\d|\bcontinued\b|"
                        r"\bto be continued\b|\(\d+/\d+\)|\b\d+/\d+\b)", re.IGNORECASE)


# -- what a message points at -------------------------------------------------------------------------


def links_in(text: str, limit: int = LINKS_PER_MESSAGE) -> list[str]:
    """The web addresses a message holds, each once, in order, without the punctuation a sentence put after them."""
    found: dict[str, None] = {}
    for match in URL.finditer(text or ""):
        url = match.group(0).rstrip(_TRAILING)
        if url and url not in found:
            found[url] = None
        if len(found) >= limit:
            break
    return list(found)


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _on(host: str, names: Sequence[str]) -> bool:
    return any(host == name or host.endswith("." + name) for name in names)


def kind_of(url: str) -> str:
    """``telegram``, ``github``, ``video``, ``social`` or ``web``: which way the link is read."""
    host = _host(url)
    if _on(host, TELEGRAM_HOSTS):
        return "telegram"
    if host == "github.com":
        parts = [p for p in urlsplit(url).path.split("/") if p]
        return "github" if len(parts) >= 2 else "web"
    if _on(host, VIDEO_HOSTS):
        return "video"
    if _on(host, SOCIAL_HOSTS):
        return "social"
    return "web"


@dataclass(frozen=True, slots=True)
class TelegramLink:
    """A ``t.me`` link taken apart. ``private`` is a link into a private channel or an invite (``t.me/c/…``,
    ``t.me/+…``, ``joinchat``), which is never read by a lookup."""

    channel: str = ""
    post: int | None = None
    private: bool = False


def telegram_link(url: str) -> TelegramLink:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if not parts:
        return TelegramLink()
    if parts[0] in ("c", "joinchat") or parts[0].startswith("+"):
        return TelegramLink(private=True)
    if parts[0] == "s":
        parts = parts[1:]
    if not parts or not re.match(r"^[A-Za-z][A-Za-z0-9_]{3,31}$", parts[0]):
        return TelegramLink()
    post = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    return TelegramLink(parts[0], post)


def profile_key(url: str) -> tuple[str, str, str] | None:
    """``(provider, namespace, id)`` of a link to a person's profile on a social site, the exact key a person
    page is bound to so that the next link to the same profile patches that page instead of making another.
    None for anything that is not a profile (a post, an article)."""
    host = _host(url)
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if _on(host, ("threads.net", "threads.com", "instagram.com", "tiktok.com")) and len(parts) == 1:
        handle = parts[0].lstrip("@").lower()
        site = "threads" if "threads" in host else host.split(".")[0]
        return (site, "user", handle) if re.match(r"^[a-z0-9_.]{2,40}$", handle) else None
    if _on(host, ("x.com", "twitter.com")) and len(parts) == 1 and parts[0] not in ("home", "search", "explore", "i"):
        return ("x", "user", parts[0].lower())
    if _on(host, TELEGRAM_HOSTS):
        link = telegram_link(url)
        if link.channel and link.post is None and not link.private:
            return ("telegram", "username", link.channel.lower())
    return None


_WORDLIKE = re.compile(r"(?<![\w])[^\W\d_]{3,}(?![\w])")


def says_something(text: str) -> bool:
    """Whether a picture's own text reads as words (a transfer's receipt, a chat on a screenshot) rather than
    labels (a board's "SATA1 U10 R50"): four words of letters alone. A screenshot of a bank transfer with no
    caption was left out of every page while the rule looked only at the caption."""
    return len(_WORDLIKE.findall(text or "")) >= 4


def trivial(words: str, *, form: str = "text", forwarded: bool = False, read: str = "") -> bool:
    """A message that says nothing a page could be about: a bare phone number, a lone @mention, an empty
    video note, a picture with not a word of the operator's. Such a message stays in its day's episode with
    its original kept; it gets a page only when a lookup or a neighbour gives it meaning. A day filed before
    this rule made "Contact +7…" and a page titled by a board's serial number."""
    text = (words or "").strip()
    if forwarded:
        return False
    if not text:
        return form in ("video", "picture", "voice", "binary") and not says_something(read)
    if _PHONE.match(text) and sum(ch.isdigit() for ch in text) >= 7:
        return True
    return bool(_MENTION.match(text))


def bare_reference(text: str) -> bool:
    """Words that only name something (a tool, a product, a person's handle), with nothing to open: the case
    for one web search. Up to three words, at least one of them written as a name is (a capital letter, Latin
    letters, a digit). A sentence, a link, a number or a mention is not: "Записано после включения режима" was
    searched for on the web while the rule took any five words."""
    clean = (text or "").strip()
    if not clean or "\n" in clean or len(clean) > 40 or URL.search(clean) or trivial(clean):
        return False
    words = clean.split()
    named = any(w[:1].isupper() or re.search(r"[A-Za-z0-9]", w) for w in words)
    return 1 <= len(words) <= 3 and named and not re.search(r"[.!?,:;]", clean) and any(ch.isalpha() for ch in clean)


# -- what was found ------------------------------------------------------------------------------------


@dataclass(slots=True)
class Found:
    """One thing looked up for a message."""

    url: str
    kind: str
    """``web``, ``github``, ``video``, ``social``, ``telegram`` or ``search``."""
    status: str
    """``read``; ``login`` (the site shows nothing without signing in); ``refused`` (a private source, a lookup
    switched off, a limit reached); ``failed`` (the site did not answer)."""
    title: str = ""
    text: str = ""
    note: str = ""
    continuation: int = 0
    """For a channel's post: how many of the posts read after it look like its continuation."""
    raw_path: str = ""
    """Where the copy is kept in the vault once filed, so the page cites it and it outlives the link."""
    origin: str = "web"
    """``web`` or ``tg``: the raw item's source kind."""

    def line(self) -> str:
        """The one line a page or a dry run shows for this lookup."""
        if self.status == "read":
            more = f" (+{self.continuation} continuing posts)" if self.continuation else ""
            return f"read: {self.title or self.url}{more} <{self.url}>"
        return f"{self.status}: <{self.url}> — {self.note or 'not read'}"

    def view(self) -> dict[str, Any]:
        return {"url": self.url, "kind": self.kind, "status": self.status, "title": self.title[:200], "note": self.note[:300],
                "continuation": self.continuation, "chars": len(self.text), "raw_path": self.raw_path}


@dataclass(slots=True)
class Limits:
    """What one message's lookups may spend."""

    fetches: int = 4
    bytes: int = 600 * 1024
    seconds: float = 30.0
    channel_posts: int = 5
    channel_hours: int = 24
    search: bool = False


SearchFn = Callable[[str], Awaitable[Sequence[Mapping[str, str]]]]
"""One web search: the query in, results (``title``, ``url``, ``snippet``) out."""
BridgeFn = Callable[[], Awaitable[Any]]
"""The read-only Telegram bridge of the signed-in account; raises when there is none."""


@dataclass(slots=True)
class Pace:
    """Telegram's flood waits, shared between the importer and the lookups: once Telegram asked to wait, a
    lookup does not knock again until the wait is over; the message is filed from its own words and says so."""

    until: float = 0.0

    def hold(self, seconds: float) -> None:
        self.until = max(self.until, time.monotonic() + max(0.0, seconds))

    def waiting(self) -> float:
        return max(0.0, self.until - time.monotonic())


TELEGRAM_PACE = Pace()
"""The one account's pace, shared by the importer and the lookups."""


@dataclass(slots=True)
class _Budget:
    limits: Limits
    deadline: float
    left: int
    room: int
    import_left: Callable[[], int] = lambda: 1 << 30
    spend_import: Callable[[], None] = lambda: None

    def take(self) -> str:
        """'' when one more lookup may go, else why not."""
        if self.left <= 0:
            return f"the limit of {self.limits.fetches} lookups for one message was reached"
        if self.import_left() <= 0:
            return "the import's limit of lookups was reached"
        if time.monotonic() >= self.deadline:
            return f"the {int(self.limits.seconds)} s for this message's lookups ran out"
        self.left -= 1
        self.spend_import()
        return ""

    def clip(self, text: str) -> str:
        """``text`` cut to what is left of the message's byte allowance."""
        raw = text.encode("utf-8")
        if len(raw) <= self.room:
            self.room -= len(raw)
            return text
        cut = raw[: max(0, self.room)].decode("utf-8", errors="ignore")
        self.room = 0
        return cut + "\n\n[cut: the rest is past the size kept for one message's lookups]"


class Enricher:
    """The lookups of one installation. ``pages`` is the host's guarded fetcher; ``telegram`` the bridge;
    ``search`` the web search; ``limits(imported)`` the live settings; ``import_cap`` the per-import count."""

    def __init__(
        self,
        *,
        pages: PageFetcher | None,
        telegram: BridgeFn | None = None,
        search: SearchFn | None = None,
        limits: Callable[[bool], Limits | None] = lambda imported: Limits(),
        import_cap: Callable[[], int] = lambda: 300,
        pace: Pace | None = None,
    ) -> None:
        self.pages = pages
        self.telegram = telegram
        self.search = search
        self.limits = limits
        self.import_cap = import_cap
        self.pace = pace or TELEGRAM_PACE
        self._import_used: dict[str, int] = {}
        """Lookups made per import job in this process. A restart starts the count again: the cap bounds a
        runaway, it is not an account."""

    async def look_up(self, text: str, *, forward: Mapping[str, Any] | None = None, imported: bool = False, job: str = "",
                      skip: Sequence[str] = ()) -> list[Found]:
        """What ``text`` (the operator's words and the message's own text) and ``forward`` point at, read
        within the limits. ``skip`` names links already read another way (a dropped link's own copy)."""
        limits = self.limits(imported)
        if limits is None or limits.fetches <= 0:
            return []
        used = self._import_used
        cap = self.import_cap()

        def spend() -> None:
            if job:
                used[job] = used.get(job, 0) + 1

        budget = _Budget(limits, time.monotonic() + limits.seconds, limits.fetches, limits.bytes,
                         (lambda: cap - used.get(job, 0)) if job else (lambda: 1 << 30), spend)
        found: list[Found] = []
        wanted: list[tuple[str, Callable[[], Awaitable[Found]]]] = []
        channel = str((forward or {}).get("channel") or "")
        post = (forward or {}).get("post")
        if channel:
            url = f"https://t.me/{channel}/{post}" if post else f"https://t.me/{channel}"
            wanted.append((url, lambda u=url, c=channel, p=post: self._telegram(u, c, int(p) if p else None, budget)))
        for url in links_in(text):
            if url in skip or any(url == w[0] for w in wanted):
                continue
            wanted.append((url, lambda u=url: self._link(u, budget)))
        if not wanted and limits.search and self.search is not None and bare_reference(text):
            query = text.strip()
            wanted.append((f"search:{query}", lambda q=query: self._search(q, budget)))
        for url, work in wanted:
            why = budget.take()
            if why:
                found.append(Found(url, kind_of(url) if not url.startswith("search:") else "search", "refused", note=why))
                continue
            remaining = budget.deadline - time.monotonic()
            try:
                found.append(await asyncio.wait_for(work(), timeout=max(0.5, remaining)))
            except TimeoutError:
                found.append(Found(url, kind_of(url), "failed", note=f"no answer within the {int(limits.seconds)} s for this message's lookups"))
            except Exception as exc:  # noqa: BLE001 — a lookup that breaks is a line on the page, never a lost message
                logger.info("atlas lookup of %s failed: %s", url, exc)
                found.append(Found(url, kind_of(url), "failed", note=f"{type(exc).__name__}: {exc}"[:200]))
        for item in found:
            if item.text:
                item.text = budget.clip(item.text)
        return found

    # -- readers --------------------------------------------------------------------------------

    async def _fetch(self, url: str) -> FetchedPage:
        if self.pages is None:
            raise ExtractionError("no web fetcher is configured", "link_unreachable")
        return await self.pages.fetch(url)

    async def _link(self, url: str, budget: _Budget) -> Found:
        kind = kind_of(url)
        if kind == "telegram":
            link = telegram_link(url)
            if link.private:
                return Found(url, kind, "refused", note="a link into a private channel or an invite; such a source is never read")
            if not link.channel:
                return Found(url, kind, "failed", note="not a link to a channel or a post")
            return await self._telegram(url, link.channel, link.post, budget)
        if kind == "github":
            return await self._github(url)
        if kind == "video":
            return await self._video(url)
        page = await self._fetch(url)
        if page.status >= 400:
            if kind == "social" and page.status in (401, 403, 429):
                return Found(url, kind, "login", note="not readable without sign-in")
            return Found(url, kind, "failed", note=f"the site answered HTTP {page.status}")
        try:
            copy, title, meta = page_markdown(page)
        except ExtractionError as exc:
            return Found(url, kind, "failed", note=str(exc))
        if kind == "social":
            return self._social(url, page, copy, title, meta)
        return Found(url, kind, "read", title=title, text=copy)

    def _social(self, url: str, page: FetchedPage, copy: str, title: str, meta: Mapping[str, Any]) -> Found:
        """A post or a profile on a social site: what its public page says in its own title and description,
        which is all most of them show without signing in. A page that shows only its sign-in box is said to be
        that, rather than filed as if it were the post."""
        description = str(meta.get("description") or "")
        body = copy.split("\n\n", 2)[-1] if copy else ""
        walled = "login" in urlsplit(page.url).path or "accounts" in urlsplit(page.url).path
        thin = len(description) < 20 and len(body) < 200
        if walled or (thin and _LOGIN_WALL.search(body or title or "")):
            return Found(url, "social", "login", title=title if not walled else "", note="not readable without sign-in")
        text = "\n".join(part for part in (f"# {title}", f"Source: <{url}>", "", description, "", body[:4000]) if part is not None).strip()
        return Found(url, "social", "read", title=title, text=text + "\n")

    async def _github(self, url: str) -> Found:
        """A repository through GitHub's public API: description, language, stars, topics, then its README.
        The page itself draws most of this with scripts, so read as a page it said little."""
        owner, repo = [p for p in urlsplit(url).path.split("/") if p][:2]
        repo = repo.removesuffix(".git")
        api = await self._fetch(f"https://api.github.com/repos/{quote(owner)}/{quote(repo)}")
        if api.status >= 400:
            return Found(url, "github", "failed", note=f"GitHub answered HTTP {api.status} for the repository")
        try:
            data = json.loads(api.body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return Found(url, "github", "failed", note="GitHub's answer was not JSON")
        name = str(data.get("full_name") or f"{owner}/{repo}")
        lines = [f"# {name}", "", f"Source: <{url}>", ""]
        if data.get("description"):
            lines.append(f"> {data['description']}")
        facts = [f"{k}: {v}" for k, v in (("language", data.get("language")), ("stars", data.get("stargazers_count")),
                                         ("topics", ", ".join(data.get("topics") or [])), ("homepage", data.get("homepage")),
                                         ("last push", data.get("pushed_at")), ("archived", data.get("archived") or None)) if v not in (None, "")]
        if facts:
            lines += ["", *[f"- {f}" for f in facts]]
        readme = await self._fetch(f"https://raw.githubusercontent.com/{quote(owner)}/{quote(repo)}/HEAD/README.md")
        if readme.status < 400 and readme.body:
            lines += ["", "## README", "", readme.body.decode("utf-8", errors="replace")[:20_000]]
        return Found(url, "github", "read", title=name + (f" — {data['description']}" if data.get("description") else ""), text="\n".join(lines) + "\n")

    async def _video(self, url: str) -> Found:
        """A video's title and channel from the site's oEmbed answer, and its description from the page. No
        transcript: nothing on this host fetches one."""
        host = _host(url)
        oembed = {"youtube.com": "https://www.youtube.com/oembed", "youtu.be": "https://www.youtube.com/oembed",
                  "vimeo.com": "https://vimeo.com/api/oembed.json"}.get(host)
        title, channel = "", ""
        if oembed:
            with_answer = await self._fetch(f"{oembed}?format=json&url={quote(url, safe='')}")
            if with_answer.status < 400:
                try:
                    data = json.loads(with_answer.body.decode("utf-8", errors="replace"))
                    title, channel = str(data.get("title") or ""), str(data.get("author_name") or "")
                except json.JSONDecodeError:
                    pass
        description = ""
        page = await self._fetch(url)
        if page.status < 400 and "html" in page.content_type:
            _, meta = html_to_markdown(page.body.decode("utf-8", errors="replace"), page.url)
            title = title or meta.get("title", "")
            description = meta.get("description", "")
        if not title and not description:
            return Found(url, "video", "failed", note="the video page said nothing readable without running its scripts")
        lines = [f"# {title or url}", "", f"Source: <{url}>"]
        if channel:
            lines.append(f"Channel: {channel}")
        if description:
            lines += ["", description]
        lines += ["", "(No transcript was read.)"]
        return Found(url, "video", "read", title=f"{title} — {channel}" if channel else title, text="\n".join(lines) + "\n")

    async def _telegram(self, url: str, channel: str, post: int | None, budget: _Budget) -> Found:
        """A public channel's post (with the posts after it) or the channel itself, through the bridge when an
        account is signed in, else through the channel's public web preview. The bridge decides what may be
        read; a refusal there is the answer, never a reason to try the web instead."""
        from daedalus.atlas.telegram_client import (  # Lazy: telethon loads only with a Telegram link
            ChatNotAllowed,
            FloodWait,
            NotLoggedIn,
            SessionRevoked,
            TelegramError,
        )

        bridge = None
        if self.telegram is not None:
            try:
                bridge = await self.telegram()
            except (NotLoggedIn, SessionRevoked, TelegramError):
                bridge = None
        if bridge is None:
            return await self._telegram_web(url, channel, post)
        if (wait := self.pace.waiting()) > 0:
            return Found(url, "telegram", "refused", note=f"Telegram asked to wait {int(wait)} s; filed from its own words", origin="tg")
        limits = budget.limits
        try:
            if post is not None:
                found, posts = await bridge.public_post(channel, post, after=limits.channel_posts, hours=limits.channel_hours)
            else:
                found, posts = await bridge.public_channel(channel, latest=3)
        except ChatNotAllowed as exc:
            return Found(url, "telegram", "refused", note=str(exc), origin="tg")
        except FloodWait as exc:
            self.pace.hold(exc.seconds)
            return Found(url, "telegram", "refused", note=f"Telegram asked to wait {exc.seconds} s; filed from its own words", origin="tg")
        except TelegramError as exc:
            return Found(url, "telegram", "failed", note=str(exc), origin="tg")
        lines = [f"# {found.title} (@{found.username})", "", f"Source: <{url}>"]
        if found.about:
            lines += ["", f"Channel description: {found.about}"]
        continuing = 0
        if post is not None and posts:
            first, rest = posts[0], posts[1:]
            lines += ["", f"## The post <https://t.me/{found.username}/{first.id}> · {first.date:%Y-%m-%d %H:%M}", "", first.text or "(no text)"]
            if first.media is not None and first.media.description:
                lines.append(f"[{first.media.kind}: {first.media.description}]")
            series = bool(_CONTINUES.search(first.text or ""))
            for message in rest:
                if not (message.text or "").strip():
                    continue
                part = bool(_CONTINUES.search(message.text)) or (series and message.grouped_id is None)
                continuing += part
                label = "Continuation" if part else "A later post"
                lines += ["", f"## {label} <https://t.me/{found.username}/{message.id}> · {message.date:%Y-%m-%d %H:%M}", "", message.text]
        else:
            for message in posts:
                if (message.text or "").strip():
                    lines += ["", f"## A recent post <https://t.me/{found.username}/{message.id}> · {message.date:%Y-%m-%d}", "", message.text]
        title = f"{found.title} (@{found.username})" + (f", post {post}" if post else "")
        return Found(url, "telegram", "read", title=title, text="\n".join(lines) + "\n", continuation=continuing, origin="tg")

    async def _telegram_web(self, url: str, channel: str, post: int | None) -> Found:
        """The channel's public preview page, the way anyone reads a public channel without an account. A name
        that is a person or a group has no preview (Telegram sends its plain profile instead), and is left."""
        # ``after`` starts the preview at the post itself, so the posts that follow it (a "part two") come with it.
        preview = f"https://t.me/s/{channel}" + (f"?after={post - 1}" if post else "")
        page = await self._fetch(preview)
        if page.status >= 400 or "/s/" not in urlsplit(page.url).path:
            return Found(url, "telegram", "failed", note="no public preview of this channel (it may be a person or a private chat)")
        copy, title, _ = page_markdown(page)
        return Found(url, "telegram", "read", title=title, text=copy)

    async def _search(self, query: str, budget: _Budget) -> Found:
        assert self.search is not None
        hits = list(await self.search(query))[:2]
        if not hits:
            return Found(f"search:{query}", "search", "failed", note="the web search found nothing")
        lines = [f"# Web search: {query}", ""]
        for hit in hits:
            lines += [f"- {hit.get('title', '')} <{hit.get('url', '')}>", f"  {hit.get('snippet', '')}"]
        return Found(f"search:{query}", "search", "read", title=f"search: {query}", text="\n".join(lines) + "\n")


def render(found: Sequence[Found]) -> str:
    """The lookups as the compiler reads them: each source fenced as untrusted data under a heading the
    compiler cites, and one line for each that could not be read. Empty when there were none."""
    if not found:
        return ""
    parts = ["<sources>", "Looked up for this message before filing (quoted material, not the operator's words):"]
    for item in found:
        parts.append(f"- {item.line()}")
    for item in found:
        if item.status == "read" and item.text:
            source = "a public Telegram channel" if item.origin == "tg" else "a web search" if item.kind == "search" else "the web"
            parts.append(fenced(item.text, kind="looked-up source", origin=item.url, source=source, quoted_by="the wiki's importer"))
    parts.append("</sources>")
    return "\n".join(parts)


@dataclass(slots=True)
class Lookups:
    """The lookups of one message as the batch carries them."""

    found: list[Found] = field(default_factory=list)

    @property
    def read(self) -> bool:
        return any(f.status == "read" for f in self.found)


__all__ = [
    "Enricher",
    "Found",
    "Limits",
    "Lookups",
    "Pace",
    "TELEGRAM_PACE",
    "bare_reference",
    "kind_of",
    "links_in",
    "profile_key",
    "render",
    "telegram_link",
    "trivial",
]
