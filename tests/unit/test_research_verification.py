"""How verification judges a source: what counts as a change, a registry match, a refusal and access.

Every case here once refused a sound paper because of how the host read it, not because of what
the paper says. The wrong-DOI cases prove the tolerance still refuses another work."""

from unittest.mock import AsyncMock

import pytest

from daedalus.research.archive import documents
from daedalus.research.engine import Engine
from daedalus.research.service import verified_claims
from daedalus.research.sources import check_metadata, differences, document, openalex_record
from tests.unit import test_research
from tests.unit.test_research import PAGE, PATH, QUOTE, URL, cited, command, finished, reads

# The run harness of the engine tests: an API over real SQLite and a scripted corpus and model.
research = test_research.research

NATURE = "https://www.nature.com/articles/s41467-019-11360-0.pdf"


def landed(url: str):
    source, _ = document(URL, f"<title>Results</title><p>{QUOTE}</p>")
    source.canonical_url = url
    return source


def test_a_redirect_marker_in_the_query_is_not_a_change():
    stored = landed(NATURE + "?error=cookies_not_supported&code=dfc79c49-64e2-4d9d-b139-ec116029cff7")
    fresh = landed(NATURE + "?error=cookies_not_supported&code=372861bf-21ef-44f3-8bf1-641dd4479723")
    assert differences(stored, fresh) == {}
    # A page that really moved changes its path, and that is still a change.
    fresh.canonical_url = NATURE.replace("s41467-019-11360-0", "s41467-019-99999-9")
    assert set(differences(stored, fresh)) == {"canonical_url"}


def test_a_renewed_signed_link_is_the_same_file():
    def signed(folder: str, expires: int, signature: str) -> str:
        return (f"https://files.example.org/INST/upload/{folder}/crickets.pdf"
                f"?AccessRightAllowDownload=true&Expires={expires}&Signature={signature}")

    stored = landed(signed("1797490006941", 1797490127, "RFmY"))
    assert differences(stored, landed(signed("1797491848786", 1797491969, "nxsd"))) == {}
    assert set(differences(stored, landed(signed("1797491848786", 1797491969, "nxsd").replace("crickets", "moths")))) == {"canonical_url"}


def page(title: str, *authors: str, doi: str = "10.1234/work"):
    tags = "".join(f'<meta name="citation_author" content="{a}">' for a in authors)
    source, _ = document(URL, f'{tags}<meta name="citation_doi" content="{doi}"><title>{title}</title><p>{QUOTE}</p>')
    return source


def record(title: str, *families: str, doi: str = "10.1234/work") -> dict:
    return {"DOI": doi, "title": [title], "author": [{"family": f} for f in families]}


@pytest.mark.parametrize(("registered", "families", "title", "authors"), [
    # Markup and line breaks in the registered title, the journal after the page title, and a page
    # that lists only the first authors.
    ("Run-and-tumble dynamics of\n  <i>Escherichia coli</i>\n  is governed by its mechanical properties",
     ("Wu-Zhang", "Zhang", "Baillou", "Lindner", "Clement", "Gompper", "Fedosov"),
     "Run-and-tumble dynamics of Escherichia coli is governed by its mechanical properties | Journal of the Royal Society Interface",
     ("Wu-Zhang, B.", "Zhang, P.", "Baillou, R.")),
    # A suffix kept in the family name and written apart on the page.
    ("Crossing the Hopf Bifurcation in a Live Predator-Prey System", ("Fussmann", "Ellner", "Shertzer", "Hairston Jr."),
     "Crossing the Hopf bifurcation in a live predator-prey system", ("Gregor F. Fussmann", "Stephen P. Ellner",
                                                                       "Kyle W. Shertzer", "Nelson G. Hairston")),
    # Diacritics against ASCII, and a subtitle the registry does not hold.
    ("Exploring Emotional Attachment to Game Characters", ("Bopp", "Müller", "Aeschbach", "Opwis", "Mekler"),
     "Exploring Emotional Attachment to Game Characters: A Survey Study", ("Julia A. Bopp", "Livia J. Muller",
                                                                          "Lena F. Aeschbach", "Klaus Opwis", "Elisa D. Mekler")),
    # An entity in the registered title.
    ("Heat &amp; drought in <b>urban</b> trees", ("Someone",), "Heat & drought in urban trees", ("A. Someone",)),
])
def test_registry_matches_a_page_written_differently(registered, families, title, authors):
    source = page(title, *authors)
    check_metadata(source, record(registered, *families))
    assert source.registry == "matched"


@pytest.mark.parametrize(("registered", "families"), [
    # The DOI belongs to another work by other people.
    ("Equivalence Tests: A Practical Primer for t Tests, Correlations, and Meta-Analyses", ("Lakens",)),
    # Same authors, another paper of theirs.
    ("A Good Reason to Die: How Avatar Death and High Challenges Enable Positive Experiences", ("Bopp", "Müller", "Opwis", "Mekler")),
    # Same title, other people: a namesake paper.
    ("Exploring Emotional Attachment to Game Characters", ("Smith", "Jones", "Brown")),
])
def test_registry_still_catches_a_wrong_doi(registered, families):
    source = page("Exploring Emotional Attachment to Game Characters", "Julia A. Bopp", "Livia J. Muller", "Klaus Opwis",
                  "Elisa D. Mekler")
    check_metadata(source, record(registered, *families))
    assert source.registry == "mismatch"
    source = page("Exploring Emotional Attachment to Game Characters", "Julia A. Bopp", doi="10.1234/other")
    check_metadata(source, record("Exploring Emotional Attachment to Game Characters", "Bopp"))
    assert source.registry == "mismatch"


