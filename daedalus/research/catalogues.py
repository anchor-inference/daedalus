"""Bibliographic indexes nominate public documents. An abstract in search results is never proof."""

import json
import re
from collections.abc import Awaitable, Callable
from urllib.parse import urlencode

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

ENDPOINTS = {
    "github": "https://api.github.com/search/repositories",
    "openalex": "https://api.openalex.org/works",
    "semantic_scholar": "https://api.semanticscholar.org/graph/v1/paper/search",
    "crossref": "https://api.crossref.org/works",
    "pubmed": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
    "arxiv": "https://export.arxiv.org/api/query",
}


def address(provider: str, query: str) -> str:
    params = {
        "github": dict(q=query, per_page=6),
        "openalex": dict(search=query, per_page=6, filter="is_oa:true", select="doi,primary_location,best_oa_location"),
        "semantic_scholar": dict(query=query, limit=6, fields="url,openAccessPdf,externalIds"),
        "crossref": {"query.bibliographic": query, "rows": 6, "select": "URL,DOI,resource"},
        "pubmed": dict(db="pubmed", term=query, retmode="json", retmax=6, sort="relevance"),
        "arxiv": dict(search_query="all:" + query, start=0, max_results=6),
    }
    return ENDPOINTS[provider] + "?" + urlencode(params[provider])


def locations(provider: str, raw: bytes) -> list[str]:
    if provider == "arxiv":
        feed = fromstring(raw, forbid_dtd=True)
        return ["https://arxiv.org/pdf/" + uid.split("/abs/")[1] for entry in feed.findall("{*}entry")
                if (uid := entry.findtext("{*}id")) and "/abs/" in uid][:6]
    data = json.loads(raw)
    if provider == "pubmed":
        return [f"https://pubmed.ncbi.nlm.nih.gov/{uid}/" for uid in data["esearchresult"]["idlist"][:6]
                if str(uid).isdigit()]
    if provider == "github":
        return [row["html_url"] for row in data["items"][:6]]
    if provider == "crossref":
        return [((row.get("resource") or {}).get("primary") or {}).get("URL") or row["URL"]
                for row in data["message"]["items"][:6]]
    if provider == "openalex":
        hits = []
        for row in data["results"][:6]:
            oa = row.get("best_oa_location") or {}
            primary = row.get("primary_location") or {}
            hits.append(oa.get("pdf_url") or oa.get("landing_page_url") or primary.get("landing_page_url") or row.get("doi"))
        return hits
    return [(row.get("openAccessPdf") or {}).get("url") or row.get("url") for row in data["data"][:6]]


class Catalogue:
    def __init__(self, name: str, request: Callable[[str], Awaitable[bytes]]):
        self.name = name
        self.request = request

    async def search(self, query: str) -> list[str]:
        if self.name == "github" and (repo := re.search(r"(?<![\w.-])([a-zA-Z0-9][\w-]*/[a-zA-Z0-9][\w.-]*)(?![\w/])", query)):
            return ["https://github.com/" + repo[1].rstrip(".")]
        try:
            raw = await self.request(address(self.name, query))
            return [url for url in locations(self.name, raw) if isinstance(url, str) and url]
        except (ValueError, LookupError, AttributeError, TypeError, SyntaxError, DefusedXmlException) as exc:
            raise OSError("catalogue returned unusable metadata") from exc


def pubmed_record(raw: bytes, uid: str) -> dict:
    try:
        root = fromstring(raw)
        article = root.find("./PubmedArticle")
        if article is None or article.findtext(".//PMID") != uid:
            raise ValueError("unrelated PubMed record")
        title = article.find(".//ArticleTitle")
        abstract = [" ".join(p.itertext()) for p in article.findall(".//Abstract/AbstractText")]
        if title is None or not abstract:
            raise ValueError("no abstract available")
        authors = [" ".join(filter(None, [a.findtext("ForeName"), a.findtext("LastName"), a.findtext("CollectiveName")]))
                   for a in article.findall(".//AuthorList/Author")]
        identifiers = {a.get("IdType"): a.text for a in article.findall(".//PubmedData/ArticleIdList/ArticleId")}
        links = []
        if pmc := identifiers.get("pmc"):
            links.append(f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/")
        if doi := identifiers.get("doi"):
            links.append("https://doi.org/" + doi)
        notices = {a.get("RefType") for a in article.findall(".//CommentsCorrections")}
        return dict(title="".join(title.itertext()), authors=authors[:30], text="\n".join(abstract),
                    doi=doi or "", published=article.findtext(".//PubDate/Year") or "", links=links,
                    notice="retracted" if "RetractionIn" in notices else "corrected" if "ErratumIn" in notices else "unknown")
    except (SyntaxError, DefusedXmlException) as exc:
        raise ValueError("invalid publication XML") from exc
