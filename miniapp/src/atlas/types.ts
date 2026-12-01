// What the Atlas routes answer, field for field as the host's store returns them (daedalus/stores/
// atlas.py); the contract that fixes each shape is written down once beside the routes. A list row is
// the page without its body, so a listing of three hundred pages stays small.

export const KINDS = ["thought", "image", "link", "file", "concept", "decision", "quote", "event", "person", "project"] as const;
export type Kind = (typeof KINDS)[number];

export const RELATIONS = ["supports", "contradicts", "mentions", "inspired_by", "part_of", "recommended_by", "derived_from", "uses", "supersedes"] as const;
export type Relation = (typeof RELATIONS)[number];

export type Sensitivity = "normal" | "private" | "sensitive";

export type NodeRow = {
  id: string;
  slug: string;
  kind: Kind;
  title: string;
  summary: string;
  aliases: string[];
  raw_refs: string[];
  cluster_id: string | null;
  sensitivity: Sensitivity;
  confidence: number;
  version: number;
  created_at: string;
  updated_at: string;
  /** Search answers only: the host's fused rank (higher is better) and the matched words in brackets. */
  score?: number;
  snippet?: string;
};

export type AtlasNode = NodeRow & {
  /** The page it was moved under, by slug; null for a page at the top. */
  parent_slug?: string | null;
  role?: string;
  body_md: string;
  frontmatter: Record<string, unknown>;
  file_hash: string;
  deleted_at: string | null;
};

/** A page named by another answer: enough to draw a link with its title. */
export type NodeLite = { slug: string; title: string; kind: Kind; sensitivity: Sensitivity; aliases?: string[]; updated_at?: string };

export type Edge = { id: string; from_slug: string; to_slug: string; relation: Relation; why: string; confidence: number; raw_id: string | null; created_at: string };

export type Cluster = { id: string; name: string; color_token: string; summary: string; node_count: number; updated_at: string };

export type RawItem = {
  id: string;
  sha256: string;
  source_kind: "drop" | "tg" | "web" | "file" | "voice";
  source_ref: string;
  path: string;
  mime: string;
  size: number;
  extracted_text: string;
  status: string;
  created_at: string;
  deduplicated: boolean;
  /** The file's own name, and the one address its bytes are fetched from. */
  name: string;
  url: string;
};

export type Revision = {
  id: string;
  node_slug: string;
  version: number;
  diff_unified: string;
  prev_title: string;
  prev_summary: string;
  prev_aliases: string[];
  prev_sensitivity: Sensitivity;
  actor: "agent" | "operator" | "watcher" | "system";
  reason: string;
  raw_id: string | null;
  created_at: string;
};

export type TraceStep = {
  step: string;
  tool: string;
  status: "running" | "done" | "failed";
  text: string;
  slug: string | null;
  at: string;
  ms: number | null;
};

export type ClarifyOption = { id: string; label: string };
export type Clarification = {
  question: string;
  options: ClarifyOption[];
  free_text: boolean;
  default: string | null;
  context: Record<string, unknown>;
  answered: { option: string | null; text: string; at: string } | null;
};

export type DropStatus = "queued" | "processing" | "done" | "needs_clarification" | "failed";

/** Where a drop was made: the app's own stream, the quick capture, or the desktop's Quick Drop window (the `source` field of `POST /api/atlas/drops`). */
export type DropSource = "app" | "quick" | "desk";

export type DropNode = { slug: string; title: string; kind: Kind; action: "created" | "patched"; version: number; deleted?: boolean };

export type Drop = {
  /** When the operator had deleted for good what this drop of his brings back (his fresh decision files it). */
  revived?: string;
  id: string;
  raw_id: string | null;
  author_input: string;
  status: DropStatus;
  step: string;
  trace: TraceStep[];
  clarification: Clarification | null;
  created_nodes: string[];
  error: string;
  created_at: string;
  updated_at: string;
  raws: RawItem[];
  nodes: DropNode[];
  /** Why the drop was kept as a page without being read; null once it is read. */
  unread?: Unread | null;
  spend?: DropSpend | null;
  /** Read from an import (a Telegram chat) rather than dropped by hand. */
  imported?: boolean;
};

/** The reason a drop was kept unread (one of the host's reason words), the reader's own message and the page. */
export type Unread = { reason: string; detail: string; slug?: string | null; drop?: string };

export type NodeDetail = { node: AtlasNode; backlinks: Edge[]; outgoing: Edge[]; neighbours: NodeLite[]; raws: RawItem[]; cluster: Cluster | null };

export type NodePreview = { slug: string; title: string; kind: Kind; summary: string; cluster_id: string | null; sensitivity: Sensitivity; updated_at: string; excerpt: string };