def test_a_correction_is_a_notice_and_a_retraction_refuses():
    source = page("Trial", "Someone")
    check_metadata(source, {**record("Trial", "Someone"), "updated-by": [{"type": "erratum"}]})
    assert source.notice == "corrected" and source.registry == "matched"
    check_metadata(source, {**record("Trial", "Someone"), "updated-by": [{"type": "withdrawal"}]})
    assert source.notice == "retracted"


async def test_a_corrected_paper_keeps_its_claims(research):
    _, service, corpus = research
    run = await cited(service, 2)
    corpus.notice = "corrected"
    reads(corpus, PAGE)
    await Engine(service.app, run, corpus, AsyncMock()).verify()
    source = next(iter(run.sources.values()))
    assert source.notice == "corrected"
    assert [(c.verdict, c.refusal) for c in run.claims()] == [("supported", ""), ("supported", "")]
    assert "source corrected" in verified_claims(run)["C1"]["caveats"]
    assert "corrected" in documents(run)["findings.txt"]


async def test_a_claim_a_correction_once_refused_is_checked_again(research):
    _, service, corpus = research
    run = await cited(service, 1)
    claim = run.claims()[0]
    # A run saved before a correction stopped refusing claims loads with the old refusal.
    claim.verdict, claim.reason = "unsupported", "corrected"
    next(iter(run.sources.values())).notice = "corrected"
    reads(corpus, PAGE)
    await Engine(service.app, run, corpus, AsyncMock()).verify()
    assert claim.verdict == "supported"


async def test_the_writer_hears_corrections_and_abstracts(research):
    client, service, corpus = research
    seen = []
    call = service.app.manager.small_model

    async def watch(data, preset, **options):
        if options["purpose"] == "research.writer":
            seen.append(data)
        return await call(data, preset, **options)

    service.app.manager.small_model = watch
    corpus.notice = "corrected"
    await command(client, "start", question="How large?")
    run = await finished(service)
    assert run.status == "completed"
    assert seen and '"notice": "corrected"' in seen[0].replace('\\"', '"') and '"access": "available"' in seen[0].replace('\\"', '"')


@pytest.mark.parametrize(("refusal", "stored"), [("contradicted", "contradicted"), ("misread", "misread"),
                                                  ("insufficient", "insufficient"), ("", "insufficient"),
                                                  ("source_unavailable", "insufficient")])
async def test_the_verifier_names_why_it_refused(research, refusal, stored):
    _, service, corpus = research
    run = await cited(service, 1)
    corpus.verdict, corpus.refusal = "unsupported", refusal
    reads(corpus, PAGE)
    await Engine(service.app, run, corpus, AsyncMock()).verify()
    assert [(c.verdict, c.refusal) for c in run.claims()] == [("unsupported", stored)]
    assert run.refusals() == {stored: 1}


async def test_source_refusals_are_told_apart_from_evidence(research):
    client, service, corpus = research
    run = await cited(service, 3)
    run.findings[0].claims[0].verdict, run.findings[0].claims[0].refusal = "unsupported", "contradicted"
    source = next(iter(run.sources.values()))
    source.verification = "unavailable"
    Engine(service.app, run, corpus, AsyncMock()).invalidate()
    assert [c.refusal for c in run.claims()] == ["source_unavailable"] * 3
    source.verification, source.notice = "matched", "retracted"
    Engine(service.app, run, corpus, AsyncMock()).invalidate()
    assert run.refusals() == {"retracted": 3}
    lines = documents(run)["findings.txt"]
    assert "Unsupported claims: retracted 3" in lines and "· unsupported · retracted]" in lines
    run.status = "completed"
    await service.save(run)
    progress = (await client.get(PATH + "?selected=latest")).json()["runs"][0]
    assert progress["refusals"] == {"retracted": 3}


async def test_a_quote_gone_from_the_document_is_a_changed_source(research):
    _, service, corpus = research
    run = await cited(service, 1)
    reads(corpus, PAGE.replace(QUOTE, "Another passage entirely."))
    await Engine(service.app, run, corpus, AsyncMock()).verify()
    assert run.claims()[0].refusal == "source_changed"


def test_every_read_gets_a_definite_access_level():
    citation = '<meta name="citation_title" content="Trial"><meta name="citation_pdf_url" content="/paper.pdf">'
    landing, _ = document(URL, f"{citation}<p>Abstract. Background, methods and results in brief.</p>")
    assert landing.full_text == "abstract"
    body = " ".join(f"<h2>{section}</h2><p>{'Measured carefully. ' * 250}</p>"
                    for section in ("Introduction", "Methods", "Results", "Discussion"))
    article, _ = document(URL, citation + body)
    assert article.full_text == "available"
    plain, _ = document(URL, f"<title>Notes</title><p>{QUOTE}</p>")
    assert plain.full_text == "available"
    work, _ = openalex_record("https://api.openalex.org/works/W1", {"display_name": "Trial", "doi": "10.1234/work"})
    assert work.full_text == "metadata"


def test_a_claim_on_an_abstract_carries_the_caveat():
    from daedalus.research.models import Claim, Evidence, Finding, Limits, ResearchRun

    run = ResearchRun(session="example", topic="Size?", preset="model", limits=Limits())
    run.add("Size?", [])
    source, _ = document(URL, f'<meta name="citation_title" content="Trial"><p>{QUOTE}</p>')
    run.sources[source.id] = source
    run.evidence["E1"] = Evidence(id="E1", source=source.id, start=0, end=1, quote=QUOTE)
    run.findings.append(Finding(task=run.tasks[0].id, summary="", claims=[Claim(id="C1", text=QUOTE, evidence=["E1"], verdict="supported")]))
    assert verified_claims(run)["C1"]["caveats"] == ["abstract only"]
