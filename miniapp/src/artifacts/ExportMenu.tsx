// The viewer's Export: what to export (the artboard in hand, what is chosen on the canvas, the
// canvas's page as one drawing, every artboard) and in which format, then the file downloaded under the host's name. The box stays
// open while the host works and says what came of it there: the notes the host sent beside the
// file, or why it made none.

import { useRef, useState } from "react";
import { saveBlob } from "../linkexport";
import { t } from "../i18n";
import { Icon } from "../icons";
import { Button, MenuRow, Popover, Segmented } from "../ui/primitives";
import { choicesFor, exportBody, failureOf, runExport, scopesFor, themeNow, type ExportChoice, type ExportFailure, type ExportScope } from "./exporting";

export type ExportWhere = { board: string | null; boardName: string; page: string | null; chosen: string[] };

type Outcome = { kind: "busy"; label: string } | { kind: "done"; name: string; notes: string[] } | { kind: "failed"; failure: ExportFailure } | null;

function choiceLabel(choice: ExportChoice, type: string): string {
  if (choice.format === "png") return t("artifacts.export.png", { n: choice.scale ?? 2 });
  if (choice.format === "pdf") return choice.paper ? t(`artifacts.export.pdf.${choice.paper}`) : t(type === "page" ? "artifacts.export.pdf.page" : "artifacts.export.pdf.fit");
  return t(`artifacts.export.${choice.format}`);
}

function choiceHint(choice: ExportChoice, scope: ExportScope | null): string | undefined {
  if (choice.format === "zip") return t("artifacts.export.zip.hint");
  if (choice.format === "html" && scope !== "all") return t("artifacts.export.html.hint");
  if (scope !== "all") return undefined;
  return choice.format === "pdf" ? t("artifacts.export.all.pdf") : t("artifacts.export.all.each");
}

function failureText(failure: ExportFailure): string {
  if (failure.kind === "no_browser") return t("artifacts.export.error.nobrowser");
  if (failure.kind === "render") return t("artifacts.export.error.render", { detail: failure.detail });
  if (failure.kind === "export") return t("artifacts.export.error.export", { detail: failure.detail });
  return failure.detail;
}

export function ExportMenu({ artifactId, type, title, where, narrow, iconOnly = false }: { artifactId: string; type: string; title: string; where: () => ExportWhere; narrow: boolean; iconOnly?: boolean }) {
  const button = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [place, setPlace] = useState<ExportWhere>({ board: null, boardName: "", page: null, chosen: [] });
  const [scope, setScope] = useState<ExportScope | null>(null);
  const [outcome, setOutcome] = useState<Outcome>(null);
  const scopes = scopesFor(type, place.board, place.chosen.length);
  const choices = choicesFor(type, scope);
  const busy = outcome?.kind === "busy";

  function toggle() {
    if (open) {
      setOpen(false);
      return;
    }
    const now = where();
    setPlace(now);
    const offered = scopesFor(type, now.board, now.chosen.length);
    setScope((current) => (current && offered.includes(current) ? current : offered[0] ?? null));
    if (!busy) setOutcome(null);
    setOpen(true);
  }

  async function run(choice: ExportChoice) {
    if (busy) return;
    const label = choiceLabel(choice, type);
    setOutcome({ kind: "busy", label });
    const extension = choice.format;
    try {
      const made = await runExport(artifactId, exportBody(choice, scope, { ...place, theme: themeNow() }), `${title.trim() || t("artifacts.export.untitled")}.${extension}`);
      saveBlob(made.blob, made.name);
      setOutcome({ kind: "done", name: made.name, notes: made.notes });
    } catch (error) {
      setOutcome({ kind: "failed", failure: failureOf(error) });
    }
  }

  const scopeName = (id: ExportScope) => (id === "board" ? (place.boardName || t("artifacts.export.scope.board")) : t(`artifacts.export.scope.${id}`));
  return (
    <>
      <span ref={button} className="af-export-anchor">
        <Button variant="quiet" size={iconOnly ? "sm" : "md"} icon="download" busy={busy} aria-label={t("artifacts.export")} title={t("artifacts.export")} aria-expanded={open} aria-haspopup="dialog" onClick={toggle} data-action="export">
          {!narrow && !iconOnly && <span className="af-bar-word">{busy ? t("artifacts.export.busy") : t("artifacts.export")}</span>}
        </Button>
      </span>
      {open && (
        <Popover anchor={button.current} onClose={() => setOpen(false)} label={t("artifacts.export")} role="dialog" side="bottom" align="end" width={320} className="af-export">
          {scopes.length > 0 && (
            <div className="af-export-scope">
              <Segmented<ExportScope> value={scope ?? scopes[0]} onChange={setScope} label={t("artifacts.export.scope")} options={scopes.map((id) => ({ id, label: scopeName(id) }))} />
            </div>
          )}
          <div className="menu-group" role="presentation">{t("artifacts.export.format")}</div>
          {choices.map((choice) => (
            <MenuRow key={choice.id} label={choiceLabel(choice, type)} sub={choiceHint(choice, scope)} icon={choice.format === "zip" ? "folder" : choice.format === "html" ? "globe" : "image"} disabled={busy} data={{ export: choice.id }} onSelect={() => void run(choice)} />
          ))}
          {outcome && (
            <div className={`af-export-status ${outcome.kind}`} role={outcome.kind === "failed" ? "alert" : "status"} data-export-state={outcome.kind}>
              {outcome.kind === "busy" && <><span className="spinner" aria-hidden="true" /><span>{t("artifacts.export.working", { what: outcome.label })}</span></>}
              {outcome.kind === "failed" && <><Icon name="alert" size={14} /><span>{failureText(outcome.failure)}</span></>}
              {outcome.kind === "done" && (
                <div className="af-export-done">
                  <span className="af-export-name"><Icon name="check" size={14} />{t("artifacts.export.saved", { name: outcome.name })}</span>
                  {outcome.notes.length > 0 && (
                    <ul className="af-export-notes" aria-label={t("artifacts.export.notes")}>
                      {outcome.notes.map((note, index) => <li key={index}>{note}</li>)}
                    </ul>
                  )}
                </div>
              )}
            </div>
          )}
        </Popover>
      )}
    </>
  );
}
