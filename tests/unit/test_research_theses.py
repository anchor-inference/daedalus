"""Theses: atomic claims grouped across questions and sources, with independent works counted.

A review of two finished runs found every claim backed by one quote and no thesis ever backed by
several sources or opposed by any. These cases hold the grouping to its contract: the host decides
what counts as one work, the model only which claims assert one proposition, and a failed call
costs only its own claims."""
import json

from daedalus.research import theses
from daedalus.research.archive import documents
from daedalus.research.engine import Engine
from daedalus.research.models import Claim, Evidence, Finding, Limits, ResearchRun, Source, Thesis, ThesisBatch
from tests.support.models import DEFAULT_PRESET
from tests.unit import test_research
from tests.unit.test_research import PATH, Writer, engine_for, write_report

research = test_research.research

LOWERS = "Daily aspirin lowers heart attack risk in older adults."
LOWERS_AGAIN = "In older adults daily aspirin lowers the risk of heart attack."
LOWERS_TRIAL = "A trial found daily aspirin lowers heart attack risk in older adults by a fifth."
RAISES = "Daily aspirin does not lower heart attack risk in older adults."
SLEEP = "Sleep duration was unrelated to commuting distance."


def source(key: str, **fields) -> Source:
    fields.setdefault("url", f"https://example.org/{key.lower()}")
    fields.setdefault("title", f"Work {key}")
    fields.setdefault("canonical_url", fields["url"])
    return Source(id=key, retrieved="2026-01-01", kind="html", full_text="full", digest="0", **fields)


def aspirin_run() -> ResearchRun:
    """Two questions whose claims assert one proposition from three independent works, one claim
    whose own passage says the opposite, and an unrelated claim."""
    run = ResearchRun(session="example", topic="Does aspirin prevent heart attacks?", preset=DEFAULT_PRESET, workspace=True,
                      limits=Limits(seconds=80000, parallel=2), stage="writing", covered=True, reason="coverage")
    works = {
        "S1": dict(doi="10.1000/one", authors=["Ann Lee", "Bo Chen"], title="Aspirin and cardiac events in a cohort of older adults"),
        "S2": dict(doi="10.1000/two", authors=["Cy Park"], title="A randomised trial of aspirin in primary prevention"),
        "S3": dict(doi="10.1000/three", authors=["Di Ruiz", "Ed Moss"], title="Pooled analysis of aspirin for heart attack prevention"),
        "S4": dict(doi="10.1000/four", authors=["Fay Wu"], title="Aspirin showed no benefit in a large elderly trial"),
        "S5": dict(doi="10.1000/five", authors=["Gil Ono"], title="Commuting and sleep in city workers"),
    }
    for key, fields in works.items():
        run.sources[key] = source(key, **fields)
        run.evidence["E" + key[1:]] = Evidence(id="E" + key[1:], source=key, start=0, end=20, quote=f"Passage of {key}.")
    run.add("Does aspirin prevent heart attacks?", [])
    run.add("What did the trials of aspirin find?", [])
    for task in run.tasks:
        task.status = "done"
    run.findings = [
        Finding(task="Q1", summary="", claims=[
            Claim(id="C1", text=LOWERS, evidence=["E1"], verdict="supported", reason="Stated"),
            Claim(id="C2", text=LOWERS_AGAIN, evidence=["E2"], verdict="supported", reason="Stated"),
            Claim(id="C5", text=SLEEP, evidence=["E5"], verdict="supported", reason="Stated")]),
        Finding(task="Q2", summary="", claims=[
            Claim(id="C3", text=LOWERS_TRIAL, evidence=["E3"], verdict="supported", reason="Stated"),
            Claim(id="C4", text=RAISES, evidence=["E4"], verdict="conflicting", reason="The trial found no benefit")]),
    ]
    return run


