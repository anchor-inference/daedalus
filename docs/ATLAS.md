# Atlas

Atlas is a personal wiki that keeps itself. You drop things into it — a thought, a link, a screenshot, a
PDF, a voice note, a whole Telegram chat — and a model files each one: it reads what was dropped, finds
the pages it is about, writes or extends pages, links them with a sentence saying why, and asks you when
it is not sure. The pages are plain Markdown files you can open in Obsidian. Atlas is the third mode
of the app, beside Agents and Orchestration; Companion is unrelated and stays where it was.

![The stream of drops](screenshots/atlas-stream.png)

## Where things are

- **The mode.** The mode menu at the top of the sidebar → Atlas. Its column has seven places: Stream
  (what you dropped and what each drop did), Wiki, Kinds, Graph, Archivist, Sources and Hygiene.
- **Dropping from anywhere.** `Ctrl+Shift+Space` (or the palette's "Drop into Atlas") opens the capture
  box over any screen. The desktop launcher has a Quick Drop window on its own key (`Alt+Shift+D` by
  default) for text, the clipboard and a screen area.
- **The vault.** Everything lives in one folder on the state volume, `atlas/` beside the database:
  `wiki/` holds one Markdown file per page, `raw/` the originals exactly as they were dropped,
  `index.md`, `log.md` and `schema.md` at the top. Sources → Vault shows its path on this machine.

![A page of the wiki](screenshots/atlas-wiki.png)

![The graph](screenshots/atlas-graph.png)

## Opening the vault in Obsidian

Obsidian → *Open folder as vault* → the `atlas/` folder. Edit a page there and the app follows within
seconds: the watcher reads the file, keeps a revision of the change, and the search and the graph use
the new text. A page's frontmatter (`kind`, `aliases`, `sensitivity`, `cluster`) is read back the same
way. `schema.md` is yours: what you write there is read by the Archivist at the start of every turn.

On a server the folder is inside the Docker volume; sync it to your computer with whatever you already
use for files, or open it over a network share. Two writers at once (the app and Obsidian on the same
file) are resolved by the newer file winning, with both kept in the page's history.

## Sensitive pages

A page marked *sensitive* (passports, health, money, passwords — the compiler proposes the mark, you
can set it on any page) is visible only inside the mode. Every query that serves anything outside the
mode leaves it out in the SQL itself: an ordinary chat's `AtlasAsk` does not find it, a hand-over to an
agent or a task refuses it by name and sends nothing, the export leaves it out unless you tick the box,
and a live link never carries any Atlas tool or route. The Archivist's own conversation is never shared.

## The Archivist

Atlas → Archivist is a chat with the agent that keeps the wiki. It has its own tools and no others: it
searches, reads, creates and extends pages, links and merges them, reads a picture or a page, puts a
date into your calendar, hands a task to an agent or the board, and reads (never writes) your Telegram.
It has no shell and no general file tools. It asks rather than guesses: a page it is less than 0.80
sure of is not written until you have answered its question. An ordinary chat reaches the wiki only
through `AtlasAsk`, read-only and without sensitive pages; write `@atlas` in a chat and the agent there
consults the wiki with it.

![The Archivist](screenshots/atlas-archivist.png)

## Telegram

Atlas reads your own Telegram account — Saved Messages and the chats you tick — through a user session.
It is read-only below the tools: the client refuses every request that is not on a short list of
reading requests before anything is sent, so no bug and no instruction in a message can have it send,
edit, delete or mark anything read.

1. Get an `api_id` and `api_hash` for your account at my.telegram.org (*API development tools*).
2. Put them in `.env` as `DAEDALUS_TG_API_ID` and `DAEDALUS_TG_API_HASH` and restart, or type them into
   Sources → Telegram → *Your own api_id and api_hash*.
3. Sources → Telegram → *QR code*, and scan it in Telegram on your phone (Settings → Devices → Link
   desktop device). Or sign in by phone number and code; a cloud password is asked when you have one.
4. Saved Messages are on; tick any other chat you want imported. Every other chat is off until ticked.
5. *Import*: the history is read oldest first, each message (an album as one) becomes a drop, and the
   job can be paused, resumed and survives a restart. Words from other people are marked as theirs
   before a model reads them.

The session is stored encrypted with a key in the secrets directory. If that key is lost (a new volume,
a deleted file), the session cannot be read and Sources asks you to sign in again.

## Calendar

A dated drop asks whether to put the date into the calendar; *Add to calendar* books an all-day event
whose description links back to the page. The calendar itself is Daedalus's own, connected to Google
in Calendar → Connections in one of two ways:

- **Secret address (read only, recommended).** In Google Calendar's settings for a calendar, copy
  *Secret address in iCal format* and paste it into Connections. Nothing else is needed.
- **Signed in (experimental).** Sign in to Google once in a browser of the host's own browser contour,
  shown live in the app; the cookies stay in that browser and no agent's tool can reach it. It reads the
  list of calendars and their secret addresses for you. Writing your changes back to Google drives
  Google's own event editor and is off unless you turn on *Write changes back to Google (experimental)*:
  it depends on Google's page markup and breaks when Google changes it.

## Settings

Settings → Atlas switches the mode on and off (off, its routes answer 404 and it leaves the mode menu;
the vault and the rows stay), picks the models that compile drops and read pictures, sets how many
drops are compiled at once, the size limits, and the hour of the nightly hygiene pass. The same
settings are the `[atlas]` section of `config.toml` (see `CONFIGURATION.md`). A host that started with
the mode off starts it only after a restart.

## What is experimental

- Driving Google Calendar's own pages (sign-in, calendar list, writing back): written against a fake of
  those pages and never run against Google itself.
- Telegram: verified against a fake client; the first real sign-in and import are where a missing
  reading request would show, as a loud refusal, never as a write.
- How well a given model files Russian and mixed-language drops depends on the model you choose for
  compiling; the thresholds for duplicates and related pages are set by hand.
