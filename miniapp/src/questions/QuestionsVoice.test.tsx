// @vitest-environment jsdom
// An answer spoken into a question card: the microphone is beside the paperclip only when speech is
// set up, the bar stands where the field was while it records, and the words land in the answer after
// what was already typed — the composer's voice note, with a recorder that hands over its bytes at once.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WaitingQuestion } from "../api";
import { setLang } from "../i18n";
import { prime } from "../store";
import { QuestionsPanel } from "./QuestionsPanel";

vi.mock("../wav", () => ({ blobToWav: async (blob: Blob) => blob }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ASK: WaitingQuestion = {
  id: "ask-colour", short_id: "qc0l01", project_id: null, origin: "session", kind: "question", title: "Which colour for the header?", text: "Which colour for the header?",
  detail: { options: ["Blue", "Green"] }, routed_to: "operator", suggestion: "", created_at: "2026-12-11T09:00:00Z", resolved_at: null, resolved_by: null, resolution: {},
  project_name: "", asker: "", section: "questions", options: ["Blue", "Green"], multi: false, host: false, always: false, urgent: false, files: true, session_id: "s1",
} as unknown as WaitingQuestion;

const HEARD = "make it the blue of the logo";

let host: HTMLDivElement;
let root: Root;
let asrConfigured: boolean;
let transcribed: string[];
let answered: { url: string; body: unknown }[];

/** A recorder that has its one chunk ready the moment it is stopped, as the browser's does a little later. */
class FakeRecorder {
  static isTypeSupported() { return true; }
  state = "inactive";
  mimeType = "audio/webm";
  ondataavailable: ((e: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  constructor(public stream: { getTracks: () => { stop: () => void }[] }) {}
  start() { this.state = "recording"; }
  stop() {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob(["sound"], { type: "audio/webm" }) });
    this.onstop?.();
  }
}

/** The store keeps what it read across cases; each case says what the host's speech settings are. */
function primeAsr() {
  prime("/api/asr", { configured: asrConfigured, reason: "", provider: "x", model: "x", max_seconds: 120, autosend: false });
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
}

beforeEach(() => {
  setLang("en");
  localStorage.clear();
  asrConfigured = true;
  transcribed = [];
  answered = [];
  primeAsr();
  vi.stubGlobal("MediaRecorder", FakeRecorder);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }) } });
  vi.stubGlobal("fetch", vi.fn(async (input: string, init: RequestInit = {}) => {
    const url = String(input);
    if (url.includes("/api/questions")) return json({ questions: [ASK] });
    if (url.endsWith("/api/asr")) return json({ configured: asrConfigured, reason: "", provider: "x", model: "x", max_seconds: 120, autosend: false });
    if (url.endsWith("/transcribe") && init.method === "POST") {
      transcribed.push(url);
      return json({ transcript: HEARD, text: HEARD, autosend: false });
    }
    if (url.endsWith("/asks/answer") && init.method === "POST") {
      answered.push({ url, body: JSON.parse(String(init.body)) });
      return json({ results: [] });
    }
    return json({});
  }));
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: undefined });
});

async function settle() {
  for (let i = 0; i < 6; i++) await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
}

const card = () => host.querySelector<HTMLElement>(".q-card[data-ask='qc0l01']")!;
const field = () => card().querySelector<HTMLTextAreaElement>(".q-field")!;

describe("a spoken answer", () => {
  it("lands the words in the answer after what was typed", async () => {
    // The session's own scope: its list has its own key, so the store's cache from another case is not read.
    await act(async () => root.render(<QuestionsPanel scope={{ sessionId: "s1" }} toast={() => undefined} />));
    await settle();
    const mic = card().querySelector<HTMLButtonElement>(".q-files > .mic");
    expect(mic).not.toBeNull();
    // Beside the paperclip, in the field's row.
    expect(mic!.previousElementSibling?.classList.contains("q-attach")).toBe(true);

    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    await act(async () => {
      setter.call(field(), "Not green.");
      field().dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(field().value).toBe("Not green.");

    await act(async () => mic!.click());
    await settle();
    // Recording: the bar stands where the field and its row were.
    expect(card().querySelector(".voicebar[data-phase='recording']")).not.toBeNull();
    expect(field().hidden).toBe(true);
    expect(card().querySelector<HTMLElement>(".q-files")!.hidden).toBe(true);

    await act(async () => card().querySelector<HTMLButtonElement>(".voicebar-stop")!.click());
    await settle();
    expect(transcribed).toEqual(["/api/sessions/s1/transcribe"]);
    expect(card().querySelector(".voicebar")).toBeNull();
    expect(field().hidden).toBe(false);
    expect(field().value).toBe(`Not green.\n\n${HEARD}`);
    expect(card().dataset.state).toBe("ready");
    // The draft is kept on this device like a typed one.
    expect(JSON.parse(localStorage.getItem("daedalus.questions.drafts") ?? "{}")["ask-colour"].text).toBe(`Not green.\n\n${HEARD}`);
  });

  it("sends the list with the words in it when the recording ends with ↑", async () => {
    await act(async () => root.render(<QuestionsPanel scope={{ sessionId: "s3" }} toast={() => undefined} />));
    await settle();
    await act(async () => card().querySelector<HTMLButtonElement>(".q-files > .mic")!.click());
    await settle();
    await act(async () => card().querySelector<HTMLButtonElement>(".voicebar-send")!.click());
    await settle();
    expect(answered).toEqual([{ url: "/api/sessions/s3/asks/answer", body: [{ ask_id: "ask-colour", text: HEARD }] }]);
  });

  it("offers no microphone where speech-to-text is not set up", async () => {
    asrConfigured = false;
    primeAsr();
    await act(async () => root.render(<QuestionsPanel scope={{ sessionId: "s2" }} toast={() => undefined} />));
    await settle();
    expect(card().querySelector(".q-field")).not.toBeNull();
    expect(card().querySelector(".q-attach")).not.toBeNull();
    expect(card().querySelector(".mic")).toBeNull();
  });
});
