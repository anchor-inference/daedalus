"""How a claim is quoted from passages the host numbered, kept to one proposition, and checked in
calls that share a document so a provider can cache it."""

import json
import re
from unittest.mock import AsyncMock

from daedalus.research.engine import Engine
from daedalus.research.models import Claim, ResearchRun
from daedalus.research.sources import PASSAGE_CHARACTERS, PASSAGE_FLOOR, numbered, passages
from tests.support.models import DEFAULT_PRESET
from tests.unit import test_research
from tests.unit.test_research import PAGE, QUOTE, cited, command, finished, reads

research = test_research.research

PAPER = ("Abstract\n\nWe measured current-generation accelerators (N3) in 2025. Throughput rose by 31% "
         "against the previous node, while power fell 12%. See Fig. 2 for details.\n\n"
         + "A table row, " * 60 + "ends here.\n\nShort.\n\nThe next-generation design is planned for 2027.")


def test_passages_are_stable_bounded_and_cover_the_text():
    spans = passages(PAPER)
    # The cut depends on the text alone, so the numbers a model saw name the same text later.
    assert spans == passages(PAPER) == passages(str(PAPER))
    assert all(PASSAGE_FLOOR <= end - start <= PASSAGE_CHARACTERS for start, end in spans)
    assert all(not PAPER[start].isspace() and not PAPER[end - 1].isspace() for start, end in spans)
    assert [b[0] >= a[1] for a, b in zip(spans, spans[1:], strict=False)] == [True] * (len(spans) - 1)
    texts = [PAPER[start:end] for start, end in spans]
    assert "Throughput rose by 31% against the previous node, while power fell 12%." in texts
    # A run-on row is quoted in pieces, and a fragment too short to quote joins its neighbour.
    assert sum("A table row" in t for t in texts) >= 2
    assert "Short." not in texts and any("Short." in t for t in texts)
    # Everything but space between passages is in some passage.
    assert "".join("".join(PAPER[start:end] for start, end in spans).split()) == "".join(PAPER.split())


def test_numbered_passages_keep_their_ids_when_only_some_fit():
    long = " ".join(f"Unrelated sentence number {i} about the weather." for i in range(200)) + "\n\n" + PAPER
    spans = passages(long)
    whole, every = numbered(long, spans, "throughput", 100_000)
    assert every == set(range(len(spans))) and whole.startswith("[P1] Unrelated")
    part, shown = numbered(long, spans, "throughput power", 300)
    assert shown and shown < every
    assert "Throughput rose by 31%" in part and "number 3 about" not in part
    # A passage shown alone carries the number it has in the whole document.
    for index in shown:
        line = f"[P{index + 1}] " + " ".join(long[spans[index][0]:spans[index][1]].split())
        assert line in part and line in whole


async def test_a_claim_on_several_passages_is_quoted_from_the_document(research, monkeypatch):
    client, service, corpus = research
    body = "Results " + QUOTE + " The cohort held 480 adults. It ran for two years."

    async def fetch(url):
        corpus.reads.append(url)
        return test_research.document(url, f"<title>Results</title><p>{QUOTE} The cohort held 480 adults. It ran for two years.</p>")

    async def call(data, preset, **kwargs):
        answer = await corpus.call(data, preset, **kwargs)
        if kwargs["purpose"] != "research.worker":
            return answer
        sid = re.search(r"S[0-9a-f]{16}", data)[0]
        assert "[P2] The cohort held 480 adults." in data
        result = json.loads(answer)
        result["claims"] = [dict(text="The cohort of 480 adults was followed for two years.", source=sid, passages=["P3", "P2"])]
        return json.dumps(result)

    monkeypatch.setattr(corpus, "fetch", fetch)
    monkeypatch.setattr(service.app.manager, "small_model", call)
    await command(client, "start", question="Cohort?")
    run = await finished(service)
    assert not run.claims_dropped
    quotes = {run.evidence[c.evidence[0]].quote for c in run.claims()}
    assert quotes == {"The cohort held 480 adults. It ran for two years."}
    for evidence in run.evidence.values():
        assert body[evidence.start:evidence.end] == evidence.quote


async def test_the_verifier_narrows_a_compound_claim_and_refuses_the_rest(research):
    _, service, corpus = research
    run = await cited(service, 2)
    reads(corpus, PAGE)
    run.claims()[0].text = "The measured change was twelve percent in next-generation chips."
    corpus.call = AsyncMock(return_value=json.dumps({"checks": [
        dict(id="C1", verdict="supported", reason="The passage states twelve percent, not the generation.",
             narrowed="The measured change was twelve percent.", dropped=["in next-generation chips"], refusal="misread"),
        dict(id="C2", verdict="supported", reason="Stated", narrowed="2 " + QUOTE),
    ]}))
    service.app.manager.small_model = corpus.call
    await Engine(service.app, run, corpus, AsyncMock()).verify()
    claims = {c.id: c for c in run.claims()}
    first = claims["C1"]
    assert (first.verdict, first.text) == ("supported", "The measured change was twelve percent.")
    assert first.original == "The measured change was twelve percent in next-generation chips."
    # The part left out stays in the run as a refused claim of its own, counted as misread.
    dropped = claims["C3"]
    assert (dropped.text, dropped.verdict, dropped.refusal, dropped.evidence) == (
        "in next-generation chips", "unsupported", "misread", first.evidence)
    assert run.refusals()["misread"] == 1
    # A narrowed wording equal to the claim changes nothing.
    assert claims["C2"].original == "" and len(claims) == 3


async def test_verifier_calls_for_one_document_share_their_prefix(research, monkeypatch):
    _, service, corpus = research
    run = await cited(service, 20)
    reads(corpus, PAGE)
    asked = []

    async def call(data, preset, **kwargs):
        asked.append((kwargs["instructions"], data))
        return await corpus.call(data, preset, **kwargs)

    service.app.manager.small_model = call
    engine = Engine(service.app, run, corpus, AsyncMock())
    plan = engine.plan(run.claims())
    # One document, its claims split evenly over the fewest calls.
    assert [len(batch) for _, batches in plan for batch in batches] == [7, 7, 6]
    await engine.verify()
    assert len(asked) == 3 and {c.verdict for c in run.claims()} == {"supported"}
    prefixes = {instructions + data[:data.index('"claims"')] for instructions, data in asked}
    # The instructions and the document lead every call byte for byte; the claims and the clock follow.
    assert len(prefixes) == 1
    prefix = prefixes.pop()
    assert '"document"' in prefix and QUOTE in prefix and "seconds elapsed" not in prefix
    for _, data in asked:
        assert data.index('"document"') < data.index('"claims"') < data.index("seconds elapsed")


def test_extraction_and_the_writer_think_one_step_less_by_default():
    run = ResearchRun(session="example", topic="Size?", preset=DEFAULT_PRESET, limits=test_research.Limits(),
                      leader_effort="xhigh", worker_effort="high", reviewer_effort="xhigh")
    assert run.model_for("worker")[1] == "medium"
    assert run.model_for("writer")[1] == "high"
    assert run.model_for("researcher")[1] == "high"
    assert {run.model_for(role)[1] for role in ("verifier", "audit", "summary", "planner")} == {"xhigh"}
    # An effort the operator chose for extraction is kept, and the lowest one is not turned off.
    run.extract_effort = "high"
    assert run.model_for("worker")[1] == "high"
    run.extract_effort, run.worker_effort, run.leader_effort = "", "low", "none"
    assert run.model_for("worker")[1] == "low" and run.model_for("writer")[1] == "none"
    assert Claim(id="C1", text="x", evidence=[]).original == ""
