"""Public search and document reading. A hit only nominates a URL, never evidence."""

import asyncio
import base64
import hashlib
import html
import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

import httpx

from daedalus.config import WebToolsConfig
from daedalus.security.redact import redact
from daedalus.security.untrusted import inert, injection_signs
from daedalus.tools import web, websearch

from . import pdf
from .catalogues import ENDPOINTS, Catalogue, pubmed_record
from .models import Source

DOMAINS = {
    "web": (), "github": ("github.com",), "openalex": ("openalex.org",),
    "semantic_scholar": ("semanticscholar.org",), "crossref": ("crossref.org",),
    "arxiv": ("arxiv.org",), "pubmed": ("pubmed.ncbi.nlm.nih.gov",),
}


class SearchProvider(Protocol):
    async def search(self, query: str) -> list[str]: ...


class WebProvider:
    def __init__(self, config: WebToolsConfig, domains: tuple[str, ...]):
        self.config = config
        self.domains = domains

    async def search(self, query: str) -> list[str]:
        result = await websearch.search(websearch.SearchQuery(query, limit=6, domains=self.domains), self.config)
        # No hits because every backend failed is not an empty answer. Cached as empty, it finished
        # the question without evidence for the whole run. One backend that answered with nothing is
        # an answer, though: a fallback that is not installed always fails, and reading its error as
        # an outage gave up narrow questions that simply had no hits.
        if not result.hits and result.attempts and all(a.error for a in result.attempts):
            raise OSError("search unavailable")
        return [hit.url for hit in result.hits]


def public_text(text: str) -> bool:
    return bool(text.strip()) and redact(text) == text and not injection_signs(text) and not re.search(
        r"@|://|\b(?:password|token|secret|пароль)\s*[:=]|(?:\d+\.){3}\d+", text, re.I,
    )


