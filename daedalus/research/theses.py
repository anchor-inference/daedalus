"""Group atomic claims into theses and count the independent works behind each.

A claim stays one source's assertion, checked against one passage. Reviews of finished runs found
every claim backed by exactly one quote, so a report could never say that three studies agree or
that one does not: the claims that assert one proposition were scattered over questions and the
writer saw each alone. A thesis gathers them, with the claims whose evidence says otherwise.

What the model decides is only which claims assert the same thing and which oppose it. How many
independent works stand behind a thesis, and so its verdict, the host computes from the sources'
identifiers: a model asked to count independence counts pages."""
import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any

from daedalus.security.redact import redact

from .models import Claim, ResearchRun, Source, Thesis
from .sources import NAME_SUFFIXES, address, folded, titles_agree

# Raised whenever what a grouping call sees or what a thesis holds changes meaning, so a resume asks
# again instead of trusting a grouping made under other rules.
THESIS_FORMAT = 1
# A title this short is contained in many others ("Results", "Introduction"), so two works are not
# merged on their titles alone below it.
TITLE_WORDS = 5
# What one claim shows the grouping call. The passage is what tells two claims about different
# populations or conditions apart; the whole quote was already checked by the verifier.
QUOTE_CHARACTERS = 400
REASON_CHARACTERS = 300
THESIS_CHARACTERS = 600
QUALIFICATIONS = 6
QUALIFICATION_CHARACTERS = 400

DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)
ARXIV = re.compile(r"(?:arxiv\.org/(?:abs|pdf)/|arxiv[.:]\s*)(\d{4}\.\d{4,5})", re.I)
ET_AL = re.compile(r"\bet\.?\s+al\.?", re.I)
INITIALS = re.compile(r"^[A-Z]{1,3}\.?$")
# Words too common in claims to say two of them are about the same thing.
COMMON = {"the", "and", "for", "with", "that", "this", "from", "was", "were", "are", "has", "have", "had", "not",
          "than", "its", "into", "per", "between", "after", "before", "over", "under", "more", "less", "which",
          "when", "while", "also", "but", "both", "all", "can", "may", "these", "those", "their", "they", "been",
          "being", "such", "other", "one", "two", "study", "studies", "found", "shows", "showed", "reported"}


def doi_of(text: str) -> str:
    match = DOI.search(text or "")
    return match.group().rstrip(".,;)]").casefold() if match else ""


def page_of(url: str) -> str:
    """A web address as one document: host without ``www.``, no query markers a server mints per
    visit, no fragment, no trailing slash. Empty for anything that is not a web address."""
    if not re.match(r"https?://", url or "", re.I):
        return ""
    try:
        base = address(url)
    except ValueError:
        return ""
    head, _, path = base.partition("://")[2].partition("/")
    return head.casefold().removeprefix("www.") + "/" + path.rstrip("/")


def identities(source: Source, origins: Iterable[str] = ()) -> set[str]:
    """Every identifier that names the work behind ``source``: its DOI, its arXiv number, its
    canonical page, and the primary works the verifier traced its claims to. Two sources that share
    any of them are one work: a news story and the paper it reports, a preprint and its DOI."""
    keys = set()
    for text in (source.doi, source.canonical_url, source.url, *origins):
        if doi := doi_of(text):
            keys.add("doi:" + doi)
        if match := ARXIV.search(text or ""):
            keys.add("arxiv:" + match.group(1))
        if page := page_of(text):
            keys.add("page:" + page)
    for text in origins:
        # An origin that is neither a DOI nor an address, such as a PubMed or a trial number.
        words = folded(text or "")
        if not doi_of(text) and not page_of(text) and len("".join(words)) >= 4:
            keys.add("id:" + " ".join(words))
    return keys


def person(name: str) -> tuple[str, str]:
    """An author as (family name, given name), whichever way the name is written: "Smith, Jane",
    "Jane Smith", "J. Smith Jr" or the catalogue style "Smith JA". The given name is a single letter
    where only initials are known. Empty for an unusable name."""
    name = ET_AL.sub(" ", name).strip()
    if "," in name:
        family, _, given = name.partition(",")
    else:
        raw = name.split()
        if len(raw) >= 2 and INITIALS.match(raw[-1]):
            family, given = " ".join(raw[:-1]), raw[-1][0]
        else:
            raw = [w for w in raw if w.casefold().strip(".") not in NAME_SUFFIXES]
            family, given = (raw[-1], " ".join(raw[:-1])) if raw else ("", "")
    family_words = [w for w in folded(family) if w not in NAME_SUFFIXES]
    given_words = folded(given)
    if not family_words:
        return "", ""
    return " ".join(family_words), given_words[0] if given_words else ""


