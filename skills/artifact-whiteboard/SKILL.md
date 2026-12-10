---
name: artifact-whiteboard
description: Draw clear, editable whiteboards in Daedalus (flows, plans, architectures, decision trees, mind maps, a page beside the cards that plan it) with ArtifactCreate and WhiteboardEdit, and link the operator to the board.
requires: artifacts
---
# Whiteboard artifacts

A whiteboard is a living board the operator opens at `/app/artifacts/<id>` and edits by hand: cards
with Markdown, groups, links, arrows between card sides, and live views of the chat's page and design
artifacts. It is not a picture. It is one file, `board.json`, in Obsidian's JSON Canvas format, kept
with every version like any artifact. The tools compute card sizes, placement and edge sides; you
decide the content.

## Workflow

1. **Lay out first.** Anything with flow or structure (steps, components, a decision tree) goes
   through `ArtifactCreate(type="whiteboard", title, nodes=[{id, text, color?}], edges=[{from, to,
   label?}], direction="right"|"down")`, which places the cards for you; or `WhiteboardEdit` with
   `layout_graph={nodes, edges, direction}` to add a laid-out part beside an existing board. Do not
   place cards by coordinates unless asked.
2. **Tweak with `WhiteboardEdit`:** change a card's words (`{id, text}`), recolour it (`{id, color}`),
   add a card (it goes right of the board, sized for its words), connect two cards (`edges: [{from, to,
   label}]`), group cards (a `group` node whose box surrounds them), delete (`delete_ids`; a card's
   edges go with it, a group's contents stay), rename the board (`title`).
3. **Read before every edit.** `ArtifactRead(id)` shows the version, every node with its id, place,
   size and words, what each group holds, and the edges. Pass that version as `base_version`. The
   operator may be moving cards right now: your edit still lands when it touches other items, and is
   refused only when the operator changed an item it touches; then read again and redo the change on
   what is there. Do not rewrite `board.json` with `ArtifactWrite`: a whole-file write is refused
   whenever the operator moved anything.
4. **Link it.** Finish with a markdown link: `[Payment flow](/app/artifacts/<id>)`.

## A page on the board

To show a page next to the cards that plan it, make it a page or design artifact of this chat
(`ArtifactCreate(type="page")` and `ArtifactWrite`), then put it on the board:
`WhiteboardEdit(nodes=[{"type": "artifact", "artifact": "<page id>"}])`. It is drawn live at 1280×800
unless you give `width` and `height` (390×844 for a phone). Change the page with the artifact tools; the
board shows its live version. `ArtifactCheck` looks at the page itself.

## Content

- **Short card text:** a bold first line, detail below (`"**Validate order**\nschema + stock"`).
  Cards are Markdown: lists, links and code work.
- **At most about 15 cards** per board section. Split a large system into groups, or an overview
  board and one board per part.
- **One direction per flow:** `right` for processes and pipelines, `down` for hierarchies and
  decision trees. A loop back is fine; label it.
- **Edge labels** only where they carry meaning: the branch of a decision (`yes` / `no`), a protocol,
  a data name.
- **Stable, readable ids** (`api`, `queue`, `worker`), so later edits can name them.

## Colours

`color` is a preset `"1"` to `"6"` (red, orange, yellow, green, cyan, purple), which each app draws in
its own shade, or `#rrggbb`. Use a handful, consistently: green for the happy path's end, red for
failure or risk, yellow for a decision or something needing attention, cyan or purple for extra groups
when a legend card says what they mean. Leave most cards uncoloured.

## Scope

A whiteboard belongs to this chat (the default) or to its project (`scope="project"`), where every chat
of the project sees it. Choose the project for a board the whole project works from (a roadmap, an
architecture); the chat for anything that belongs to this conversation alone.

## Files

`ArtifactExport(id, format="zip")` hands over `board.json` with the board's pictures; renamed to
`.canvas`, Obsidian opens it. Pictures and other renders of a board are not made yet.
