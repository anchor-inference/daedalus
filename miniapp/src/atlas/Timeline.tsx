// Timeline: the episodes the assistant seals over what came in, made readable. Months are sections, each with
// its month's summary; a month opens to its weeks, and a week (or a day) opens its episode: the text, the quotes
// with the raw each came from, the people in it. A wide window keeps the months as a rail on the left and the
// open episode in the middle. A person in the address narrows it to the episodes that mention them.

import { useMemo, useState } from "react";
import { t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath, navigate } from "../router";
import { go, Page, PageHeader, useMedia } from "../shell";
import { useQuery } from "../store";
import { EmptyState, RowSkeleton } from "../ui/primitives";
import { nodeKey } from "./api";
import { period } from "./People";
import type { AtlasNode, Episode } from "./types";

/** The episode page's lines under its own header: its heading and its summary are already drawn above
 *  them, and the pane said the title and the lead twice, a third time in the body. */
export function bodyLines(body: string, episode: Pick<Episode, "title" | "summary">): string[] {
  const same = (a: string, b: string) => a.replace(/^#+\s*/, "").replace(/[.\s]+$/, "").trim().toLowerCase() === b.replace(/[.\s]+$/, "").trim().toLowerCase();
  return body.split("\n").filter((l) => l.trim()).filter((l) => !same(l, episode.title) && !(episode.summary && same(l, episode.summary))).slice(0, 40);
}

function EpisodePane({ episode }: { episode: Episode }) {
  const node = useQuery<AtlasNode>(nodeKey(episode.slug), { staleMs: 30000 }).data;
  const page = atlasPath("pages", episode.slug);
  return (
    <article className="atlas-episode" data-episode={episode.slug}>
      <header className="atlas-episode-head">
        <span className="atlas-episode-period num">{period(episode)}</span>
        <h2 className="atlas-episode-title">{episode.title}</h2>
      </header>
      {episode.summary && <p className="atlas-episode-lead">{episode.summary}</p>}
      {node?.body_md && <div className="atlas-episode-body">{bodyLines(node.body_md, episode).map((line, i) => (
        line.startsWith(">") ? <blockquote key={i} className="atlas-quote">{line.replace(/^>\s?/, "")}</blockquote> : <p key={i}>{line.replace(/^#+\s*/, "")}</p>
      ))}</div>}
      {episode.people.length > 0 && (
        <div className="atlas-episode-people">
          {episode.people.map((p) => {
            const href = atlasPath("people", p.slug);
            return <a key={p.slug} className="atlas-chip" href={href} onClick={(e) => go(e, href)}><Icon name="user" size={12} />{p.title}</a>;
          })}
        </div>
      )}
      <div className="atlas-episode-foot">
        <span className="num">{t("atlas.timeline.raws", { n: episode.raw_count })}</span>
        <a href={page} onClick={(e) => go(e, page)}>{t("atlas.timeline.page")}</a>
      </div>
    </article>
  );
}

function Month({ month, weeks, open, chosen, onToggle }: { month: Episode; weeks: Episode[]; open: boolean; chosen: string | null; onToggle: () => void }) {
  return (
    <section className={`atlas-month ${open ? "open" : ""}`} data-month={month.slug}>
      <button type="button" className="atlas-month-head" onClick={onToggle} aria-expanded={open}>
        <span className="atlas-month-name">{period(month)}</span>
        <span className="atlas-month-sum">{month.summary}</span>
        <span className="atlas-month-chev" aria-hidden><Icon name="chevron" size={16} /></span>
      </button>
      {open && weeks.length > 0 && (
        <div className="atlas-weeks">
          {weeks.map((week) => {
            const href = atlasPath("timeline", week.slug);
            return (
              <a key={week.slug} className={`atlas-episode-row ${chosen === week.slug ? "on" : ""}`} href={href} onClick={(e) => go(e, href)} data-week={week.slug}>
                <span className="atlas-episode-period num">{period(week)}</span>
                <span className="atlas-episode-sum">{week.summary || week.title}</span>
              </a>
            );
          })}
        </div>
      )}
    </section>
  );
}

export function TimelineScreen({ slug, query }: { slug: string | null; query: URLSearchParams }) {
  const person = query.get("person");
  const key = `/api/atlas/timeline${person ? `?person=${encodeURIComponent(person)}` : ""}`;
  const { data, error, loading } = useQuery<{ episodes: Episode[] }>(key, { staleMs: 30000 });
  const wide = useMedia("(min-width: 1024px)");
  const episodes = useMemo(() => data?.episodes ?? [], [data]);
  const bySlug = useMemo(() => new Map(episodes.map((e) => [e.slug, e])), [episodes]);
  const months = useMemo(() => episodes.filter((e) => e.level === "month").sort((a, b) => b.period_from.localeCompare(a.period_from)), [episodes]);
  // Weeks and days that no month holds yet (the month is still being collected) stand as their own section.
  const loose = useMemo(() => {
    const held = new Set(months.flatMap((m) => m.children));
    return episodes.filter((e) => e.level !== "month" && !held.has(e.slug) && !(e.parent_slug && bySlug.has(e.parent_slug))).sort((a, b) => b.period_from.localeCompare(a.period_from));
  }, [episodes, months, bySlug]);
  const [openMonth, setOpenMonth] = useState<string | null>(null);
  const chosen = slug ? bySlug.get(slug) ?? null : null;
  const current = openMonth ?? (chosen?.parent_slug || months[0]?.slug || null);
  const who = person ? episodes.flatMap((e) => e.people).find((p) => p.slug === person)?.title ?? person : null;
  const back = !wide && slug ? atlasPath("timeline", null, person ? { person } : undefined) : undefined;
  const list = (
    <div className="atlas-months">
      {person && (
        <div className="atlas-filter-line">
          <span>{t("atlas.timeline.with", { who: who ?? "" })}</span>
          <button type="button" className="linkbtn" onClick={() => navigate(atlasPath("timeline"))}>{t("atlas.timeline.all")}</button>
        </div>
      )}
      {loose.length > 0 && (
        <section className="atlas-month open" data-month="loose">
          <div className="atlas-month-head static"><span className="atlas-month-name">{t("atlas.timeline.collecting")}</span></div>
          <div className="atlas-weeks">
            {loose.map((e) => {
              const href = atlasPath("timeline", e.slug);
              return <a key={e.slug} className={`atlas-episode-row ${slug === e.slug ? "on" : ""}`} href={href} onClick={(ev) => go(ev, href)}><span className="atlas-episode-period num">{period(e)}</span><span className="atlas-episode-sum">{e.summary || e.title}</span></a>;
            })}
          </div>
        </section>
      )}
      {months.map((month) => (
        <Month key={month.slug} month={month} weeks={month.children.map((c) => bySlug.get(c)).filter((e): e is Episode => !!e)} open={current === month.slug}
          chosen={slug} onToggle={() => setOpenMonth(current === month.slug ? "" : month.slug)} />
      ))}
    </div>
  );
  const shown = chosen ?? (wide ? months.find((m) => m.slug === current) ?? loose[0] ?? null : null);
  return (
    <>
      <PageHeader title={t("atlas.view.timeline")} subtitle={who ? t("atlas.timeline.with", { who }) : undefined} back={back} />
      <Page width="full" className="atlas-page atlas-timeline" data-atlas-view="timeline">
        {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.timeline.error")} body={error} />}
        {!data && loading && <RowSkeleton />}
        {data && episodes.length === 0 && (
          <div className="atlas-hero" data-state="empty">
            <span className="atlas-hero-mark" aria-hidden><Icon name="clock" size={28} /></span>
            <h2 className="atlas-hero-title">{t("atlas.timeline.empty")}</h2>
            <p className="atlas-hero-body">{t("atlas.timeline.emptyBody")}</p>
          </div>
        )}
        {episodes.length > 0 && (
          <div className={`atlas-split ${wide ? "wide" : ""}`}>
            {(wide || !slug) && <div className="atlas-split-list">{list}</div>}
            {shown && (wide || slug) && <div className="atlas-split-pane"><EpisodePane episode={shown} /></div>}
          </div>
        )}
      </Page>
    </>
  );
}