export type Page<T> = { items: T[]; total: number; offset: number; limit: number };

export type ArchivistState = "idle" | "compiling" | "needs_you" | "error";

export type AtlasStatus = {
  counts: { nodes: number; edges: number; raws: number; drops_open: number; needs_you: number; lint_open: number; clusters: number };
  kinds: Record<Kind, number>;
  archivist: { state: ArchivistState; compiling: number; needs_you: number; detail: string };
  clusters: Cluster[];
  recent: NodeLite[];
  sources: { telegram: string; calendar: string };
  /** The models, the spend and the queue of compiling; absent from a host older than them. */
  compile?: CompileView;
};

/** A model Atlas calls, as the host chose it: by the operator's setting, or for being cheap. */
export type AtlasModel = {
  preset: string;
  label: string;
  model: string;
  provider: string;
  billing: "subscription" | "local" | "metered";
  /** The dearer of the input and output price per million tokens; null when unknown. */
  usd_per_mtok: number | null;
  chosen_by: "setting" | "translation" | "vision" | "cheapest" | "rules" | string;
  effort: string;
};

export type CompilePause = { reason: "operator" | "no_model" | "daily_cap" | "import_cap" | string; spent_usd?: number; cap_usd?: number; job?: string };

export type CompileView = {
  compiler: AtlasModel | null;
  vision: AtlasModel | null;
  today: { usd: number; tokens: number; calls: number; unpriced: number };
  caps: { usd_per_day: number; usd_per_import: number; confirm_import_usd: number };
  queue: { waiting: number; compiling: number; concurrency: number; eta_seconds: number | null };
  measured: { usd_per_drop: number; tokens_per_drop: number | null; measured: boolean; drops_per_minute: number | null };
  paused: CompilePause | null;
  import?: { job: string; drops: number; compiled: number; waiting: number; usd: number; tokens: number };
};

export type CompileEstimate = {
  /** null when Telegram would not count the chosen range. */
  messages: number | null;
  known?: boolean;
  since_date?: string | null;
  /** Messages the operator removed before, which the import skips. */
  removed?: number;
  compiler: AtlasModel | null;
  usd: number;
  tokens: number | null;
  measured: boolean;
  usd_per_drop: number;
  minutes: number | null;
  confirm: boolean;
  threshold_usd: number;
};

/** What reading one drop cost: the compiling model, the tokens and the money (null when a call had no price). */
export type DropSpend = { preset: string; model: string; billing: string; calls: number; input_tokens: number; output_tokens: number; cost_usd: number | null; vision: string | null };

export type VaultFile = { name: "index.md" | "log.md" | "schema.md"; body: string; updated_at: string; editable: boolean; truncated?: boolean };

export type GraphNode = { slug: string; title: string; kind: Kind; cluster_id: string | null; sensitivity: Sensitivity; degree: number; updated_at: string };
export type GraphAnswer = { nodes: GraphNode[]; edges: Omit<Edge, "raw_id" | "created_at">[]; clusters: Cluster[]; total_nodes: number; total_edges: number; truncated: boolean; focus: string | null };

export type LintIssue = {
  id: string;
  kind: "conflict" | "orphan" | "duplicate" | "stale";
  primary_slug: string;
  secondary_slug: string | null;
  payload: Record<string, unknown>;
  status: "open" | "resolved" | "dismissed";
  created_at: string;
  resolved_at: string | null;
  primary_title: string;
  secondary_title: string | null;
};

/** The six destinations of the mode, in the order the column lists them: the assistant first, because asking
 *  something that remembers is what the mode is for; the mode's own settings last, as in every other mode. */
export const VIEWS = ["chat", "memory", "people", "timeline", "sources", "settings"] as const;
export type AtlasView = (typeof VIEWS)[number];

/** The tabs of Memory and of Sources, each its own address under the destination. */
export const MEMORY_TABS = ["pages", "kinds", "graph", "journal"] as const;
export type MemoryTab = (typeof MEMORY_TABS)[number];
export const SOURCE_TABS = ["incoming", "all", "telegram", "vault"] as const;
export type SourceTab = (typeof SOURCE_TABS)[number];

// What the assistant's routes answer (daedalus/extensions/api_atlas.py), field for field.

/** A page as the assistant's day names it: enough to link it, and whether it may be shown outside the mode. */
export type PageRef = { slug: string; title: string; sensitivity?: Sensitivity; role?: string; archived?: boolean };
export type NudgeAction = { type: "open" | "ask" | "collect" | string; link?: string; page?: PageRef; pages?: PageRef[]; title?: string;
  calendar?: { title: string; date: string; page: string } };
export type Nudge = { id: string; kind: string; subject_key: string; title: string; body: string; pages: PageRef[];
  action: NudgeAction; score: number; status: string; due_at: string; created_at: string; sensitive?: boolean; count?: number };