class Grouper(Writer):
    """The report's models with a grouping model that answers what ``answer`` returns for the
    claim ids it is shown, or fails when ``fail`` is set."""

    def __init__(self, answer=None):
        super().__init__()
        self.answer = answer or (lambda ids: {"theses": [{"text": "Aspirin lowers heart attack risk in older adults.",
                                                          "support": [k for k in ids if k != "C4"],
                                                          "against": [k for k in ids if k == "C4"],
                                                          "qualifications": ["Older adults only."]}]})
        self.fail = False
        self.shown: list[list[str]] = []
        self.packets: list[dict] = []

    async def __call__(self, data, preset, *, purpose, on_usage, **options):
        role = purpose.split(".")[1]
        if role == "corroboration":
            self.calls.append((role, ""))
            if self.fail:
                raise ValueError("model 'x' is not allowed for helpers of this session")
            ids = list(self.payload(data)["claims"])
            self.shown.append(ids)
            return json.dumps(self.answer(ids))
        if role == "writer":
            self.packets.append(self.payload(data))
        return await super().__call__(data, preset, purpose=purpose, on_usage=on_usage, **options)


def test_one_doi_is_one_work_however_it_is_written():
    a = source("S1", doi="10.1000/ABC")
    b = source("S2", url="https://doi.org/10.1000/abc")
    c = source("S3", canonical_url="https://www.example.com/paper?doi=10.1000/abc.")
    assert theses.works([a, b, c]) == [["S1", "S2", "S3"]]


def test_a_preprint_and_its_journal_version_are_one_work():
    title = "Sparse attention scales to long documents without loss"
    preprint = source("S1", url="https://arxiv.org/abs/2401.01234", title=title + " (preprint)")
    journal = source("S2", doi="10.1000/journal", title=title)
    assert theses.works([preprint, journal]) == [["S1", "S2"]]
    # Also when the journal page names the preprint as its origin and the titles were reworded.
    reworded = source("S3", doi="10.1000/other", title="Long-document attention, revisited")
    assert theses.works([preprint, reworded], {"S3": ["arXiv:2401.01234"]}) == [["S1", "S3"]]


def test_one_author_group_is_one_work_across_papers():
    first = source("S1", doi="10.1000/a", authors=["Smith, Jane", "Kumar, Ravi", "Olsen, Pia"])
    second = source("S2", doi="10.1000/b", authors=["J. Smith", "R. Kumar", "T. Novak"])
    assert theses.works([first, second]) == [["S1", "S2"]]
    # Catalogue style, and a single author matched by name and initial.
    assert theses.same_authors(["Smith JA"], ["Jane Smith"])
    assert not theses.same_authors(["John Smith"], ["Jane Smith"])
    # One shared co-author among many is a collaborator, not the same group.
    assert not theses.same_authors(["A Smith", "B Kumar", "C Olsen", "D Wu"], ["A Smith", "E Park", "F Moss", "G Ruiz"])


def test_independent_works_stay_apart():
    first = source("S1", doi="10.1000/a", authors=["Ann Lee"], title="Aspirin in older adults: a cohort study")
    second = source("S2", doi="10.1000/b", authors=["Cy Park"], title="A randomised trial of aspirin in primary prevention")
    third = source("S3", url="https://news.example.net/aspirin", title="Aspirin news")
    assert theses.works([first, second, third]) == [["S1"], ["S2"], ["S3"]]


def test_unknown_authors_and_short_titles_never_merge_works():
    assert theses.works([source("S1", title="Results"), source("S2", title="Results")]) == [["S1"], ["S2"]]
    assert not theses.same_authors([], ["Ann Lee"]) and not theses.same_authors(["et al."], ["et al."])


def test_secondary_reports_of_one_primary_work_count_once():
    paper = source("S1", doi="10.1000/primary")
    news = source("S2", url="https://news.example.net/story")
    blog = source("S3", url="https://blog.example.com/post")
    origins = {"S2": ["10.1000/primary"], "S3": ["https://doi.org/10.1000/primary"]}
    assert theses.works([paper, news, blog], origins) == [["S1", "S2", "S3"]]
    # A page and its mirror at the same canonical address are one document.
    mirror = source("S4", url="https://www.blog.example.com/post/")
    assert theses.works([blog, mirror]) == [["S3", "S4"]]


def test_invented_ids_refuse_the_whole_proposal():
    run = aspirin_run()
    found, refused = theses.validated(run, {"theses": [
        {"text": "Invented", "support": ["C1", "C99"], "against": []},
        {"text": "Kept", "support": ["C1", "C2"], "against": []},
        {"text": "Taken twice", "support": ["C2"], "against": []},
        {"text": "Not a list", "support": "C3"},
        "not a thesis",
    ]}, ["C1", "C2", "C3", "C4"])
    assert [(t.text, t.supporting) for t in found] == [("Kept", ["C1", "C2"])]
    assert refused == 4


