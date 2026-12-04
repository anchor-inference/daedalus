# Atlas

> **Alpha.** Atlas works and is used every day, but it changes fast and its data formats may change
> between releases. Keep an export (Memory → Pages → Export). The app marks it the same way: an
> "Alpha" label beside the mode's name and at the top of its settings.

Atlas is your personal assistant: you give it everything worth remembering (a thought, a link, a screenshot, a
PDF, a voice note, a whole Telegram chat) and ask it about any of it later. It keeps all of it in a wiki of its
own: it files each thing itself, finds the pages it is about, writes or extends pages and links them with a
sentence saying why. When it is unsure it files the thing anyway and marks the doubt on the page; it does not
ask you where things go. It answers from its pages and its record of what happened, naming where each answer
came from, and it says so when it does not know. The pages are plain Markdown files you can open in Obsidian.
Atlas is the third mode of the app, beside Agents and Orchestration; Companion is unrelated and stays where it was.

![Today](screenshots/atlas-today.png)

## Where things are

- **The mode.** The mode menu at the top of the sidebar → Atlas. Its column has six places, each by name:
  - **Atlas**, the assistant (`/app/atlas/chat`; it was called Today): the conversation, and beside it (above it
    on a phone) the day: the brief, the week's review, up to three suggestions with *Do it*, *Later* and *Never
    about this*, what the assistant did by itself with an undo for each, the helpers it started, and its state
    (the model answering, the day's spend against its caps, the next run).
  - **Memory**: the pages, their kinds, the graph, and the journal of what the assistant reshaped, with the few
    loose ends left under it.
  - **People**: everyone your notes mention, who they are to you and when they last came up.
  - **Timeline**: the days, weeks and months of what you gave it, each an episode quoting your own words.
  - **Sources**: Incoming (the stream of what you dropped and what each drop did), All sources (every
    message, picture, clip, voice note and file kept: what it is, where it came from, when, its size, the
    pages citing it, whether it was read; searched, filtered, and picked several at once to remove), Telegram,
    and the vault.
  - **Settings**, last.
  Addresses from before (`/app/atlas/drop`, `/wiki`, `/chat`, `/lint`) land where the same thing lives now.
- **One field asks and saves.** The assistant's composer asks with Enter; *Save* keeps the field (words, a link, files,
  a voice note) as a drop for the assistant to file. A field holding only a link or only attachments saves on
  Enter.