/** One line of the brief, by its section: a date, a calendar or planner event, a reminder, an open thread, the night's counts. */
export type BriefItem = { section: "date" | "event" | "reminder" | "thread" | "overnight" | string; on?: string; at?: string; what?: string; title?: string;
  text?: string; since?: string; yearly?: boolean; source?: string; page?: PageRef | null; counts?: Record<string, number> };
export type Brief = { date: string; items: BriefItem[]; text_md: string; prepared_at: string; model: string; cost_usd: number | null; headline?: string;
  offer_telegram?: boolean };
export type JournalEntry = { id: string; run_id?: string | null; at: string; actor?: string; action: string; summary: string; slugs?: string[];
  undone_at?: string | null; can_undo?: boolean };
/** The week on Today, counted by the host (no model call); it lives inside the mode, so it may name any page. */
export type WeekReview = {
  from: string; to: string; at: string;
  added: { pages: number; episodes: number; drops: number };
  settled: Record<string, number>;
  pages: { slug: string; title: string }[];
  threads: { slug: string; title: string; what: string }[];
  people: { slug: string; title: string; n: number }[];
  /** Kinds of suggestion turned away again and again in the last month, not muted yet. */
  dismissed?: { kind: string; n: number }[];
};
export type Today = {
  brief: Brief | null;
  review?: WeekReview | null;
  nudges: Nudge[];
  did: { run_id: string | null; at: string | null; summary: string; entries: JournalEntry[] } | null;
  state: { compiling: number; unsettled: number; spend: { compile_today: number; life_24h: number; helpers_24h?: number; caps: { compile: number; life: number; helpers?: number } }; next_run_at: string | null };
};
export type NudgeResult = { nudge: Nudge; resolution?: string; learned?: string;
  result?: { type: "opened" | "asked" | "collected" | string; link?: string; session_id?: string; slug?: string } };
export type Run = { id: string; wake: string; job: string; started_at: string; finished_at: string | null; status: string; calls: number; cost_usd: number | null; summary: string };
/** What the background runs cost in the last 24 h, as the host books it: unpriced calls are counted apart, never as free. */
export type LifeSpend = { usd: number; tokens: number; calls: number; unpriced: number; by_purpose: Record<string, { usd: number; tokens: number; calls: number }> };
export type Runs = { runs: Run[]; next_run_at: string | null; running?: unknown; spend_24h: LifeSpend; cap: { usd: number; tokens: number; on: boolean } };
export type Person = { slug: string; title: string; summary: string; aliases: string[]; last_seen_at: string | null; mentions_30d: number; open_threads: number; wish: string | null };
export type Episode = { slug: string; title: string; level: "day" | "week" | "month" | "quarter" | "arc"; period_from: string; period_to: string; summary: string;
  raw_count: number; parent_slug: string | null; children: string[]; people: { slug: string; title: string }[] };
/** The conversation's view: its session, the model answering and what that model costs per million tokens. */
export type AssistantView = { session_id: string; model: string; model_name: string; billing: string; usd_in: number | null; usd_out: number | null; busy: boolean };

/** A passage struck out of several pages, waiting on the removal's card: each page's changed lines before and after. */
export type StrikePage = { slug: string; title: string; kind: string; role: string; before: string[]; after: string[]; raws: string[] };
export type Strike = { id: string; kind: "strike"; status: "pending" | "done" | "cancelled" | "expired"; what: string; session_id: string; created_at: string;
  expires_at: string; pages: StrikePage[]; messages: number; result: { action?: string; pages?: number; skipped?: number; messages?: number } };
/** One page of a removal, frozen when it was proposed. `mine`: the operator wrote or edited it himself. */
export type RemovalPage = { slug: string; title: string; kind: string; role: string; level: string; mine: boolean; sensitivity: Sensitivity; archived: boolean; when: string };
export type RemovalRaw = { id: string; group: string; size: number; when: string; name: string };
/** A set proposed for removal and answered once (`GET/POST /api/atlas/removals…`). */
export type Removal = {
  id: string; status: "pending" | "done" | "cancelled" | "expired"; reason: string; suggested: "archive" | "delete"; proposed_by: "assistant" | "operator";
  session_id: string; created_at: string; expires_at: string; result: { action?: "archive" | "delete"; pages?: number; raws?: number; bytes?: number };
  pages: RemovalPage[]; raws: RemovalRaw[]; counts: Record<string, number>; raw_counts: Record<string, number>; bytes: number; mine?: number;
  effects: { links: { slug: string; title: string; n: number }[]; links_total: number; episodes: { slug: string; title: string; n: number }[]; kept_sources: number };
};
