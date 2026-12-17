"""Public search and document reading. A hit only nominates a URL, never evidence."""

import asyncio
import base64
import hashlib
import html
import json
import re
import unicodedata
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
    # A record without an abstract holds the work's description only: title, venue and date.
    source.full_text = "abstract" if abstract else "metadata"
    oa = record.get("best_oa_location") or {}
    source.links = [link for link in dict.fromkeys(canonical(x or "") for x in (
        oa.get("pdf_url"), oa.get("landing_page_url"), location.get("landing_page_url"))) if link]
    return source, body


# Query parameters that sign a temporary link to a stored file. Such a link is issued afresh on
# every visit, often under a new upload folder too, so only its host and file name are stable.
SIGNED_LINK = {"signature", "x-amz-signature", "x-goog-signature", "key-pair-id", "expires", "x-amz-expires", "sig", "se"}


def address(url: str) -> str:
    """The part of a canonical address that names a document across two reads of one URL.

    Both reads start from the same stored address, so a landing that differs only in its query
    carries a marker the server minted for that visit, not another document: nature.com redirects
    to ``…pdf?error=cookies_not_supported&code=<new uuid>`` every time, and that once marked every
    Nature paper changed. A page that really moved changes its host or path. A signed download link
    (CloudFront, S3, Google Cloud) also renews the folder it points into, so it keeps the file name."""
    u = urlsplit(url)
    path = u.path
    if {name.lower() for name, _ in parse_qsl(u.query, keep_blank_values=True)} & SIGNED_LINK:
        path = path.rsplit("/", 1)[-1]
    return f"{u.scheme}://{u.netloc}{path}"


def differences(stored: Source, fresh: Source) -> dict[str, tuple]:
    """The fields in which a re-read names a different document, with both values for the log.

    The DOI is compared exactly and the canonical address by its ``address``: they are what tells a
    substituted page. Authors compare as a set of normalised names, because catalogues reorder and
    re-case them and write "Surname, Given" as often as "Given Surname", and the title by its words,
    because the same title arrives with different spacing and punctuation. A changed passage is
    caught apart from these, when the quote is no longer found in the fresh text."""
    def words(text: str) -> str:
        return " ".join(re.findall(r"\w+", text.casefold()))

    def names(authors: list[str]) -> list[str]:
        return sorted({" ".join(sorted(words(a).split())) for a in authors} - {""})

    pairs = {
        "doi": (stored.doi, fresh.doi),
        "title": (words(stored.title), words(fresh.title)),
        "authors": (names(stored.authors), names(fresh.authors)),
    }
    found = {field: pair for field, pair in pairs.items() if pair[0] != pair[1]}
    if address(stored.canonical_url) != address(fresh.canonical_url):
        found["canonical_url"] = (stored.canonical_url, fresh.canonical_url)
    return found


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


# Headings a research article's full text carries and its abstract page does not, as a group.
ARTICLE_SECTIONS = ("introduction", "methods", "results", "discussion", "conclusion")


def access(meta: dict[str, list[str]], text: str) -> str:
    """How much of a work an HTML page holds: ``available`` (the whole of it) or ``abstract``.

    Only a page that describes a scholarly work (citation tags) can be a landing page in front of
    the paper; any other page is itself the document. A scholarly page counts as the full text when
    it is long and names most of an article's sections. Before, every page with a PDF link was
    taken for an abstract and every other one was left ``unknown``, so most supported claims
    reached the report with no access level at all, while Nature, PLOS and PubMed Central pages
    carry the whole paper next to their PDF link. A structured abstract names some sections too,
    which is why length is required as well."""
    if not any(key.startswith("citation_") for key in meta):
        return "available"
    lowered = text.casefold()
    sections = sum(re.search(rf"\b{name}s?\b", lowered) is not None for name in ARTICLE_SECTIONS)
    return "available" if len(text) >= 15000 and sections >= 3 else "abstract"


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
        full_text=access(meta, text) if html else "available",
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