def canonical(url: str) -> str:
    try:
        u = urlsplit(url)
        if (u.scheme not in ("http", "https") or not u.hostname or u.username is not None
                or u.port not in (None, 80, 443) or len(url) > 2048 or redact(url) != url
                or re.search(r'[\s\\<>"]', url)):
            return ""
        query = urlencode([(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                           if not k.lower().startswith(("utm_", "fbclid", "gclid"))])
        return u._replace(netloc=u.netloc.lower(), fragment="", query=query, path=u.path or "/").geturl()
    except ValueError:
        return ""


OPENALEX_WORK = re.compile(r"https?://(?:www\.|api\.)?openalex\.org/(?:works/)?(W\d+)/?", re.I)


# Query parameters that carry the words of a search, not a page's tab or view.
SEARCH_TERMS = {"q", "query", "search", "search_query", "keyword", "keywords", "term", "terms", "text", "s", "k", "kw"}


def listing(url: str) -> bool:
    """Whether an address is a catalogue listing or search page rather than one document.

    A listing is regenerated from its index on every visit, so a passage quoted from it has no
    stable home and its re-read looks like a substituted page. On openalex.org everything except a
    single work is such a page: keywords, topics, authors, sources and the search screen."""
    u = urlsplit(url)
    host = (u.hostname or "").removeprefix("www.")
    segments = [s for s in u.path.lower().split("/") if s]
    if host in ("openalex.org", "api.openalex.org"):
        return not OPENALEX_WORK.fullmatch(url)
    if host.startswith("scholar.google."):
        return True
    if host == "pubmed.ncbi.nlm.nih.gov" and not segments:
        return True
    if host == "github.com" and segments[:1] in (["search"], ["topics"]):
        return True
    if host == "arxiv.org" and segments[:1] in (["list"], ["a"], ["search"]):
        return True
    # Elsewhere only a search route carrying a search term is a listing. Refusing any path with a
    # "search" segment rejected real documents: Google's Search Central guides under /search/docs,
    # MDN's page on URL.search, a repository named "search" and Azure AI Search's documentation.
    # Any query string was not enough either: a repository's /search?tab=readme-ov-file is its page.
    terms = {name.lower() for name, _ in parse_qsl(u.query, keep_blank_values=True)}
    return bool(segments) and segments[-1] in ("search", "keywords") and bool(terms & SEARCH_TERMS)


def openalex_record(endpoint: str, record: dict) -> tuple[Source, str]:
    """A work from the OpenAlex API, identified by its DOI when it has one.

    The openalex.org page is a script-built application whose title and author tags differ between
    visits, so it is read through the JSON record and filed under the DOI it names."""
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", record.get("doi") or "", flags=re.I).lower()
    positions = record.get("abstract_inverted_index") or {}
    words = sorted((place, word) for word, places in positions.items() for place in places)
    abstract = " ".join(word for _, word in words)
    location = record.get("primary_location") or {}
    venue = (location.get("source") or {}).get("display_name") or ""
    facts = [f"Type: {record.get('type') or 'unknown'}", f"Published: {record.get('publication_date') or ''}"]
    if venue:
        facts.append(f"Venue: {venue}")
    authors = [a["author"]["display_name"] for a in record.get("authorships", [])
               if (a.get("author") or {}).get("display_name")]
    metadata = [("citation_title", record.get("display_name") or record.get("title") or ""), ("citation_doi", doi),
                ("citation_publication_date", record.get("publication_date") or "")]
    metadata.extend(("citation_author", a) for a in authors)
    head = "".join(f'<meta name="{key}" content="{html.escape(value)}">' for key, value in metadata)
    text = "\n".join([record.get("display_name") or "", *facts, abstract])
    source, body = document(endpoint, head + "<p>" + html.escape(text) + "</p>")
    if source.doi:
        source.canonical_url = "https://doi.org/" + source.doi
    source.full_text = "abstract" if abstract else "unknown"
    oa = record.get("best_oa_location") or {}
    source.links = [link for link in dict.fromkeys(canonical(x or "") for x in (
        oa.get("pdf_url"), oa.get("landing_page_url"), location.get("landing_page_url"))) if link]
    return source, body


def differences(stored: Source, fresh: Source) -> dict[str, tuple]:
    """The fields in which a re-read names a different document, with both values for the log.

    The DOI and the canonical address are compared exactly: they are what tells a substituted page.
    Authors compare as a set of normalised names, because catalogues reorder and re-case them and
    write "Surname, Given" as often as "Given Surname", and the title by its words, because the same
    title arrives with different spacing and punctuation."""
    def words(text: str) -> str:
        return " ".join(re.findall(r"\w+", text.casefold()))

    def names(authors: list[str]) -> list[str]:
        return sorted({" ".join(sorted(words(a).split())) for a in authors} - {""})

    pairs = {
        "doi": (stored.doi, fresh.doi),
        "canonical_url": (stored.canonical_url, fresh.canonical_url),
        "title": (words(stored.title), words(fresh.title)),
        "authors": (names(stored.authors), names(fresh.authors)),
    }
    return {field: pair for field, pair in pairs.items() if pair[0] != pair[1]}


class Head(HTMLParser):
    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.canonical = url
        self.meta: dict[str, list[str]] = {}
        self.links: list[str] = []
        self.title = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "meta" and a.get("content"):
            key = (a.get("name") or a.get("property") or "").lower()
            self.meta.setdefault(key, []).append(inert(a["content"])[:300])
        if tag in ("a", "link") and a.get("href"):
            try:
                link = canonical(urljoin(self.url, a["href"]))
            except ValueError:
                return
            if link and tag == "link" and a.get("rel") == "canonical" and urlsplit(link).hostname == urlsplit(self.url).hostname:
                self.canonical = link
            if link and tag == "a" and link != self.url and link not in self.links:
                self.links.append(link)
                if len(self.links) > 200:
                    self.links.pop(0)

    def handle_data(self, data):
        if self.in_title:
            self.title += data

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False


def document(url: str, raw: str, html: bool = True) -> tuple[Source, str]:
    head = Head(url)
    if html:
        head.feed(raw)
    text = redact(inert(web.html_to_text(raw) if html else raw))
    if not text or any(injection_signs(value[i:i+200000]) for value in (text, raw)
                       for i in range(0, len(value), 199800)):
        raise ValueError("unusable document")
    if text.casefold().strip() in ("redirecting", "redirecting...", "loading...", "just a moment..."):
        raise ValueError("empty landing page")
    if len(text) < 5000 and re.search(
        r"cookies must be enabled|enable javascript and cookies|verify (that )?you are human|"
        r"checking your browser|just a moment\.{3}|access denied|captcha verification", text, re.I,
    ):
        raise ValueError("interstitial page")
    meta = head.meta
    title = (meta.get("citation_title") or meta.get("og:title") or [head.title.strip()])[0]
    doi = re.sub(r"^(https?://(dx\.)?doi.org/|doi:\s*)", "", meta.get("citation_doi", [""])[0].lower())
    if not re.fullmatch(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", doi):
        doi = ""
    # Poppler preserves column padding and line wraps. The model quotes ordinary spaces.
    # Normalize before hashing and indexing, so every offset still addresses an exact substring.
    text = " ".join(text.split())
    digest = hashlib.sha256(text.encode()).hexdigest()
    key = doi or head.canonical
    if meta.get("citation_pdf_url"):
        pdf_url = canonical(urljoin(url, meta["citation_pdf_url"][0]))
        if pdf_url:
            head.links.append(pdf_url)
    return Source(
        id="S" + hashlib.sha256(key.encode()).hexdigest()[:16], url=url, canonical_url=head.canonical,
        title=redact(title[:300]), authors=meta.get("citation_author", meta.get("author", []))[:30],
        published=(meta.get("citation_publication_date") or meta.get("article:published_time") or [""])[0],
        doi=doi, retrieved=datetime.now(UTC).isoformat(), kind="publication" if doi else "web",
        full_text=("abstract" if meta.get("citation_pdf_url") else "unknown") if html else "available",
        digest=digest, links=head.links[-39:],
    ), text


class Reader:
    def __init__(self, config: WebToolsConfig):
        self.config = config
        self.providers: dict[str, SearchProvider] = {k: WebProvider(config, v) for k, v in DOMAINS.items()}
        self.providers.update({k: Catalogue(k, self.catalogue) for k in ENDPOINTS})
        self.lock = asyncio.Lock()
        self.host_times: dict[str, float] = {}
        self.next_request = 0.0

    async def pace(self, host: str = ""):
        async with self.lock:
            now = asyncio.get_running_loop().time
            when = max(self.next_request, self.host_times.get(host, 0), now())
            self.next_request = when + 0.4
            if host:
                self.host_times[host] = when + {"export.arxiv.org": 3.1, "api.semanticscholar.org": 1.1}.get(host, 0.4)
        await asyncio.sleep(max(0, when - now()))

    async def catalogue(self, url: str) -> bytes:
        if not any(url.startswith(endpoint + "?") for endpoint in ENDPOINTS.values()):
            raise ValueError("unknown catalogue")
        _, data, _ = await self._get(url, registry=True)
        return data

    async def fetch(self, url: str) -> tuple[Source, str]:
        if listing(url):
            raise ValueError("listing page")
        if match := OPENALEX_WORK.fullmatch(url):
            endpoint = "https://api.openalex.org/works/" + match[1].upper()
            _, raw, _ = await self._get(endpoint, registry=True)
            try:
                return openalex_record(endpoint, json.loads(raw))
            except (TypeError, AttributeError) as exc:
                raise ValueError("malformed catalogue record") from exc
        if match := re.fullmatch(r"https://pubmed\.ncbi\.nlm\.nih\.gov/(\d+)/?", url):
            uid = match[1]
            endpoint = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&retmode=xml&id=" + uid
            _, raw, _ = await self._get(endpoint, registry=True)
            article = pubmed_record(raw, uid)
            metadata = [("citation_title", article["title"]), ("citation_doi", article["doi"]),
                        ("citation_publication_date", article["published"])]
            metadata.extend(("citation_author", a) for a in article["authors"])
            head = "".join(f'<meta name="{key}" content="{html.escape(value)}">' for key, value in metadata)
            source, body = document(url, head + html.escape(article["text"]))
            source.links = [link for link in article["links"] if canonical(link)]
            source.full_text, source.notice = "abstract", article["notice"]
            return source, body
        if match := re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/?", url):
            endpoint = f"https://api.github.com/repos/{match[1]}/readme"
            _, raw, _ = await self._get(endpoint, registry=True)
            readme = json.loads(raw)
            text = base64.b64decode(readme["content"]).decode("utf-8", "replace")
            source, body = document(url, text, False)
            source.kind, source.title = "repository", match[1]
            return source, body
        target, raw, mime = await self._get(url)
        if listing(target):
            raise ValueError("listing page")
        if mime == "application/pdf":
            parsed = await pdf.pages(raw)
            text = "\n".join(f"[Page {i}]\n{page}" for i, page in enumerate(parsed["pages"], 1))
            source, body = await asyncio.to_thread(document, target, text, False)
            source.kind = "pdf"
            source.title = redact(inert(parsed["title"]))
            source.authors = [redact(inert(parsed["author"]))] if parsed["author"] else []
            source.full_text = "available" if parsed["total"] == len(parsed["pages"]) else "partial"
            if target.startswith("https://arxiv.org/pdf/"):
                source.canonical_url = target.replace("/pdf/", "/abs/").removesuffix(".pdf")
            source.pages = [match.start() for match in re.finditer(r"\[Page \d+\]", body)]
        else:
            source, body = await asyncio.to_thread(document, target, raw.decode("utf-8"), mime != "text/plain")
        source.url = url
        return source, body

    async def crossref(self, source: Source):
        """A registry outage leaves an explicit unknown, never a clean bill of health."""
        try:
            _, raw, _ = await self._get("https://api.crossref.org/works/" + quote(source.doi, safe=""), registry=True)
            check_metadata(source, json.loads(raw)["message"])
        except (OSError, ValueError, TypeError, LookupError, AttributeError, httpx.HTTPError, web.DownloadRefused):
            source.registry = "unknown"

    async def _get(self, url: str, *, registry: bool = False) -> tuple[str, bytes, str]:
        # A proxy would resolve the hostname again after the public-address check.
        origin = urlsplit(url).netloc
        async with httpx.AsyncClient(trust_env=False, timeout=min(20, self.config.fetch_timeout_seconds)) as client:
            for _ in range(5):
                url = canonical(url)
                if not url or (registry and (urlsplit(url).netloc != origin or not url.startswith("https://"))):
                    break
                await self.pace(urlsplit(url).hostname or "")
                target, headers, ext = await web._pinned(url, "")
                headers.update({"User-Agent": self.config.user_agent, "Accept-Encoding": "identity"})
                client.cookies.clear()
                async with client.stream("GET", target, headers=headers, extensions=ext) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["location"])
                        continue
                    response.raise_for_status()
                    mime = response.headers.get("content-type", "").split(";")[0].lower()
                    allowed = ("application/json", "application/vnd.crossref-api-message+json", "application/atom+xml",
                               "application/xml", "text/xml") if registry else (
                                   "text/html", "text/plain", "application/xhtml+xml", "application/pdf",
                               )
                    if mime not in allowed:
                        break
                    maximum = 16_000_000 if mime == "application/pdf" else 2_000_000
                    data = bytearray()
                    async for block in response.aiter_raw():
                        data.extend(block)
                        if len(data) > maximum:
                            raise ValueError("document too large")
                    if response.headers.get("content-encoding", "identity") != "identity":
                        break
                    if registry or mime == "application/pdf":
                        return url, bytes(data), mime
                    return url, data.decode(response.encoding or "utf-8", "replace").encode(), mime
        raise ValueError("unavailable text")


def check_metadata(source: Source, record: dict):
    def normalize(text: str):
        return re.sub(r"\W+", "", text.casefold())

    updates = {u["type"].lower() for u in record.get("updated-by", [])}
    if updates & {"retraction", "withdrawal", "removal"}:
        source.notice = "retracted"
    elif updates:
        source.notice = "corrected"
    titles = record.get("title", [])
    names = [normalize(a.get("family", "")) for a in record.get("author", []) if a.get("family")]
    authors = [normalize(a) for a in source.authors]
    if (record["DOI"].lower() != source.doi
            or (titles and source.title and normalize(titles[0]) != normalize(source.title))
            or (authors and names and not all(any(n in a for a in authors) for n in names[:30]))):
        source.registry = "mismatch"
    elif names and authors and titles and source.title:
        source.registry = "matched"
    else:
        source.registry = "incomplete"
