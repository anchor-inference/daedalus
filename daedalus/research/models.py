"""Durable research state. Document bodies live separately so a checkpoint never copies the corpus."""

import hashlib
from typing import Literal, get_args
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, computed_field

from daedalus.config import REASONING_EFFORTS, TaskEffort


class Limits(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    seconds: int = Field(900, ge=5, le=86400)
    parallel: int = Field(8, ge=1, le=12)
    verifiers: int = Field(8, ge=1, le=12)
    depth: int = Field(3, ge=1, le=10)
    usd: float | None = Field(None, gt=0, le=10000)
    # Share of the time target a follow-up may still run past it. A hard stop at the
    # target would forbid the late follow-ups that can carry a third of the evidence.
    overrun: float = Field(0.2, ge=0, le=2)
    tokens: int | None = Field(None, gt=0)


# The operator's question, typed or dictated: as long as a chat message may be, since the question
# is that message. The planner turns it into short search queries, so its length only costs tokens.
TOPIC_LIMIT = 20_000
# A researcher's question, start to report, measured over recent runs.
TASK_SECONDS = 1600


PRESETS = {
    "standard": Limits(),
    "deep": Limits(seconds=3600, depth=5),
    "exhaustive": Limits(seconds=14400, depth=8),
}


class Spend(BaseModel):
    """Calls a run caused outside its own engine, summed from the usage ledger. ``tokens`` is input
    plus output: the ledger's input already holds the cached part, which ``cache_read`` only breaks out."""
    calls: int = 0
    tokens: int = 0
    cache_read: int = 0
    usd: float = 0
    unpriced: int = 0
    """Calls the ledger holds no price for: their money is missing from ``usd``, not zero."""


class Usage(BaseModel):
    """The engine's own calls in the top-level fields, the researcher sessions in ``children`` and the
    chat turn that delivered the answer in ``leader``. Limits apply to the totals, because a budget
    that ignored the researchers once let a run spend nearly two hundred times what it reported."""
    seconds: float = 0
    tokens: int = 0
    searches: int = 0
    calls: int = 0
    usd: float = 0
    estimated: bool = False
    unpriced: bool = False
    duplicates_avoided: int = 0
    stalled: float = 0
    """Seconds of ``seconds`` spent waiting out an outage, counted once however many calls waited
    together. The time target is measured without them."""
    children: Spend = Spend()
    leader: Spend = Spend()
    leader_turns: dict[str, Spend] = {}
    """Each answer turn's spend by its run id; ``leader`` is their sum. A later delivery used to replace
    the earlier answer's spend, and re-adopting the same turn after a crash must not count it twice."""

    @computed_field
    @property
    def total_usd(self) -> float:
        return self.usd + self.children.usd + self.leader.usd

    @computed_field
    @property
    def total_tokens(self) -> int:
        return self.tokens + self.children.tokens + self.leader.tokens

    @computed_field
    @property
    def total_unpriced(self) -> bool:
        return self.unpriced or bool(self.children.unpriced or self.leader.unpriced)

    def over(self, limits: "Limits", usd: float = 0, tokens: int = 0) -> str:
        """The limit that ``usd`` and ``tokens`` more would cross, as the run's stop reason; "" when none."""
        # An unpriced call adds nothing to the dollars compared, so under a dollar limit it is over
        # by itself. Callers each checked it apart, and a researcher that finished between two of
        # their checks spent without bound.
        if limits.usd is not None and self.total_unpriced:
            return "unknown_price"
        if limits.usd is not None and self.total_usd + usd > limits.usd:
            return "usd"
        if limits.tokens is not None and self.total_tokens + tokens > limits.tokens:
            return "tokens"
        return ""


class Stop(Exception):
    """Ends the research pass with its message as the run's reason. It lives with the run's state
    rather than in the engine so the researcher wait loop can raise a budget stop without importing
    the engine that imports it."""


ACCOUNTING = 1
"""What ``ResearchRun.accounting`` says for a run counted with its researchers, its answer turn and
cache read once. A checkpoint without the field was counted before that, and its spend shows only
the engine's calls."""


class ResearchTask(BaseModel):
    child: str = ""
    report: str = ""
    attempt: int = 0
    gap: str = ""
    id: str
    question: str
    scope: str = ""
    """What the planner gave this question and left to its neighbours, so researchers of related
    questions do not each cover the same ground."""
    depends: list[str] = []
    depth: int = 1
    status: str = "pending"
    query: str = ""
    provider: str = "web"
    candidates: list[str] = []
    read: list[str] = []
    discovered: list[str] = []
    rounds: int = 0
    failures: int = 0
    """Attempts that failed. The third gives the task up as ``abandoned``; a resume reopens it."""
    held_answer: str | None = None
    """The researcher's answer while it mends its experiment manifest in the one follow-up turn; that
    turn's own reply is a note about the manifest, not the report. ``None`` until the follow-up is asked."""
    sufficient: list[bool] = []
    """One entry per extraction round: whether the model called the evidence sufficient. Rounds with
    no documents never ask it and add nothing. Says why the early exit did or did not fire."""
    leads: list[str] = []

    def register(self, urls: list[str]) -> bool:
        known = set(self.discovered)
        self.discovered.extend(dict.fromkeys(u for u in urls if u and u not in known))
        return len(known) != len(self.discovered)


class Snapshot(BaseModel):
    """The second read of a source that settled its verification for the rest of the run.

    It lives in the checkpoint because a restart used to empty an in-memory cache, read the page
    again and could reach the opposite verdict for claims citing the same passage."""
    digest: str = ""
    title: str = ""
    authors: list[str] = []
    doi: str = ""
    canonical_url: str = ""
    differs: list[str] = []


class Source(BaseModel):
    id: str
    url: str
    canonical_url: str
    doi: str = ""
    title: str
    authors: list[str] = []
    published: str = ""
    retrieved: str
    kind: str
    # How much of the work was read: available (all of it), partial (a cut PDF), abstract, or
    # metadata (a catalogue record with no abstract). Runs read before every source got a level
    # still hold "unknown".
    full_text: str
    digest: str
    verification: str = "unchecked"
    registry: str = "unknown"
    notice: str = "unknown"
    links: list[str] = []
    pages: list[int] = []
    snapshot: Snapshot | None = None
    # Rereads for verification that failed for now, and the run second before which the next is
    # not tried. Only the third failure settles the source as unavailable.
    rereads_failed: int = 0
    reread_after: float = 0


class Evidence(BaseModel):
    id: str
    source: str
    start: int
    end: int
    quote: str
    page: int | None = None


# The source decided: it could not be read again, it named another document on two reads or no
# longer holds the quoted passage, or it was retracted. A correction is not among them: it is a
# caveat the writer states, and the claim keeps its verdict.
SOURCE_REFUSALS = ("source_unavailable", "source_changed", "retracted")
# The verifier decided: the passage says something else or about another work or author, it is
# related but does not establish the claim, or it states the opposite.
EVIDENCE_REFUSALS = ("misread", "insufficient", "contradicted")
REFUSALS = SOURCE_REFUSALS + EVIDENCE_REFUSALS


class Claim(BaseModel):
    id: str
    text: str
    evidence: list[str]
    verdict: str = "unchecked"
    reason: str = ""
    origin: str = ""
    # Why an unsupported claim was refused, as one of REFUSALS. ``reason`` is the verifier's prose;
    # this is what the run counts, so a reviewer can tell a host that failed to read a source from
    # evidence that did not hold. Empty for a claim that was not refused.
    refusal: str = ""
    # The wording the researcher gave, when the verifier narrowed the claim to what its passage
    # entails; on a part refused that way, the wording it was split from.
    original: str = ""
    # The claim a part refused by narrowing was split from. Such a part has no wording of its own
    # to check again: a source that is clean again must not return it to unchecked, or the next
    # pass narrows the claim it came from a second time.
    split_from: str = ""


ThesisVerdict = Literal["corroborated", "single_source", "contested", "contradicted", "unassessed"]
THESIS_VERDICTS: tuple[str, ...] = get_args(ThesisVerdict)


class Thesis(BaseModel):
    """One proposition several atomic claims may assert, across questions and sources.

    A claim stays one source's assertion; a thesis is what the report states. Every claim backed
    by a single quote left the writer unable to say that three studies agree or that one does not,
    so a thesis gathers the claims that assert the same thing and those whose evidence says the
    opposite. ``sources`` and ``opposing_sources`` count independent works, not pages or claims:
    the host computes them, never the model. ``unassessed`` marks a thesis the grouping never
    looked at, after its call failed, so the writer neither claims agreement nor a lone source."""
    id: str
    text: str
    tasks: list[str] = []
    supporting: list[str] = []
    contradicting: list[str] = []
    qualifications: list[str] = []
    sources: int = 0
    opposing_sources: int = 0
    verdict: ThesisVerdict = "unassessed"


class ThesisBatch(BaseModel):
    """One grouping call's claims and its validated answer. ``digest`` covers all the call saw, so
    a resume asks again only for a batch whose claims changed, and a batch whose call failed stays
    unsettled for the next pass while this one writes from one thesis per claim."""
    digest: str
    claims: list[str]
    theses: list[Thesis] = []
    settled: bool = False


class Finding(BaseModel):
    task: str
    summary: str
    claims: list[Claim]


class AuditIssue(BaseModel):
    kind: str = "other"
    quote: str = ""
    detail: str = ""


class Rejection(BaseModel):
    """Why one writer draft was refused: by the host's own checks or by the independent audit."""
    by: Literal["host", "audit"]
    revision: str = ""
    issues: list[AuditIssue] = []
    length: int = 0
    # The title of the report section the draft was for, so a list of refusals across sections
    # still says which part each one concerns.
    section: str = ""


class Paragraph(BaseModel):
    """One paragraph of a report part, with its own audit decision.

    A whole part was once refused for one disputed sentence: a run of eighteen sections kept two,
    though the audits called most of the rest accurate. Each paragraph is now judged alone, an
    accepted one is kept verbatim, a disputed one goes back to its writer with its issues, and
    one still disputed when the attempts are spent is left out and named under the report's
    limitations."""
    text: str
    status: Literal["pending", "accepted", "disputed", "dropped"] = "pending"
    issues: list[AuditIssue] = []
    # A few words naming what the paragraph asserts, from the audit, so a paragraph left out can
    # be named without printing the unsupported text in the report.
    topic: str = ""
    audits: int = 0


class ReportSection(BaseModel):
    """One part of the report, written, checked and accepted on its own.

    A single writer call for the whole report was rejected for one fault anywhere in it, and the
    whole run then ended partial with nothing written. A section is refused alone and rewritten
    alone. ``digest`` is the hash of everything its writer saw: an accepted section is kept across
    a resume only while that input is unchanged."""
    id: str
    title: str
    tasks: list[str]
    digest: str = ""
    status: Literal["pending", "accepted", "refused"] = "pending"
    text: str = ""
    # The last draft that was written. It is saved before the audit is asked, so an audit that
    # failed after all its waits does not take the only copy of a finished draft with it, and a
    # refused one stays readable beside its objections.
    draft: str = ""
    checked: bool = False
    """Whether ``draft`` has had its audit decision. A draft saved before a restart that has not
    goes straight to the audit on resume instead of being written again."""
    attempts: int = 0
    """Audit decisions spent on this section in the current pass; a format repair spends none."""
    repairs: int = 0
    rejections: list[Rejection] = []
    paragraphs: list[Paragraph] = []
    """The checked draft split into paragraphs, each with its own audit decision. Saved after
    every step, so a restart in the middle of a salvage repeats no paragraph's decision."""
    notes: list[AuditIssue] = []
    """What the audit said of the part as a whole, such as a material finding it leaves out. No
    single paragraph carries it, so it refuses nothing and is reported under the limitations."""

    def dropped(self) -> list[Paragraph]:
        return [p for p in self.paragraphs if p.status == "dropped"]


class AggregateCheck(BaseModel):
    """One reported figure of an experiment against what the host computed itself."""
    name: str
    reported: float | None = None
    # From the researcher's raw outputs, then from the rerun's. None where it could not be computed.
    original: float | None = None
    rerun: float | None = None
    agrees: bool | None = None
    note: str = ""


Verdict = Literal["", "reproduced", "qualified", "failed", "inconclusive", "not_checked"]


class ExperimentCheck(BaseModel):
    """The independent check of one experiment a researcher declared, or of the files it did not.

    ``reproduction`` and ``methodology`` are kept apart on purpose: a simulation can be repeated
    to the last digit and still rest on a test that does not suit its data, and the external
    review that asked for this found exactly that. ``verdict`` is the one word for both, and
    an empty verdict is a check the stage has not finished yet."""
    id: str
    # "<task>:<index in its manifest>" or "<task>:undeclared": what a resume matches on.
    key: str
    task: str
    name: str = ""
    script: str = ""
    # Of the declaration and every file it names; a changed file invalidates the verdict.
    digest: str = ""
    verdict: Verdict = ""
    reproduction: Literal["", "reproduced", "partial", "failed", "inconclusive", "not_run"] = ""
    methodology: Literal["", "sound", "concerns", "invalid", "unassessed"] = ""
    reason: str = ""
    aggregates: list[AggregateCheck] = []
    discrepancies: list[str] = []
    issues: list[str] = []
    conclusions: list[str] = []
    # Conclusions the checker found the experiment cannot carry.
    unsupported: list[str] = []
    perturbations: list[dict] = []
    # Scripts and result files nobody declared, listed so they are not mistaken for checked work.
    files: list[str] = []
    environment: str = ""
    # Compute time of the reruns, apart from the model's spend.
    seconds: float = 0.0


def lighter(effort: TaskEffort) -> TaskEffort:
    """One reasoning step below ``effort``, never below low, and empty or none as they are.

    Extraction and the section writer once spent 1.32 million reasoning tokens in one run at the
    effort chosen for the researchers and the leader. Picking passages that entail a claim and
    writing up claims already checked are bounded tasks, so they think one step less unless the
    operator set an effort for them; the verifier and the audit keep theirs."""
    if effort not in REASONING_EFFORTS:
        return effort
    return REASONING_EFFORTS[max(0, REASONING_EFFORTS.index(effort) - 1)]


class ResearchRun(BaseModel):
    answer: str = ""
    archive_failed: bool = False
    started_at: str = ""
    workspace: bool = False
    events: list[tuple[int, str, str]] = []

    # The store's row order moves whenever a checkpoint is rewritten, so "latest" needs its own clock.
    # Runs saved before this field existed read as 0 and keep their stored order among themselves.
    created: float = 0.0
    id: str = Field(default_factory=lambda: uuid4().hex)
    session: str
    topic: str
    preset: str
    vision_preset: str = ""
    worker_preset: str = ""
    leader_effort: TaskEffort = ""
    worker_effort: TaskEffort = ""
    extract_effort: TaskEffort = ""
    """Effort of the extraction calls alone; empty means one step below the researchers' ``worker_effort``."""
    reviewer_effort: TaskEffort = ""
    reviewer_preset: str = ""
    limits: Limits
    used: Usage = Usage()
    accounting: int = 0
    status: Literal["running", "paused", "cancelled", "partial", "completed"] = "running"
    stage: str = "planning"
    reason: str = ""
    tasks: list[ResearchTask] = []
    sources: dict[str, Source] = {}
    aliases: dict[str, str] = {}
    # Pages whose read failed for now, by the run second when a task may try them again. Unlike
    # an empty alias they are not refused for the rest of the run.
    unreachable: dict[str, float] = {}
    evidence: dict[str, Evidence] = {}
    findings: list[Finding] = []
    queries: dict[str, list[str]] = {}
    gaps: list[str] = []
    # Planned questions past the plan's size. They stay open questions of the report and the critic
    # may take one up as a follow-up; the plan used to drop them without a trace.
    deferred: list[str] = []
    claims_dropped: dict[str, int] = {}
    """Claims the extraction model returned that were discarded, by reason."""
    # The report the engine assembled from the accepted sections, and the text of
    # ``research/<id>/report.md``. Empty when no section was accepted; the leader then writes the
    # report itself from the verified claims.
    synthesis: str = ""
    sections: list[ReportSection] = []
    collected: str = ""
    """How the collection ended, kept apart from ``reason``: a resume clears the reason and,
    while writing, skips the collection, so the outcome is derived again from this."""
    summary: ReportSection | None = None
    stale: int = 0
    covered: bool = False
    delivered: bool = False
    # The operator asked to wrap up: the wave in progress completes, no follow-up is
    # proposed, and the run goes straight to verification, the writer and delivery.
    finishing: bool = False
    # Who asked to wrap up: "operator" from the panel, "leader" from ResearchControl. The leader
    # can call it on its own judgement, and was then told the operator had asked.
    finish_by: Literal["", "operator", "leader"] = ""
    # The outcome a failed hand-off replaced with "delivery_failed". A re-delivery restores it:
    # it once left the run "running" for good and told the leader the wrong reason.
    undelivered_status: str = ""
    undelivered_reason: str = ""
    # Why the critic's proposals were turned away, so a stop can be explained by cause.
    rejected_follow_ups: dict[str, int] = {}
    # Links in the leader's answer that no verified claim cites. The answer itself is
    # left as written; the list lets the reader tell checked support from leads.
    unverified_links: list[str] = []
    experiment_checks: list[ExperimentCheck] = []
    # The claims grouped into theses before the report is written, and the grouping calls that
    # produced them, kept so a resume repeats only the calls whose claims changed.
    theses: list[Thesis] = []
    thesis_batches: list[ThesisBatch] = []

    @property
    def plan_size(self) -> int:
        """How many questions the first plan may hold. A researcher's question took about 26 minutes
        in the runs measured; the plan fills about half of what the parallel slots carry within the
        target, leaving the rest to follow-ups. It was a fixed 12 whatever the target or the topic."""
        return max(6, min(40, round(self.limits.parallel * self.limits.seconds / TASK_SECONDS / 2)))

    @property
    def label(self) -> str:
        """The topic cut to a line, for messages that repeat it on every turn of the chat."""
        topic = " ".join(self.topic.split())
        return topic if len(topic) <= 120 else topic[:119].rstrip() + "…"

    def record(self, action: str, target: str = ""):
        self.events.append((int(self.used.seconds), action, target))

    def drop(self, reason: str, count: int = 1):
        if count > 0:
            self.claims_dropped[reason] = self.claims_dropped.get(reason, 0) + count

    def model_for(self, role: str) -> tuple[str, TaskEffort]:
        if role == "visual":
            return self.vision_preset, ""
        if role == "researcher":
            return self.worker_preset or self.preset, self.worker_effort
        if role == "worker":
            # The extraction call is short and structured; it may want a different effort than a
            # researcher that runs a whole agent loop. Empty thinks one step less than the researcher.
            return self.worker_preset or self.preset, self.extract_effort or lighter(self.worker_effort)
        if role == "repair":
            # Mending citations and markup is mechanical; the extraction model is cheap and enough.
            return self.worker_preset or self.preset, self.extract_effort or self.worker_effort
        if role in ("critic", "verifier", "audit", "checker", "corroboration"):
            return self.reviewer_preset or self.preset, self.reviewer_effort
        if role == "writer":
            return self.preset, lighter(self.leader_effort)
        return self.preset, self.leader_effort

    def add(self, question: str, depends: list[str]) -> bool:
        question = " ".join(question.split())
        depths = {t.id: t.depth for t in self.tasks}
        if not question or any(t.question.casefold() == question.casefold() for t in self.tasks):
            return False
        # Only existing vertices can be parents, so a proposed cycle cannot enter the graph.
        if not all(parent in depths for parent in depends):
            return False
        depth = 1 + max((depths[parent] for parent in depends), default=0)
        if depth > self.limits.depth:
            if question not in self.gaps:
                self.gaps.append(question)
            return False
        self.tasks.append(ResearchTask(id=f"Q{len(depths)+1}", question=question, depends=depends, depth=depth))
        return True

    def source_index(self) -> tuple[dict[str, str], dict[str, list[str]]]:
        # Map reported URLs to the reader's actual IDs once redirects and mirrors are known.
        pending = {}
        questions = {}
        known = {s.url: s.id for s in self.sources.values()}
        known.update({s.canonical_url: s.id for s in self.sources.values()})
        for task in self.tasks:
            ids = dict.fromkeys(task.read)
            for url in task.discovered:
                sid = self.aliases.get(url) or known.get(url)
                if not sid:
                    sid = "D" + hashlib.sha256(url.encode()).hexdigest()[:16]
                    pending[sid] = url
                ids[sid] = None
            questions[task.id] = list(ids)
        return pending, questions

    def claims(self) -> list[Claim]:
        return [c for f in self.findings for c in f.claims]

    def refusals(self) -> dict[str, int]:
        """Unsupported claims counted by why they were refused, in the order of ``REFUSALS``.
        A claim refused before the categories existed counts as ``unclassified``."""
        counts = {}
        for claim in self.claims():
            if claim.verdict == "unsupported":
                key = claim.refusal or "unclassified"
                counts[key] = counts.get(key, 0) + 1
        order = [*REFUSALS, "unclassified"]
        return dict(sorted(counts.items(), key=lambda item: order.index(item[0]) if item[0] in order else len(order)))

    def unanswered(self) -> list[str]:
        if not self.tasks:
            return [self.topic]
        supported = {f.task for f in self.findings if any(c.verdict == "supported" for c in f.claims)}
        return list(dict.fromkeys([*self.gaps, *(t.question for t in self.tasks if t.id not in supported), *self.deferred]))

    def engine_report(self) -> str:
        """The report the engine assembled from audited sections, or "".

        Before sections, ``synthesis`` held the single writer's draft. Read as a report, a run
        from then had that draft written over the leader's report.md and called audited."""
        return self.synthesis if self.sections else ""

    def written(self) -> list[ReportSection]:
        """The sections and the summary, in the report's order."""
        return [*([self.summary] if self.summary else []), *self.sections]

    def refused(self) -> list[ReportSection]:
        """The parts the audit refused, which leave the report partial."""
        return [s for s in self.written() if s.status == "refused"]

    def objections(self) -> list[Rejection]:
        """Every refusal of a report part, by the audit or the host; ``refusals`` counts the claims."""
        return [item for s in self.written() for item in s.rejections]

    def refused_draft(self) -> str:
        """The last drafts of the parts not accepted, refused or cut off before their audit, and the
        paragraphs an accepted part left out, each under its title. None of it passed the audit, so it must never stand in for the report or
        make a run complete."""
        parts = [f"{s.title}\n\n{s.draft}" for s in self.written() if s.status != "accepted" and s.draft]
        # The paragraphs an accepted part left out are unaudited text too, and the operator reads
        # them beside the objections that removed them.
        parts += [f"{s.title} (left out)\n\n" + "\n\n".join(p.text for p in s.dropped())
                  for s in self.written() if s.status == "accepted" and s.dropped()]
        return "\n\n".join(parts)
