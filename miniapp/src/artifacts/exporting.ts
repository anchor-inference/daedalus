// Exporting an artifact as a file: which formats make sense for what is being exported, the request
// the host's export route takes (`POST /api/artifacts/{id}/export`), and the answer turned into a
// download under the name the host gave it, with the notes it sent beside it.
//
// The host renders pictures, PDFs and SVGs in a headless browser some installations do not have; it
// says so (503 `no_browser`), and HTML and ZIP, which need none, still work. Tweak values set live
// in the app are not carried: the route takes no such field, so an export shows the defaults.

import { api, ApiError } from "../api";

export type ExportFormat = "png" | "pdf" | "svg" | "html" | "zip";
/** What is exported: the artboard chosen or focused, what is chosen on the canvas, the whole of the
 *  canvas's page as one picture, or every artboard. A page artifact has no scope of its own. */
export type ExportScope = "board" | "selection" | "canvas" | "all";

export type ExportChoice = { id: string; format: ExportFormat; scale?: 1 | 2; paper?: "a4" | "letter" };

export const CHOICES: readonly ExportChoice[] = [
  { id: "png1", format: "png", scale: 1 },
  { id: "png2", format: "png", scale: 2 },
  { id: "pdf", format: "pdf" },
  { id: "pdf-a4", format: "pdf", paper: "a4" },
  { id: "pdf-letter", format: "pdf", paper: "letter" },
  { id: "svg", format: "svg" },
  { id: "html", format: "html" },
  { id: "zip", format: "zip" },
];

/** The formats the host takes for this kind and scope. The canvas, and what is chosen on it, is one
 *  drawing the size of its content: a picture, a one-page PDF or an SVG, never a paper size or a
 *  page of HTML. */
export function choicesFor(type: string, scope: ExportScope | null): ExportChoice[] {
  if (type === "design" && (scope === "canvas" || scope === "selection")) return CHOICES.filter((choice) => choice.format === "png" || choice.format === "svg" || (choice.format === "pdf" && !choice.paper) || (choice.format === "zip" && scope === "canvas"));
  return [...CHOICES];
}

/** The scopes there are: "this artboard" only with one chosen or focused, "the selection" only with
 *  something chosen on the canvas, "the canvas" only for a design. */
export function scopesFor(type: string, board: string | null, chosen = 0): ExportScope[] {
  if (type !== "design") return [];
  return [...(board ? ["board" as const] : []), ...(chosen > 0 ? ["selection" as const] : []), "canvas", "all"];
}

export type ExportBody = { format: ExportFormat; scale?: number; paper?: "a4" | "letter"; paths?: string[]; whole_canvas?: boolean; page?: string; select?: string[]; theme?: "dark" | "light"; element?: string };

export type ExportPlace = { board: string | null; page: string | null; chosen?: readonly string[]; theme?: "dark" | "light" };

/** The request for a choice. A zip is the artifact's files whatever the scope; the whole canvas is
 *  the page of it on screen, drawn in the theme the operator sees it in; the selection is that
 *  drawing with only the chosen items in it. */
export function exportBody(choice: ExportChoice, scope: ExportScope | null, where: ExportPlace): ExportBody {
  const body: ExportBody = { format: choice.format };
  if (choice.scale) body.scale = choice.scale;
  if (choice.paper) body.paper = choice.paper;
  if (choice.format === "zip") return body;
  if (scope === "board" && where.board) body.paths = [where.board];
  if (scope === "canvas" || scope === "selection") {
    body.whole_canvas = true;
    if (where.page) body.page = where.page;
    if (where.theme) body.theme = where.theme;
    if (scope === "selection" && where.chosen?.length) body.select = [...where.chosen];
  }
  return body;
}

/** The theme the app is drawn in, which an export of the canvas is drawn in too. */
export function themeNow(): "dark" | "light" {
  return typeof document !== "undefined" && document.documentElement.dataset.scheme === "light" ? "light" : "dark";
}

/** The file name the host gave, from `Content-Disposition`: the UTF-8 form when there is one. */
export function filenameOf(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback;
  const extended = /filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)/.exec(disposition);
  if (extended) {
    try {
      return decodeURIComponent(extended[1].trim().replace(/^"|"$/g, ""));
    } catch {
      /* the plain form below */
    }
  }
  const plain = /filename\s*=\s*"([^"]*)"|filename\s*=\s*([^;]+)/.exec(disposition);
  const name = (plain?.[1] ?? plain?.[2] ?? "").trim();
  return name || fallback;
}

/** The notes the host sent beside the file (`X-Export-Notes`, a JSON list), or none. */
export function notesOf(header: string | null): string[] {
  if (!header) return [];
  try {
    const parsed = JSON.parse(header);
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === "string" && !!item.trim()).slice(0, 10) : [];
  } catch {
    return [];
  }
}

export type Exported = { blob: Blob; name: string; notes: string[] };

/** Why an export was refused, as the host named it: a missing browser, a render that failed, an
 *  export the host would not make, or anything else (the message is then the host's words). */
export type ExportFailure = { kind: "no_browser" | "render" | "export" | "other"; detail: string };

export function failureOf(error: unknown): ExportFailure {
  if (error instanceof ApiError) {
    const kind = String(error.data.error ?? "");
    const detail = typeof error.data.detail === "string" ? error.data.detail : error.message;
    if (kind === "no_browser" || kind === "render" || kind === "export") return { kind, detail };
    return { kind: "other", detail };
  }
  return { kind: "other", detail: error instanceof Error ? error.message : String(error) };
}

export async function runExport(artifactId: string, body: ExportBody, fallbackName: string): Promise<Exported> {
  const response = await api.fetch(`/api/artifacts/${encodeURIComponent(artifactId)}/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    let data: Record<string, unknown> = {};
    try {
      const parsed = await response.json();
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) data = parsed;
    } catch {
      /* a proxy's page */
    }
    const detail = typeof data.detail === "string" ? data.detail : `Request failed (${response.status})`;
    throw new ApiError(response.status, detail, data);
  }
  const blob = await response.blob();
  return { blob, name: filenameOf(response.headers.get("Content-Disposition"), fallbackName), notes: notesOf(response.headers.get("X-Export-Notes")) };
}