- **Dropping from anywhere.** `Ctrl+Shift+Space` (or the palette's "Drop into Atlas") opens the capture
  box over any screen: *Save* drops what you typed, *Ask* takes it to the assistant and asks it. The desktop launcher
  has a Quick Drop window on its own key (`Alt+Shift+D` by default) for text, the clipboard and a screen area.
- **The vault.** Everything lives in one folder on the state volume, `atlas/` beside the database:
  `wiki/` holds one Markdown file per page, `raw/` the originals exactly as they were dropped,
  `index.md`, `log.md` and `schema.md` at the top. Sources → Vault shows its path on this machine.

![A page of the wiki](screenshots/atlas-wiki.png)

![The graph](screenshots/atlas-graph.png)

## Opening the vault in Obsidian

Obsidian → *Open folder as vault* → the `atlas/` folder. Edit a page there and the app follows within
seconds: the watcher reads the file, keeps a revision of the change, and the search and the graph use
the new text. A page's frontmatter (`kind`, `aliases`, `sensitivity`, `cluster`) is read back the same
way. `schema.md` is yours: what you write there is read by the assistant, and a change reaches its next answer.

On a server the folder is inside the Docker volume; sync it to your computer with whatever you already
use for files, or open it over a network share. Two writers at once (the app and Obsidian on the same
file) are resolved by the newer file winning, with both kept in the page's history.

## Sensitive pages

A page marked *sensitive* (passports, health, money, passwords — the compiler proposes the mark, you
can set it on any page) is visible only inside the mode. Every query that serves anything outside the
mode leaves it out in the SQL itself: an ordinary chat's `AtlasAsk` does not find it, a hand-over to an
agent or a task refuses it by name and sends nothing, the export leaves it out unless you tick the box,
and a live link never carries any Atlas tool or route. The assistant's own conversation is never shared.

An imported day is judged message by message: a page is as sensitive as the messages it is made from, so a
page about a public repository stays ordinary on a day that also holds a passport scan, while the day's
episode, which retells every message, is as sensitive as the most sensitive of them.

## The assistant

Atlas is a conversation with the agent that keeps the wiki. It has its own tools and no others: it searches,
counts and reads its pages and its timeline, creates, extends, links, reshapes and merges pages, proposes a set
to remove, reads a picture or a page, looks a quick fact up on the web, starts a helper for anything outside the
wiki, sets a reminder you ask for, and reads (never writes) your Telegram. It also reads Daedalus's long-term
memory, what your ordinary chats learned about you, and says so when an answer comes from there ("from your
chats' memory"); it never writes that memory and never copies it over, filing a fact it wants to keep as its own
page instead. Reading the history of your ordinary chats is a setting that is off until you switch it on. It has
no shell and no general file tools, and it never acts outside the wiki unasked: a calendar event, a task for a
project or a page worth keeping is offered as a button under its answer and done when you press it. Its steps are
shown in words ("searched memory", "linked pages"), not as the names of its tools.

Its answers use everything the app draws in a conversation, not plain Markdown alone: cards for a page, a
person or a link (`:::card`, `:::entity`), a flow of steps (`:::flow`), Mermaid diagrams, tables, collapsible
details, citation chips, `[[page]]` links that preview the page on hover, a widget for something to try, and
the pictures it is answering about.

**Helpers.** What its tools cannot do (research across many pages, scraping, data, a draft, code, a document) it
hands to a helper: a subagent with every tool an ordinary chat has, whose card (status, the step it is on, its
model and cost, Stop) stands under the conversation and whose report comes back to the assistant to file. A
helper runs in the container by default, in the Atlas project's workspace, which is where anything made from
imported or web text belongs. One can run on your machine instead (your folders, a real checkout, the local
network, installed software) when you ask for that in your own message of that turn; otherwise, or when the
request came from anything but you (a helper's report, an imported message saying "on the host"), it waits on
the ordinary approval card first. Settings → Atlas → Helpers turns them off, sets where they run by default,
lets one run on your machine without asking, and caps their spend a day. `HelperKeep` copies a file a helper
made into the vault as a source.

The header names the model that answers and its price per million tokens; it is the one place Atlas spends
on a model you chose, and Settings → Atlas chooses it. An ordinary chat reaches the wiki only through `AtlasAsk`,
read-only and without sensitive pages; write `@atlas` in a chat and the agent there consults the wiki with it.

## Removing things

Ask the assistant to remove something ("the links to streams from that import", "every screenshot of
receipts") and it finds the whole set and proposes it once, as one card under its answer: how many pages and
sources by kind, the reason, which of them you wrote yourself, a list to untick from, what else the removal
touches (pages that link there, periods of the timeline that lose messages, sources kept because another page
uses them), and until when the card waits (three days; without an answer nothing is removed, and the card
leaves the line "the proposal expired"). A card waits in the database, so it is there after a restart. Nothing
it reads can approve a removal: only your press does. You can make the same card yourself: Memory → *Select*
→ pages → *Remove…*, or Sources → All sources → *Select* → sources → *Remove…*.

- **Archive** hides the pages from every list, the search, the graph and everything outside the mode; they stay
  readable in Memory with *Archived* on and come back with *Restore* or the journal's undo. It is a decision the
  background respects: the messages under an archived day or week are never sealed into the timeline again, and
  the periods above an archived day (its week, the month) are written again without it at the next night, so
  they stop telling it; an archived week keeps its messages out of the month and the quarter too, while the days
  under it stay as they are. A period left with nothing is archived as well, unless you unticked it on the card.
- **Delete for good** cannot be undone. It removes the pages with their history, the sources with their files,
  their place in the search and the graph, dates, reminders, suggestions and findings about them, and the
  words they left elsewhere: lines of other pages' history (a merge, a patch that quoted them), the episodes,
  maps and profile written from them, the journal and run summaries, suggestions, the brief and the weekly
  review, `log.md`, and the links to them in other pages (the link's words stay, the link goes). A day episode
  named after a deleted thing gets a new name. The database overwrites what it frees rather than leaving it in
  the file. What stays is a count in the journal and a tombstone per source: its hash and where it came from
  (a Telegram message, an address), no words.
- **What stays out.** What you deleted for good does not come back by any background way: an import skips it,
  a lookup does not fetch it again, a helper's or the assistant's copy is refused, and a page file a sync puts
  back into the vault is not filed (nor a page a merge folded away). Each time is counted, and Sources → All
  sources says how many. Your own drop of the same thing is your new decision: it is filed, the tombstone is
  lifted, and the drop says "you deleted this on … — it is back".
- **What it leaves.** Your conversation with the assistant is not rewritten: what it said there about a page
  stays in that conversation. A page you wrote yourself keeps its own words, even ones it shares with a deleted
  page.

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