async def test_a_contradiction_is_attached_and_counted(research):
    _, service, _ = research
    run = aspirin_run()
    writer = Grouper()
    await write_report(service, run, writer)
    assert writer.shown == [["C1", "C2", "C3", "C4"]]
    main, sleep = run.theses
    assert (main.supporting, main.contradicting, main.sources, main.opposing_sources) == (["C1", "C2", "C3"], ["C4"], 3, 1)
    assert main.verdict == "contested" and main.tasks == ["Q1", "Q2"] and main.qualifications == ["Older adults only."]
    assert (sleep.supporting, sleep.verdict, sleep.sources) == (["C5"], "single_source", 1)
    # A disagreeing claim the model left out is still attached where it belongs.
    run = aspirin_run()
    found, _ = theses.validated(run, {"theses": [{"text": "Aspirin lowers heart attack risk in older adults.",
                                                    "support": ["C1", "C2", "C3"]}]}, ["C1", "C2", "C3", "C4"])
    assert found[0].contradicting == ["C4"]


async def test_three_papers_by_one_group_are_one_source(research):
    _, service, _ = research
    run = aspirin_run()
    for key in ("S2", "S3"):
        run.sources[key].authors = ["Ann Lee", "Bo Chen"]
    await write_report(service, run, Grouper())
    assert (run.theses[0].sources, run.theses[0].verdict) == (1, "contested")


async def test_a_retracted_source_supports_nothing(research):
    _, service, _ = research
    run = aspirin_run()
    run.sources["S2"].notice = "retracted"
    found, _ = theses.validated(run, {"theses": [{"text": "x", "support": ["C1", "C2"], "against": []}]}, ["C1", "C2"])
    assert found[0].supporting == ["C1"]
    # Nor does a stored grouping made before the retraction.
    assembled = theses.assembled(run, [Thesis(id="", text="x", supporting=["C1", "C2", "C3"])], set())
    assert assembled[0].supporting == ["C1", "C3"] and assembled[0].sources == 2
    # Through the whole run: verification rejects the claim, and it reaches no thesis.
    engine = engine_for(service, run)
    engine.invalidate()
    assert run.findings[0].claims[1].verdict == "unsupported"
    await write_report(service, run, Grouper())
    assert "C2" not in {k for t in run.theses for k in (*t.supporting, *t.contradicting)}
    assert run.theses[0].sources == 2


async def test_a_failed_grouping_leaves_one_thesis_per_claim_and_is_asked_again(research):
    _, service, _ = research
    run = aspirin_run()
    writer = Grouper()
    writer.fail = True
    await write_report(service, run, writer)
    assert run.status == "completed" and run.synthesis
    assert [(t.supporting, t.verdict) for t in run.theses] == [
        (["C1"], "unassessed"), (["C2"], "unassessed"), (["C5"], "single_source"), (["C3"], "unassessed")]
    assert [b.settled for b in run.thesis_batches] == [False]
    assert any(action == "grouping_failed" for _, action, _ in run.events)
    # A resume asks again, and the sections whose theses changed are written again.
    writer.fail = False
    run.status, run.stage = "running", "writing"
    before = writer.count("writer")
    await write_report(service, run, writer)
    assert run.theses[0].verdict == "contested" and writer.count("corroboration") == 2
    assert writer.count("writer") > before


async def test_the_section_writer_receives_its_theses(research):
    _, service, _ = research
    run = aspirin_run()
    writer = Grouper()
    await write_report(service, run, writer)
    by_section = {p["section"]: p for p in writer.packets}
    first = by_section["Does aspirin prevent heart attacks?"]["theses"]
    second = by_section["What did the trials of aspirin find?"]["theses"]
    # The counts are the whole thesis's; each section may cite only its own supporting claims.
    assert first["T1"]["support"] == ["C1", "C2"] and second["T1"]["support"] == ["C3"]
    assert first["T1"]["sources"] == second["T1"]["sources"] == 3
    assert first["T1"]["verdict"] == "contested" and first["T1"]["opposing_sources"] == 1
    against = first["T1"]["against"]["C4"]
    assert against["verdict"] == "conflicting" and against["reason"] == "The trial found no benefit"
    assert against["evidence"][0]["quote"] == "Passage of S4."
    assert first["T2"]["verdict"] == "single_source"


