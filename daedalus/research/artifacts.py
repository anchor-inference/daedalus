"""Render every export from the same checkpoint, including interrupted runs."""

import json
import re

from .models import ResearchRun


def literal(value: str) -> str:
    return re.sub(r"([\\\[\]<>*_#!|`~])", r"\\\1", " ".join(value.split()))


def report(run: ResearchRun) -> str:
    lines = [f"# {literal(run.topic)}", f"{run.status} · {run.reason}"]
    if run.synthesis:
        lines.extend(literal(line).replace("\\[C", "[C").replace("\\]", "]") for line in run.synthesis.splitlines())
    elif run.findings:
        lines.append("## Preliminary findings (unverified)")
        lines.extend(f"- {f.task} — {literal(f.summary)}" for f in run.findings if f.summary)
    lines.append("## Claims and evidence")
    for claim in run.claims():
        lines.append(f"**[{claim.id}] {claim.verdict}** — {literal(claim.text)}")
        lines.append(literal(claim.reason) + " · " + literal(claim.origin))
        for eid in claim.evidence:
            e = run.evidence[eid]
            s = run.sources[e.source]
            link = f"{s.url}#page={e.page}" if e.page else s.url
            lines.append(f"> {literal(e.quote)} — [{s.id}](<{link}>) · {e.start}–{e.end}")
    lines.append("## Limitations and open questions")
    lines.append("Offsets refer to normalized text. A metadata match is not independent confirmation. "
                 "Retractions and corrections may be absent from the retrieved page. Repeated origins count once.")
    lines.extend("- " + literal(q) for q in run.unanswered())
    lines.append("## Sources")
    for s in run.sources.values():
        lines.append(f"- [{s.id}](<{s.url}>) {literal(s.title)} · {s.verification} · Crossref {s.registry} · {s.notice}")
    return "\n\n".join(lines) + "\n"


def artifacts(run: ResearchRun) -> dict[str, str]:
    return {
        "report.md": report(run),
        "sources.json": json.dumps([s.model_dump() for s in run.sources.values()], ensure_ascii=False, indent=2),
        "evidence.jsonl": "".join(e.model_dump_json() + "\n" for e in run.evidence.values()),
        "findings.jsonl": "".join(f.model_dump_json() + "\n" for f in run.findings),
        "research_plan.json": run.model_dump_json(exclude={"aliases", "queries", "sources", "findings", "evidence", "synthesis"}, indent=2),
    }