def same_person(left: tuple[str, str], right: tuple[str, str]) -> bool:
    """One family name and compatible given names: equal, or an initial and a name it begins. Two
    full given names that differ are two people, as John and Jane Smith are."""
    (family, given), (other, other_given) = left, right
    if family != other:
        return False
    if not given or not other_given:
        # A name with no given part is an organisation or a bare family name: only its twin matches.
        return given == other_given
    if len(given) == 1 or len(other_given) == 1:
        return given[0] == other_given[0]
    return given == other_given


def same_authors(left: list[str], right: list[str]) -> bool:
    """Whether two works come from one author group. Unknown authors on either side tell nothing,
    so they never merge works. One named author must be the same person; a longer list must share
    two people and most of the shorter list, since one shared co-author is a collaboration."""
    a = list(dict.fromkeys(p for p in map(person, left) if p[0]))
    b = list(dict.fromkeys(p for p in map(person, right) if p[0]))
    if not a or not b:
        return False
    shorter, longer = sorted((a, b), key=len)
    shared = sum(any(same_person(p, q) for q in longer) for p in shorter)
    if len(shorter) == 1:
        return shared == 1
    return shared >= 2 and 2 * shared > len(shorter)


def same_title(left: str, right: str) -> bool:
    """Whether two titles name one work, as a preprint and its journal version usually do."""
    if min(len(folded(left)), len(folded(right))) < TITLE_WORDS:
        return False
    return titles_agree(left, right)