async def test_a_section_digest_follows_its_theses(research):
    _, service, _ = research
    run = aspirin_run()
    engine = engine_for(service, run)
    run.theses = theses.assembled(run, [], set())
    before = {s.id: s.digest for s, _ in engine.plan_sections()}
    run.theses = theses.assembled(run, [Thesis(id="", text="Together", supporting=["C1", "C2", "C3"])], set())
    after = {s.id: s.digest for s, _ in engine.plan_sections()}
    assert before.keys() == after.keys() and all(before[key] != after[key] for key in before)
    # The same theses again plan the same sections.
    assert after == {s.id: s.digest for s, _ in engine.plan_sections()}


async def test_a_resume_groups_only_what_changed(research):
    _, service, _ = research
    run = aspirin_run()
    writer = Grouper()
    await write_report(service, run, writer)
    assert writer.count("corroboration") == 1 and [b.settled for b in run.thesis_batches] == [True]
    # A resume with the same claims asks nothing again and rewrites no section.
    run.status, run.stage = "running", "writing"
    writes = writer.count("writer")
    await write_report(service, run, writer)
    assert writer.count("corroboration") == 1 and writer.count("writer") == writes
    # A new claim on the same proposition changes only that batch's input.
    run.sources["S6"] = source("S6", doi="10.1000/six", authors=["Hal Ito"], title="Aspirin cohort in Japan")
    run.evidence["E6"] = Evidence(id="E6", source="S6", start=0, end=20, quote="Passage of S6.")
    run.findings[1].claims.append(Claim(id="C6", text="Daily aspirin lowers heart attack risk in older Japanese adults.",
                                        evidence=["E6"], verdict="supported", reason="Stated"))
    run.status, run.stage = "running", "writing"
    await write_report(service, run, writer)
    assert writer.count("corroboration") == 2 and writer.shown[-1] == ["C1", "C2", "C3", "C4", "C6"]
    assert run.theses[0].sources == 4


async def test_a_grouping_batch_survives_a_pause(research):
    _, service, _ = research
    run = aspirin_run()
    run.thesis_batches = [ThesisBatch(digest="stale", claims=["C1", "C2"], settled=True)]
    writer = Grouper()
    await write_report(service, run, writer)
    # A batch whose claims changed is not reused.
    assert writer.count("corroboration") == 1 and all(b.digest != "stale" for b in run.thesis_batches)
    stored = (await service.runs("example"))[0]
    assert stored.theses == run.theses and stored.thesis_batches == run.thesis_batches


def test_large_groups_are_split_to_fit_a_call():
    entries = {f"C{i}": dict(text=f"Aspirin lowers heart attack risk {i}", verdict="supported", quote="q" * 300)
               for i in range(1, 41)}
    entries["C99"] = dict(text="Commuting is unrelated to sleep", verdict="supported", quote="")
    parts = theses.batches(entries, 4000)
    assert len(parts) > 1 and all(theses.size({k: entries[k] for k in p}) <= 4000 for p in parts)
    # Every kin claim is in exactly one call, and a claim kin to none is sent to none.
    assert sorted(k for p in parts for k in p) == sorted(k for k in entries if k != "C99")


async def test_archive_and_progress_show_the_theses(research):
    client, service, _ = research
    run = aspirin_run()
    await write_report(service, run, Grouper())
    text = documents(run)["theses.txt"]
    assert "[T1 · contested · 3 independent for · 1 against]" in text
    assert "  - [C4] " + RAISES + " (conflicting: The trial found no benefit)" in text
    listed = (await client.get(PATH + "?selected=latest")).json()["runs"][0]
    assert listed["theses"] == {"contested": 1, "single_source": 1}


async def test_the_research_reserves_room_for_grouping(research):
    _, service, _ = research
    run = aspirin_run()
    engine = Engine(service.app, run, service.reader, lambda: None)
    assert engine.grouping_load()[0] == 1
    tokens, _ = engine.writing_reserve()
    run.findings[1].claims[0].text = "Unrelated words entirely here."
    run.findings[0].claims[1].text = "Nothing in common whatsoever."
    run.findings[1].claims[1].text = "Different topic altogether now."
    assert engine.grouping_load() == (0, 0) and engine.writing_reserve()[0] < tokens
