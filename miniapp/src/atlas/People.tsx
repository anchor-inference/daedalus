// People: the person pages, which drown in a list of thousands, as a list of their own. A row is the name, the
// one-line relation from the page's summary, when they were last mentioned, and a badge for an open thread or a
// standing wish. A wide window keeps the list on the left and the person on the right with the last episodes that
// mention them; a phone opens the person as a page of its own.

import { useState } from "react";
import { relTime } from "../format";
import { plural, t } from "../i18n";
import { Icon } from "../icons";
import { atlasPath, navigate } from "../router";
import { go, Page, PageHeader, useMedia } from "../shell";
import { useQuery } from "../store";
import { Button, EmptyState, RowSkeleton } from "../ui/primitives";
import type { Episode, Person } from "./types";

export const peopleKey = (query: string) => `/api/atlas/people${query ? `?query=${encodeURIComponent(query)}` : ""}`;

function PersonRow({ person, on }: { person: Person; on: boolean }) {
  const href = atlasPath("people", person.slug);
  return (
    <a className={`atlas-person-row ${on ? "on" : ""}`} href={href} onClick={(e) => go(e, href)} data-person={person.slug} aria-current={on ? "page" : undefined}>
      <span className="atlas-person-avatar" aria-hidden>{person.title.trim().charAt(0).toUpperCase()}</span>
      {/* The chips sit on the summary's line, the time on the name's: in a column of their own beside both
          lines they took a third of a phone's row, and the names were cut to a dozen letters. */}
      <span className="atlas-person-text">
        <span className="atlas-person-line">
          <span className="atlas-person-name">{person.title}</span>
          {person.last_seen_at && <span className="atlas-person-when num">{relTime(person.last_seen_at)}</span>}
        </span>
        <span className="atlas-person-line">
          <span className="atlas-person-sum">{person.summary}</span>
          {person.open_threads > 0 && <span className="atlas-chip attn">{plural("atlas.people.threads", person.open_threads)}</span>}
          {person.wish && <span className="atlas-chip">{t("atlas.people.wish")}</span>}
        </span>
      </span>
    </a>
  );
}

/** One person: who they are to the operator, the page, and the episodes that mention them. */
function PersonPane({ person }: { person: Person }) {
  const episodes = useQuery<{ episodes: Episode[] }>(`/api/atlas/timeline?person=${encodeURIComponent(person.slug)}`, { staleMs: 30000 }).data?.episodes ?? [];
  const page = atlasPath("pages", person.slug);
  const timeline = atlasPath("timeline", null, { person: person.slug });
  return (
    <article className="atlas-person-pane" data-person-pane={person.slug}>
      <header className="atlas-person-head">
        <span className="atlas-person-avatar big" aria-hidden>{person.title.trim().charAt(0).toUpperCase()}</span>
        <div>
          <h2 className="atlas-person-title">{person.title}</h2>
          {person.summary && <p className="atlas-person-lead">{person.summary}</p>}
          {person.aliases.length > 0 && <p className="atlas-person-aka">{t("atlas.people.aka", { names: person.aliases.join(", ") })}</p>}
        </div>
      </header>
      <div className="atlas-person-facts">
        {person.last_seen_at && <span>{t("atlas.people.lastSeen", { when: relTime(person.last_seen_at) })}</span>}
        <span>{plural("atlas.people.mentions", person.mentions_30d)}</span>
        {person.wish && <span>{t("atlas.people.wishIs", { wish: person.wish })}</span>}
      </div>
      <div className="atlas-person-actions">
        <Button size="sm" icon="book" onClick={() => navigate(page)} data-action="person-page">{t("atlas.people.page")}</Button>
        <Button size="sm" icon="clock" onClick={() => navigate(timeline)} data-action="person-timeline">{t("atlas.people.timeline")}</Button>
      </div>
      {episodes.length > 0 && (
        <section className="atlas-person-episodes">
          <h3 className="atlas-day-h">{t("atlas.people.episodes")}</h3>
          {episodes.slice(0, 6).map((episode) => {
            const href = atlasPath("timeline", episode.slug);
            return (
              <a key={episode.slug} className="atlas-episode-row" href={href} onClick={(e) => go(e, href)}>
                <span className="atlas-episode-period num">{period(episode)}</span>
                <span className="atlas-episode-sum">{episode.summary || episode.title}</span>
              </a>
            );
          })}
        </section>
      )}
    </article>
  );
}