def works(sources: list[Source], origins: dict[str, Iterable[str]] | None = None) -> list[list[str]]:
    """The sources gathered into independent works, as lists of source ids in first-seen order.

    Two sources are one work when they share a DOI, an arXiv number, a canonical page or a primary
    work the verifier named; when their titles match, as a preprint's and its journal version's
    do; or when one author group wrote both. Counting pages instead once let three mirrors of one
    paper read as three studies. Where the evidence cannot tell, two sources stay apart."""
    origins = origins or {}
    ids = list(dict.fromkeys(s.id for s in sources))
    by_id = {s.id: s for s in sources}
    parent = {key: key for key in ids}

    def root(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def join(a: str, b: str):
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[max(ra, rb, key=ids.index)] = min(ra, rb, key=ids.index)

    seen: dict[str, str] = {}
    for key in ids:
        for name in identities(by_id[key], origins.get(key, ())):
            if name in seen:
                join(seen[name], key)
            else:
                seen[name] = key
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            left, right = by_id[a], by_id[b]
            if same_title(left.title, right.title) or same_authors(left.authors, right.authors):
                join(a, b)
    grouped: dict[str, list[str]] = {}
    for key in ids:
        grouped.setdefault(root(key), []).append(key)
    return list(grouped.values())


def retracted(run: ResearchRun, claim: Claim) -> bool:
    """Whether any source of ``claim`` was retracted. A retracted work supports nothing and opposes
    nothing, whatever the verifier made of its passage."""
    if claim.refusal == "retracted":
        return True
    for key in claim.evidence:
        evidence = run.evidence.get(key)
        source = run.sources.get(evidence.source) if evidence else None
        if source and source.notice == "retracted":
            return True
    return False


def sources_of(run: ResearchRun, claim: Claim) -> list[Source]:
    found = []
    for key in claim.evidence:
        if (evidence := run.evidence.get(key)) and (source := run.sources.get(evidence.source)):
            found.append(source)
    return found


def supports(run: ResearchRun, claim: Claim) -> bool:
    return claim.verdict == "supported" and not retracted(run, claim)


def opposes(run: ResearchRun, claim: Claim) -> bool:
    """A claim whose own passage disagrees with it: the verifier found the evidence conflicting, or
    stating the opposite. Its text is the proposition, so its passage is evidence against it."""
    return (claim.verdict == "conflicting" or claim.refusal == "contradicted") and not retracted(run, claim)


def eligible(run: ResearchRun) -> dict[str, Claim]:
    """The claims a thesis may hold, in the run's order: supported ones, and those whose own
    passage disagrees with them."""
    return {c.id: c for c in run.claims() if supports(run, c) or opposes(run, c)}


def entry(run: ResearchRun, claim: Claim, task: str) -> dict:
    """What a grouping call sees of one claim."""
    sources = sources_of(run, claim)
    quote = next((e.quote for key in claim.evidence if (e := run.evidence.get(key))), "")
    data = dict(text=claim.text, question=task, verdict=claim.verdict if claim.verdict != "unsupported" else claim.refusal,
                source=sources[0].title if sources else "", published=sources[0].published if sources else "",
                quote=quote[:QUOTE_CHARACTERS])
    if claim.verdict != "supported" and claim.reason:
        data["reason"] = claim.reason[:REASON_CHARACTERS]
    return data


def terms(text: str) -> set[str]:
    return {w for w in re.findall(r"\w{3,}", text.casefold()) if w not in COMMON}


def kin(left: set[str], right: set[str]) -> bool:
    """Whether two claims may be about the same thing: at least two shared content words, and a good
    part of the shorter one's. Looser than the duplicate test on purpose: it only decides what one
    grouping call sees together, and the model decides."""
    shared = len(left & right)
    return shared >= 2 and shared >= 0.4 * min(len(left), len(right))


def candidates(texts: dict[str, str]) -> list[list[str]]:
    """Claims joined, through any chain of kinship, into groups that one grouping call should see
    together, in the order of their first claim. A claim kin to none is its own group."""
    ids = list(texts)
    words = {key: terms(texts[key]) for key in ids}
    parent = {key: key for key in ids}

    def root(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if root(a) != root(b) and kin(words[a], words[b]):
                ra, rb = root(a), root(b)
                parent[max(ra, rb, key=ids.index)] = min(ra, rb, key=ids.index)
    grouped: dict[str, list[str]] = {}
    for key in ids:
        grouped.setdefault(root(key), []).append(key)
    return list(grouped.values())


def size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def batches(entries: dict[str, dict], room: int) -> list[list[str]]:
    """The claims to group, in calls of at most ``room`` characters of JSON each.

    Only claims kin to another are sent: a claim that shares no content words with any other
    becomes its own thesis without a call. Candidate groups are packed whole into calls, so a split
    never parts two claims a call should compare, unless one group alone exceeds a call; that one is
    cut into consecutive parts."""
    groups = [g for g in candidates({key: value["text"] for key, value in entries.items()}) if len(g) > 1]
    if not any(entries[key]["verdict"] == "supported" for g in groups for key in g):
        return []
    parts: list[list[str]] = []
    for group in groups:
        part: list[str] = []
        for key in group:
            if part and size({k: entries[k] for k in [*part, key]}) > room:
                parts.append(part)
                part = []
            part.append(key)
        parts.append(part)
    packed: list[list[str]] = []
    for part in parts:
        if packed and size({k: entries[k] for k in [*packed[-1], *part]}) <= room:
            packed[-1].extend(part)
        else:
            packed.append(part)
    return [p for p in packed if len(p) > 1 and any(entries[key]["verdict"] == "supported" for key in p)]


def digest_of(entries: dict[str, dict]) -> str:
    return hashlib.sha256(json.dumps(dict(format=THESIS_FORMAT, claims=entries), ensure_ascii=False,
                                     sort_keys=True).encode()).hexdigest()


def text_of(value: Any, limit: int) -> str:
    return redact(" ".join(value.split())[:limit]) if isinstance(value, str) else ""


def validated(run: ResearchRun, answer: dict, batch: list[str]) -> tuple[list[Thesis], int]:
    """The theses a grouping call proposed, as far as they hold up, and how many it proposed that
    did not.

    A thesis naming a claim outside its call is refused whole: a model that invents an id has
    misread the batch for that group, and keeping the rest of it would build on the misreading. A
    claim supports one thesis at most, the first that names it. A claim that cannot support, being
    unsupported or retracted, is moved to the opposing side when its own passage disagrees with it
    and dropped otherwise; a retracted claim takes neither side. Counts and verdicts are left to
    ``assembled``: the model's say ends at which claims belong together."""
    known = set(batch)
    claims = {c.id: c for c in run.claims() if c.id in known}
    used: set[str] = set()
    found: list[Thesis] = []
    refused = 0
    proposals = answer.get("theses") if isinstance(answer.get("theses"), list) else []
    for proposal in proposals:
        if not isinstance(proposal, dict):
            refused += 1
            continue
        support = proposal.get("support") if isinstance(proposal.get("support"), list) else []
        against = proposal.get("against") if isinstance(proposal.get("against"), list) else []
        named = [key for key in (*support, *against) if isinstance(key, str)]
        if len(named) != len(support) + len(against) or any(key not in known for key in named):
            refused += 1
            continue
        backing, opposing = [], []
        for key in dict.fromkeys(support):
            claim = claims[key]
            if supports(run, claim) and key not in used:
                backing.append(key)
            elif opposes(run, claim):
                opposing.append(key)
        for key in dict.fromkeys(against):
            if key not in backing and key not in opposing and not retracted(run, claims[key]):
                opposing.append(key)
        if not backing:
            refused += 1
            continue
        used.update(backing)
        limits = proposal.get("qualifications") if isinstance(proposal.get("qualifications"), list) else []
        found.append(Thesis(id="", text=text_of(proposal.get("text"), THESIS_CHARACTERS) or claims[backing[0]].text,
                            supporting=backing, contradicting=opposing, verdict="single_source",
                            qualifications=[q for q in (text_of(x, QUALIFICATION_CHARACTERS) for x in limits[:QUALIFICATIONS]) if q]))
    # A disagreeing claim the call left out still belongs where it is most clearly about the same
    # thing, so it is not lost to a model that only grouped the agreeing ones.
    placed = {key for t in found for key in (*t.supporting, *t.contradicting)}
    for key in batch:
        claim = claims[key]
        if key in placed or not opposes(run, claim):
            continue
        words = terms(claim.text)
        scored = [(len(words & terms(" ".join([t.text, *(claims[k].text for k in t.supporting)]))), index)
                  for index, t in enumerate(found)]
        best = max(scored, default=(0, -1))
        if best[1] >= 0 and kin(words, terms(found[best[1]].text) | terms(" ".join(claims[k].text for k in found[best[1]].supporting))):
            found[best[1]].contradicting.append(key)
    return found, refused


def assembled(run: ResearchRun, grouped: list[Thesis], unassessed: set[str]) -> list[Thesis]:
    """Every thesis of the run, numbered in the order of the claims: those the grouping calls
    settled, then one per supported claim they did not place. A claim in ``unassessed`` was in a
    call that failed, so its thesis says the grouping never looked at it rather than that it stands
    alone. Counts and verdicts are computed here, from the sources."""
    claims = eligible(run)
    tasks = {c.id: f.task for f in run.findings for c in f.claims}

    def count(keys: list[str]) -> int:
        # Only the primary works these claims were traced to join their sources: a review's claim
        # about one trial must not tie the review to every other trial it cites elsewhere.
        sources, origins = {}, {}
        for key in keys:
            for source in sources_of(run, claims[key]):
                sources[source.id] = source
                if claims[key].origin:
                    origins.setdefault(source.id, set()).add(claims[key].origin)
        return len(works(list(sources.values()), origins))

    every = []
    for thesis in grouped:
        # A stored grouping is reused only while its claims are unchanged, but a claim's standing
        # is checked again here so that nothing outside the eligible set ever counts.
        t = thesis.model_copy(deep=True)
        t.supporting = [k for k in t.supporting if k in claims and supports(run, claims[k])]
        t.contradicting = [k for k in t.contradicting if k in claims and k not in t.supporting]
        if t.supporting:
            every.append(t)
    placed = {key for t in every for key in t.supporting}
    for key, claim in claims.items():
        if key not in placed and supports(run, claim):
            every.append(Thesis(id="", text=claim.text, supporting=[key],
                                verdict="unassessed" if key in unassessed else "single_source"))
    order = {key: index for index, key in enumerate(claims)}
    every.sort(key=lambda t: order[t.supporting[0]])
    for number, t in enumerate(every, 1):
        t.id = f"T{number}"
        t.tasks = list(dict.fromkeys(tasks[k] for k in (*t.supporting, *t.contradicting) if k in tasks))
        t.sources, t.opposing_sources = count(t.supporting), count(t.contradicting)
        if t.verdict == "unassessed":
            continue
        if t.opposing_sources:
            t.verdict = "contradicted" if t.opposing_sources > t.sources else "contested"
        else:
            t.verdict = "corroborated" if t.sources >= 2 else "single_source"
    return every


def counts(run: ResearchRun) -> dict[str, int]:
    """Theses by verdict, for the progress view."""
    found: dict[str, int] = {}
    for t in run.theses:
        found[t.verdict] = found.get(t.verdict, 0) + 1
    return found


def text(run: ResearchRun) -> str:
    """theses.txt: each thesis with its counts, the claims for and against it, and its limits."""
    claims = {c.id: c for c in run.claims()}
    lines = ["Theses: claims asserting one proposition, grouped across questions and sources.",
             "Sources count independent works: one DOI, a preprint and its journal version, one author",
             "group or one primary work reported by several pages count once.", ""]
    for t in run.theses:
        lines.append(f"[{t.id} · {t.verdict} · {t.sources} independent for · {t.opposing_sources} against] {t.text}")
        if t.tasks:
            lines.append("  questions: " + ", ".join(t.tasks))
        for key in t.supporting:
            lines.append(f"  + [{key}] {claims[key].text}" if key in claims else f"  + [{key}]")
        for key in t.contradicting:
            claim = claims.get(key)
            note = f" ({claim.verdict}{': ' + claim.reason if claim.reason else ''})" if claim and claim.verdict != "supported" else ""
            lines.append(f"  - [{key}] {claim.text if claim else ''}{note}")
        lines.extend(f"  limit: {q}" for q in t.qualifications)
        lines.append("")
    return "\n".join(lines)