# Name suffixes Crossref keeps in a family name and a page writes after the given name or drops.
NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def folded(text: str) -> list[str]:
    """The words of a title or a name as a registry and a publisher both mean them: markup and
    entities removed, accents dropped, case ignored. Crossref writes species names in ``<i>``,
    keeps "Müller" where a page or a PDF says "Muller", and spells "&amp;" as an entity."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", text))
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.findall(r"\w+", text.casefold())


def titles_agree(registered: str, page: str) -> bool:
    """Whether a page's title is the registered one. One may contain the other whole, because a
    page appends its journal (" | Journal of …") and a registry often keeps the title without its
    subtitle; otherwise most of their words must be shared. A wrong DOI names another work, whose
    title shares a few common words at most. A title of a word or two is contained in many others,
    so for those the author comparison is what tells the works apart."""
    a, b = folded(registered), folded(page)
    short, long = sorted((a, b), key=len)
    if f" {' '.join(short)} " in f" {' '.join(long)} ":
        return True
    return len(set(a) & set(b)) >= 0.7 * len(set(a) | set(b))


def authors_agree(families: list[str], authors: list[str]) -> bool:
    """Whether a page's authors are the registered ones. A page often lists only the first few, a
    PDF names everyone in one string and Crossref may list a consortium the page leaves out, so the
    shorter list must mostly be found in the longer: more than half of it, not all."""
    wanted = [set(folded(f)) - NAME_SUFFIXES for f in families]
    wanted = [w for w in wanted if w]
    present = [set(folded(a)) for a in authors]
    present = [p for p in present if p]
    found = sum(any(w <= p for p in present) for w in wanted)
    return 2 * found > min(len(wanted), len(present))


def check_metadata(source: Source, record: dict):
    """Compare a page with its DOI's Crossref record and take the record's notices.

    Exact comparison marked nine real papers in ten hours a mismatch, because of markup in the
    registered title, a subtitle, accents and a "Jr." in a family name, and each mismatch took every
    claim citing the paper down as changed. The comparison now tolerates how one title and one
    author list are written, and still refuses a page that names another work or other people.
    A correction or an erratum is a caveat, not a fault of the paper; only a retraction refuses."""
    updates = {u["type"].lower() for u in record.get("updated-by", [])}
    if updates & {"retraction", "withdrawal", "removal"}:
        source.notice = "retracted"
    elif updates:
        source.notice = "corrected"
    titles = [t for t in record.get("title", []) if folded(t)]
    families = [a["family"] for a in record.get("author", []) if a.get("family")]
    if (record["DOI"].lower() != source.doi
            or (titles and folded(source.title) and not titles_agree(titles[0], source.title))
            or (families and source.authors and not authors_agree(families, source.authors))):
        source.registry = "mismatch"
    elif families and source.authors and titles and source.title:
        source.registry = "matched"
    else:
        source.registry = "incomplete"


# The longest passage a document is cut into, and the shortest that stands alone: the bounds an
# extracted quote has always had, so a claim on one passage is quoted within them.
PASSAGE_CHARACTERS = 400
PASSAGE_FLOOR = 8
# A claim may rest on a run of consecutive passages: two or three short sentences of a finding.
QUOTE_CHARACTERS = 2 * PASSAGE_CHARACTERS
# A sentence ends at a stop, an exclamation or a question mark followed by space; a paragraph at
# a blank line. Abbreviations ("et al.", "Fig.") cut a sentence early, which only means a claim
# cites two neighbouring passages.
SENTENCE_END = re.compile(r"(?<=[.!?…])[\"'”’»)\]]*\s+|\n\s*\n")


def passages(body: str) -> list[tuple[int, int]]:
    """The document cut into numbered passages: ``(start, end)`` offsets of sentences and short
    paragraphs, each within ``PASSAGE_FLOOR``..``PASSAGE_CHARACTERS`` and holding no leading or
    trailing space. Passage ``P{n}`` is the n-th span.

    The extraction model once copied its quote out of the passage, and 111 claims of one run were
    thrown away because the copy differed from the source by a word or a space. It now names
    passages and the host quotes the source itself. The cut depends on the text alone, so the
    numbers are the same for every reading of a document with the same digest."""
    spans: list[tuple[int, int]] = []
    begin = 0
    for match in [*SENTENCE_END.finditer(body), None]:
        # The closing quote or bracket the match starts with belongs to the sentence it ends.
        stop = match.start() + len(match.group().rstrip()) if match else len(body)
        spans.extend(_pieces(body, begin, stop))
        begin = match.end() if match else len(body)
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        # A heading or a numbered marker too short to quote joins the passage after it; the last
        # one joins the passage before it.
        if merged and merged[-1][1] - merged[-1][0] < PASSAGE_FLOOR and end - merged[-1][0] <= PASSAGE_CHARACTERS:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    if len(merged) > 1 and merged[-1][1] - merged[-1][0] < PASSAGE_FLOOR and merged[-1][1] - merged[-2][0] <= PASSAGE_CHARACTERS:
        merged[-2:] = [(merged[-2][0], merged[-1][1])]
    return [(start, end) for start, end in merged if end - start >= PASSAGE_FLOOR]


def _pieces(body: str, start: int, stop: int) -> list[tuple[int, int]]:
    """``body[start:stop]`` without its outer space, cut at clause or word boundaries into pieces
    no longer than ``PASSAGE_CHARACTERS``. A table row or a run-on sentence of a PDF is one
    "sentence" of thousands of characters, and it is quoted piece by piece."""
    while start < stop and body[start].isspace():
        start += 1
    while stop > start and body[stop - 1].isspace():
        stop -= 1
    out = []
    while stop - start > PASSAGE_CHARACTERS:
        window = body[start:start + PASSAGE_CHARACTERS]
        cut = max(window.rfind("; "), window.rfind(", "), window.rfind("\n"))
        if cut < PASSAGE_CHARACTERS // 2:
            cut = window.rfind(" ")
        cut = cut + 1 if cut >= PASSAGE_CHARACTERS // 4 else PASSAGE_CHARACTERS
        end = start + cut
        while end > start and body[end - 1].isspace():
            end -= 1
        out.append((start, end))
        start += cut
        while start < stop and body[start].isspace():
            start += 1
    if stop > start:
        out.append((start, stop))
    return out


def numbered(body: str, spans: list[tuple[int, int]], question: str, room: int) -> tuple[str, set[int]]:
    """The passages of a document most about the question as ``[P12] text`` lines, as many as
    ``room`` characters hold, in document order with ``…`` where passages were left out, and the
    indexes of the passages shown.

    Passages are ranked in runs of neighbours about 1500 characters long, so a finding keeps the
    sentences around it. Space inside a passage is collapsed for the model only; the quote is
    taken from the document."""
    def line(index: int) -> str:
        start, end = spans[index]
        return f"[P{index + 1}] " + " ".join(body[start:end].split())

    if sum(end - start + 8 for start, end in spans) <= room:
        return "\n".join(line(i) for i in range(len(spans))), set(range(len(spans)))
    runs: list[list[int]] = [[]]
    for index, (_, end) in enumerate(spans):
        if runs[-1] and end - spans[runs[-1][0]][0] > 1500:
            runs.append([])
        runs[-1].append(index)
    terms = set(re.findall(r"\w{3,}", question.casefold()))

    def score(run: list[int]) -> int:
        return len(terms.intersection(re.findall(r"\w{3,}", body[spans[run[0]][0]:spans[run[-1]][1]].casefold())))

    shown: set[int] = set()
    used = 0
    for run in sorted(runs, key=score, reverse=True):
        size = sum(spans[i][1] - spans[i][0] + 8 for i in run)
        if shown and used + size > room:
            break
        shown.update(run)
        used += size
    lines, last = [], -1
    for index in sorted(shown):
        if last >= 0 and index != last + 1:
            lines.append("…")
        lines.append(line(index))
        last = index
    return "\n".join(lines), shown


def locate(text: str, quote: str) -> tuple[int, int] | None:
    """Where ``quote`` stands in ``text`` with any run of space in either matching any other, as
    offsets into ``text``; None when it is not there."""
    words = quote.split()
    if not words:
        return None
    match = re.search(r"\s+".join(map(re.escape, words)), text)
    return (match.start(), match.end()) if match else None