export function period(episode: Pick<Episode, "level" | "period_from" | "period_to">): string {
  const from = new Date(episode.period_from);
  const locale = document.documentElement.lang === "ru" ? "ru-RU" : "en-GB";
  if (episode.level === "month") {
    const month = from.toLocaleDateString(locale, { month: "long", year: "numeric" });
    return month.charAt(0).toUpperCase() + month.slice(1);
  }
  if (episode.level === "day") return from.toLocaleDateString(locale, { day: "numeric", month: "long" });
  const to = new Date(episode.period_to);
  return `${from.toLocaleDateString(locale, { day: "numeric", month: "short" })} – ${to.toLocaleDateString(locale, { day: "numeric", month: "short" })}`;
}

export function PeopleScreen({ slug }: { slug: string | null }) {
  const [query, setQuery] = useState("");
  const { data, error, loading } = useQuery<{ people: Person[]; next: string | null }>(peopleKey(query.trim()), { staleMs: 15000 });
  const wide = useMedia("(min-width: 1024px)");
  const people = data?.people ?? [];
  const chosen = people.find((p) => p.slug === slug) ?? (wide ? people[0] : undefined);
  const back = !wide && slug ? atlasPath("people") : undefined;
  const subtitle = data ? plural("atlas.people.count", people.length) : undefined;
  const filter = (
    <label className="atlas-people-search">
      <Icon name="search" size={16} />
      <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("atlas.people.search")} aria-label={t("atlas.people.search")} />
    </label>
  );
  const nobody = !!data && people.length === 0 && !query.trim();
  return (
    <>
      <PageHeader title={chosen && back ? chosen.title : t("atlas.view.people")} subtitle={back ? undefined : subtitle} back={back} />
      <Page width="full" className="atlas-page atlas-people" data-atlas-view="people">
        {error && !data && <EmptyState icon="alert" tone="bad" title={t("atlas.people.error")} body={error} />}
        {!data && loading && <RowSkeleton />}
        {nobody && (
          <div className="atlas-hero" data-state="empty">
            <span className="atlas-hero-mark" aria-hidden><Icon name="user" size={28} /></span>
            <h2 className="atlas-hero-title">{t("atlas.people.empty")}</h2>
            <p className="atlas-hero-body">{t("atlas.people.emptyBody")}</p>
            <div className="atlas-hero-starters">
              <button type="button" className="atlas-starter" onClick={() => navigate(atlasPath("telegram"))} data-starter="import">
                <span className="atlas-starter-t">{t("atlas.today.start.import")}</span>
                <span className="atlas-starter-m">{t("atlas.today.start.import.sub")}</span>
              </button>
            </div>
          </div>
        )}
        {!nobody && data && (
          <div className={`atlas-split ${wide ? "wide" : ""}`}>
            {(wide || !slug) && (
              <div className="atlas-split-list">
                {filter}
                {people.length === 0 && <p className="atlas-day-quiet">{t("atlas.people.none", { query: query.trim() })}</p>}
                <div className="atlas-person-list" role="list">{people.map((p) => <PersonRow key={p.slug} person={p} on={chosen?.slug === p.slug && wide} />)}</div>
              </div>
            )}
            {chosen && (wide || slug) && <div className="atlas-split-pane"><PersonPane person={chosen} /></div>}
          </div>
        )}
      </Page>
    </>
  );
}
