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
  messages: number;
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

/** The eight destinations of the mode, in the order the column lists them. */
// The conversation with the Archivist comes second: asking an agent that remembers is what the mode
// is for, and at the bottom of the list it read as an afterthought.
// The mode's own settings come last, as Settings comes last in every other mode's column.
export const VIEWS = ["drop", "chat", "wiki", "kinds", "graph", "sources", "lint", "settings"] as const;
export type AtlasView = (typeof VIEWS)[number];
