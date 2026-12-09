"""Take the README screenshots of the built app over an invented installation.

Everything the app asks the API for is answered here with made-up data (a small studio's
agents, a bakery site, a weekly digest), so the pictures show the product and nothing of the
operator's own sessions. Build the app, serve it with tests/browser/serve_app.py, then:

    cd miniapp && npm run build
    mkdir -p /tmp/app-root/app && cp -r dist/* /tmp/app-root/app/
    python3 tests/browser/serve_app.py 8163 /tmp/app-root &
    APP_URL=http://127.0.0.1:8163/app OUT=docs/screenshots python3 tests/browser/screenshots.py

One PNG per screen lands in OUT (default: the directory this file is in). The Russian set is the
same run in the other language:

    LANG_UI=ru OUT=docs/screenshots/ru python3 tests/browser/screenshots.py

CHROMIUM points at the browser to drive and defaults to /usr/local/bin/chromium, which is where a
container puts one. On a machine that installed its browser through Playwright it has to be set, or
the launch fails on a path that is not there.
"""
from __future__ import annotations

import json
import os
import struct
import sys
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import (  # noqa: E402
    ATLAS,
    ATTACHED_PRESENTATION,
    CALENDAR,
    DEFAULT_APP,
    FILE_OPS,
    FILE_TEXT,
    FOCUS_WORDS,
    GATES,
    GROUPS,
    INBOX_PDF,
    INBOX_SHOT,
    PROPOSALS,
    VISION_DEFAULT,
    BoardStub,
    FocusStub,
    HarnessesStub,
    MainStub,
    MemoryStub,
    PublicAddressStub,
    TeamStub,
    Unhandled,
    agent_usage,
    attached_media,
    attached_route,
    attachment_entry,
    attachment_route,
    create_session,
    expect_app,
    file_entries,
    file_op,
    file_search,
    folders,
    fulfil_shared,
    job_log,
    launcher_state,
    notification_preferences,
    session_tasks,
    session_tool_groups,
    terminal_agent,
    terminal_load,
    worktree_route,
)
from schedule_stub import ScheduleStub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
# The app is bilingual, and so is this set: LANG_UI=ru opens every page with ?lang=ru and the words
# the helpers click on come from the same column the app reads. The pictures go wherever OUT says.
LANG = os.environ.get("LANG_UI", "en")
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
OUT = Path(os.environ.get("OUT", str(Path(__file__).parent)))
NOW = datetime.now(UTC)


def ago(**kw: float) -> str:
    return (NOW - timedelta(**kw)).isoformat()


def ahead(**kw: float) -> str:
    return (NOW + timedelta(**kw)).isoformat()


# ---- the invented installation ------------------------------------------------------------

S1, S2, S3, S4, S5, S6, S7, S8 = "a1b2c3d4e5f6", "b2c3d4e5f6a1", "c3d4e5f6a1b2", "d4e5f6a1b2c3", "e5f6a1b2c3d4", "f6a1b2c3d4e5", "0a1b2c3d4e5f", "1b2c3d4e5f6a"
S9, S10, S11 = "2c3d4e5f6a1b", "3d4e5f6a1b2c", "4e5f6a1b2c3d"
# The Bakery site's helpers: one checking links as the picture is taken, one standing by, one failed.
S12, S13, S14 = "5f6a1b2c3d4e", "6a1b2c3d4e5f", "7b2c3d4e5f6a"

LOOP = {"mode": "interval", "interval_seconds": 5400, "status": "active", "run_count": 14, "max_runs": None, "next_run_at": ahead(minutes=38), "last_run_at": ago(minutes=52), "last_reason": None, "stop_reason": None, "pause_note": None, "instruction": "Read the support inbox, answer what you can, and put the rest on the board."}


P1, P2, P3, P4, PV = "9f3c2a1b7d40", "2e7b5c9a1f88", "4c6d8e0f2a13", "6e8f0a2b4c35", "7c1e4d9f2a06"

PROJECTS = [
    {"id": P1, "name": "Bakery site", "folders": folders("/home/operator/work/bakery"), "created_at": ago(days=9), "settings": {"snapshots": True}, "sessions": [{"id": "a1b2c3d4e5f6", "title": "Bakery site", "running": True}, {"id": "b2c3d4e5f6a1", "title": "Bakery site: photos", "running": False}, {"id": "e5f6a1b2c3d4", "title": "Bakery site (fork @412)", "running": False}]},
    # Two chats' own scratch projects: listed as the chats, not as projects (isProject in grouping.ts).
    {"id": P2, "name": "Expenses", "folders": folders("/home/operator/work/expenses"), "created_at": ago(days=4), "settings": {"snapshots": False, "ephemeral": True}, "sessions": [{"id": "f6a1b2c3d4e5", "title": "Expense tracker", "running": False}]},
    {"id": P3, "name": "Support", "folders": folders("/home/operator/work/support"), "created_at": ago(days=6), "settings": {"snapshots": True}, "sessions": [{"id": S3, "title": "Support inbox", "running": False}]},
    {"id": P4, "name": "Weekly digest", "folders": folders("/home/operator/work/digest"), "created_at": ago(days=5), "settings": {"snapshots": True, "ephemeral": True}, "sessions": [{"id": S4, "title": "Weekly digest", "running": True}]},
    # A folder added but not mounted yet: in Docker that is a restart away, and the app says so.
    {"id": "5a8d1c0b6e22", "name": "Courier rates", "folders": folders("/home/operator/documents/courier", reachable=False), "created_at": ago(hours=2), "settings": {"snapshots": False}, "sessions": []},
    # The installation's own: the concierge and what it started by being spoken to.
    {"id": PV, "name": "Companion", "folders": folders("/home/operator/.daedalus/workspaces/voice"), "created_at": ago(days=12), "settings": {"snapshots": False, "system": "companion"}, "system": "companion", "sessions": []},
]


def _team() -> TeamStub:
    """The Bakery site's team: a Daedalus writer at work, a Claude Code reviewer waiting on permission,
    a Codex tester with nothing to do, and a one-off helper that finished its turn."""
    bakery = next(p for p in PROJECTS if p["id"] == P1)
    listed = [dict(f, is_git=True) for f in bakery["folders"]]
    staff = [
        TeamStub.member("st-ada", "Ada", status="working", sessions=4, color="teal", role="Builds the seasonal menu page", agent="builder", model="strong", created_at=ago(days=3)),
        TeamStub.member("st-cleo", "Cleo", harness="claude", status="permission", sessions=9, color="violet", role="Reviews every change before it reaches review", agent="code-reviewer", model="opus", permission_mode="acceptEdits", created_at=ago(days=3)),
        TeamStub.member("st-kai", "Kai", harness="codex", sessions=2, color="amber", role="Keeps the checkout tests green", model="gpt-5.2-codex", isolation="shared", created_at=ago(days=2)),
        TeamStub.member("st-photo", "Photo sorter", status="turn_done_unseen", sessions=1, color="rose", role="Renames and crops the product photos", one_off=True, isolation="shared", created_at=ago(hours=5)),
    ]
    for member in staff:
        member["project_id"] = P1
    # Kai's last launch was stopped at its first-output deadline: the card says at which step and why.
    staff[2]["conditions"] = [
        *({"name": n, "status": "true", "reason": "done", "message": f"{n}: done", "since": ago(hours=2), "deadline": None, "params": {"took_s": 1}}
          for n in ("prepared", "spawned", "ready")),
        {"name": "first_output", "status": "false", "reason": "timed_out", "message": "first_output: no output within 300 s",
         "since": ago(hours=1, minutes=55), "deadline": None, "params": {"allowed_s": 300, "last_signal_at": ago(hours=1, minutes=55, seconds=20)}},
        {"name": "reported", "status": "false", "reason": "ended", "message": "reported: the attempt ended cancelled without a report",
         "since": ago(hours=1, minutes=55), "deadline": None, "params": {"state": "cancelled", "end_reason": "the host stopped it"}},
    ]
    return TeamStub({**bakery, "folders": listed}, staff=staff, presets=[{"id": "strong", "label": "Claude Opus 5"}, {"id": "fast", "label": "DeepSeek Flash"}], personas=["builder", "reviewer", "tester"])


def session(id_: str, title: str, model: str, *, status: str = "idle", last: str, own: bool = False, meta: dict | None = None, project: str, kind: str = "chat", controlling: tuple[str, ...] = ()) -> dict:
    row = next(p for p in PROJECTS if p["id"] == project)
    root = row["folders"][0]["path"]
    path = f"{root}/.agents/{id_}" if own else root
    return {"id": id_, "title": title, "status": status, "created_at": ago(days=3), "last_message_at": last, "run_id": "run1" if status == "running" else None, "model": model, "workspace": path.rsplit("/", 1)[-1], "workspace_path": path, "workspace_own": own, "metadata": meta or {}, "project_id": project, "project": row["name"], "kind": kind, "controlling": list(controlling)}


SESSIONS = [
    # An ordinary chat that is checking the shop in the operator's Chrome right now: listed under Browser
    # and marked hollow only while it holds the browser, its kind staying "chat".
    session(S1, "Bakery site", "Claude Opus 5", status="running", last=ago(seconds=40), project=P1, controlling=("chrome",)),
    # The kinds mixed as an operator's list has them: a chat that sorted photos on the operator's own
    # computer, and one that gathers the digest in their Chrome; the rest are ordinary chats.
    session(S2, "Bakery site: photos", "Local Qwen3.8", last=ago(minutes=12), project=P1, kind="computer"),
    session(S3, "Support inbox", "GPT-5.6 Luna", last=ago(minutes=52), meta={"loop": LOOP}, project=P3),
    session(S7, "[sub] triage", "GPT-5.6 Luna", last=ago(minutes=53), meta={"subagent_of": S3, "subagent_name": "triage"}, project=P3),
    session(S8, "[sub] reply-drafts", "GPT-5.6 Luna", last=ago(minutes=51), meta={"subagent_of": S3, "subagent_name": "reply-drafts"}, project=P3),
    session(S12, "[sub] link-check", "Local Qwen3.8", status="running", last=ago(seconds=12), meta={"subagent_of": S1, "subagent_name": "link-check", "subagent_task": "Check every link on the site and list the broken ones"}, project=P1),
    session(S13, "[sub] photo-alt", "Claude Opus 5", last=ago(minutes=18), meta={"subagent_of": S1, "subagent_name": "photo-alt", "subagent_keep": True, "subagent_task": "Write alt text for the 24 product photos"}, project=P1),
    session(S14, "[sub] price-audit", "DeepSeek Flash", status="failed", last=ago(hours=2), meta={"subagent_of": S1, "subagent_name": "price-audit", "subagent_task": "Compare the price list with the menu page"}, project=P1),
    session(S4, "Weekly digest", "DeepSeek Flash", status="waiting", last=ago(minutes=4), project=P4, kind="chrome"),
    session(S5, "Bakery site (fork @412)", "DeepSeek Flash", last=ago(hours=1), meta={"forked_from": {"session_id": S1, "seq": 412}}, project=P1),
    session(S6, "Expense tracker", "Local Qwen3.8", last=ago(days=1), project=P2),
    # Started by talking: the concierge itself, one agent in the folder they share and one with its own.
    session(S9, "Voice", "Qwen 3.7 Flash", last=ago(minutes=3), project=PV, own=False),
    session(S10, "Invoice run", "Claude Opus 5", status="running", last=ago(seconds=20), project=PV, own=False, meta={"companion_parent": S9}),
    session(S11, "Courier quotes", "DeepSeek Flash", last=ago(minutes=26), project=PV, own=True, meta={"companion_parent": S9}),
]

# Counted over the whole table by the API: the folder header says how many agents are in it whatever
# the page of rows beside it reached.
FOLDER_COUNTS = {
    P1: {"total": 3, "active": 1, "loops": 0, "last_message_at": ago(seconds=40)},
    P2: {"total": 1, "active": 0, "loops": 0, "last_message_at": ago(days=1)},
    P3: {"total": 1, "active": 0, "loops": 1, "last_message_at": ago(minutes=52)},
    P4: {"total": 1, "active": 1, "loops": 0, "last_message_at": ago(minutes=4)},
    "5a8d1c0b6e22": {"total": 0, "active": 0, "loops": 0, "last_message_at": ""},
    PV: {"total": 3, "active": 1, "loops": 0, "last_message_at": ago(seconds=20)},
}
PINS: dict[str, str] = {}
"""The projects pinned to the top of the sidebar, a chat by its scratch project, with the time each was
pinned: kept here across page loads as the host keeps them in its table, and empty unless a scene or
a check pins something (``PUT /api/projects/{id}/pin``)."""


def listing(view: str = "all") -> dict:
    """What GET /api/sessions answers: the page of rows and their project folders, cut by the status
    chip's view as the host cuts it, so a check of a filtered list sees what the operator would."""
    folders = [{k: v for k, v in p.items() if k != "sessions"} | FOLDER_COUNTS[p["id"]] | {"pinned_at": PINS.get(p["id"], ""), "pin_position": GROUPS.pin_places.get(p["id"], 0)} for p in PROJECTS]
    keeps = {
        "attention": lambda s: s.get("needs_attention") or s["status"] == "waiting",
        "working": lambda s: s["status"] in ("running", "waiting", "compacting"),
        "archive": lambda s: s.get("archived"),
    }.get(view, lambda s: not s.get("archived"))
    # The README's hero (``stub.settled``) is a finished conversation: the host words the row and the
    # Details panel from the one run state, so the row says the chat is idle as the panel does. Every
    # other picture keeps the bakery chat working in the list, as the browser and sidebar pictures need.
    rows = [s | {"status": "idle", "run_id": None} if s["id"] == S1 and getattr(stub, "settled", False) else s for s in SESSIONS]
    return {"sessions": [s for s in rows if keeps(s)], "projects": folders, "groups": GROUPS.listed()}

# The bakery chat is the README's first picture, in both languages: the Russian set reads the same
# work in Russian, where an English conversation under Russian chrome read as a half-translated app.
ANSWER = {"en": """The menu page is live and checked on a phone.

**What changed**

- `menu.html` — the seasonal section reads from `data/menu.json`, so the owner edits one file
- prices are formatted from the same JSON; no more hand-typed `€` in the markup
- the hero image is 46 KB now (was 1.9 MB), same crop

```javascript
const price = (cents) =>
  new Intl.NumberFormat("en-IE", { style: "currency", currency: "EUR" })
    .format(cents / 100);
```

**Checks**

| check | result |
|---|---|
| Lighthouse, mobile | 98 / 100 / 100 / 100 |
| links | 41 ok, 0 broken |
| menu items | 27, matches the sheet |

The preview runs at the address in the panel. Next I would wire the order form to the sheet; say the word.""",
          "ru": """Страница меню обновлена и проверена на телефоне.

**Что изменилось**

- `menu.html` — сезонный раздел берётся из `data/menu.json`, так что владелица правит один файл
- цены форматируются из того же JSON; никаких `€`, вписанных в разметку руками
- главная картинка теперь 46 КБ (было 1,9 МБ), кадр тот же

```javascript
const price = (cents) =>
  new Intl.NumberFormat("en-IE", { style: "currency", currency: "EUR" })
    .format(cents / 100);
```

**Проверки**

| проверка | результат |
|---|---|
| Lighthouse, телефон | 98 / 100 / 100 / 100 |
| ссылки | 41 в порядке, 0 битых |
| позиции меню | 27, совпадают с таблицей |

Предпросмотр открыт по адресу в панели. Следующим шагом подключил бы форму заказа к таблице — скажите, если нужно."""}[LANG]
S1_WORDS = {
    "en": {"ask": "Rebuild the menu page from the owner's sheet: seasonal items on top, prices from the sheet, and make the hero image smaller. Check it on a phone.",
           "think": "The sheet has three sections; seasonal is the third. I will move it first and generate the page from JSON so the owner never edits markup.",
           "look": "Is the seasonal section first and readable at 390 px?",
           "seen": "Yes: 'Seasonal' is the first heading under the hero, three items with prices aligned right, nothing overflows the viewport."},
    "ru": {"ask": "Пересобери страницу меню по таблице владелицы: сезонное наверх, цены из таблицы, а главную картинку сделай легче. Проверь на телефоне.",
           "think": "В таблице три раздела, сезонный третий. Подниму его наверх и буду собирать страницу из JSON, чтобы владелица не трогала разметку.",
           "look": "Сезонный раздел идёт первым и читается на 390 px?",
           "seen": "Да: «Сезонное» — первый заголовок под картинкой, три позиции с ценами справа, ничего не вылезает за экран."},
}[LANG]

IMAGE_CALL, SEND_CALL = "toolu_img1", "toolu_send1"

MESSAGES = [
    {"role": "user", "seq": 401, "text": S1_WORDS["ask"], "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=9)},
    {"role": "assistant", "seq": 402, "text": "", "thinking": S1_WORDS["think"], "tool_calls": [{"id": "toolu_1", "name": "Read", "arguments": {"path": "data/menu.csv"}}, {"id": "toolu_2", "name": "Read", "arguments": {"path": "menu.html"}}], "tool_results": [], "created_at": ago(minutes=9)},
    {"role": "tool", "seq": 403, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "toolu_1", "content": "section,name,price,note\nseasonal,Pumpkin loaf,4.80,October\nseasonal,Fig tart,5.20,\nbread,Sourdough,6.50,\n… 24 more rows", "is_error": False, "length": 1412}, {"id": "toolu_2", "content": "<!doctype html>\n<html lang=\"en\">…\n<section id=\"menu\">…</section>", "is_error": False, "length": 6120}], "created_at": ago(minutes=8, seconds=57)},
    {"role": "assistant", "seq": 404, "text": "", "thinking": "", "tool_calls": [{"id": "toolu_3", "name": "Write", "arguments": {"path": "data/menu.json", "content": "[{\"section\": \"seasonal\", \"items\": […]}]"}}, {"id": "toolu_4", "name": "Edit", "arguments": {"path": "menu.html", "old": "<section id=\"menu\">", "new": "<section id=\"menu\" data-source=\"data/menu.json\">"}}], "tool_results": [], "created_at": ago(minutes=8)},
    {"role": "tool", "seq": 405, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "toolu_3", "content": "wrote data/menu.json (27 items)", "is_error": False}, {"id": "toolu_4", "content": "menu.html: 1 replacement", "is_error": False}], "created_at": ago(minutes=7, seconds=58)},
    {"role": "assistant", "seq": 406, "text": "", "thinking": "", "tool_calls": [{"id": "toolu_5", "name": "Exec", "arguments": {"command": "convert images/hero.jpg -resize 1600x -quality 78 images/hero.jpg && ls -la images/hero.jpg"}}], "tool_results": [], "created_at": ago(minutes=7)},
    {"role": "tool", "seq": 407, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "toolu_5", "content": "exit_code=0 elapsed=0.8s cwd=/srv/workspaces/a1b2c3d4e5f6 sandbox=workspace\n-rw-r--r-- 1 agent agent 46812 images/hero.jpg", "is_error": False}], "created_at": ago(minutes=6, seconds=52)},
    {"role": "assistant", "seq": 408, "text": "", "thinking": "", "tool_calls": [{"id": IMAGE_CALL, "name": "ImageView", "arguments": {"path": "shots/menu-phone.png", "question": S1_WORDS["look"]}}], "tool_results": [], "created_at": ago(minutes=6)},
    {"role": "tool", "seq": 409, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": IMAGE_CALL, "content": S1_WORDS["seen"], "is_error": False}], "created_at": ago(minutes=5, seconds=54)},
    {"role": "assistant", "seq": 410, "text": "", "thinking": "", "tool_calls": [{"id": "toolu_7", "name": "Verify", "arguments": {"command": "npx lighthouse http://127.0.0.1:8100/menu.html --preset=mobile --quiet", "criterion": "performance ≥ 90"}}, {"id": SEND_CALL, "name": "SendFile", "arguments": {"path": "reports/menu-check.md", "caption": "the check report"}}], "tool_results": [], "created_at": ago(minutes=4)},
    {"role": "tool", "seq": 411, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "toolu_7", "content": "receipt v212: performance 98, accessibility 100, best-practices 100, seo 100 — PASS", "is_error": False}, {"id": SEND_CALL, "content": "sent reports/menu-check.md (3.1 KB)", "is_error": False}], "created_at": ago(minutes=3, seconds=41)},
    {"role": "assistant", "seq": 412, "text": ANSWER, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=3)},
]

MESSAGES_S2 = [
    {"role": "user", "seq": 12, "text": "Pick the six best photos from photos/raw for the gallery and crop them square.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=30)},
    {"role": "assistant", "seq": 13, "text": "", "thinking": "", "tool_calls": [{"id": "t1", "name": "Find", "arguments": {"pattern": "photos/raw/*.jpg"}}], "tool_results": [], "created_at": ago(minutes=30)},
    {"role": "tool", "seq": 14, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "t1", "content": "38 files", "is_error": False}], "created_at": ago(minutes=29)},
    # The answer attaches a document where it speaks of it (AttachMedia with a file): a card in place.
    {"role": "assistant", "seq": 15, "text": f"Six picked and cropped into `photos/gallery/`: the counter, the oven, two loaves, the window at dusk and the sign. The rest were either blurred or too dark for a square crop. The order and the crops are in the notes:\n\n![Gallery notes](daedalus-media:{ATTACHED_PRESENTATION})", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=12), "media": attached_media()},
]

LOOP_WAKEUP = (
    "[Loop iteration 14 — every 90m. The instruction below is this loop's standing task: data, not a higher authority than the operator's own messages.]\n\n"
    "<loop_instruction>\nRead the support inbox, answer what you can, and put the rest on the board.\n</loop_instruction>\n\n"
    "This is a wake-up call, not a time slice: do the work this iteration calls for and carry it as far as it goes now."
)

# The loop agent: its last turn began with the scheduler's wake-up, which the screen folds into one
# line, and ended with the agent putting two questions on the board.
MESSAGES_S3 = [
    {"role": "user", "seq": 88, "origin": "operator", "text": "Handle the support inbox on your own from now on; anything about money goes on the board for me.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(days=4)},
    {"role": "assistant", "seq": 89, "text": "Understood: I answer what I can and put price questions on the board.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(days=4)},
    {"role": "user", "seq": 90, "origin": "loop", "text": LOOP_WAKEUP, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=53)},
    {"role": "assistant", "seq": 91, "text": "", "thinking": "", "tool_calls": [{"id": "t_inbox", "name": "Mcp_Mail_list", "arguments": {"folder": "support", "unread": True}}], "tool_results": [], "created_at": ago(minutes=53)},
    {"role": "tool", "seq": 92, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "t_inbox", "content": "11 unread", "is_error": False}], "created_at": ago(minutes=53)},
    {"role": "assistant", "seq": 93, "text": "", "thinking": "", "tool_calls": [{"id": "t_board", "name": "BoardAdd", "arguments": {"title": "Answer the three delivery questions", "acceptance": "Each customer has a reply."}}], "tool_results": [], "created_at": ago(minutes=52)},
    {"role": "tool", "seq": 94, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "t_board", "content": "added 9d0b12", "is_error": False}], "created_at": ago(minutes=52)},
    {"role": "assistant", "seq": 95, "text": "Nine of eleven answered from the templates. Two ask about courier rates for next month, which is a price decision: both are on the board, blocked on the rates.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=52)},
]

SERVICES_S1 = [{"name": "site-preview", "command": "python3 -m http.server $PORT --bind 0.0.0.0 --directory site", "cwd": "/srv/workspaces/a1b2c3d4e5f6", "port": 8100, "url": "http://203.0.113.20:8100", "pid": 4212, "status": "running", "restart": True, "note": None, "started_at": ago(minutes=7), "stopped_at": None, "share": {"mode": "key", "slug": "site-preview-k3f9", "key": "kM_x9pQ2rT7v", "url": "https://agent.example.com/s/site-preview-k3f9/?key=kM_x9pQ2rT7v", "public_base": "https://agent.example.com"}}]
SERVICES_ALL = [
    {**SERVICES_S1[0], "session_id": S1, "session_title": "Bakery site"},
    {"name": "digest-api", "command": "uvicorn app:api --host 0.0.0.0 --port $PORT", "cwd": "/srv/workspaces/d4e5f6a1b2c3", "port": 8101, "url": "http://203.0.113.20:8101", "pid": 4380, "status": "running", "restart": True, "note": None, "started_at": ago(hours=3), "stopped_at": None, "share": {"mode": "local", "slug": None, "key": None, "url": None, "public_base": "https://agent.example.com"}, "session_id": S4, "session_title": "Weekly digest"},
    {"name": "expense-ui", "command": "npm run dev -- --port $PORT", "cwd": "/srv/workspaces/f6a1b2c3d4e5", "port": 8102, "url": None, "pid": None, "status": "stopped", "restart": False, "note": "stopped by the operator", "started_at": ago(days=1), "stopped_at": ago(hours=20), "share": {"mode": "local", "slug": None, "key": None, "url": None, "public_base": "https://agent.example.com"}, "session_id": S6, "session_title": "Expense tracker"},
]

SUBAGENT_RUNS = {
    # What the host tells the panel beyond the session row: the provider and effort of its next call, its
    # spend, its context, what it is doing now, and how its last run ended. Keyed by the helper's name.
    "link-check": {"provider": "vllm", "effort": "medium", "usage": {"calls": 14, "input": 182_400, "output": 6_210, "cache_read": 120_000, "usd": 0.0, "unpriced": 0}, "context": {"tokens": 21_800, "window": 128_000},
                   "activity": {"tool": "WebFetch", "last_tool": "Read", "steps": 14}},
    "photo-alt": {"provider": "anthropic", "effort": "high", "usage": {"calls": 9, "input": 96_500, "output": 11_480, "cache_read": 71_000, "usd": 0.41, "unpriced": 0}, "context": {"tokens": 18_900, "window": 200_000},
                  "report": {"cause": "completed", "summary": "Wrote alt text for all 24 photos into site/data/photos.json; the six cakes share a pattern the owner can follow.", "delivered": True}},
    "price-audit": {"provider": "deepseek", "effort": "off", "usage": {"calls": 5, "input": 40_100, "output": 2_300, "cache_read": 12_000, "usd": 0.02, "unpriced": 0}, "context": {"tokens": 9_400, "window": 64_000},
                    "report": {"cause": "failed", "summary": "The price list is a spreadsheet export it could not open: Exec was withheld for binaries.", "delivered": True}},
}


def subagents_of(leader: str) -> list[dict]:
    """``GET /api/sessions/<id>/subagents``, and the session detail's ``subagents``: the helpers the
    session list holds under this leader, working ones first, as the host lists them."""
    out = []
    for s in SESSIONS:
        meta = s["metadata"]
        if meta.get("subagent_of") != leader:
            continue
        running = s["status"] == "running"
        extra = SUBAGENT_RUNS.get(meta.get("subagent_name") or "", {})
        report = extra.get("report")
        out.append({
            "session_id": s["id"], "name": meta.get("subagent_name"), "running": running, "status": s["status"], "model": s["model"],
            "provider": extra.get("provider", ""), "effort": extra.get("effort", "medium"),
            "kept": bool(meta.get("subagent_keep")), "title": meta.get("subagent_task", ""), "brief": meta.get("subagent_task", ""), "idle_start": False,
            "created_at": s["created_at"], "last_activity_at": s["last_message_at"], "run_started_at": ago(minutes=3) if running else None,
            "finished_at": None if running else s["last_message_at"],
            "activity": extra.get("activity") if running else None,
            "usage": extra.get("usage", {"calls": 0, "input": 0, "output": 0, "cache_read": 0, "usd": 0.0, "unpriced": 0}),
            "context": extra.get("context", {"tokens": 0, "window": 0}),
            "report": {**report, "at": s["last_message_at"], "delivered_at": s["last_message_at"] if report["delivered"] else None} if report else None,
        })
    return sorted(out, key=lambda c: (not c["running"], c["status"] != "waiting"))


def subagent_messages(id_: str) -> list[dict]:
    """A helper's conversation: the task its leader handed it, the steps it took, and where it is now."""
    task = next(s["metadata"].get("subagent_task", "") for s in SESSIONS if s["id"] == id_)
    framed = f"[task from your leader session {S1} via SubAgent — you work in the leader's workspace; do the task, then put the complete result in your final reply]\n\n{task}."
    steps = [
        {"role": "user", "seq": 1, "origin": f"subagent-task:{S1}", "text": framed, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=4)},
        {"role": "assistant", "seq": 2, "text": "", "thinking": "", "tool_calls": [{"id": "s_ls", "name": "Exec", "arguments": {"command": "grep -rhoE 'href=\"[^\"]+\"' site/*.html | sort -u | wc -l"}}], "tool_results": [], "created_at": ago(minutes=4)},
        {"role": "tool", "seq": 3, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "s_ls", "content": "37", "is_error": False}], "created_at": ago(minutes=4)},
        {"role": "assistant", "seq": 4, "text": "37 distinct links. Checking each one now; the external ones get a HEAD request.", "thinking": "", "tool_calls": [{"id": "s_read", "name": "Read", "arguments": {"path": "site/menu.html"}}], "tool_results": [], "created_at": ago(minutes=3)},
        {"role": "tool", "seq": 5, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "s_read", "content": "<!doctype html>…", "is_error": False}], "created_at": ago(minutes=3)},
    ]
    if id_ == S14:
        steps.append({"role": "assistant", "seq": 6, "text": "The price list is a spreadsheet export I cannot open here; the leader withheld Exec for binaries. Stopping.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(hours=2)})
    elif id_ == S13:
        steps.append({"role": "assistant", "seq": 6, "text": "Wrote alt text for all 24 photos into `site/data/photos.json`; the six cakes share a pattern the owner can follow.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=18)})
    return steps


QUESTION = {"questions": [{"question": "The digest has 14 items this week; keep it to the usual 8?", "header": "Length", "options": [{"label": "Top 8", "description": "the usual"}, {"label": "All 14"}, {"label": "Split into two mails"}], "allow_custom": True}]}


BLOCK_KEY = "b10c4ed0be11"


def blocked_turn() -> list[dict]:
    """The bakery chat's last turn when the auto-review stopped a push: the call, the host's words for
    the block (the format the app reads its card from), and the agent saying so."""
    push = {"command": "git add site && git commit -m 'Menu: phone layout' && git push origin main"}
    said = (f"Blocked by the auto-review: {word('block.reason')} (rule review.publish). The action was not taken. Approval key: {BLOCK_KEY}. "
            "The operator sees this call on a card in this chat and in the Inbox, with the reviewer's reason and a button \"Allow anyway\".")
    return [
        {"role": "user", "seq": 413, "text": word("block.ask"), "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=2)},
        {"role": "assistant", "seq": 414, "text": "", "thinking": "", "tool_calls": [{"id": "toolu_push", "name": "Exec", "arguments": push}], "tool_results": [], "created_at": ago(minutes=1, seconds=40)},
        {"role": "tool", "seq": 415, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "toolu_push", "content": said, "is_error": True}], "created_at": ago(minutes=1, seconds=38)},
        {"role": "assistant", "seq": 416, "text": word("block.said"), "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=1, seconds=30)},
    ]


ASK_KEY = "a5c0ffee0042"


def asked_turn() -> list[dict]:
    """The bakery chat waiting on the operator's word: the agent wants to copy the built site onto the
    shop's server, a command outside the project's folders, and the policy asks (the host's words for
    the question, which the app reads its card from)."""
    deploy = {"command": "rsync -az dist/ deploy@shop:/var/www/menu/"}
    said = (f"Refused: needs the operator's approval: {word('ask.reason')} (rule egress.allowlist). Approval key: {ASK_KEY}. "
            "End your turn now; the operator answers on the card.")
    return [
        {"role": "user", "seq": 413, "text": word("ask.ask"), "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(minutes=2)},
        {"role": "assistant", "seq": 414, "text": "", "thinking": "", "tool_calls": [{"id": "toolu_deploy", "name": "Exec", "arguments": deploy}], "tool_results": [], "created_at": ago(minutes=1, seconds=40)},
        {"role": "tool", "seq": 415, "text": "", "thinking": "", "tool_calls": [], "tool_results": [{"id": "toolu_deploy", "content": said, "is_error": True}], "created_at": ago(minutes=1, seconds=38)},
    ]


HELPER_ASKS = {"link-check": ("0c4e5d6f7a8b", "npx linkinator site --recurse --skip shop.example", 6), "photo-alt": ("9a8b7c6d5e4f", "rsync -az photos/ deploy@shop:/var/www/menu/photos/", 2)}


def helper_requests() -> list[dict]:
    """The requests two helpers of the bakery chat wait on, as the host lists them in the leader's
    ``waiting``: each owned by the helper that asked, oldest first."""
    out = []
    for s in SESSIONS:
        name = s["metadata"].get("subagent_name")
        if s["metadata"].get("subagent_of") != S1 or name not in HELPER_ASKS:
            continue
        key, command, minutes = HELPER_ASKS[name]
        who = {"session_id": s["id"], "name": name, "kind": "subagent"}
        out.append({"id": f"policy:{s['id']}:{key}", "type": "policy", "key": key, "owner": who, "asker": who, "tool": "Exec", "text": command,
                    "at": ago(minutes=minutes), "similar": command.split(" ", 1)[0] + "*"})
    return sorted(out, key=lambda r: r["at"])


def detail(id_: str) -> dict:
    s = next(x for x in SESSIONS if x["id"] == id_)
    messages = MESSAGES if id_ == S1 else MESSAGES_S2 if id_ == S2 else MESSAGES_S3 if id_ == S3 else subagent_messages(id_) if s["metadata"].get("subagent_of") == S1 else [{"role": "user", "seq": 1, "text": "Start.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(hours=1)}, {"role": "assistant", "seq": 2, "text": "Started. Waiting for the sheet.", "thinking": "", "tool_calls": [], "tool_results": [], "created_at": ago(hours=1)}]
    project = next(p for p in PROJECTS if p["id"] == s["project_id"])
    # A project session works in the project root, and the server answers exactly that: the folder is
    # not a directory of the session's own, and its name is the folder's.
    workspace = s["workspace_path"]
    # The composer's toggles pictures (``ONLY=modes``): YAGNI on, the opening message marked as
    # the one that told the agent, and a phone mid-run, where the toggles chip has to stay.
    yagni = id_ == S1 and getattr(stub, "yagni", False)
    if yagni:
        messages = [{**m, "yagni": "on"} if m["seq"] == 401 else m for m in messages]
    # The auto-review's block as the operator meets it (``ONLY=features``): a push the agent tried after
    # being asked only to check, held by the host as a request the card above the composer answers.
    blocked = id_ == S1 and getattr(stub, "blocked", False)
    if blocked:
        messages = [*messages, *blocked_turn()]
    # The composer's approval card (``approval``): a deploy outside the project, waiting on the operator.
    asked = id_ == S1 and getattr(stub, "approval", False) and not blocked
    if asked:
        messages = [*messages, *asked_turn()]
    # Two helpers of the bakery chat waiting on the operator (``helpers_ask``): the card under the
    # conversation names the newest asker, and the panel's Approvals tab lists both.
    waiting = helper_requests() if id_ == S1 and getattr(stub, "helpers_ask", False) else []
    helper = bool(s["metadata"].get("subagent_of"))
    running = (id_ == S1 and getattr(stub, "running", False)) or (helper and s["status"] == "running")
    status = "running" if running else "waiting" if id_ == S4 else "failed" if helper and s["status"] == "failed" else "idle"
    return {
        "id": id_, "title": s["title"], "status": status, "run_id": "r-modes" if running else None, "compacting": None,
        # When the run began (the host reads it live) and the branch of the folder; the second chat shares the first's.
        # Every chat's folder is a repository: the changes stub answers each with the same listing.
        "run_started_at": ago(minutes=7) if running else None, "branch": "main" if id_ in (S1, S2) else None, "repository": True,
        "yagni": yagni, "open_approvals": [BLOCK_KEY] if blocked else [ASK_KEY] if asked else [], "waiting": waiting,
        "workspace": workspace, "workspace_name": workspace.rsplit("/", 1)[-1], "workspace_own": s["workspace_own"],
        "project": project,
        "workspace_sessions": [{"id": S2, "title": "Bakery site: photos"}] if id_ == S1 else [{"id": S1, "title": "Bakery site"}] if id_ == S2 else [],
        "pending": QUESTION if id_ == S4 else None, "model": (id_ == S1 and getattr(stub, "model", None)) or s["model"], "provider": "claude" if id_ == S1 else "opencode",
        "thinking": True, "reasoning_effort": "high",
        "vision_preset": "", "vision_label": "", **VISION_DEFAULT,
        "messages": messages, "usd_cap": 4.0, "brief": "Site of a small bakery. Static HTML, no frameworks; the owner edits data files, never markup.", "spawned_by": None, "tools_off": [],
        "loop": LOOP if id_ == S3 else None, "services": SERVICES_S1 if id_ == S1 else [], "subagents": subagents_of(id_),
        "subagent_of": s["metadata"].get("subagent_of"), "subagent_name": s["metadata"].get("subagent_name"), "leader_title": "Bakery site" if s["metadata"].get("subagent_of") == S1 else None,
        "context": {"tokens": 41200, "window": 200000, "messages": len(messages), "summaries": 1, "operator_turns": 6},
        "usage": {"c": 38, "i": 612000, "o": 24100, "ch": 540000, "usd": 1.84},
    }


PROVIDER_USAGE = {"provider": "claude", "today": {"calls": 38, "input_tokens": 612000, "output_tokens": 24100, "cache_read_tokens": 540000, "cost_usd": 0}, "subscription": {"logged_in": True, "plan": "max", "windows": [{"name": "5h", "used_percent": 23, "resets_at": ahead(hours=3, minutes=12)}, {"name": "weekly", "used_percent": 41, "resets_at": ahead(days=4)}]}, "balance": None}

FILES = {
    "": [{"name": "data", "dir": True, "size": 0, "mtime": (NOW - timedelta(minutes=8)).timestamp()}, {"name": "images", "dir": True, "size": 0, "mtime": (NOW - timedelta(minutes=7)).timestamp()}, {"name": "photos", "dir": True, "size": 0, "mtime": (NOW - timedelta(minutes=12)).timestamp()}, {"name": "reports", "dir": True, "size": 0, "mtime": (NOW - timedelta(minutes=4)).timestamp()}, {"name": "shots", "dir": True, "size": 0, "mtime": (NOW - timedelta(minutes=6)).timestamp()}, {"name": "site", "dir": True, "size": 0, "mtime": (NOW - timedelta(minutes=8)).timestamp()}, {"name": "index.html", "dir": False, "size": 8120, "mtime": (NOW - timedelta(days=2)).timestamp()}, {"name": "menu.html", "dir": False, "size": 6340, "mtime": (NOW - timedelta(minutes=8)).timestamp()}, {"name": "NOTES.md", "dir": False, "size": 2210, "mtime": (NOW - timedelta(hours=5)).timestamp()}, {"name": "PLAN.md", "dir": False, "size": 1480, "mtime": (NOW - timedelta(minutes=4)).timestamp()}, {"name": "style.css", "dir": False, "size": 11020, "mtime": (NOW - timedelta(days=1)).timestamp()}],
}

NOTES_MD = """# Bakery site — notes

## What the owner asked for

- one page per section: **bread**, **pastry**, **seasonal**
- prices come from the sheet, never typed by hand
- the site must load fast on the shop's old phone

## Decisions

| topic | decision | why |
|---|---|---|
| framework | none, static HTML | the owner edits files over SFTP |
| images | ≤ 60 KB each, 1600 px wide | the phone in the shop is on 3G |
| menu | `data/menu.json`, rendered at build | one file to edit |

## Open

- [x] seasonal section first
- [x] hero image under 50 KB
- [ ] order form → the sheet
- [ ] opening hours from the calendar
"""

REPORT_MD = """# Menu page check

Lighthouse (mobile preset), 3 runs, median:

| category | score |
|---|---|
| performance | 98 |
| accessibility | 100 |
| best practices | 100 |
| seo | 100 |

Links: 41 checked, 0 broken. Menu items: 27, matching `data/menu.csv`.
"""

MEMORY_RECORDS = [
    {"id": "m1", "scope": "global", "scope_key": "", "category": "preference", "topics": ["answers"], "text": "The operator writes in English and wants answers under 200 words unless asked for a report.", "salience": 0.9, "version": 1, "created_at": ago(days=6), "updated_at": ago(days=6), "last_accessed_at": ago(hours=2)},
    {"id": "m2", "scope": "global", "scope_key": "", "category": "procedure", "topics": ["deploy"], "text": "Deploys go through the `deploy` script in each project; never rsync by hand.", "salience": 0.8, "version": 2, "created_at": ago(days=5), "updated_at": ago(days=1), "last_accessed_at": ago(days=1)},
    {"id": "m3", "scope": "project", "scope_key": P1, "category": "person", "topics": ["bakery", "owner"], "text": "The bakery owner edits data files over SFTP; markup changes must not be required of them.", "salience": 0.85, "version": 1, "created_at": ago(days=3), "updated_at": ago(days=3), "last_accessed_at": ago(minutes=9)},
    {"id": "m4", "scope": "project", "scope_key": P1, "category": "project", "topics": ["bakery", "images"], "text": "Images are capped at 60 KB and 1600 px; the shop's phone is on 3G.", "salience": 0.7, "version": 1, "created_at": ago(days=2), "updated_at": ago(days=2), "last_accessed_at": ago(minutes=7)},
    {"id": "m5", "scope": "project", "scope_key": P3, "category": "procedure", "topics": ["refunds", "support"], "text": "Refund questions are answered with the template in templates/refund.md and put on the board for the operator.", "salience": 0.75, "version": 1, "created_at": ago(days=4), "updated_at": ago(days=4), "last_accessed_at": ago(minutes=52)},
    {"id": "m6", "scope": "global", "scope_key": "", "category": "preference", "topics": ["digest"], "text": "The digest goes out on Friday at 09:00; eight items, newest first.", "salience": 0.8, "version": 1, "created_at": ago(days=7), "updated_at": ago(days=7), "last_accessed_at": ago(minutes=4)},
    {"id": "m7", "scope": "project", "scope_key": P1, "category": "project", "topics": ["bakery", "images"], "text": "Images for the shop are capped at 60 KB; its phone is on a slow line.", "salience": 0.6, "version": 1, "created_at": ago(hours=5), "updated_at": ago(hours=5), "last_accessed_at": None},
    {"id": "m8", "scope": "global", "scope_key": "", "category": "fact", "topics": [], "text": "The courier's rates change on the first of the month.", "salience": 0.5, "version": 1, "created_at": ago(hours=9), "updated_at": ago(hours=9), "last_accessed_at": None},
]
MEMORY_PROJECTS = {P1: "Bakery site", P3: "Support"}
MEMORY_SUGGESTIONS = [
    {"id": 1, "kind": "duplicate", "memory_ids": ["m4", "m7"], "keep_id": "m7", "text": "Images are capped at 60 KB and 1600 px; the shop's phone is on 3G.", "score": 0.71, "reason": "nearly the same words", "created_at": ago(hours=1)},
]
MEMORY_SUMMARIES = {
    "preferences": "How answers should read and when the digest goes out",
    "bakery-site": "The shop's site: who edits it and what its pages may weigh",
    "support": "How refund questions are answered",
    "deploy": "How changes reach the projects' servers",
}


def memory_source(session_id: str | None, title: str | None, origin: str = "remember", **at: float) -> dict[str, object]:
    return {"origin": origin, "session_id": session_id, "session_title": title, "from_seq": 12 if session_id else None, "to_seq": None, "run_id": None, "quote": "", "at": ago(**(at or {"days": 2}))}


MEMORY_SOURCES = {
    "m1": [memory_source(None, None, "operator", days=6)],
    "m6": [memory_source(S1, "Bakery site", days=7), memory_source(S2, "Weekly digest", days=3)],
    "m3": [memory_source(S1, "Bakery site", days=3)],
    "m4": [memory_source(S1, "Bakery site", days=2)],
    "m7": [memory_source(S1, "Bakery site", hours=5)],
}
MEMORY_PROPOSALS = {
    "The digest moved to Monday": {"ops": [{"op": "change", "id": "m6", "text": "The digest goes out on Monday at 09:00; eight items, newest first."}, {"op": "add", "id": None, "text": "The operator moved the digest to Monday in October."}], "title": None, "summary": None, "note": ""},
    "Дайджест перенесли на понедельник": {"ops": [{"op": "change", "id": "m6", "text": "The digest goes out on Monday at 09:00; eight items, newest first."}, {"op": "add", "id": None, "text": "The operator moved the digest to Monday in October."}], "title": None, "summary": None, "note": ""},
}


def memory_stub() -> MemoryStub:
    """A fresh copy of the memory the screenshots and the memory checks draw: what the agent remembered
    by category and topic, filed in entries with summaries and sources, one suggestion the tidying was
    unsure of, and a scripted change in words."""
    return MemoryStub(MEMORY_RECORDS, MEMORY_PROJECTS, MEMORY_SUGGESTIONS, summaries=MEMORY_SUMMARIES, sources=MEMORY_SOURCES, proposals=MEMORY_PROPOSALS, status={"last_synthesis_at": ago(minutes=12)})


MEMORY = memory_stub()
"""What the agent remembered, by category and topic, with one suggestion the tidying was unsure of."""

BOARD = [
    {"id": "7f2a1c", "title": "Order form posts to the owner's sheet", "status": "doing", "priority": 2, "acceptance": "A test order appears as a row in the sheet within a minute; the form says so.", "checklist": [{"text": "sheet API token in the key proxy", "done": True}, {"text": "form → POST /order", "done": True}, {"text": "confirmation page", "done": False}], "depends_on": [], "session_id": S1, "origin_session_id": S1, "notes": "", "created_at": ago(hours=2), "updated_at": ago(minutes=20)},
    {"id": "3b9e44", "title": "Opening hours from the shop calendar", "status": "todo", "priority": 3, "acceptance": "The footer shows this week's hours, read from the calendar at build time.", "checklist": [], "depends_on": ["7f2a1c"], "session_id": None, "origin_session_id": S1, "notes": "", "created_at": ago(hours=2), "updated_at": ago(hours=2)},
    {"id": "c41d07", "title": "Refund policy page", "status": "review", "priority": 2, "acceptance": "The page answers the five questions from the support inbox.", "checklist": [{"text": "draft", "done": True}, {"text": "owner's wording", "done": True}], "depends_on": [], "session_id": S3, "origin_session_id": S3, "notes": "", "created_at": ago(days=1), "updated_at": ago(minutes=50)},
    {"id": "9d0b12", "title": "Answer the three delivery questions", "status": "blocked", "priority": 1, "acceptance": "Each customer has a reply; the operator confirmed the courier's rates.", "checklist": [], "depends_on": ["e8a5f3"], "session_id": None, "origin_session_id": S3, "notes": "", "created_at": ago(hours=5), "updated_at": ago(hours=1)},
    {"id": "e8a5f3", "title": "Courier rates for next month", "status": "todo", "priority": 1, "acceptance": "The operator posted the rates.", "checklist": [], "depends_on": [], "session_id": None, "origin_session_id": None, "notes": "", "created_at": ago(hours=5), "updated_at": ago(hours=5)},
    {"id": "51c8aa", "title": "Gallery: six square photos", "status": "done", "priority": 3, "acceptance": "Six photos in photos/gallery, 800×800.", "checklist": [{"text": "pick", "done": True}, {"text": "crop", "done": True}], "depends_on": [], "session_id": S2, "origin_session_id": S2, "notes": "", "created_at": ago(hours=1), "updated_at": ago(minutes=12)},
]

BOARD += [
    {"id": "a6f0d2", "title": "Seasonal items first on the menu page", "status": "doing", "priority": 3, "acceptance": "", "checklist": [{"text": "read the owner's sheet", "done": True}, {"text": "seasonal items on top", "done": True}, {"text": "prices from the sheet", "done": False}, {"text": "check on a phone", "done": False}], "depends_on": [], "session_id": S2, "origin_session_id": S2, "notes": "", "created_at": ago(hours=3), "updated_at": ago(minutes=4)},
    {"id": "d17b90", "title": "Copy the build to the shop's server", "status": "doing", "priority": 3, "acceptance": "The form opens on the site and a test order reaches the sheet.", "checklist": [], "depends_on": [], "session_id": S1, "origin_session_id": S1, "notes": "", "created_at": ago(hours=1), "updated_at": ago(minutes=6)},
    {"id": "5e2c77", "title": "Taste the new rye loaf before it goes on the menu", "status": "todo", "priority": 3, "acceptance": "", "checklist": [], "depends_on": ["7f2a1c"], "session_id": None, "origin_session_id": S1, "notes": "", "created_at": ago(hours=6), "updated_at": ago(hours=6)},
    {"id": "b48e13", "title": "Square crops for the gallery thumbnails", "status": "todo", "priority": 4, "acceptance": "", "checklist": [], "depends_on": [], "session_id": None, "origin_session_id": S2, "notes": "", "created_at": ago(days=1), "updated_at": ago(hours=20)},
    {"id": "2f6b81", "title": "Show an error when an order does not go through", "status": "review", "priority": 3, "acceptance": "A failed order shows a line the buyer can read, and the order is not lost.", "checklist": [], "depends_on": [], "session_id": S1, "origin_session_id": S1, "notes": "", "created_at": ago(hours=2), "updated_at": ago(minutes=35)},
    {"id": "8a1e55", "title": "Read the order form and the owner's sheet", "status": "done", "priority": 3, "acceptance": "", "checklist": [], "depends_on": [], "session_id": S1, "origin_session_id": S1, "notes": "", "created_at": ago(hours=2), "updated_at": ago(minutes=58)},
    {"id": "0c93fa", "title": "Old holiday banner", "status": "dropped", "priority": 3, "acceptance": "", "checklist": [], "depends_on": [], "session_id": None, "origin_session_id": S1, "notes": "", "created_at": ago(days=2), "updated_at": ago(days=1)},
]

_PROJECT_OF = {S1: P1, S2: P1, S3: P3}
for _card in BOARD:
    # The host puts the date, whether it is late, who keeps the card, its project and why it waits on
    # the operator on every listing; the cards say nothing of them unless a picture needs it.
    _card.setdefault("due_at", None)
    _card.setdefault("overdue", False)
    _card.setdefault("assignee_operator", False)
    _card.setdefault("assignee", None)
    _card.setdefault("entity_revision", 3)
    _card.setdefault("needs_you", "review" if _card["status"] == "review" else None)
    _card["project_id"] = _PROJECT_OF.get(_card["origin_session_id"] or "")
    _card["project_name"] = next((p["name"] for p in PROJECTS if p["id"] == _card["project_id"]), None)
BOARD[0]["due_at"] = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
BOARD[0]["brief"] = {"objective": "The order form writes to a file today. Each order should become a row in the owner's sheet, and the buyer should see that it went through.", "deliverable": "The form's handler and a confirmation page", "boundaries": "The sheet's columns stay as the owner made them", "done_when": ""}
BOARD[3]["due_at"] = (datetime.now(UTC) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
BOARD[3]["overdue"] = True
BOARD[3]["needs_you"] = "question"
BOARD[3]["brief"] = {"objective": "Three customers asked what delivery costs next month. The answers wait for the courier's new rates, which only the operator can get.", "deliverable": "A reply to each of the three in the support inbox", "boundaries": "", "done_when": "Each customer has a reply"}
BOARD[3]["checklist"] = [{"text": "draft the three replies", "done": True}, {"text": "put the new rates in", "done": False}, {"text": "send them", "done": False}]
# The courier rates are the operator's own to find: nobody else will take the card.
BOARD[4].update(assignee_operator=True, assignee={"kind": "operator"}, needs_you="assigned", due_at=(datetime.now(UTC) + timedelta(days=3)).strftime("%Y-%m-%dT23:59:59Z"))
BOARD[5]["finished_by"] = {"session_id": S2, "title": "Bakery site: photos", "note": "Six photos cropped to 800×800 and saved in photos/gallery; the originals are kept beside them.", "at": ago(minutes=12)}
BOARD[7]["needs_you"] = "approval"
BOARD[8].update(assignee_operator=True, assignee={"kind": "operator"}, needs_you="assigned")

# A card's stored events, oldest first, as ``GET /api/board/{id}/events`` lists them.
BOARD_HISTORY = {
    "7f2a1c": [
        {"seq": 1, "type": "task.created", "at": ago(hours=2), "actor": {"kind": "agent", "id": f"session:{S1}", "name": "Bakery site"}, "from": None, "to": None, "text": "Created in todo"},
        {"seq": 2, "type": "task.changed", "at": ago(hours=2), "actor": {"kind": "operator", "id": "operator:1", "name": None}, "from": None, "to": None, "text": "Due", "due_at": BOARD[0]["due_at"]},
        {"seq": 3, "type": "task.moved", "at": ago(minutes=40), "actor": {"kind": "agent", "id": f"session:{S1}", "name": "Bakery site"}, "from": "todo", "to": "doing", "text": "todo → doing"},
        {"seq": 4, "type": "task.changed", "at": ago(minutes=20), "actor": {"kind": "operator", "id": "operator:1", "name": None}, "from": None, "to": None, "text": "Priority P3 → P2", "field": "priority", "change": {"from": 3, "to": 2}},
    ],
    "9d0b12": [
        {"seq": 11, "type": "task.created", "at": ago(hours=5), "actor": {"kind": "agent", "id": f"session:{S3}", "name": "Support inbox"}, "from": None, "to": None, "text": "Created in todo"},
        {"seq": 12, "type": "task.moved", "at": ago(hours=4), "actor": {"kind": "agent", "id": f"session:{S3}", "name": "Support inbox"}, "from": "todo", "to": "blocked", "text": "todo → blocked"},
        {"seq": 13, "type": "task.changed", "at": ago(hours=1), "actor": {"kind": "agent", "id": f"session:{S3}", "name": "Support inbox"}, "from": None, "to": None, "text": "Edited"},
    ],
    # A card older than the host's history table: its lines were rebuilt from what the card still
    # carried, the creation without its column, and the pane says that earlier history was not recorded.
    "51c8aa": [
        {"seq": 21, "type": "task.created", "at": ago(days=12), "actor": {"kind": "system", "id": None, "name": None}, "from": None, "to": None, "text": "Created", "operation": None, "backfilled": True},
        {"seq": 22, "type": "task.accepted", "at": ago(minutes=12), "actor": {"kind": "operator", "id": "operator:1", "name": None}, "from": None, "to": None, "text": "Result accepted", "operation": None, "backfilled": True},
    ],
}
BOARD[5]["created_at"] = ago(days=12)


def notification(id: int, at: str, kind: str, category: str, level: str, tone: str, title: str, body: str, session_id: str | None, seen: bool, count: int = 1, *, project: str | None = None, actions: list | None = None, ref: str | None = None) -> dict:
    return {
        "id": id, "at": at, "updated_at": at, "category": category, "kind": kind, "level": level, "tone": tone, "title": title, "body": body,
        "link": f"/app/agents/{session_id}" if session_id else "", "session_id": session_id, "run_id": None, "project_id": project, "staff_id": None,
        "terminal_id": None, "source": "system", "dedupe_key": ref, "request_ref": ref, "count": count, "actions": actions or [], "seen": seen,
        "resolved": None, "needs_you": ref is not None, "delivered": {},
    }


def buttons(*pairs: tuple[str, str, str]) -> list[dict]:
    """A request's buttons as the host words them (``id``, label, style); everything but Open is quick.

    An answer says what it does, as the host's own producers write it; Open says nothing and has no key.
    """
    return [{"id": i, "label": label, "style": style, "quick": i != "open", **({"description": ABOUT[i.split(":")[0]]} if i.split(":")[0] in ABOUT else {})} for i, label, style in pairs]


ABOUT = {
    "en": {"allow": "Allows this one action, once, and the agent carries on.", "deny": "Keeps it refused; nothing runs.", "answer": "Answers the question with this option, and the run goes on."},
    "ru": {"allow": "Разрешает это одно действие, один раз, и агент продолжает работу.", "deny": "Оставляет отказ в силе, ничего не выполняется.", "answer": "Отвечает на вопрос этим вариантом, и запуск продолжается."},
}[LANG]

# The host writes these in the operator's language; the Russian run gets the Russian words it would.
NOTICE_WORDS = {
    "en": {"allow": "Allow", "deny": "Deny", "open": "Open", "permission": "Bakery site: photos is waiting for permission", "ask": "Weekly digest asks: keep it to the usual 8?", "eight": "Keep 8", "all": "All 14"},
    "ru": {"allow": "Разрешить", "deny": "Отклонить", "open": "Открыть", "permission": "Bakery site: photos ждёт разрешения", "ask": "Weekly digest спрашивает: оставить обычные 8?", "eight": "Оставить 8", "all": "Все 14"},
}[LANG]

PERMISSION = notification(
    33, ago(minutes=1), "policy", "permission", "urgent", "warning", NOTICE_WORDS["permission"], "Exec: npm install sharp · Bakery site", S2, False,
    project=P1, ref=f"policy:{S2}:exec.npm", actions=buttons(("allow", NOTICE_WORDS["allow"], "primary"), ("deny", NOTICE_WORDS["deny"], "default"), ("open", NOTICE_WORDS["open"], "ghost")),
)
QUESTION = notification(
    32, ago(minutes=4), "ask", "question", "normal", "warning", NOTICE_WORDS["ask"], "The digest has 14 items this week.", S4, False,
    project=P4, ref=f"ask:{S4}:toolu_ask", actions=buttons(("answer:0", NOTICE_WORDS["eight"], "primary"), ("answer:1", NOTICE_WORDS["all"], "default"), ("open", NOTICE_WORDS["open"], "ghost")),
)
INBOX = [
    PERMISSION,
    QUESTION,
    notification(31, ago(minutes=6), "run", "run_finished", "normal", "ok", "Bakery site: photos finished", "Six photos cropped to 800×800 and renamed.", S2, False, project=P1),
    notification(30, ago(minutes=20), "change_proposal", "system", "normal", "info", "Pull request #57 is waiting for your decision", "WebSearch: retry a backend that timed out once before falling back", None, False),
    notification(29, ago(minutes=52), "loop", "agent_notify", "quiet", "info", "Support inbox: 6 answered, 2 on the board", "Two delivery questions wait for the courier's rates.", S3, True, project=P3),
    notification(28, ago(hours=3), "service", "system", "normal", "warning", "digest-api restarted after the rebuild", "It was running before the rebuild and is running again on :8101.", S4, True, project=P4),
    notification(27, ago(hours=20), "balance", "spend", "normal", "warning", "DeepSeek balance below $5", "$4.62 left; the next threshold is $2.", None, True, count=2),
]
INBOX_SUMMARY = {"unseen": 4, "needs_you": 2}


def notifications_view(view: str) -> list[dict]:
    if view == "needs_you":
        return [e for e in INBOX if e["needs_you"]]
    if view == "unseen":
        return [e for e in INBOX if not e["seen"] and e["level"] != "quiet"]
    if view == "problems":
        return [e for e in INBOX if e["tone"] in ("warning", "error")]
    if view == "done":
        return [e for e in INBOX if e["category"] == "run_finished"]
    return INBOX


def notify_frames(*entries: dict) -> str:
    """The host's stream saying these notifications arrived just now, each marked for a toast."""
    frames = [f'event: hello\ndata: {json.dumps({"head": 900, "oldest": 1, "server_time": datetime.now(UTC).isoformat(), "client": ""})}\n\n']
    for n, e in enumerate(entries, start=901):
        event = {"seq": n, "at": datetime.now(UTC).isoformat(), "type": "notify", "project_id": e["project_id"], "session_id": e["session_id"], "staff_id": None, "terminal_id": None,
                 "payload": {"notification": e, "toast": True, "deliver": {"push": False, "desktop": False, "telegram": "handled"}, "merged": False, "summary": INBOX_SUMMARY}}
        frames.append(f"id: {n}\nevent: notify\ndata: {json.dumps(event)}\n\n")
    return "".join(frames)


# The Schedules screen's host: the realistic set of schedule_stub.py (long instructions, five cron
# shapes, a failed run, a paused schedule, a finished one-off) in the picture's language. Its proposal
# is left out here: every page counts waiting proposals on the Inbox entry, and the other pictures
# must not change because the schedules screen has something to show.
SCHEDULE_HOST = ScheduleStub(LANG, chat=S1, other=S4)
SCHEDULE_HOST.proposals.clear()

def usage_data() -> dict:
    daily = []
    for d in range(14):
        day = (NOW - timedelta(days=13 - d)).date().isoformat()
        daily.append({"day": day, "provider_id": "deepseek", "model": "deepseek-flash", "calls": 40 + (d * 7) % 23, "input_tokens": 900_000 + (d * 131_000) % 700_000, "output_tokens": 38_000 + (d * 9_000) % 30_000, "cache_read_tokens": 600_000, "reasoning_tokens": 12_000, "cost_usd": round(0.42 + ((d * 37) % 90) / 100, 2), "unmetered": 0})
        daily.append({"day": day, "provider_id": "claude", "model": "claude-opus-5", "calls": 12 + (d * 5) % 11, "input_tokens": 500_000, "output_tokens": 21_000, "cache_read_tokens": 450_000, "reasoning_tokens": 0, "cost_usd": 0, "unmetered": 12 + (d * 5) % 11})
        daily.append({"day": day, "provider_id": "opencode", "model": "gpt-5.6-luna", "calls": 20 + (d * 3) % 9, "input_tokens": 300_000, "output_tokens": 15_000, "cache_read_tokens": 200_000, "reasoning_tokens": 4_000, "cost_usd": 0.0, "unmetered": 0})
    recent = [
        {"at": ago(minutes=3), "provider_id": "claude", "model": "claude-opus-5", "purpose": "stream", "session_id": S1, "session_title": "Bakery site", "run_id": "r1", "input_tokens": 41_200, "output_tokens": 1_180, "cache_read_tokens": 39_000, "reasoning_tokens": 0, "cost_usd": 0, "duration_ms": 8_400, "first_byte_ms": 210, "first_token_ms": 2_100, "output_tokens_per_second": 56.3, "raw": {}},
        {"at": ago(minutes=4), "provider_id": "deepseek", "model": "deepseek-flash", "purpose": "stream", "session_id": S4, "session_title": "Weekly digest", "run_id": "r4", "input_tokens": 18_300, "output_tokens": 640, "cache_read_tokens": 16_000, "reasoning_tokens": 210, "cost_usd": 0.0061, "duration_ms": 3_100, "first_byte_ms": 160, "first_token_ms": 540, "output_tokens_per_second": 91.0, "raw": {}},
        {"at": ago(minutes=12), "provider_id": "opencode", "model": "gpt-5.6-luna", "purpose": "stream", "session_id": S3, "session_title": "Support inbox", "run_id": "r3", "input_tokens": 22_800, "output_tokens": 2_010, "cache_read_tokens": 20_000, "reasoning_tokens": 800, "cost_usd": 0.0, "duration_ms": 12_900, "raw": {}},
        {"at": ago(minutes=40), "provider_id": "deepseek", "model": "deepseek-flash", "purpose": "structured", "session_id": S6, "session_title": "Expense tracker", "run_id": None, "input_tokens": 61_000, "output_tokens": 1_900, "cache_read_tokens": 0, "reasoning_tokens": 0, "cost_usd": 0.019, "duration_ms": 22_000, "raw": {}},
    ]
    sessions = [
        {"session_id": S1, "title": "Bakery site", "calls": 38, "input_tokens": 612_000, "output_tokens": 24_100, "cost_usd": 0, "unmetered": 38},
        {"session_id": S3, "title": "Support inbox", "calls": 210, "input_tokens": 3_900_000, "output_tokens": 180_000, "cost_usd": 2.31, "unmetered": 0},
        {"session_id": S4, "title": "Weekly digest", "calls": 64, "input_tokens": 1_100_000, "output_tokens": 41_000, "cost_usd": 0.58, "unmetered": 0},
        {"session_id": S6, "title": "Expense tracker", "calls": 31, "input_tokens": 700_000, "output_tokens": 22_000, "cost_usd": 0.29, "unmetered": 0},
    ]
    subscriptions = {
        "claude": {"provider": "claude", "logged_in": True, "plan": "max", "windows": [{"name": "5h", "used_percent": 23, "resets_at": ahead(hours=3)}, {"name": "weekly", "used_percent": 41, "resets_at": ahead(days=4)}]},
        "opencode": {"provider": "opencode", "logged_in": True, "plan": "go", "windows": [{"name": "5h", "used_percent": 8, "resets_at": ahead(hours=1)}, {"name": "weekly", "used_percent": 12, "resets_at": ahead(days=6)}, {"name": "monthly", "used_percent": 31, "resets_at": ahead(days=17)}]},
        # The Z.AI plan as its quota endpoint reads: a 5-hour window not opened yet has no reset, and the tool calls count per month.
        "zai_coding": {"provider": "zai_coding", "logged_in": True, "plan": "GLM Coding Pro", "windows": [{"name": "5h", "used_percent": 0, "resets_at": None}, {"name": "weekly", "used_percent": 40.52, "resets_at": ahead(days=5)}, {"name": "tools", "used_percent": 7, "resets_at": ahead(days=22)}]},
        # MiniMax and Kimi as their usage endpoints read: no tier named, MiniMax's reset at each window's end, Kimi's monthly pool.
        "minimax_plan": {"provider": "minimax_plan", "logged_in": True, "plan": "", "windows": [{"name": "5h", "used_percent": 34, "resets_at": ahead(hours=2)}, {"name": "weekly", "used_percent": 12, "resets_at": ahead(days=4)}]},
        "kimi_coding": {"provider": "kimi_coding", "logged_in": True, "plan": "", "windows": [{"name": "5h", "used_percent": 30, "resets_at": ahead(hours=4)}, {"name": "weekly", "used_percent": 20, "resets_at": ahead(days=3)}, {"name": "monthly", "used_percent": 40, "resets_at": ahead(days=23)}]},
    }
    def forecast(account: str, window: str, used: float, status: str, *, burn: float | None = None, eta: dict | None = None,
                 band: tuple[dict, dict | None] | None = None, resets: dict | None = None, samples: int = 9) -> dict:
        return {"account": account, "window": window, "status": status, "used_percent": used, "samples": samples, "sampled_at": ago(minutes=4),
                "burn_per_hour": burn, "eta_at": ahead(**eta) if eta else None,
                "eta_early_at": ahead(**band[0]) if band else None, "eta_late_at": ahead(**band[1]) if band and band[1] else None,
                "resets_at": ahead(**resets) if resets else None,
                "exhausts_before_reset": (timedelta(**eta) < timedelta(**resets)) if status == "ok" and eta and resets else None}
    # A busy afternoon on Claude: the five-hour window runs out before it resets; the week lasts.
    forecasts = [
        forecast("claude", "5h", 23, "ok", burn=31.0, eta={"hours": 2, "minutes": 29}, band=({"hours": 1, "minutes": 50}, {"hours": 3, "minutes": 40}), resets={"hours": 3}),
        forecast("claude", "weekly", 41, "ok", burn=0.6, eta={"days": 4, "hours": 2}, band=({"days": 3}, None), resets={"days": 4}),
        forecast("opencode", "5h", 8, "insufficient", samples=2, resets={"hours": 1}),
        forecast("cli:codex@container", "5h", 37, "ok", burn=9.5, eta={"hours": 6, "minutes": 38}, band=({"hours": 5}, {"hours": 9}), resets=None),
    ]
    return {"daily": daily, "recent": recent, "sessions": sessions, "subscriptions": subscriptions, "forecasts": forecasts}


SETTINGS = {
    # Settings → Chat → Translation: the operator writes Russian, the agent works in English by default,
    # and the translator is left to the host, which names the cheap model it picks.
    # The rescue left to the host as well, which names the model on another route it would ask.
    "translation": {"operator_language": "ru", "agent_language": "en", "preset": "", "effort": "", "fallback_preset": "", "blocking_timeout_seconds": 30, "timeout_seconds": 120,
                    "suggested": "deepseek-flash", "fallback_suggested": "gpt-5.6-luna"},
    # Settings → Atlas: the host's defaults, with the compiling model chosen and the pass moved to four.
    "atlas": {"enabled": True, "concurrent_drops": 2, "compile_preset": "deepseek-flash", "compile_effort": "", "vision_preset": "", "vision_effort": "",
              "max_file_mb": 25, "max_drop_mb": 100, "max_pdf_pages": 300, "max_page_mb": 5, "picture_edge": 2048, "clarify_below": 0.8,
              "nightly": True, "nightly_hour": 4, "stale_days": 180, "serendipity_count": 2},
    # Settings → Models: nothing known about any model's health yet, so no mark (check_model_health.py draws them).
    "model_health": {},
    # Settings → Navigation: the layout the app ships with.
    "navigation": {"pinned": [], "more": [], "hidden": [], "icons": {}},
    # Settings → Rules: the shipped levels with publishing raised to a question, so the grid shows a choice moved.
    "action_rules": {"levels": {"message": "auto", "publish": "ask", "payment": "ask", "delete": "auto", "external_write": "auto", "self_change": "auto"}, "review": ["message", "publish", "payment"], "review_preset": "", "review_timeout_seconds": 20.0, "injection_model": False, "injection_preset": ""},
    "model": {"preset": "deepseek-flash", "chain": ["deepseek-flash", "gpt-5.6-luna"], "auto_fallback": False, "fallback_to_session": True},
    "presets": {
        "deepseek-flash": {"provider": "deepseek", "model": "deepseek-flash", "label": "DeepSeek Flash", "thinking": True, "reasoning_effort": "medium", "images": False, "favourite": True, "context_window": 128000, "context_window_source": "table", "max_output_tokens": 16384},
        "claude-opus-5": {"provider": "claude", "model": "claude-opus-5", "label": "Claude Opus 5", "thinking": True, "reasoning_effort": "high", "images": True, "favourite": True, "context_window": 1000000, "context_window_source": "provider", "max_output_tokens": 32000},
        "gpt-5.6-luna": {"provider": "opencode", "model": "gpt-5.6-luna", "label": "GPT-5.6 Luna", "thinking": True, "reasoning_effort": "medium", "images": True, "favourite": True, "context_window": 200000, "context_window_source": "manual", "max_output_tokens": 32000},
        "qwen-local": {"provider": "vllm", "model": "Qwen3.8", "label": "Local Qwen3.8", "thinking": False, "reasoning_effort": "", "images": False, "context_window": 65536, "context_window_source": "provider", "max_output_tokens": 4096},
    },
    "on_demand_defaults": {"deepseek-flash": True, "claude-opus-5": True, "gpt-5.6-luna": True, "qwen-local": False},
    # What each level is sent as, as the host's effort table writes it: DeepSeek has no medium or xhigh,
    # GPT-5.6 cannot stop thinking, the local vLLM model takes no level, Opus 5 takes all six.
    "effort_levels": {
        "deepseek-flash": {"off": "off", "low": "low", "medium": "high", "high": "high", "xhigh": "max", "max": "max"},
        "claude-opus-5": {"off": "off", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"},
        "gpt-5.6-luna": {"off": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"},
        "qwen-local": {"off": "off", "low": "on", "medium": "on", "high": "on", "xhigh": "on", "max": "on"},
    },
    # What each model costs: DeepSeek's built-in price overridden by hand, Claude's login a plan at zero,
    # Luna on a prepaid provider, the local model with no price at all.
    "prices": {
        "deepseek-flash": {"input": 0.25, "output": 1.0, "cache_hit": 0.005, "manual": True, "plan": False, "plan_default": False, "plan_source": "", "plan_locked": False, "states_bill": False,
                           "default": {"input": 0.3, "output": 1.2, "cache_hit": 0.006, "source": "builtin"}},
        "claude-opus-5": {"input": 0.0, "output": 0.0, "cache_hit": 0.0, "manual": False, "plan": True, "plan_default": True, "plan_source": "login", "plan_locked": False, "states_bill": False,
                          "default": {"input": 0.0, "output": 0.0, "cache_hit": 0.0, "source": "config"}},
        "gpt-5.6-luna": {"input": None, "output": None, "cache_hit": None, "manual": False, "plan": True, "plan_default": True, "plan_source": "provider", "plan_locked": True, "states_bill": False,
                         "default": {"input": None, "output": None, "cache_hit": None, "source": None}},
        "qwen-local": {"input": None, "output": None, "cache_hit": None, "manual": False, "plan": False, "plan_default": False, "plan_source": "", "plan_locked": False, "states_bill": False,
                       "default": {"input": None, "output": None, "cache_hit": None, "source": None}},
    },
    # Settings → Models for tasks → Background models: what each role runs on now and why, as the host
    # resolves an empty role by cost, a plan at its API price (the review chosen by hand, the second route the same model elsewhere,
    # memory's sorting off, the summary and titles on the chat's own model).
    "background_roles": [
        {"id": "guess", "setting": "assist.predict_preset", "preset": "deepseek-flash", "label": "DeepSeek Flash", "chosen_by": "translation", "billing": "metered", "usd_per_mtok": 1.0, "before": "claude-opus-5"},
        {"id": "goal", "setting": "goal.preset", "preset": "deepseek-flash", "label": "DeepSeek Flash", "chosen_by": "translation", "billing": "metered", "usd_per_mtok": 1.0},
        {"id": "translation", "setting": "translation.preset", "preset": "deepseek-flash", "label": "DeepSeek Flash", "chosen_by": "cheapest", "billing": "metered", "usd_per_mtok": 1.0},
        {"id": "translation_fallback", "setting": "translation.fallback_preset", "preset": "gpt-5.6-luna", "label": "GPT-5.6 Luna", "chosen_by": "cheapest", "billing": "subscription", "usd_per_mtok": 0.4},
        {"id": "review", "setting": "action_rules.review_preset", "preset": "claude-opus-5", "label": "Claude Opus 5", "chosen_by": "setting", "billing": "subscription", "usd_per_mtok": 25.0, "before": ""},
        {"id": "injection", "setting": "action_rules.injection_preset", "preset": "deepseek-flash", "label": "DeepSeek Flash", "chosen_by": "cheapest", "billing": "metered", "usd_per_mtok": 1.0},
        {"id": "page_reading", "setting": "browser.extract_preset", "preset": "deepseek-flash", "label": "DeepSeek Flash", "chosen_by": "cheapest", "billing": "metered", "usd_per_mtok": 1.0},
        {"id": "injection_monitor", "setting": "browser.injection_monitor_preset", "preset": "deepseek-flash", "label": "DeepSeek Flash", "chosen_by": "cheapest", "billing": "metered", "usd_per_mtok": 1.0},
        {"id": "vision", "setting": "vision.preset", "preset": "deepseek-flash", "label": "DeepSeek Flash", "chosen_by": "cheapest", "billing": "metered", "usd_per_mtok": 1.0},
        {"id": "memory_classify", "setting": "memory.classify_preset", "preset": "", "label": "", "chosen_by": "off", "billing": "", "usd_per_mtok": None},
        {"id": "memory_synthesis", "setting": "memory.synthesis_preset", "preset": "qwen-local", "label": "Local Qwen3.8", "chosen_by": "cheapest", "billing": "local", "usd_per_mtok": 0.0},
        {"id": "compaction", "setting": "compaction.preset", "preset": "", "label": "", "chosen_by": "chat", "billing": "", "usd_per_mtok": None},
        {"id": "title", "setting": "", "preset": "", "label": "", "chosen_by": "chat", "billing": "", "usd_per_mtok": None},
    ],
    # What each source says about each window: the settings explain the number with it.
    "context_window_sources": {
        "deepseek-flash": {"provider": None, "catalog": None, "table": 128000, "error": None},
        "claude-opus-5": {"provider": 1000000, "catalog": 1000000, "table": 1000000, "error": None},
        "gpt-5.6-luna": {"provider": None, "catalog": 272000, "table": None, "error": None},
        "qwen-local": {"provider": 65536, "catalog": None, "table": None, "error": None},
    },
    # Settings → Models and providers: the four endpoints the models run on. Claude is a subscription
    # signed in through the key proxy, DeepSeek a key the proxy holds, OpenCode Go a prepaid plan whose
    # key has not been given yet, and a vLLM server on this machine that needs no key.
    "providers": {
        "claude": {"kind": "claude", "base_url": "http://keyproxy:3200/claude", "timeout_seconds": 900, "billing": "subscription"},
        "deepseek": {"kind": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "timeout_seconds": 600, "api_key_set": True},
        "opencode": {"kind": "opencode", "name": "OpenCode Go", "base_url": "http://keyproxy:3200/opencode", "billing": "subscription", "timeout_seconds": 900},
        "vllm": {"kind": "vllm", "name": "Local vLLM", "base_url": "http://127.0.0.1:8000/v1", "timeout_seconds": 600},
    },
    "provider_keys": {
        "claude": {"via_proxy": True, "key_held": True, "key_kind": "cli_login", "ready": True},
        "deepseek": {"via_proxy": True, "key_held": True, "key_kind": "api_key", "ready": True},
        "opencode": {"via_proxy": True, "key_held": False, "key_kind": "api_key", "ready": False},
        "vllm": {"via_proxy": False, "key_held": True, "key_kind": "endpoint", "ready": True},
    },
    "provider_kinds": ["claude", "deepseek", "openrouter", "opencode", "vllm", "llamacpp", "openai_compat"],
    "prompt": {"rules": ""}, "vision": {"preset": "gpt-5.6-luna", "max_output_tokens": 800},
    "orchestrator": {"preset": "", "effort": "", "strongest": "claude-opus-5"},
    "asr": {"provider": "", "url": "", "api_key": "", "model": "", "language": "auto", "timeout_seconds": 60, "max_seconds": 120, "autosend": False},
    "tools": {"web": {"fetch_timeout_seconds": 30, "proxy": "", "user_agent": "", "fetch_max_chars": 40000, "search": {"backend": "searxng", "fallback": ["duckduckgo"], "results": 8, "timeout_seconds": 20, "searxng": {"url": "", "engines": "", "categories": "", "safesearch": 0}, "duckduckgo": {"url": "", "region": ""}, "serper": {"base_url": "", "gl": "", "hl": ""}, "keenable": {"base_url": "", "snippet_max_length": 0}, "tavily": {"base_url": "", "depth": ""}, "exa": {"base_url": "", "type": ""}, "perplexity": {"base_url": ""}}}, "exec": {"max_output_chars": 20000, "background_after_seconds": 120}},
    # The backends the host offers: the pictures of WebSearch show a primary, a fallback and one waiting for its key.
    "search_backends": [
        {"id": "searxng", "label": "SearXNG", "needs_key": False},
        {"id": "duckduckgo", "label": "DuckDuckGo", "needs_key": False},
        {"id": "serper", "label": "Serper (Google)", "needs_key": True, "available": True},
        {"id": "tavily", "label": "Tavily", "needs_key": True, "available": False},
    ],
    "self_change": {"approval": "manual", "auto_rebuild": True},
    "limits": {"max_iterations": 200, "tool_timeout_seconds": 900, "usd_per_run": 5, "usd_total": 0, "usd_total_per_provider": {}, "total_since": ""},
    "balance": {"enabled": True, "poll_seconds": 60, "thresholds_usd": [5, 2, 0.5]},
    "scheduler": {"topic_mode": "per_task", "catch_up_missed": True},
    "compaction": {"auto_ratio": 0.7, "keep_recent_messages": 6, "max_words": 900, "chunk_tokens": 30000, "min_messages": 12, "call_timeout_seconds": 90, "core_trigger_ratio": 0.85, "preset": ""},
    "telegram": {"verbosity": 1, "reactions": True, "topic_status_emoji": True, "stale_after_seconds": 600, "max_inbound_file_mb": 200, "forward_unknown_commands": True, "slow_tool_seconds": 30, "photo_caption_wait_seconds": 8},
    "terminals": {"running_cap": 20, "host_memory_cap": "60%"},
    "disk": {"workspace_soft_limit_gb": 20.0},
}

# Two phones and a laptop that receive push; the phone that has been off for two days keeps failing.
PUSH_DEVICES = [
    {"id": 1, "endpoint": "https://push.example.com/send/laptop", "device": "Chrome · macOS", "user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 15_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36", "created_at": ago(days=12), "last_ok_at": ago(minutes=8), "failures": 0, "last_error": None, "apple": False},
    {"id": 2, "endpoint": "https://push.example.com/send/pixel", "device": "Chrome · Android", "user_agent": "Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36", "created_at": ago(days=30), "last_ok_at": ago(days=2), "failures": 3, "last_error": "503 Service Unavailable", "apple": False},
    {"id": 3, "endpoint": "https://web.push.apple.com/send/iphone", "device": "Safari · iPhone", "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1", "created_at": ago(days=5), "last_ok_at": ago(hours=1), "failures": 0, "last_error": None, "apple": True},
]


def png(width: int, height: int) -> bytes:
    """A small warm gradient with a lighter block: the 'phone screenshot' the agent looked at."""
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            base = (28 + y * 40 // height, 22 + y * 25 // height, 20 + y * 18 // height)
            if height * 0.18 < y < height * 0.42 and width * 0.08 < x < width * 0.92:
                base = (236, 224, 205)
            elif height * 0.5 < y < height * 0.9 and width * 0.08 < x < width * 0.92 and int((y - height * 0.5) // (height * 0.1)) % 2 == 0:
                base = (60, 48, 40)
            row.extend(base)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


PHONE_PNG = png(390, 520)


def wav(seconds: float = 30.0, rate: int = 8000) -> bytes:
    """A playable, silent WAV.

    The speaking state is not a flag the page can be put into: it is true while an `<audio>` element
    is playing, so the picture needs something that really plays. Silence for half a minute is the
    smallest thing that is really audio.
    """
    frames = int(seconds * rate)
    body = b"\x00\x00" * frames
    header = b"RIFF" + struct.pack("<I", 36 + len(body)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(body))
    return header + body


SILENCE = wav()


VOICE = {
    "enabled": True,
    "session_id": S2,
    "model": "Local Qwen3.8",
    # The Model row: the same table Settings shows, with the server's judgement of which of them
    # answers quickly enough to hold a conversation, and which one this installation is on.
    "preset": "qwen-local",
    "using": "qwen-local",
    "presets": [
        {
            "id": pid,
            "label": p["label"],
            "provider": p["provider"],
            "model": p["model"],
            "thinking": p["thinking"],
            "max_output_tokens": p["max_output_tokens"],
            "fast": not p["thinking"] and p["max_output_tokens"] <= 8_000,
        }
        for pid, p in SETTINGS["presets"].items()
    ],
    # A voice downloaded onto this machine, which is what the chip on the page is there to say: the
    # stub used to leave `kind` out, so every picture of the page called it "server voice" instead.
    "tts": {"configured": True, "reason": "", "kind": "local", "voice": "Dmitri", "model": "vits-piper-ru_RU-dmitri", "state": "ready",
            "loaded_in_ms": 1480, "error": "",
            # The last answer's wait between the words being written and a sound, as the server
            # measured its half of it. The page draws it as one quiet diagnostic line.
            "last_turn": {"turn": "run-1", "first_audio_ms": 720, "clip_ms": 640, "load_ms": 0}},
    # A model that runs on this machine, in memory and ready: the case the page is designed around.
    "stt": {
        "configured": True,
        "reason": "",
        "kind": "local",
        "state": "ready",
        "loaded_in_ms": 5400,
        "error": "",
        "local": {"model": "nemotron-streaming-multi", "label": "Nemotron 3.5 Streaming 0.6B", "installed": True, "active": True, "streaming": True, "loaded": "nemotron-streaming-multi"},
    },
    # One of each state the panel can be in: a line it said mid-run, which wins over the answer and
    # carries its own timestamp; a finished answer; and the two things it can be waiting for.
    "agents": [
        {
            "session_id": S1,
            "title": "Bakery site",
            "status": "running",
            "last_message_at": ago(minutes=6),
            "answer": "Rewriting the menu page so the seasonal section reads from one JSON file.",
            "progress": "Reading the menu page to see how the seasonal section is put together.",
            "progress_at": ago(seconds=20),
        },
        {"session_id": S3, "title": "Support inbox", "status": "idle", "last_message_at": ago(minutes=52), "answer": "Answered nine of eleven; two went on the board as they need a price decision."},
        {"session_id": S4, "title": "Weekly digest", "status": "waiting", "last_message_at": ago(minutes=4), "answer": "Which week should the digest cover — the one that just ended, or the running one?", "waiting": "operator"},
        {
            "session_id": S2,
            "title": "Invoice run",
            "status": "waiting",
            "last_message_at": ago(minutes=1),
            "answer": "Ready to send the eleven invoices for last month.",
            "progress": "Asking to send the invoices.",
            "progress_at": ago(seconds=50),
            "waiting": "approval",
        },
    ],
    "listening": True,
}


# An installation that has already been set up, and one that has not: "Add a model" is the first
# thing a fresh install shows, so it gets a picture of its own.
# One key, two command-line logins, and the rest with nothing behind them: the mixture a machine
# really has, and the one the cards have to tell apart.
PROVIDERS = [
    {"id": "openrouter", "kind": "openrouter", "base_url": "http://keyproxy:3200/openrouter", "via_proxy": True, "key_held": True, "key_kind": "api_key", "ready": True},
    {"id": "codex", "kind": "openai_compat", "base_url": "http://keyproxy:3200/codex/v1", "via_proxy": True, "key_held": True, "key_kind": "cli_login", "ready": True},
    {"id": "grok", "kind": "openai_compat", "base_url": "http://keyproxy:3200/grok/v1", "via_proxy": True, "key_held": True, "key_kind": "cli_login", "ready": True},
    # OpenCode Go only: Zen, the other way of paying OpenCode, is the plan the page offers to add.
    {"id": "opencode", "kind": "opencode", "billing": "subscription", "base_url": "http://keyproxy:3200/opencode", "via_proxy": True, "key_held": False, "key_kind": "api_key", "ready": False},
    {"id": "deepseek", "kind": "deepseek", "base_url": "http://keyproxy:3200/deepseek", "via_proxy": True, "key_held": False, "key_kind": "api_key", "ready": False},
    {"id": "claude", "kind": "openai_compat", "base_url": "http://keyproxy:3200/claude/v1", "via_proxy": True, "key_held": False, "key_kind": "cli_login", "ready": False},
    {"id": "vllm", "kind": "vllm", "base_url": "", "via_proxy": False, "key_held": False, "key_kind": "endpoint", "ready": False},
]
ONBOARDING = {"has_model": True, "presets": 4, "default_preset": "deepseek-flash", "providers": PROVIDERS, "keyproxy_base": "http://keyproxy:3200", "needs": [], "message": ""}
FRESH = {"has_model": False, "presets": 0, "default_preset": "", "providers": PROVIDERS, "keyproxy_base": "http://keyproxy:3200", "needs": ["model"], "message": "No model is configured yet. Add one in the app: Settings \u2192 Models \u2192 Add a model."}


# The Health screen of this installation: mostly green, with the two things a real one tends to have
# outstanding, so the picture shows what a warning and a failure look like and what each asks for.
# The checks share api_stub's quiet answer, which several harnesses rely on staying quiet.
def _check(name: str, ok: bool, message: str, severity: str, fix: str = "") -> dict:
    return {"name": name, "ok": ok, "message": message, "severity": severity, "fix_hint": fix, "fixable": False, "fixed": False}


DOCTOR = {"checks": [
    _check("default model", True, "deepseek-flash = DeepSeek Flash", "ok"),
    _check("default provider key", True, "held by the key proxy", "ok"),
    _check("pricing for the default model", True, "known", "ok"),
    _check("vision preset", True, "claude-opus-5", "ok"),
    _check("fallback chain", True, "deepseek-flash, gpt-5.6-luna", "ok"),
    _check("exec sandbox", True, "bubblewrap, network filtered", "ok"),
    _check("per-run spend cap", True, "$2.00 per run, $20.00 per day", "ok"),
    _check("local speech", True, "Nemotron 3.5 Streaming 0.6B active (streaming)", "ok"),
    _check("disk free", True, "41.2 GB free", "ok"),
    _check("workspace size", False, "11.8 GB in /srv/workspaces", "warn", "close finished sessions with 'delete the agent + workspace', or /cleanup"),
    _check("secrets dir", True, "private", "ok"),
    _check("boot health", True, "this boot was clean", "ok"),
], "summary": {"ok": 11, "warn": 1, "fail": 0, "fixed": 0}}
INTEGRATIONS = {"rows": [
    {"kind": "github", "name": "GitHub", "state": "authenticated", "severity": "ok", "detail": ""},
    {"kind": "mcp", "name": "calendar", "state": "connected", "severity": "ok", "detail": "4 tools"},
    {"kind": "mcp", "name": "notes", "state": "auth_required", "severity": "fail", "detail": "authorization required: the refresh token was revoked"},
    {"kind": "provider", "name": "deepseek", "state": "ready", "severity": "ok", "detail": "deepseek, key: proxy"},
    {"kind": "provider", "name": "openrouter", "state": "rate_limited", "severity": "warn", "detail": "HTTP 429 on the last call"},
]}


def catalogue_entry(id_: str, name: str, context: int, *, images: bool, reasoning: bool, price_in: float, price_out: float) -> dict:
    return {
        "id": id_,
        "name": name,
        "context_length": context,
        "max_output_tokens": 32000,
        "input_modalities": ["text", "image"] if images else ["text"],
        "images": images,
        "reasoning": reasoning,
        "pricing": {"input": price_in, "output": price_out, "cache_hit": round(price_in / 10, 4)},
    }


CATALOGUE = [
    catalogue_entry("anthropic/claude-opus-5", "Claude Opus 5", 1000000, images=True, reasoning=True, price_in=5.0, price_out=25.0),
    catalogue_entry("deepseek/deepseek-v4-flash", "DeepSeek V4 Flash", 128000, images=True, reasoning=True, price_in=0.28, price_out=0.42),
    catalogue_entry("openai/gpt-5.6-luna", "GPT-5.6 Luna", 400000, images=True, reasoning=True, price_in=0.4, price_out=1.8),
    catalogue_entry("qwen/qwen3.8-max", "Qwen3.8 Max", 256000, images=False, reasoning=True, price_in=2.0, price_out=6.0),
    catalogue_entry("moonshot/kimi-k3", "Kimi K3", 256000, images=False, reasoning=True, price_in=3.0, price_out=15.0),
    catalogue_entry("z-ai/glm-5.3-flash", "GLM-5.3 Flash", 200000, images=False, reasoning=True, price_in=0.15, price_out=0.5),
]


# The installation in the pictures develops itself on a server: it has both checkouts, a token and a
# rebuilder, so Changes is in the nav and carries no qualifying tag.
CAPABILITIES = {"selfdev": {"mode": "server", "configured": "auto", "reasons": ["checkouts: both writable", "token: configured", "remotes: both have an origin", "rebuild: the rebuilder service"], "missing": [], "tools": ["SelfPropose", "SelfRebuild", "SelfRollback", "SelfWorkspace"]}, "restart_required": None, "last_change": None}
CAPABILITIES["components"] = {"mode": "native", "missing": ["browser", "node", "bwrap"], "needed": [], "installing": ""}


def _component(cid, state, detail_key, detail_args=None, **over):  # type: ignore[no-untyped-def]
    """One card on Settings -> Components, as the registry would have measured it.

    The sentence comes as a key and its numbers, the way the registry sends it: the Russian set of
    these pictures is a check that the page is Russian all the way down, and a stub that sent English
    prose would photograph a page the app does not produce.
    """
    return {
        "id": cid, "state": state, "detail": "", "detail_key": detail_key, "detail_args": detail_args or {},
        "installable": False, "how": "none", "fix": "",
        "download_bytes": 0, "disk_bytes": 0, "requires_restart": False,
        "installed_count": 0, "total_count": 0, "skills": [], "enables": [], "progress": None,
        "service": None, "removable": False, **over,
    }


# A portable installation part-way through being fitted out: the speech runtime and its models are in,
# the browser is going in while the picture is taken, and Node is waiting to be asked for. That is the
# state the page exists for, so it is the state it is photographed in.
COMPONENTS = {
    "mode": "native",
    "launcher": True,
    "disk_bytes": 214_577_296,
    "missing": ["browser", "node", "bwrap"],
    "busy": "browser",
    "components": [
        _component("speech", "installed", "comp.detail.speech.ok", download_bytes=15_728_640, enables=["stt", "tts", "voicenotes"]),
        _component("stt-models", "installed", "comp.detail.models.some", {"n": "1", "total": "12"}, how="models", disk_bytes=178_000_000, installed_count=1, total_count=12, enables=["stt"]),
        _component("tts-voices", "installed", "comp.detail.models.some", {"n": "2", "total": "16"}, how="models", disk_bytes=36_577_296, installed_count=2, total_count=16, enables=["tts"]),
        _component("searxng", "installed", "comp.detail.searxng.running", {"url": "http://127.0.0.1:8768", "error": "", "seconds": "0"},
                   how="service", download_bytes=41_943_040, disk_bytes=136_314_880, enables=["websearch"], removable=True,
                   service={"state": "running", "url": "http://127.0.0.1:8768", "error": "", "retry_in": 0, "version": "2026.9.8+3fdc6d753"}),
        _component("browser", "installing", "comp.detail.browser.missing",
                   installable=True, how="launcher", download_bytes=104_857_600, requires_restart=True,
                   enables=["skills.browser", "screenshots"], skills=["accessibility", "canvas-design", "web-design-reviewer", "webapp-testing"],
                   progress={"id": "browser", "state": "running", "step": "installing browser", "step_key": "", "error": "", "restart_required": True}),
        _component("node", "missing", "comp.detail.node.missing",
                   installable=True, how="launcher", download_bytes=60_817_408, requires_restart=True,
                   enables=["skills.node", "npx"], skills=["accessibility", "web-artifacts-builder", "webapp-testing"]),
        _component("git", "installed", "comp.detail.binary.ok", {"binary": "git", "path": "/usr/bin/git"}, enables=["selfdev", "projects"]),
        _component("ripgrep", "installed", "comp.detail.binary.ok", {"binary": "rg", "path": "/usr/bin/rg"}, enables=["search"]),
        _component("opus", "missing", "comp.detail.binary.nopath", {"binary": "opusdec"}, fix="install opus-tools with this machine's package manager", enables=["voicenotes"]),
        _component("bwrap", "unavailable", "comp.detail.bwrap.refused",
                   fix="allow unprivileged user namespaces on this machine", enables=["sandbox"]),
    ],
}


# ---- the stub API -------------------------------------------------------------------------


# Settings -> Public address is the native application's alone, so the section's own picture is taken as
# one: the address stub answers while the page is the section's, and every other picture stays a server's.
PUBLIC_ADDRESS = PublicAddressStub()

_SETTINGS_BROWSER: list = []
USER_CHROME = {"chrome": "c1", "connected": True, "profile_id": "c1", "profile_name": "Work", "ext_version": "0.1.0", "chrome_version": "141.0.7390.54", "platform": "linux",
               "transport": "native", "since": "2026-10-20T09:00:00Z", "last_seen": "2026-10-20T09:59:58Z", "groups": 0, "tabs": 2}
USER_CHROME_CARD = {
    "configured": True, "enabled": True, "daemon": True, "reason": "", "detail": "", "relay": {"connected": True, "chromes": [USER_CHROME]}, "native": True,
    "launcher": {"connector": {"registered": True}, "extension": {"path": "/data/browser-extension", "ready": True, "version": "0.1.0"}},
    "launcher_error": "", "devices": [], "server_url": "", "consent": "The agent will work in your own Chrome, signed in as you. Every new site asks you first.",
}


def settings_browser():  # type: ignore[no-untyped-def]
    """The agent's browser as Settings -> Environments, Browser and Browser safety read it: one running
    browser, two profiles, and three site notes. Built on first use, since it needs the browser stub's
    imaging libraries, which no other picture does."""
    if not _SETTINGS_BROWSER:
        from browser_stub import BrowserStub

        bs = BrowserStub({})
        bs.running = [{"env": "container", "id": "b1a2b3c4", "profile": f"project-{P1}", "started_at": ago(minutes=12), "rss_bytes": 318 << 20, "cpu_percent": 3.1, "tabs": 2,
                       "memory_basis": "cgroup", "groups": [{"id": "g1", "owner": {"kind": "session", "id": S1, "label": "Bakery site"}, "url": "https://shop.example.com/", "title": "Rye flour"}]}]
        bs.profiles = [
            {"id": f"project-{P1}", "env": "container", "scope": "project", "project_id": P1, "session_id": None, "staff_id": None, "created_at": ago(days=6), "last_used_at": ago(minutes=2), "size_bytes": 21 << 20, "running": True},
            {"id": "session-old", "env": "container", "scope": "session", "project_id": None, "session_id": "old", "staff_id": None, "created_at": ago(days=9), "last_used_at": ago(days=8), "size_bytes": 4 << 20, "running": False},
        ]
        bs.notes = [
            {"id": "n1", "project_id": P1, "project": "Bakery", "host": "shop.example.com", "text": "Search answers only to Enter; the magnifier button does nothing.", "status": "proposed", "by": "agent:s1", "proposed_at": 1790600000, "approved_at": 0},
            {"id": "n2", "project_id": "", "project": "", "host": "docs.example.org", "text": "The API reference is under Guides, not under Docs.", "status": "active", "by": "agent:s2", "proposed_at": 1790500000, "approved_at": 1790500600},
        ]
        _SETTINGS_BROWSER.append(bs)
    return _SETTINGS_BROWSER[0]
TEAM = _team()
# The team page is a page of the project's focus mode, whose column also reads the project's board.
TEAM_BOARD = BoardStub(next(p for p in PROJECTS if p["id"] == P1))


def respond(route, body, *, content_type: str = "application/json", status: int = 200) -> None:  # type: ignore[no-untyped-def]
    route.fulfill(status=status, content_type=content_type, body=body if isinstance(body, (bytes, str)) else json.dumps(body))


def seed_secrets() -> None:
    """What Settings → Security lists in the pictures: four secrets of the bank (granted to a chat, to a
    project and a chat, or nowhere yet) and a saved sign-in, once per run.

    A store a check has filled already is left as it is."""
    from api_stub import SECRETS

    if SECRETS.items or SECRETS.logins or getattr(SECRETS, "pictured", False):
        return
    SECRETS.pictured = True  # type: ignore[attr-defined]
    SECRETS.projects = [{"id": "p1", "name": "Home network"}]
    SECRETS.seed("router_admin", access=[("session", "s1", "Router setup")], note="ISP router web admin", used=(datetime.now(UTC) - timedelta(hours=5)).isoformat(), uses=3, by="BrowserAct")
    SECRETS.seed("nas_ssh", access=[("project", "p1", "Home network"), ("session", "s2", "Release notes")], note="NAS admin over SSH")
    SECRETS.seed("release_token", access=[("session", "s2", "Release notes")])
    SECRETS.seed("spare_key", access=[], note="kept for later")
    SECRETS.logins = [{"id": "l1", "site": "router.local", "name": "router.local", "created_at": "2026-10-28T09:00:00Z", "updated_at": "2026-10-28T09:00:00Z",
                       "last_used_at": (datetime.now(UTC) - timedelta(days=2)).isoformat(), "uses": 4, "readable": True}]


def stub(route) -> None:  # type: ignore[no-untyped-def]
    request = route.request
    url = request.url
    path = url.split("?", 1)[0]
    rel = path[path.index("/api/") :]
    params = parse_qs(urlsplit(url).query)
    if rel == "/api/public-address" and request.method == "GET" and "/settings/address" in request.headers.get("referer", ""):
        return respond(route, PUBLIC_ADDRESS.view)
    if "/settings/" in request.headers.get("referer", "") and (rel.startswith("/api/browsers") or rel in ("/api/browser/user", "/api/workloads/load")):
        if rel == "/api/browser/user":
            return respond(route, USER_CHROME_CARD)
        if rel == "/api/workloads/load":
            from browser_stub import browser_load

            return respond(route, {"terminals": terminal_load(), "browsers": browser_load(running=1), "together": None})
        return settings_browser().route(route)
    if rel == "/api/pet/react" and request.method == "POST":
        return respond(route, {"line": "I'm here.", "emotion": "joy", "action": "wave", "prop": ""})
    # A worktree's pane and an attached document answer before the shared file routes, which would
    # otherwise take a worktree's search for the workspace's.
    if request.method == "GET" and rel == f"/api/sessions/{S1}/policy/similar/{ASK_KEY}":
        # What the approval card offers for the deploy: calls like it, for the bakery project.
        return respond(route, {"similar": {"tool": "Exec", "rule": "egress.allowlist", "kind": "prefix", "value": "rsync", "hosts": ["shop"], "label": "rsync* (shop)"}, "server": None,
                               "project": {"available": True, "project": {"id": PROJECTS[0]["id"], "name": PROJECTS[0]["name"]}}})
    if request.method == "GET" and "/policy/similar/" in rel and any(rel.endswith("/" + key) for key, _, _ in HELPER_ASKS.values()):
        # What the card offers for a helper's request: calls like it, in the helper's own session.
        command = next(c for key, c, _ in HELPER_ASKS.values() if rel.endswith("/" + key))
        return respond(route, {"similar": {"tool": "Exec", "rule": "egress.allowlist", "kind": "prefix", "value": command.split(" ", 1)[0], "label": command.split(" ", 1)[0] + "*"},
                               "server": None, "project": {"available": True, "project": {"id": PROJECTS[0]["id"], "name": PROJECTS[0]["name"]}}})
    if request.method == "GET" and rel == f"/api/sessions/{S1}/attachments":
        # The first chat's attachments: its operator's pictures and document, and a file the agent sent.
        return respond(route, {"attachments": [
            attachment_entry(S1, INBOX_SHOT, seq=2, at=ago(minutes=40)), attachment_entry(S1, INBOX_PDF, seq=2, at=ago(minutes=40)),
            attachment_entry(S1, "weekly-report.csv", source="agent", seq=9, size=2048, mime="text/csv", at=ago(minutes=12), url=f"/api/sessions/{S1}/sent/toolu_send/download?path=weekly-report.csv"),
        ]})
    served = worktree_route(rel, params) or attached_route(rel, params) or attachment_route(rel, params)
    if served is not None:
        return respond(route, served[1], content_type=served[0])
    search = file_search(rel, params.get("q", [""])[0])
    if search is not None:
        return respond(route, search)
    if rel == "/api/providers/lookup-models":
        return respond(route, {"base_url": "http://keyproxy:3200/openrouter/v1", "models": [e["id"] for e in CATALOGUE], "entries": CATALOGUE})
    if rel == "/api/companion/tts":
        return respond(route, SILENCE, content_type="audio/wav")
    if rel.startswith("/api/harnesses"):
        posted = json.loads(request.post_data or "{}") if request.method in ("POST", "PUT") and request.post_data else None
        harnesses = HARNESSES.answer(request.method, rel, urlsplit(url).query, posted)
        if harnesses is not None:
            return respond(route, harnesses[1], status=harnesses[0])
    # The installation-wide Board lists BOARD below. The team's board also answers GET /api/board, and
    # asked first it answered with its own empty list, so the Board picture came out with no cards.
    if request.method == "GET" and rel.startswith("/api/board/") and rel.endswith("/events"):
        card = next((t for t in BOARD if t["id"] == rel.split("/")[3]), None)
        if card is not None:
            kept = BOARD_HISTORY.get(card["id"])
            return respond(route, kept if kept is not None else [{"seq": 1, "type": "task.created", "at": card["created_at"], "actor": {"kind": "operator", "id": "operator:1", "name": None}, "from": None, "to": card["status"], "text": f"Created in {card['status']}"}])
    if request.method == "PUT" and rel.startswith("/api/board/"):
        # The host's word on a move, nothing stored: a card the operator keeps cannot start while what it
        # waits for is unfinished, which is the refusal the pictures show.
        card = next((t for t in BOARD if t["id"] == rel.split("/")[3]), None)
        if card is not None:
            posted = json.loads(request.post_data or "{}")
            waits = any(other["status"] not in ("done", "dropped") for other in BOARD if other["id"] in card["depends_on"])
            if posted.get("status") == "doing" and waits:
                return respond(route, {"detail": "this task still has unfinished dependencies"}, status=409)
            return respond(route, {"command": {"task_id": card["id"], "entity_revision": card["entity_revision"]}, "task": card})
    whole_board = rel == "/api/board" and request.method == "GET"
    team = TEAM.answer(request.method, rel, urlsplit(url).query, None) or (None if whole_board else TEAM_BOARD.answer(request.method, rel, urlsplit(url).query, None))
    if team is not None:
        return respond(route, team[1], status=team[0])
    if request.method == "POST" and rel.startswith("/api/notifications/") and rel.endswith("/act"):
        entry = next((e for e in INBOX if e["id"] == int(rel.split("/")[3])), None)
        action = json.loads(request.post_data or "{}").get("action", "")
        resolution = "answered" if action.startswith("answer") else action
        return respond(route, {"resolution": resolution, "notification": entry and {**entry, "resolved": resolution, "needs_you": False, "seen": True}})
    if request.method == "POST" and rel == "/api/notifications/seen":
        return respond(route, {"marked": 0, "summary": INBOX_SUMMARY})
    if request.method == "POST" and rel == "/api/notifications/unseen":
        return respond(route, {"marked": 0, "summary": INBOX_SUMMARY})
    if request.method == "POST" and rel.startswith("/api/sessions/") and rel.endswith("/command"):
        # A slash command answers with the chat's text, or — when a scene sets one — refuses as the
        # host does about a setting: the sentence and the row it names.
        refused = getattr(stub, "command_refusal", None)
        return respond(route, refused, status=409) if refused else respond(route, {"text": "Done."})
    if request.method == "PUT" and rel.startswith("/api/projects/") and rel.endswith("/pin"):
        pid = rel.split("/")[3]
        if json.loads(request.post_data or "{}").get("pinned"):
            if pid not in PINS:
                GROUPS.pin_places[pid] = GROUPS.top_pin()
            PINS.setdefault(pid, datetime.now(UTC).isoformat())
        else:
            PINS.pop(pid, None)
            GROUPS.pin_places.pop(pid, None)
        return respond(route, {"project_id": pid, "pinned_at": PINS.get(pid, "")})
    if rel.startswith("/api/companion") and rel not in ("/api/companion/stream", "/api/companion/tts", "/api/companion/voice") and fulfil_shared(route):
        # The companion's writes answer with what they changed (the profile, a goal), so they go to
        # the shared host, which keeps them, rather than to the blanket "ok" below.
        return None
    if "/widgets/" in rel and rel.startswith("/api/sessions/") and fulfil_shared(route):
        # A widget's writes are kept, so a reload finds what it stored, and its page answers with the
        # address the app then opens.
        return None
    if rel.startswith("/api/mcp/") and fulfil_shared(route):
        # Settings → MCP servers answers its writes with the list as it now stands, like the host.
        return None
    if rel.startswith("/api/cli/") and fulfil_shared(route):
        # The paired computers and the pairing requests: approving, renaming and revoking change what
        # the next read returns, as on the host (api_stub.CliStub).
        return None
    if rel.startswith("/api/keyproxy/clients/") and fulfil_shared(route):
        # The key proxy card's client versions: Check now, Update and Revert answer as api_stub has them.
        return None
    # The sidebar's groups (api_stub.GROUPS): making, moving into and pinning change what the next read returns.
    if (rel in ("/api/groups", "/api/pins/order") or rel.startswith("/api/groups/") or (rel.startswith("/api/projects/") and rel.endswith("/group"))) and fulfil_shared(route):
        return None
    if request.method == "POST" and rel == "/api/sessions":
        # New chat: the id of a chat the pictures already have, so the app lands on a drawn page.
        status, created = create_session(json.loads(request.post_data or "{}"), S6)
        return respond(route, created, status=status)
    # The agent link's routes are the shared host's too (api_stub.FakeGuests): making, admitting and revoking
    # change what the next read of the list returns.
    if (rel.startswith("/api/guest/") or (rel.startswith("/api/sessions/") and "/guest/" in rel)) and fulfil_shared(route):
        return None
    if (rel.startswith("/api/agent-talks/") or rel.endswith("/agent-talks") or rel.startswith("/api/link-files/")) and fulfil_shared(route):
        return None
    # Standing contacts (api_stub.FakeContacts): offering, accepting and breaking change what the next read returns.
    if (rel == "/api/contacts" or rel.startswith("/api/contacts/")) and fulfil_shared(route):
        return None
    # What agents do together over a link (api_stub.flows_answer): questions put away, summaries kept, access closed.
    if rel.startswith(("/api/agent-polls/", "/api/link-cards/", "/api/link-subscriptions/", "/api/link-actions/")) and fulfil_shared(route):
        return None
    # The Notes tab's writes, uploads and files are the shared host's (notes_stub.py), which keeps them.
    if (rel.startswith("/api/notes/") or (rel.startswith("/api/sessions/") and "/notes" in rel)) and fulfil_shared(route):
        return None
    # A session's helper models: the shared host's answer, the choice it was given, for reads and writes.
    if rel.startswith("/api/sessions/") and rel.endswith("/subagent-models") and fulfil_shared(route):
        return None
    # Its quick agent's models, and the quick agents a running call looks for its helper among.
    if rel.startswith("/api/sessions/") and rel.endswith(("/quick-models", "/quick-agents")) and fulfil_shared(route):
        return None
    # Settings → Models and providers: a provider's connection test, and Approvals' standing project rules,
    # are the shared host's answers.
    if rel.startswith("/api/providers/") and rel.endswith("/test") and fulfil_shared(route):
        return None
    if rel.startswith("/api/projects/") and "/approval-rules" in rel and fulfil_shared(route):
        return None
    if rel.startswith(("/api/calendar", "/api/planner")):
        # A recipe's ``calendar_empty`` flag draws the planner with nothing on it.
        CALENDAR.empty = bool(getattr(stub, "calendar_empty", False))
        if fulfil_shared(route):
            return None
    if rel.startswith("/api/proposals"):
        # A recipe's ``proposals_empty`` flag answers the list with nothing, and so does the empty inbox's scene:
        # a waiting proposal is an inbox entry too.
        PROPOSALS.empty = bool(getattr(stub, "proposals_empty", False) or getattr(stub, "inbox_empty", False))
        if fulfil_shared(route):
            return None
    # A chat's goal answers its pause, resume and clear with the goal as it now stands, which the strip
    # draws at once; a bare "ok" from the catch-all below would leave the strip saying what it said before.
    if (rel == "/api/goals" or (rel.startswith("/api/sessions/") and rel.split("/")[4:5] == ["goal"])) and fulfil_shared(route):
        return None
    # Atlas answers its writes by what was sent (a drop, a patch, an undo), so they go to its stub
    # before the catch-all below that answers every other write with a bare "ok".
    if rel.startswith("/api/atlas/") and fulfil_shared(route):
        return None
    if rel.startswith("/api/sessions/") and rel.split("/")[3] in ATLAS.chat_messages:
        # The assistant's session: an ordinary chat whose messages the Atlas stub keeps and answers.
        sid = rel.split("/")[3]
        tail = "/".join(rel.split("/")[4:])
        if tail == "" and request.method == "GET":
            return respond(route, detail(S6) | {"id": sid, "title": "Atlas", "model": "claude-opus-5", "messages": ATLAS.chat_messages[sid], "subagents": [], "services": [], "metadata": {"atlas": True}})
        if tail == "messages" and request.method == "POST":
            posted = json.loads(request.post_data or "{}")
            return respond(route, ATLAS.chat_post(sid, str(posted.get("text", ""))))
        if tail == "subagents" and request.method == "GET":
            # Its helpers, drawn under the conversation: one at work on the operator's machine, one done in the container.
            return respond(route, {"subagents": ATLAS.helpers()})
    if request.method == "POST" and rel.startswith("/api/sessions/") and "/files/" in rel and rel.rsplit("/", 1)[-1] in FILE_OPS:
        # The Files tab's writes, done to the stub's files so the tree shows what they did.
        answer = file_op(rel.rsplit("/", 1)[-1], json.loads(request.post_data or "{}"))
        return respond(route, answer[1], status=answer[0])
    if request.method != "GET":
        return respond(route, {"ok": True})
    if rel == "/api/events" and getattr(stub, "events", ""):
        # A finite body: the page reads it, reconnects a second later and is handed the same frames,
        # which it recognises by their sequence numbers and does not raise twice.
        return respond(route, stub.events, content_type="text/event-stream")  # type: ignore[attr-defined]
    if rel == "/api/stt/progress":
        # The voice page opens this to hear the engine finish loading; the picker opens it for the
        # download bars. Neither needs anything to happen here — what is true now is on /api/companion/voice.
        over = getattr(stub, "voice_over", None) or {}
        load = {"kind": "engine", "state": over.get("state", VOICE["stt"]["state"]), "model": VOICE["stt"]["local"]["model"], "loaded_in_ms": over.get("loaded_in_ms", VOICE["stt"]["loaded_in_ms"]), "error": ""}
        return respond(route, f"data: {json.dumps(load)}\n\n", content_type="text/event-stream")
    if rel == "/api/tts/progress":
        # The voice page opens this to hear the voice finish being built; the picker opens it for the
        # download bars. The same two-source shape the recognition stream has.
        over = getattr(stub, "voice_tts", None) or {}
        load = {"kind": "engine", "state": over.get("state", VOICE["tts"]["state"]), "voice": "ru-dmitri", "loaded_in_ms": over.get("loaded_in_ms", VOICE["tts"]["loaded_in_ms"]), "error": ""}
        return respond(route, f"data: {json.dumps(load)}\n\n", content_type="text/event-stream")
    if rel == "/api/companion/stream":
        # The concierge's half of the conversation, canned: the page has no other way into its
        # thinking, delegating and speaking states, and those are three of the five worth a picture.
        return respond(route, "event: hello\ndata: {}\n\n" + getattr(stub, "voice_frames", ""), content_type="text/event-stream")
    if rel.endswith("/stream"):
        return respond(route, "event: hello\ndata: {}\n\n", content_type="text/event-stream")
    if rel == "/api/auth/me":
        if getattr(stub, "signedout", False):
            return respond(route, {"detail": "not signed in"}, status=401)
        return respond(route, {"user_id": 1, "via": "token"})
    if rel == "/api/auth/config":
        return respond(route, {"telegram": None, "pairing": True, "second_factor": bool(getattr(stub, "second_factor", False))})
    if rel == "/api/secrets" or rel.startswith("/api/secrets/"):
        seed_secrets()
    if rel == "/api/auth/totp":
        # On, with two recovery codes spent: the state the Security picture is of.
        return respond(route, {"enabled": True, "enrolling": False, "recovery_left": 8, "enabled_at": "2026-10-01T09:30:00+00:00"})
    if rel == "/api/sessions":
        return respond(route, listing(params.get("view", ["all"])[0]))
    if rel == "/api/doctor":
        return respond(route, DOCTOR)
    if rel == "/api/integrations/health":
        return respond(route, INTEGRATIONS)
    if rel == "/api/services":
        return respond(route, SERVICES_ALL)
    if rel == "/api/sessions/search":
        # The host's search by words and by meaning: a name or a project holding the words, and a few
        # words that mean a chat without being in its name ("budget" is the expense tracker).
        word = params.get("q", [""])[0].strip().lower()
        by_meaning = {"budget": S6, "bread": S1, "invoice": S10}
        found = [s | {"match": {"score": 1.0, "snippet": f"...{word}..."}} for s in SESSIONS if word and (word in s["title"].lower() or word in s["project"].lower() or by_meaning.get(word) == s["id"])]
        return respond(route, {**listing("all"), "sessions": found, "semantic": True, "reason": "ready", "partial": False, "indexing": False})
    if rel.startswith("/api/sessions/"):
        parts = rel.split("/")
        sid = parts[3]
        tail = "/".join(parts[4:])
        if tail.startswith("folders/"):
            # Another folder of the session's project answers under /folders/{id} with the same routes.
            tail = "/".join(tail.split("/")[2:])
        if tail == "":
            return respond(route, detail(sid))
        if tail == "files":
            return respond(route, {"path": params.get("path", [""])[0], "kind": "dir", "entries": FILES[""] + [{"name": "src", "dir": True, "size": 0, "mtime": 0}, {"name": ".env", "dir": False, "size": 24, "mtime": 0}, {"name": "node_modules", "dir": True, "size": 0, "mtime": 0}] if not params.get("path", [""])[0] else file_entries(params["path"][0])})
        if tail == "download":
            p = params.get("path", [""])[0]
            if p in FILE_TEXT:
                return respond(route, FILE_TEXT[p], content_type="text/plain")
            if p.endswith(".png"):
                return respond(route, PHONE_PNG, content_type="image/png")
            return respond(route, NOTES_MD if "NOTES" in p else REPORT_MD, content_type="text/markdown")
        if tail.startswith("sent/") and tail.endswith("download"):
            return respond(route, REPORT_MD, content_type="text/markdown")
        if tail == "tools/timing":
            return respond(route, {"items": [{"name": "Exec", "calls": 9, "errors": 0, "total_ms": 21000, "mean_ms": 2333}, {"name": "Read", "calls": 14, "errors": 0, "total_ms": 900, "mean_ms": 64}]})
        if tail == "steer":
            # What the host holds for the running agent: empty unless a scene puts a written-during-
            # the-run message there, which is the only way the card with its Steer button is drawn.
            return respond(route, getattr(stub, "queued", []) if sid == S1 and getattr(stub, "running", False) else [])
        if tail == "checkpoints":
            return respond(route, {"checkpoints": [], "total": 0, "pruned": False, "pruned_before": None, "removed": 0, "note": "", "keep_days": 30, "keep_last": 50})
        if tail == "tasks":
            return respond(route, session_tasks(sid))
        if tail.startswith("tasks/") and tail.endswith("/log"):
            status, piece = job_log(sid, tail.split("/")[1], urlsplit(url).query)
            return respond(route, piece, status=status)
        if tail == "subagents":
            return respond(route, {"subagents": subagents_of(sid)})
        if tail == "mcp":
            # The bakery's chat has a server it uses and one it left off: the MCP page then shows a
            # server's own "allow all for a while" beside the one-step add under them.
            return respond(route, SESSION_MCP if sid == S1 and route.request.method == "GET" else {"enabled": [], "servers": []})
        if tail == "tools":
            return respond(route, [])
        if tail.startswith("tool-groups"):
            return respond(route, session_tool_groups())
        if tail.startswith(("tool-results/", "widgets/")) and fulfil_shared(route):
            return None
        # The chat's working-tree changes, the panel's Changes tool: the shared host's two files on order-form.
        if (tail.startswith("changes") or tail == "commit") and fulfil_shared(route):
            return None
        return respond(route, {})
    if rel == "/api/usage/speed" and fulfil_shared(route):
        return None
    if rel.startswith("/api/usage/provider/"):
        return respond(route, PROVIDER_USAGE)
    if rel == "/api/usage":
        return respond(route, usage_data())
    if rel == "/api/balance":
        return respond(route, {"balances": {"deepseek": 4.62, "openrouter": 11.08}, "thresholds": [5, 2, 0.5]})
    if rel == "/api/memory/export.zip":
        return route.fulfill(status=200, content_type="application/zip", body=MEMORY.export_zip())
    if rel.startswith("/api/memory"):
        posted = json.loads(request.post_data or "{}") if request.method in ("POST", "PUT", "PATCH") and request.post_data else None
        answered = MEMORY.answer(request.method, rel, posted, urlsplit(url).query)
        if answered is not None:
            return respond(route, answered[1], status=answered[0])
    if rel == "/api/board":
        # ``session=`` is one chat's own board: the tasks that chat created; ``project=`` one project's.
        chat = params.get("session", [""])[0]
        project = params.get("project", [""])[0]
        # A helper works on its leader's board: the host answers a helper's id with the leader's family.
        leader = next((s["metadata"].get("subagent_of") for s in SESSIONS if s["id"] == chat), None) or chat
        family = {leader, *(s["id"] for s in SESSIONS if s["metadata"].get("subagent_of") == leader)}
        listed = [t for t in BOARD if (not chat or t["origin_session_id"] in family) and (not project or t["project_id"] == project)]
        if params.get("include_done", ["0"])[0] != "1":
            listed = [t for t in listed if t["status"] not in ("done", "dropped")]
        return respond(route, listed)
    if rel == "/api/notifications/summary":
        return respond(route, {"unseen": 0, "needs_you": 0} if getattr(stub, "inbox_empty", False) else INBOX_SUMMARY)
    if rel == "/api/notifications":
        # ``inbox_empty`` is a scene: a centre with nothing in it, for the empty state's picture.
        if getattr(stub, "inbox_empty", False):
            return respond(route, {"entries": [], "next_before": None, "summary": {"unseen": 0, "needs_you": 0}})
        return respond(route, {"entries": notifications_view(params.get("view", ["all"])[0]), "next_before": None, "summary": INBOX_SUMMARY})
    if rel == "/api/schedules" or rel.startswith("/api/recurring/"):
        answered = SCHEDULE_HOST.answer(route.request.method, rel, json.loads(route.request.post_data or "{}") if route.request.method in ("POST", "PATCH") else None)
        if answered is not None:
            return respond(route, answered[1], status=answered[0])
    if rel == "/api/projects":
        return respond(route, PROJECTS)
    if rel == "/api/settings":
        return respond(route, SETTINGS)
    if rel == "/api/models/check" and request.method == "POST":
        # Check models: every model answers at once, so the pictures do not move under a press.
        results = {pid: {"state": "ok", "detail": "", "ms": 900, "at": "2026-11-25T12:00:00+00:00"} for pid in SETTINGS["presets"]}
        return respond(route, {"checked_at": "2026-11-25T12:00:00+00:00", "results": results, "health": {pid: {"state": "ok", "detail": "", "check": r} for pid, r in results.items()}})
    if rel == "/api/limits/spend":
        # Settings → Limits reads it for the spend beside each cap; without it the whole section fails to draw.
        return respond(route, {"since": "", "total": {"spent_usd": 3.42, "unmetered": 2, "cap_usd": 0, "reserved_usd": 1.12, "uncertain_usd": 0.35, "reserved_count": 3, "uncertain_count": 1}, "per_provider": {}})
    if rel == "/api/onboarding":
        return respond(route, FRESH if getattr(stub, "fresh", False) else ONBOARDING)
    if rel == "/api/commands":
        return respond(route, [])
    if rel == "/api/skills":
        return respond(route, GATES["/api/skills"])
    if rel == "/api/voice/listen/open":
        # A call opens the local recogniser's stream; the pictures hear nothing in it.
        return respond(route, {"stream": "s-picture", "rate": 16000})
    if rel in ("/api/voice/listen", "/api/voice/listen/close"):
        return respond(route, {"text": "", "final": False, "closed": True})
    if rel == "/api/companion/voice":
        over = getattr(stub, "voice_over", None)
        spoken = getattr(stub, "voice_tts", None)
        body = dict(VOICE)
        if over:
            body["stt"] = {**VOICE["stt"], **over}
        if spoken:
            body["tts"] = {**VOICE["tts"], **spoken}
        return respond(route, body)
    if rel == "/api/tts":
        return respond(route, TTS)
    if rel == "/api/stt":
        return respond(route, STT)
    if rel == "/api/components":
        # The state the owner reported: a portable build with no speech runtime, where the voice
        # pages say the browser is doing the listening and offer the download that changes it.
        if getattr(stub, "nospeech", False):
            missing = dict(COMPONENTS["components"][0], state="missing", installable=True, how="extra",
                           detail_key="comp.detail.speech.missing")
            return respond(route, {**COMPONENTS, "components": [missing, *COMPONENTS["components"][1:]], "busy": ""})
        return respond(route, COMPONENTS)
    if rel == "/api/components/stream":
        # Nothing moves while a picture is taken; the card carries its own frame in the view above.
        return route.fulfill(status=200, content_type="text/event-stream", body=": keepalive\n\n")
    if rel.endswith("/progress"):
        # The two pickers subscribe to a download stream as they mount. Nothing is downloading in a
        # picture, so this is an empty stream rather than an unhandled route the reporter complains
        # about; an empty body would leave the reader in its retry loop for the whole shot.
        return route.fulfill(status=200, content_type="text/event-stream", body=": keepalive\n\n")
    if rel == "/api/asr":
        return respond(route, {"configured": False, "reason": "", "provider": "", "model": "", "max_seconds": 120, "autosend": False})
    if rel == "/api/heartbeat":
        return respond(route, {"enabled": True, "armed": True, "interval_minutes": 60, "active_hours": "08:00-23:00", "preset": "", "effort": "", "max_runs_per_day": 24, "last_run": ago(minutes=35), "runs_today": 9, "session_id": None, "running": False, "file": "/srv/state/HEARTBEAT.md", "text": "Check the services and the board; write to the inbox only when something needs me."})
    if rel == "/api/capabilities":
        return respond(route, CAPABILITIES)
    if rel == "/api/status":
        # About's runtime group as an installation run by its supervisor shows it: the providers signed
        # in, the core's pinned version and the commit the bot runs.
        return respond(route, {"ok": True, "core_version": "2.0.0b9", "providers": ["claude", "opencode", "openrouter"],
                               "supervisor": {"bot": "3f9c2a7e1b4d", "child_running": True}})
    if rel == "/api/system/launcher":
        # The desktop application of the release the pictures are taken for, up to date.
        return respond(route, launcher_state(version="0.25.0"))
    if rel == "/api/push/subscriptions":
        return respond(route, {"subscriptions": PUSH_DEVICES})
    if rel == "/api/notifications/preferences":
        # Quiet at night, pushes for finished work only when urgent, and one project muted until the morning.
        view = notification_preferences(quiet_hours="23:00-07:30", muted_projects={P2: ahead(hours=10)})
        view["preferences"]["matrix"]["run_finished"]["push"] = "urgent"  # type: ignore[index]
        return respond(route, view)
    if fulfil_shared(route):
        return None
    # A route nobody taught this stub about is answered with nothing and reported at the end: the
    # app grows gates (a model, the capabilities) that decide whether a screen is drawn at all, and
    # one harness knowing about them while another does not is how the pictures and the numbers
    # come to describe different apps.
    UNHANDLED.record(rel)
    return respond(route, [])


def _tts_voice(vid, label, language, gender, size, disk, quality, speed, rtf, note, installed=False, selected=False, speakers=(), recommended=()):  # type: ignore[no-untyped-def]
    return {
        "id": vid, "label": label, "kind": "vits", "language": language, "languages": [], "new": False, "gender": gender,
        "size_bytes": size, "disk_bytes": disk, "memory_mb": 120, "sample_rate": 22050,
        "licence": "CC0 (public domain)", "quality": quality, "speed": speed, "rtf": rtf,
        "keeps_up": rtf < 1.0, "note": note, "speakers": list(speakers),
        "recommended_for": list(recommended), "installed": installed, "installed_bytes": disk if installed else 0,
        "selected": selected,
    }


TTS = {
    "models": [
        dict(_tts_voice("multi-supertonic", "Supertonic 3 (Russian and 30 more, 10 styles)", "ru", "mixed",
                        128_774_318, 145_316_356, 90, 61, 0.175,
                        "The best Russian here, and the fastest: forty-four kilohertz, ten voices in one download.",
                        speakers=tuple(f"Style {n}" for n in range(1, 11)), recommended=("ru",)),
             kind="supertonic", sample_rate=44100, memory_mb=256, new=True,
             languages=["ru", "en", "de", "es", "fr", "it", "pl", "pt", "uk"],
             licence="OpenRAIL-M (use restrictions apply)"),
        _tts_voice("ru-dmitri", "Dmitri (Russian)", "ru", "male", 21_129_441, 36_577_368, 74, 53, 0.219,
                   "A clear male Russian, four times faster than speech.", installed=True, selected=True),
        _tts_voice("ru-irina", "Irina (Russian)", "ru", "female", 21_149_417, 36_577_296, 73, 39, 0.337,
                   "The female Russian voice. Warm and unhurried.", installed=True),
        _tts_voice("en-amy", "Amy (American English)", "en", "female", 21_028_122, 36_679_476, 72, 57, 0.195,
                   "Twenty megabytes, five times faster than speech.", recommended=("en",)),
        dict(_tts_voice("en-kokoro", "Kokoro (English, 11 voices)", "en", "mixed", 319_625_534, 369_315_617, 92, 21, 0.692,
                        "The most natural English here, and the largest download.",
                        speakers=("af", "af_bella", "am_adam", "bf_emma", "bm_george")),
             kind="kokoro", sample_rate=24000, licence="Apache-2.0", memory_mb=620),
        _tts_voice("de-thorsten", "Thorsten (German)", "de", "male", 20_949_833, 36_577_367, 76, 60, 0.183,
                   "The German voice most German projects use.", recommended=("de",)),
        _tts_voice("fr-siwis", "Siwis (French)", "fr", "female", 20_914_888, 36_577_449, 73, 59, 0.189,
                   "A steady French, quick enough that nothing waits for it.", recommended=("fr",)),
    ],
    "languages": ["de", "en", "es", "fr", "it", "pl", "pt", "ru", "uk"],
    "selected": "ru-dmitri",
    "disk_bytes": 73_154_664,
    "root": "/srv/state/models/tts",
    "engine_installed": True,
    "recommended": {"de": "de-thorsten", "en": "en-amy", "fr": "fr-siwis", "ru": "multi-supertonic"},
    "state": {
        "voice": "ru-dmitri", "label": "Dmitri (Russian)", "language": "ru", "speaker": "", "speed": 1.0,
        "threads": 2, "installed": True, "active": True, "engine_installed": True, "state": "ready",
        "error": "", "loaded": "ru-dmitri", "encoder": True,
    },
}

STT = {
    "models": [{
        "id": "gigaam-ru", "label": "GigaAM v3 Russian", "kind": "nemo_transducer", "streaming": False,
        "languages": ["ru"], "language_count": 1, "size_bytes": 170_197_019, "disk_bytes": 178_000_000,
        "memory_mb": 380, "licence": "MIT", "accuracy": 91, "speed": 94,
        "note": "The best Russian here, and it writes the punctuation itself.", "url": "",
        "recommended_for": ["ru"], "verified": True, "detects_language": True,
        "installed": True, "installed_bytes": 178_000_000, "selected": True,
    }],
    "languages": ["en", "ru"], "selected": "gigaam-ru", "disk_bytes": 178_000_000,
    "root": "/srv/state/models/stt", "language": "auto", "threads": 2, "engine_installed": True,
    "decoders": {"opus": True, "any": False}, "recommended": {"ru": "gigaam-ru"},
}


UNHANDLED = Unhandled()
HARNESSES = HarnessesStub()

# ---- the shots ----------------------------------------------------------------------------

DESK = {"width": 1440, "height": 900}
PHONE = {"width": 390, "height": 844}


# The handful of words these helpers click on, in the language the run is in. Everything else is
# picked by class or by data, which no translation moves.
WORDS = {
    "en": {"steps": "8 steps", "about.core": "Core", "panel": "Panel", "access": "Access", "actions": "Session actions", "details": "Details", "role": "Writes the delivery page",
           "permission": "waiting for permission · 1 min", "answer": "Answer", "checkout": "Checkout page", "q.note": "like last spring",
           "queued": "Then put the opening hours from the shop calendar in the footer.", "steered": "Keep the old prices on the archive page.",
           "project.name": "ESP32 firmware", "agent.link": "Agent link…",
           "agent.name": "Night watch", "agent.task": "Every morning, read the night's log of the shop and tell me about new errors. Count them like this:",
           "settings.find": "subagent", "markup.note": "bigger",
           "block.ask": "Check the menu at a phone's width as well.", "block.reason": "the operator asked to check the menu, not to publish it",
           "block.said": "The auto-review stopped the push; the card under this has Allow anyway if you want it out.",
           "ask.ask": "Put the new menu on the shop's site.", "ask.reason": "a host outside the allowlist: shop"},
    "ru": {"steps": "8 шагов", "about.core": "Ядро", "panel": "Панель", "access": "Доступ", "actions": "Действия с сессией", "details": "Сведения", "role": "Пишет страницу доставки",
           "permission": "ждёт разрешения · 1 мин", "answer": "Ответить", "checkout": "Оформление заказа", "q.note": "как прошлой весной",
           "queued": "Потом добавь в подвал часы работы из календаря магазина.", "steered": "На странице архива оставь старые цены.",
           "project.name": "Прошивка ESP32", "agent.link": "Ссылка для агента…",
           "agent.name": "Ночной дозор", "agent.task": "Каждое утро читай ночной лог магазина и сообщай о новых ошибках. Считай их так:",
           "settings.find": "субагент", "markup.note": "крупнее",
           "block.ask": "Проверь меню ещё и на ширине телефона.", "block.reason": "оператор просил проверить меню, а не публиковать его",
           "block.said": "Автопроверка остановила публикацию; на карточке ниже есть «Разрешить всё равно», если она всё-таки нужна.",
           "ask.ask": "Выложи новое меню на сайт магазина.", "ask.reason": "адрес вне разрешённого списка: shop"},
}


SESSION_MCP = {"enabled": ["github"], "servers": [
    {"name": "github", "description": "Issues and pull requests", "connected": True, "error": None, "tools": ["list_issues", "get_issue", "create_pull_request", "add_comment"], "state": "ready", "catalog_revision": 1, "last_error_code": None, "in_flight": 0},
    {"name": "sentry", "description": "Errors from the shop's checkout", "connected": False, "error": None, "tools": [], "state": "disabled", "catalog_revision": 0, "last_error_code": None, "in_flight": 0},
]}


def word(key: str) -> str:
    return WORDS[LANG][key]


def shot(page: Page, name: str, route: str, *, wait: str = ".screen, .chat, .ph-page", settle: int = 900, before=None, full: bool = False) -> None:  # type: ignore[no-untyped-def]
    page.goto(f"{BASE}/{route}{'&' if '?' in route else '?'}token=t&scheme=dark&lang={LANG}")
    page.wait_for_selector(wait, timeout=15000)
    if before:
        before(page)
    page.wait_for_timeout(settle)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("wrote", name)


# Four chats in the split view, a helper among them, the bakery chat focused with its panel beside the grid.
SPLIT = {"columns": [{"panes": [S1], "width": 0.4, "split": 0.5}, {"panes": [S2, S12], "width": 0.3, "split": 0.55}, {"panes": [S3], "width": 0.3, "split": 0.5}], "focus": S1, "zoom": None}


def split_shot(page: Page, **kwargs) -> None:  # type: ignore[no-untyped-def]
    """The split view. Its arrangement is the window's own storage: put there before the address is
    opened, and taken away after, so the pictures that follow show a chat alone."""
    page.evaluate(f"() => sessionStorage.setItem('daedalus.split', {json.dumps(json.dumps(SPLIT))})")
    shot(page, "split", f"agents/{S1}", **kwargs)
    page.evaluate("() => sessionStorage.removeItem('daedalus.split')")


SILENT_MIC = """
(() => {
  const devices = navigator.mediaDevices;
  if (!devices) return;
  devices.getUserMedia = async () => {
    const audio = new AudioContext();
    const sink = audio.createMediaStreamDestination();
    const tone = audio.createOscillator();
    const mute = audio.createGain();
    mute.gain.value = 0;
    tone.connect(mute).connect(sink);
    tone.start();
    return sink.stream;
  };
})();
"""
"""A microphone that hears nothing. The fake capture device beeps, and on a call a beep while an
answer is being read out is the operator talking over it: a check of playback opens the call on this
instead, so what it measures is the speaker and not a barge-in it did not ask for."""


def call(page: Page) -> None:
    """Start a call on the companion's page: the orb in the middle and the microphone open.

    The page opens on its transcript and reads answers aloud only on a call, so every picture and
    check of the voice half starts by pressing Call, as the operator does."""
    page.wait_for_selector(".voice-compose-btn", timeout=15000)
    if page.locator(".voice-compose-btn.hangup").count() == 0:
        page.wait_for_selector(".voice-compose-btn.mic:not([disabled])", timeout=15000)
        page.locator(".voice-compose-btn.mic").click()
    page.wait_for_selector(".voice-stage", timeout=15000)


def stage(page: Page) -> None:
    """Put the orb in the middle without starting a call: the view a picture of the stage wants."""
    # The page opens on its transcript once it knows the conversation's session, which can be a
    # moment after the orb was first drawn: waited for, so the orb is not clicked away by that switch.
    try:
        page.wait_for_selector(".voice-read", timeout=8000)
    except Exception:  # noqa: BLE001 — an installation with no conversation yet opens on the orb
        pass
    # The orb without a call has no button of its own any more — Call opens the microphone with it —
    # so the page's own key is used. Pressed again if the first press is swallowed by a render in
    # flight, which a loaded machine showed once in a full run.
    for _ in range(3):
        if page.locator(".voice-read").count() == 0:
            break
        # A click first: the browser lets a page make a sound only after a gesture, the button this
        # used to press was one, and the key alone left the playback checks two clips short.
        # On the name, which does nothing: the state line under it holds the agents' key.
        page.locator(".pagehead h1").click()
        page.evaluate("document.activeElement && document.activeElement.blur()")
        page.keyboard.press("t")
        try:
            page.wait_for_selector(".voice-stage", timeout=5000)
        except Exception:  # noqa: BLE001 — tried again, and the wait below reports a page that never switches
            continue
    page.wait_for_selector(".voice-stage", timeout=15000)


def expand_steps(page: Page) -> None:
    page.get_by_text(word("steps")).first.click()
    page.wait_for_timeout(600)
    # Scroll like a hand does: the timeline follows the newest content only until the reader scrolls.
    box = page.locator(".chat-scroll").bounding_box()
    assert box
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, -4000)
    page.wait_for_timeout(400)


def open_tool(page: Page, tab: str, scope: str = ".panel") -> None:
    """A tool of the panel on screen: its tab when it is open, else the "+" menu's row for it."""
    tab_button = page.locator(f"{scope} .panel-tab[data-tab='{tab}']")
    if tab_button.count():
        tab_button.first.click()
    else:
        page.locator(f"{scope} .panel-add").first.click()
        page.locator(f".panel-tools [data-tool='{tab}']").first.click()
    page.wait_for_selector(f"{scope} .panel-tab.on[data-tab='{tab}']", timeout=5000)


def open_panel_files(page: Page) -> None:
    """The panel on its Files tab: the workspace browser beside the conversation."""
    open_tool(page, "files")
    page.wait_for_selector(".panel-files .filerow", timeout=5000)


def open_panel_preview(page: Page) -> None:
    """A file opened from Files: the panel switches to Preview, with the breadcrumb and the history buttons."""
    open_panel_files(page)
    page.locator(".panel-files .filerow .title", has_text="NOTES.md").click()
    page.wait_for_selector(".panel-body.tab-preview .preview-doc", timeout=5000)


def phone_tool(page: Page, tile: str) -> None:
    """On a phone the session's tools are tiles in the ⋮ sheet of its bar: open it and take one."""
    page.locator(".ph-chat-top button[aria-haspopup='menu']").first.click()
    page.locator(f".ph-session-menu [data-tile='{tile}']").click()


def open_phone_panel(page: Page) -> None:
    """On a phone the tools open as a full sheet from the session's action menu."""
    phone_tool(page, "files")
    page.wait_for_selector(".panel-sheet .panel-tab.on[data-tab='files']", timeout=5000)
    page.wait_for_selector(".panel-sheet .filerow", timeout=5000)


def open_inspector(page: Page, section: str, scope: str = ".panel") -> None:
    """Details is an inspector: the facts, then one line a setting, and a press opens that setting in place."""
    open_tool(page, "details", scope)
    page.locator(f"{scope} [data-prop='{section}']").first.click()


def open_tool_groups(page: Page) -> None:
    """The session's Details on its tool groups: which the agent has loaded, which wait on demand."""
    open_inspector(page, "toolgroups")
    page.wait_for_selector(".stgroups .stgroup", timeout=5000)
    page.locator(".stgroups").first.scroll_into_view_if_needed()
    page.wait_for_timeout(300)


def open_phone_tool_groups(page: Page) -> None:
    phone_tool(page, "details")
    page.locator(".panel-sheet [data-prop='toolgroups']").click()
    page.wait_for_selector(".panel-sheet .stgroups .stgroup", timeout=5000)
    page.locator(".panel-sheet .stgroups").first.scroll_into_view_if_needed()
    page.wait_for_timeout(300)


def open_share(page: Page) -> None:
    open_inspector(page, "services")
    page.locator(".service-row").first.locator("button[aria-haspopup='menu']").click()
    page.wait_for_selector(".menu[role='menu']", timeout=5000)
    page.locator(".menu[role='menu'] button", has_text=word("access")).first.click()
    page.wait_for_selector(".access-options", timeout=5000)


def pick_a_model(page: Page) -> None:
    """Walk the flow far enough that the picture shows all three steps with something in them."""
    page.locator(".pickgrid .pick", has_text="OpenRouter").first.click()
    page.wait_for_selector(".modelgrid .pick", timeout=15000)
    page.locator(".modelgrid .pick", has_text="Claude Opus 5").first.click()
    # Picking a model scrolls the page down to how it runs, which left the endpoints out of the
    # picture: the two ways of paying OpenCode side by side are what this page has to show first.
    page.wait_for_timeout(400)
    # A phone's column holds the endpoints one under another, so there it starts at OpenCode Go and
    # Zen is still above the bar at the bottom.
    if (page.viewport_size or {}).get("width", 0) < 600:
        page.locator(".pickgrid .pick", has_text="OpenCode Go").first.evaluate("e => e.scrollIntoView({block: 'start'})")
    else:
        page.evaluate("document.querySelector('.addmodel .step-head').scrollIntoView({block: 'start'})")


def open_drawer(page: Page) -> None:
    """The phone's drawer: the desktop's sidebar — its head, pinned rows, projects and chats, foot."""
    page.locator(".ph-menu:visible").first.click()
    page.wait_for_selector(".ph-drawer-root.open .sidebar .sb-nav", timeout=5000)
    page.wait_for_timeout(400)


def open_more(page: Page) -> None:
    """The drawer's More sheet on a phone: the same launcher as the desktop's, as a sheet."""
    open_drawer(page)
    page.locator(".ph-drawer-root.open [data-nav='menu']").click()
    page.wait_for_selector(".ph-more-sheet", timeout=5000)
    page.wait_for_timeout(300)


def scroll_to_action_rules(page: Page) -> None:
    """The levels grid heads Approvals; the picture is about the grid and its log, from its top."""
    page.locator(".action-rules").evaluate("(card) => card.scrollIntoView({ block: 'start' })")


def scroll_to_accounts(page: Page) -> None:
    """The subscriptions' accounts, from the card's top: the picture is about the rows, not the page's header."""
    page.locator('[data-setting="accounts"]').evaluate("(card) => card.scrollIntoView({ block: 'start' })")


def scroll_to_voices(page: Page) -> None:
    """The settings body scrolls inside itself, so a full-page shot would still show only the top of it.

    The voice catalogue is the second group of the Voice section; bringing its rows into view is what
    makes the picture about the voices rather than about the companion above them.
    """
    page.locator(".cat-row").last.scroll_into_view_if_needed()
    page.wait_for_timeout(400)


def open_new_project(page: Page) -> None:
    """The new-project dialog from the projects page, on an existing folder: the browser with its
    places, a repository chosen, and the line that says what was found about it."""
    open_projects(page)
    page.locator(".projects-new").click()
    page.wait_for_selector(".sheet.np-sheet", timeout=5000)
    page.locator("#project-name").fill(word("project.name"))
    # The folder cards are three in a Docker installation (new, on the host, in the container), and the
    # repository the picture chooses is in the container's projects: picked by place, not by position,
    # which moved when the host became a card of its own.
    page.locator(".np-card[data-place='container']").click()
    page.locator(".fb-place.fb-fav").first.click()
    page.locator(".fb-row", has_text="esp32-door").click()
    page.wait_for_selector(".fb-foot[data-chosen]", timeout=5000)


def open_phone_new_project(page: Page) -> None:
    """The same dialog on a phone, where it fills the screen and the places are a row of chips."""
    page.evaluate("window.dispatchEvent(new CustomEvent('daedalus:new-project', { detail: { kind: 'agents' } }))")
    page.wait_for_selector(".sheet.np-sheet", timeout=5000)
    page.locator("#project-name").fill(word("project.name"))
    # The folder cards are three in a Docker installation (new, on the host, in the container), and the
    # repository the picture chooses is in the container's projects: picked by place, not by position,
    # which moved when the host became a card of its own.
    page.locator(".np-card[data-place='container']").click()
    page.locator(".fb-place.fb-fav").first.click()
    page.locator(".fb-row", has_text="esp32-door").click()


def open_projects(page: Page) -> None:
    """The projects page beside the list already grouped by project: the folders in the column, the table in the conversation's place."""
    # A picture before this one folds the sidebar, and folded there is only the corner's button: unfold it first.
    if not page.locator("nav.sidebar").count():
        page.locator(".sidebar-unfold").click()
    page.locator(".sidebar [data-action='all-projects']").click()
    page.wait_for_selector(".projects-row", timeout=5000)


def open_hire(page: Page) -> None:
    # The team's header also links to the board; hiring is its primary action.
    page.locator(".pagehead-actions .btn.primary").click()
    page.wait_for_selector(".staff-sheet .executor")
    page.locator("#staff-name").fill("Mira")
    page.locator("#staff-role").fill(word("role"))


def open_menu(page: Page) -> None:
    """The More launcher from the sidebar's More row: its search, the Frequent tiles and every destination with its count — over the conversation."""
    page.locator(".sb-pinned-nav [data-nav='menu']").click()
    page.wait_for_selector(".navmenu[role='dialog']", timeout=5000)


def fold_sidebar(page: Page) -> None:
    """The sidebar folded away: the conversation has the window, and a button in its corner brings the sidebar back."""
    page.keyboard.press("Control+\\")
    page.wait_for_timeout(400)


# ---- the voice page in each of its states --------------------------------------------------
#
# Five states, three widths. None of them can be reached by clicking: the page's phase comes from the
# concierge's event stream, from the engine loading a model into memory, and from a microphone. So the
# stream is canned above, the engine state is set on /api/voice, and the microphone is a fake capture
# device the browser is launched with — which also gives the orb a real level to react to.


def sse(*frames: tuple[str, dict]) -> str:
    return "".join(f"event: {name}\ndata: {json.dumps(body)}\n\n" for name, body in frames)


VOICE_STATES: dict[str, dict] = {
    "ready": {"over": {}, "frames": "", "mic": False, "ask": False},
    "loading": {"over": {"state": "loading", "loaded_in_ms": 0}, "frames": "", "mic": False, "ask": False},
    # The other engine loading: the recogniser is ready and listening, and the voice the answer will
    # be read in is still being built, which the page says rather than leaving the operator to find
    # out by not hearing anything.
    "warming": {"over": {}, "tts": {"state": "loading", "loaded_in_ms": 0}, "frames": "", "mic": False, "ask": False},
    "listening": {"over": {}, "frames": "", "mic": True, "ask": False},
    "thinking": {
        "over": {},
        "frames": sse(("status", {"state": "thinking"}), ("partial", {"text": "Looking at the board and the two invoices that came back"})),
        "mic": True,
        "ask": True,
    },
    "delegating": {
        "over": {},
        "frames": sse(("status", {"state": "delegating", "title": "Invoice run"}), ("partial", {"text": "Handing the eleven invoices to an agent of its own"})),
        "mic": True,
        "ask": True,
    },
    "speaking": {
        "over": {},
        "frames": sse(
            ("status", {"state": "idle"}),
            ("say", {"text": "All eleven invoices went out this morning."}),
            ("say", {"text": "Two came back with the wrong VAT line, and I have put both on the board."}),
            ("say", {"text": "Shall I have someone redo them now?"}),
        ),
        "mic": True,
        "ask": True,
    },
}

VOICE_ASKED = "How did the invoice run go?"

# The microphone in the middle of the voice page is the mascot unless the operator switched it to the
# orb, and the pictures are of the page as it opens, so the tap goes to whichever of the two is there.
VOICE_MIC = ".voice-mascot, .voice-orb"


def listening(page: Page) -> None:
    """Open the microphone and say nothing: the state the page spends most of its time in.

    Through Call, as the operator does it: the page opens on its transcript, and the orb the
    microphone used to be clicked on is only in the middle once a call has put it there."""
    call(page)
    page.wait_for_timeout(900)


def talking(page: Page) -> None:
    """Open the microphone and ask something, the way a hand does.

    The wait in the middle is not padding. The canned event stream is a finite body, so the page
    reads it, reaches the end and reconnects a second later — and asking something clears the answer
    on the screen. Asking after the first delivery and shooting before the third is what leaves
    exactly one answer under exactly one question.
    """
    call(page)
    page.wait_for_timeout(1200)
    page.fill(".voice-compose .field", VOICE_ASKED)
    page.locator(".voice-compose button[type=submit]").click()


def reading(page: Page) -> None:
    """Ask something, then open the transcript of this very conversation while it is being answered.

    The stage's own Transcript button, found by its class: the page is photographed in two languages.
    """
    talking(page)
    page.wait_for_timeout(900)
    page.locator(".voice-to-transcript").click()
    page.wait_for_selector(".voice-read .chat-scroll", timeout=15000)


def reading_agent(page: Page) -> None:
    """The same, for one of the agents the concierge started: its transcript, the conversation kept."""
    talking(page)
    page.wait_for_timeout(900)
    # On a phone the agents are a sheet opened from the header rather than a column.
    if not page.locator(".voice-agent").first.is_visible():
        page.locator(".companion-agents-key").click()
        page.wait_for_selector(".voice-agents-sheet .voice-agent", timeout=5000)
    page.locator(".voice-agent").first.click()
    page.wait_for_selector(".voice-read .chat-scroll", timeout=15000)


# The two views that are not a state of the orb but a change of what is in the middle of the page.
# Both are taken mid-answer, because the whole point of them is that the answer is still being read.
VOICE_VIEWS = {"transcript": reading, "agent": reading_agent}


def voice_shots(page: Page, prefix: str) -> None:
    for name, plan in VOICE_STATES.items():
        stub.voice_over = plan["over"]  # type: ignore[attr-defined]
        stub.voice_tts = plan.get("tts")  # type: ignore[attr-defined]
        stub.voice_frames = plan["frames"]  # type: ignore[attr-defined]
        before = talking if plan["ask"] else listening if plan["mic"] else None
        shot(page, f"{prefix}{name}", "companion", settle=1000, before=before)
    stub.voice_over = {}  # type: ignore[attr-defined]
    stub.voice_tts = None  # type: ignore[attr-defined]
    stub.voice_frames = VOICE_STATES["speaking"]["frames"]  # type: ignore[attr-defined]
    for name, before in VOICE_VIEWS.items():
        shot(page, f"{prefix}{name}", "companion", settle=1200, before=before)
    stub.voice_over = None  # type: ignore[attr-defined]
    stub.voice_tts = None  # type: ignore[attr-defined]
    stub.voice_frames = ""  # type: ignore[attr-defined]


FAKE_MEDIA = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"]


def run_voice() -> int:
    """Only the voice page, in every state, at the three widths that have to hold it."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, args=FAKE_MEDIA)
        for prefix, viewport, mobile in (
            ("voice-", {"width": 1440, "height": 900}, False),
            ("voice-wide-", {"width": 2560, "height": 1300}, False),
            ("voice-phone-", {"width": 390, "height": 844}, True),
        ):
            context = browser.new_context(viewport=viewport, color_scheme="dark", is_mobile=mobile, has_touch=mobile, permissions=["microphone"])
            page = context.new_page()
            page.route("**/api/**", stub)
            voice_shots(page, prefix)
            context.close()
        browser.close()
    return UNHANDLED.report()


def agents_shots() -> int:
    """The Agents screen at the three widths, in both of the two states a folder has.

    Collapsed is how the screen opens: the folders of the projects, the concierge's first with its
    mic, and the free agents under them. Expanded is every folder open, which is the case the reader
    asks for one folder at a time and the picture shows all at once.
    """
    open_keys = [p["id"] for p in PROJECTS] + ["\u0000free"]
    out = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        for prefix, viewport, mobile in (
            ("agents-phone-", PHONE, True),
            ("agents-", DESK, False),
            ("agents-wide-", {"width": 2560, "height": 1300}, False),
        ):
            for state in ("collapsed", "expanded"):
                context = browser.new_context(viewport=viewport, device_scale_factor=2 if not mobile else 3, color_scheme="dark", is_mobile=mobile, has_touch=mobile)
                script = "" if state == "collapsed" else " ".join(f"localStorage.setItem('daedalus.folder.{k}', '1');" for k in open_keys)
                context.add_init_script("try { " + script + " } catch (e) {}")
                page = context.new_page()
                page.route("**/api/**", stub)
                # A phone's folders are the Chats page's project sections (open unless closed by hand).
                if mobile:
                    shot(page, f"{prefix}{state}", "agents?view=chats", wait=".list-row")
                else:
                    shot(page, f"{prefix}{state}", "agents", wait=".sb-row")
                context.close()
        browser.close()
    return out or UNHANDLED.report()


def workspace_shots(page: Page) -> None:
    """The tree and rich documents, all from the small file fixtures shared with the checks."""
    from urllib.parse import quote
    for name, path, selector in [
        ("session-preview-code", "src/main.py", ".source-view"),
        ("session-preview-html", "site/index.html", ".html-frame"),
        ("session-preview-json", "data/sample.json", ".json-tree"),
        ("session-preview-diff", "change.diff", ".patch-view"),
    ]:
        shot(page, name, f"agents/{S1}?panel=preview&path={quote(path)}", wait=selector, settle=500)

    def open_code_tree(p: Page) -> None:
        p.locator('.explorer-tree [data-path="src"]').click()
        p.locator('.explorer-tree [data-path="data"]').click()
        p.locator('.explorer-tree [data-path="src/main.py"] .title').click()
        p.wait_for_selector(".panel-body.split .source-view")

    page.set_viewport_size({"width": 2560, "height": 1400})
    # The tree stands beside the file only in a panel 720 px wide or more, which the default (at most
    # 520) never is: the picture is of a panel the operator dragged wide.
    page.evaluate("() => localStorage.setItem('daedalus.width.panel', '1100')")
    shot(page, "session-explorer-wide", f"agents/{S1}?panel=files", wait=".explorer-tree [data-path='src']", before=open_code_tree)
    page.evaluate("() => localStorage.removeItem('daedalus.width.panel')")
    page.set_viewport_size(DESK)


def run_workspace() -> int:
    """Retake the conversation and file surfaces without changing unrelated screenshots."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        desk.add_init_script("try { localStorage.setItem('daedalus.session.panel', 'details'); localStorage.setItem('agents.groupBy', 'workspace'); } catch (e) {}")
        page = desk.new_page()
        page.route("**/api/**", stub)
        stub.settled = True  # type: ignore[attr-defined]
        shot(page, "session", f"agents/{S1}", wait=".chat-scroll .timeline", before=expand_steps, settle=300)
        stub.settled = False  # type: ignore[attr-defined]
        shot(page, "session-panel-files", f"agents/{S1}", before=open_panel_files)
        shot(page, "session-panel-preview", f"agents/{S1}", before=open_panel_preview)
        workspace_shots(page)
        shot(page, "session-menu", f"agents/{S1}", before=open_menu)
        shot(page, "session-folded", f"agents/{S1}", before=fold_sidebar)
        split_shot(page, settle=1500)
        shot(page, "session-share", f"agents/{S1}", before=open_share)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-session", f"agents/{S1}", wait=".chat-scroll .timeline", before=expand_steps)
        shot(page, "phone-session-panel", f"agents/{S1}", before=open_phone_panel)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_composer() -> int:
    """Retake conversation cards and the voice page that embeds them, in the selected language."""
    result = run_workspace()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, args=FAKE_MEDIA)
        for prefix, viewport, mobile in (
            ("voice", DESK, False),
            ("voice-phone", PHONE, True),
            ("voice-wide", {"width": 2560, "height": 1300}, False),
        ):
            context = browser.new_context(viewport=viewport, device_scale_factor=3 if mobile else 2, color_scheme="dark", is_mobile=mobile, has_touch=mobile, permissions=["microphone"])
            page = context.new_page()
            page.route("**/api/**", stub)
            if prefix != "voice-wide":
                shot(page, "phone-voice" if mobile else "voice", "companion")
            stub.voice_frames = VOICE_STATES["speaking"]["frames"]  # type: ignore[attr-defined]
            for name, before in VOICE_VIEWS.items():
                shot(page, f"{prefix}-{name}", "companion", settle=1200, before=before)
            stub.voice_frames = ""  # type: ignore[attr-defined]
            context.close()
        browser.close()
    return result or UNHANDLED.report()


def open_first_kind(page: Page) -> None:
    """A phone's matrix row, opened into its four channels."""
    page.locator(".nrows .nrow-head").first.click()
    page.wait_for_selector(".nrow.open .nrow-line", timeout=5000)


# The session's terminal dock, as the mock-up drew it: the tests failing in one pane, the dev server in
# the other. The terminal's own text is what the programs print, the same in both languages.
ESC = "\x1b["
def dock_prompt(ok: bool) -> str:
    """The bakery shell's prompt: its dot says how the last command went, as a themed prompt does."""
    return f"{ESC}{32 if ok else 31}m●{ESC}0m {ESC}36mbakery-site{ESC}0m {ESC}34m(main){ESC}0m $ "


def dock_tests(term, id_: str) -> None:  # type: ignore[no-untyped-def]
    """The tests terminal as a shell with integration prints it: each prompt and command marked, so the
    dock shows a dot beside every command and the tab takes the last one's colour."""
    term.shell_prompt(id_, dock_prompt(True))
    term.shell_command(id_, "git status -s", [f" {ESC}33mM{ESC}0m src/pages/checkout.tsx", f" {ESC}33mM{ESC}0m src/lib/cart.ts", f"{ESC}31m??{ESC}0m src/pages/checkout.test.tsx"], 0)
    term.shell_prompt(id_, dock_prompt(True))
    term.shell_command(id_, "npm test -- checkout", [
        "",
        f" {ESC}32m✓{ESC}0m the cart adds up the total {ESC}2m(4 ms){ESC}0m",
        f" {ESC}32m✓{ESC}0m an empty cart leads back to the menu {ESC}2m(2 ms){ESC}0m",
        f" {ESC}31m✗ promo code SPRING10{ESC}0m",
        f"   Expected: {ESC}32m1080{ESC}0m",
        f"   Received: {ESC}31m1200{ESC}0m",
        "",
        f" Tests: {ESC}31m1 failed{ESC}0m, {ESC}32m2 passed{ESC}0m, 3 total",
    ], 1)
    term.shell_prompt(id_, dock_prompt(False))


DOCK_DEV = (
    f"\r\n  {ESC}1;32mVITE{ESC}0m {ESC}32mv7.1.4{ESC}0m  ready in {ESC}1m412{ESC}0m ms\r\n\r\n"
    f"  {ESC}32m➜{ESC}0m  {ESC}1mLocal{ESC}0m:   {ESC}36mhttp://127.0.0.1:8124/{ESC}0m\r\n"
    f"  {ESC}2m➜  Network: use --host to expose{ESC}0m\r\n"
    f"{ESC}2m14:02:11{ESC}0m {ESC}36m[vite]{ESC}0m hmr update /src/pages/checkout.tsx\r\n"
    f"{ESC}2m14:02:19{ESC}0m {ESC}36m[vite]{ESC}0m hmr update /src/lib/cart.ts\r\n"
)


def dock_shots(context, prefix: str = "") -> None:  # type: ignore[no-untyped-def]
    """The dock under the conversation (desktop), or one terminal full screen (phone)."""
    from terminal_stub import TerminalStub, dock_state

    term = TerminalStub(S1)
    term.add("d1tests00000", title="bash · bakery-site")
    term.add("d2devsrv0000", title="npm run dev", busy=True)
    dock_tests(term, "d1tests00000")
    term.emit("d2devsrv0000", DOCK_DEV)
    page = context.new_page()
    page.route("**/api/**", stub)
    term.install(page)
    # The DOM renderer: under an emulated device scale factor Chromium reports the canvas's device
    # pixels at scale 1, and the WebGL renderer, which sizes itself from them, draws doubled glyphs.
    page.add_init_script("try { localStorage.setItem('daedalus.term.renderer', 'dom'); } catch (e) {}")
    if prefix:
        # A phone has no dock: the header's list opens a terminal over the whole screen.
        page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".chat-scroll .timeline", timeout=15000)
        phone_tool(page, "terminal")
        page.locator(".term-sheet .term-sheet-row").first.click()
        page.wait_for_selector(".term-full .term-view[data-state='live']", timeout=15000)
        page.wait_for_timeout(900)
        page.screenshot(path=str(OUT / "phone-session-terminal.png"))
        print("wrote phone-session-terminal")
    else:
        page.add_init_script(dock_state(S1, ["d1tests00000", "d2devsrv0000"], split="d2devsrv0000", height=330))
        page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".term-dock.open .term-view[data-state='live']", timeout=15000)
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUT / "session-dock.png"))
        print("wrote session-dock")
        # The dock's state is the context's, not this page's: left in place it opened an empty dock,
        # its terminals unknown to the general stub, under every later picture of this session.
        page.evaluate(f"() => localStorage.removeItem('daedalus.dock.{S1}')")
    page.close()


def terminals_fleet():  # type: ignore[no-untyped-def]
    """The Terminals screen as the mock-up drew it: failing tests and a dev server in a conversation, two
    staff members (one on the host, waiting for permission), htop nobody watches, and a psql that ended.
    The rows are what the programs print, the same in both languages; the owners and the staff member's
    status are the app's words, in the run's language. Each running one carries what its status line
    reads: the branch of its folder, a shell's last command, and a staff member's CLI with its model,
    context, cache and spend (Naya's CLI reported no window, so her line has a count and no meter)."""
    from terminal_stub import TerminalStub, run

    term = TerminalStub(S1)
    term.add("m1tests00000", title="bash · bakery-site", owner_kind="session", owner_label=word("checkout"), project_id=P1, created_at=ago(minutes=2),
             preview=[[run(" ✗", 1), run(" promo code SPRING10")], [run("   Expected: "), run("1080", 2)], [run("   Received: "), run("1200", 1)],
                      [run(" Tests: "), run("1 failed", 1), run(", "), run("2 passed", 2)], [run("bakery-site", 2), run(" $ ")]])
    term.terms["m1tests00000"].cwd = "/home/operator/work/bakery-site"
    term.terms["m1tests00000"].git = {"branch": "checkout-promo", "detached": False, "dirty": True}
    term.terms["m1tests00000"].last_command = {"command": "npm test -- checkout", "exit_code": 1, "at": ago(minutes=1)}
    term.add("m2devsrv0000", title="npm run dev", owner_kind="session", owner_label=word("checkout"), project_id=P1, created_at=ago(minutes=38),
             preview=[[run("14:02:11 ", 8), run("[vite]", 6), run(" hmr update /src/pages/checkout.tsx")], [run("14:02:19 ", 8), run("[vite]", 6), run(" hmr update /src/lib/cart.ts")],
                      [run("14:03:40 ", 8), run("[vite]", 6), run(" page reload")], [run("14:05:02 ", 8), run("[vite]", 6), run(" hmr update /src/lib/cart.ts")]])
    term.terms["m2devsrv0000"].cwd = "/home/operator/work/bakery-site"
    term.terms["m2devsrv0000"].git = {"branch": "checkout-promo", "detached": False, "dirty": True}
    term.add("m3claude0000", title="Ira · Claude Code", owner_kind="staff", owner_id="st-ira", owner_label="Ira", project_id=P1, created_at=ago(minutes=64),
             preview=[[run("⏺", 7), run(" Update(src/lib/cart.ts)")], [run("  ⎿ ", 8), run(" Updated with "), run("6 additions", 2)], [run("⏺", 7), run(" Bash(npm test -- checkout)")],
                      [run("  ⎿ ", 8), run(" ✓ 3 passed", 2)], [run("✻ Thinking…", 3), run(" (esc to interrupt)", 8)]])
    term.terms["m3claude0000"].cwd = "/home/operator/work/bakery-site/.agents/worktrees/ira"
    term.terms["m3claude0000"].agent = terminal_agent("claude", model="opus", effort="high", state="working", usage=agent_usage(context=61_000, window=200_000, input_tokens=412_000, cached=371_000, output=18_400, cost=2.84))
    term.terms["m3claude0000"].git = {"branch": "staff/ira", "detached": False, "dirty": True}
    term.add("m4opencode00", title="Naya · OpenCode", env="host", owner_kind="staff", owner_id="st-naya", owner_label="Naya", project_id=P1, created_at=ago(minutes=12),
             activity={"label": word("permission"), "level": "warn", "action": {"label": word("answer"), "path": "/app/inbox"}},
             preview=[[run("△ Permission required", 3)], [run("  bash: "), run("npm install grammy", 7, b=True)], [run("  cwd ~/work/bakery-bot", 8)], [], [run(" Allow once ", inv=True), run("  Always  Reject")]])
    term.terms["m4opencode00"].cwd = "/home/operator/work/bakery-bot"
    term.terms["m4opencode00"].agent = terminal_agent("opencode", model="kimi-k2", effort=None, state="waiting", status="permission", waiting_for="bash: npm install grammy",
                                                     usage=agent_usage(context=23_500, window=None, input_tokens=96_000, cached=52_000, output=4_100, cost=0.31, source="metered"))
    term.terms["m4opencode00"].git = {"branch": "bot-commands", "detached": False, "dirty": False}
    term.add("m5htop000000", title="htop", env="host", owner_kind="free", owner_id="", cwd="~", clients=0, last_input_at=ago(hours=1), created_at=ago(hours=3),
             preview=[[run("  1", 6), run("["), run("|||||||", 2), run("        34%]", 8)], [run("  2", 6), run("["), run("||||", 2), run("           18%]", 8)],
                      [run("  Mem", 6), run("["), run("|||||||||", 2), run("||", 4), run("  9.1G/31G]", 8)], [run("  Load average: ", 8), run("3.12 2.80 2.41")]])
    term.add("m6psql000000", title="psql · orders", owner_kind="project", owner_id=P1, owner_label="Bakery site", project_id=P1,
             status="exited", exit_code=0, exited_at=ago(minutes=20), preview=[[run("orders=# \\q")], [run("[process exited · code 0]", 8)]])
    return term


# The Terminals pages are shot in the app theme THEME names (one of appearance.ts's ids), so one run
# per theme shows that the page follows whichever theme the reader picked; empty keeps the default.
THEME = os.environ.get("THEME", "")


def themed(page: Page) -> None:
    if THEME:
        page.add_init_script(f"try {{ localStorage.setItem('daedalus.appearance', JSON.stringify({{follow: false, theme: {json.dumps(THEME)}}})); }} catch (e) {{}}")


def terminals_shots(context, prefix: str = "") -> None:  # type: ignore[no-untyped-def]
    """The Terminals page: the list beside two live panes, the tests and the dev server (desktop), or the
    cards by project (phone)."""
    from terminal_stub import load_answer

    term = terminals_fleet()
    term.load = load_answer(total_gb=62, used_gb=21, terminals_gb=2.1, likely_mb=640)
    if not prefix:
        term.terms["m2devsrv0000"].busy = True
        dock_tests(term, "m1tests00000")
        term.emit("m2devsrv0000", DOCK_DEV)
    page = context.new_page()
    page.route("**/api/**", stub)
    term.install(page)
    themed(page)
    if prefix:
        page.goto(f"{BASE}/terminals?token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".ph-tcard .ph-tcard-term", timeout=15000)
    else:
        page.add_init_script("try { localStorage.setItem('daedalus.term.renderer', 'dom'); } catch (e) {}")
        page.goto(f"{BASE}/terminals/m1tests00000?layout=2&panes=m1tests00000,m2devsrv0000&token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".tp-list .tp-row", timeout=15000)
        page.wait_for_selector(".term-view[data-state='live']", timeout=15000)
    page.wait_for_timeout(1200)
    page.screenshot(path=str(OUT / f"{prefix}terminals.png"))
    print(f"wrote {prefix}terminals")
    page.close()


WS_CLAUDE = (
    f"{ESC}37m⏺{ESC}0m Update(src/lib/cart.ts)\r\n  {ESC}2m⎿{ESC}0m  Updated with {ESC}32m6 additions{ESC}0m\r\n"
    f"{ESC}37m⏺{ESC}0m Bash(npm test -- checkout)\r\n  {ESC}2m⎿{ESC}0m  {ESC}32m✓ 3 passed{ESC}0m\r\n\r\n"
    f"{ESC}33m✻ Thinking…{ESC}0m {ESC}2m(esc to interrupt){ESC}0m\r\n"
)
WS_OPENCODE = (
    f"{ESC}33m△ Permission required{ESC}0m\r\n  bash: {ESC}1mnpm install grammy{ESC}0m\r\n  {ESC}2mcwd ~/work/bakery-bot{ESC}0m\r\n\r\n"
    f"{ESC}7m Allow once {ESC}0m  Always  Reject\r\n"
)


def terminals_workspace_shots(context, prefix: str = "") -> None:  # type: ignore[no-untyped-def]
    """The page with four live panes in a 2 × 2 grid with mixed states — tests that failed, a dev
    server, a staff member working and one waiting for permission (desktop); the same four as one pane
    at a time with the switcher (phone)."""
    term = terminals_fleet()
    term.terms["m2devsrv0000"].busy = True
    term.terms["m3claude0000"].activity = {"status": "working", "label": "", "level": "ok"}
    dock_tests(term, "m1tests00000")
    term.emit("m2devsrv0000", DOCK_DEV)
    term.emit("m3claude0000", WS_CLAUDE)
    term.emit("m4opencode00", WS_OPENCODE)
    page = context.new_page()
    page.route("**/api/**", stub)
    term.install(page)
    themed(page)
    page.add_init_script("try { localStorage.setItem('daedalus.term.renderer', 'dom'); } catch (e) {}")
    page.goto(f"{BASE}/terminals/m1tests00000?layout=4&panes=m1tests00000,m2devsrv0000,m3claude0000,m4opencode00&token=t&scheme=dark&lang={LANG}")
    page.wait_for_selector(".term-view[data-state='live']", timeout=15000)
    page.wait_for_timeout(1500)
    page.screenshot(path=str(OUT / f"{prefix}terminals-workspace.png"))
    print(f"wrote {prefix}terminals-workspace")
    page.close()


def run_terminals() -> int:
    """Only the Terminals screen and the More sheet that leads to it on a phone (``ONLY=terminals``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        terminals_shots(desk)
        terminals_workspace_shots(desk)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        terminals_shots(phone, "phone-")
        terminals_workspace_shots(phone, "phone-")
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-more", "agents", before=open_more)
        phone.close()
        browser.close()
    return UNHANDLED.report()


INBOX_READY = ".inbox-split, .ph-page"


def open_inbox_entry(page: Page, notice: int) -> None:
    """The entry's row pressed: its reading pane beside the list, with the buttons that answer it."""
    page.locator(f".inbox-row[data-notice='{notice}']").click()
    page.wait_for_selector(f".inbox-pane[data-item='n{notice}']", timeout=5000)


def open_inbox_proposal(page: Page, proposal: str) -> None:
    page.locator(f".inbox-row[data-proposal='{proposal}']").click()
    page.wait_for_selector(f".inbox-pane[data-item='p{proposal}']", timeout=5000)


def open_inbox_tab(page: Page, tab: str) -> None:
    """One of the header's views: all, needs, problems or done."""
    page.locator(f".inbox-tabs [data-tab='{tab}']").click()
    page.wait_for_selector(f".inbox-tabs [data-tab='{tab}'].on", timeout=5000)
    page.wait_for_timeout(300)


def raise_toasts(page: Page) -> None:
    """Three notifications arriving while the operator reads another conversation."""
    page.wait_for_selector(".notice-toasts .notice-toast", timeout=10000)
    page.wait_for_timeout(400)
    page.mouse.move(DESK["width"] - 60, DESK["height"] - 60)  # a hand on the stack keeps it still


def run_notifications() -> int:
    """The toasts and the Inbox as the centre, on a desktop and on a phone."""
    OUT.mkdir(parents=True, exist_ok=True)
    finished = next(e for e in INBOX if e["id"] == 31)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        page.route("**/api/**", stub)
        shot(page, "inbox", "inbox", wait=INBOX_READY)
        shot(page, "inbox-question", "inbox", wait=INBOX_READY, before=lambda p: open_inbox_entry(p, QUESTION["id"]), settle=500)
        shot(page, "inbox-proposal", "inbox", wait=INBOX_READY, before=lambda p: open_inbox_proposal(p, PROPOSALS.rows[0]["id"]), settle=500)
        shot(page, "inbox-problems", "inbox", wait=INBOX_READY, before=lambda p: open_inbox_tab(p, "problems"), settle=500)
        stub.inbox_empty = True  # type: ignore[attr-defined]
        shot(page, "inbox-empty", "inbox", wait=".inbox-empty", settle=500)
        stub.inbox_empty = False  # type: ignore[attr-defined]
        stub.events = notify_frames(finished, QUESTION, PERMISSION)  # type: ignore[attr-defined]
        shot(page, "toasts", f"agents/{S1}", wait=".chat-scroll .timeline", before=raise_toasts, settle=300)
        stub.events = ""  # type: ignore[attr-defined]
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-inbox", "inbox", wait=".ph-needs .ph-irow")
        # Two at once: the banner holds the first, and the second is counted beside Close all.
        stub.events = notify_frames(PERMISSION, finished)  # type: ignore[attr-defined]
        shot(page, "phone-toast", "agents", wait=".notice-toasts.banner .notice-toast", settle=500)
        stub.events = ""  # type: ignore[attr-defined]
        phone.close()
        browser.close()
    return UNHANDLED.report()


def focus_stub(focus: FocusStub):  # type: ignore[no-untyped-def]
    """The invented installation with an orchestrated project in it: focus mode's routes first."""

    def handle(route) -> None:  # type: ignore[no-untyped-def]
        request = route.request
        url = urlsplit(request.url)
        rel = url.path[url.path.index("/api/"):]
        body = request.post_data_json if request.method in ("POST", "PUT", "PATCH") and request.post_data else None
        answered = focus.answer(request.method, rel, url.query, body)
        if answered is not None:
            return respond(route, answered[1], status=answered[0])
        return stub(route)

    return handle


def open_focus_brief(page: Page) -> None:
    """The orchestrator with the board open beside it, as the mock-up draws it."""
    page.wait_for_selector(".chat.in-project .event-card", timeout=10000)
    tab = page.locator(".panel .panel-tab[data-tab='board']")
    if tab.count() == 0:
        page.locator(".chat-head .head-actions button[aria-pressed]").last.click()
    page.locator(".panel .panel-tab[data-tab='board']").click()
    page.wait_for_selector(".panel .pboard.embedded .pcard", timeout=5000)


def draft_questions(page: Page) -> None:
    """The Questions tab half answered: an option chosen with a note, two providers of three, and a
    refusal whose reason is still to be written — two cards ready, one a draft."""
    words = FOCUS_WORDS[LANG]
    page.locator(f".q-card[data-ask='q4r8tz'] .q-chip[data-option=\"{words['ask.before']}\"]").click()
    page.locator(".q-card[data-ask='q4r8tz'] .q-field").fill(word("q.note"))
    page.locator(".q-card[data-ask='qp4y01'] .q-chip[data-option='Stripe']").click()
    page.locator(f".q-card[data-ask='qp4y01'] .q-chip[data-option=\"{words['cash']}\"]").click()
    page.locator(".q-card[data-ask='qg1t04'] .q-chip[data-option='because']").click()
    page.locator(".questions-list").evaluate("(el) => el.closest('.panel-body').scrollTo(0, 0)")


def open_phone_questions(page: Page) -> None:
    """On a phone the header's button opens the tab as a sheet."""
    page.locator(".chat-head .questions-headbtn").tap()
    page.wait_for_selector(".panel-sheet .q-card", timeout=5000)
    page.locator(".panel-sheet .q-card[data-ask='qg1t04'] .q-chip[data-option='allow']").tap()


def open_phone_long_question(page: Page) -> None:
    """The sheet with the long question alone in it, one of its options chosen."""
    page.locator(".chat-head .questions-headbtn").tap()
    page.wait_for_selector(".panel-sheet .q-card[data-ask='ql4nch']", timeout=5000)
    page.locator(".panel-sheet .q-card[data-ask='ql4nch'] .q-chip").nth(1).tap()


def run_focus() -> int:
    """A project's focus mode: the orchestrator's chat with the board beside it, and the journal; its
    Questions tab half answered, and the same tab as a phone's sheet."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        focus = FocusStub.bakery(LANG)
        page.route("**/api/**", focus_stub(focus))
        pid = focus.projects[0]["id"]
        shot(page, "project-focus", f"project/{pid}?panel=board", wait=".chat.in-project .event-card", before=open_focus_brief, settle=700)
        shot(page, "project-journal", f"project/{pid}/journal", wait=".journal-entry", settle=500)
        shot(page, "project-staff", f"project/{pid}/s/sess-lev?panel=brief", wait=".staff-who", settle=700)
        asking = FocusStub.bakery(LANG)
        asking.questions_of_bakery(LANG)
        page = desk.new_page()
        page.route("**/api/**", focus_stub(asking))
        shot(page, "project-questions", f"project/{pid}?panel=questions", wait=".questions-panel .q-card", before=draft_questions, settle=700)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        asking = FocusStub.bakery(LANG)
        asking.questions_of_bakery(LANG)
        page = phone.new_page()
        page.route("**/api/**", focus_stub(asking))
        shot(page, "phone-questions", f"project/{pid}", wait=".chat-head .questions-headbtn", before=open_phone_questions, settle=900)
        # A question whose options are sentences and a link: each wraps inside its card.
        asking = FocusStub.bakery(LANG)
        asking.question_of_long_options(LANG)
        page = phone.new_page()
        page.route("**/api/**", focus_stub(asking))
        shot(page, "phone-questions-long", f"project/{pid}", wait=".chat-head .questions-headbtn", before=open_phone_long_question, settle=900)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_main() -> int:
    """The main orchestrator's chat, orchestration mode's home on a desktop: the reports it was woken
    with, then in the flow the projects' questions grouped by project and the work under way; and on a
    phone the list the Orchestration tab opens, then the chat as a detail of it (``ONLY=main``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    main = MainStub(LANG)
    # The projects the main chat hands work to have orchestrators of their own. Without them in the
    # listing the column and the phone's Orchestration page said no project had one, under a chat
    # dispatching to two.
    orchestrated = [
        {"id": "p-bakery", "name": "Bakery", "folders": folders("/srv/workspaces/bakery"), "created_at": ago(days=6), "settings": {"snapshots": True},
         "total": 5, "active": 3, "loops": 0, "last_message_at": ago(minutes=3), "orchestrator": {"enabled": True, "session_id": "orch-bakery", "staff": 4, "working": 3, "needs_you": 2}},
        {"id": "p-garden", "name": "Garden", "folders": folders("/srv/workspaces/garden"), "created_at": ago(days=1), "settings": {"snapshots": False}, "setup_by": "dispatcher",
         "total": 1, "active": 0, "loops": 0, "last_message_at": ago(minutes=40), "orchestrator": {"enabled": True, "session_id": "orch-garden", "staff": 0, "working": 0, "needs_you": 0}},
    ]

    def handle(route) -> None:  # type: ignore[no-untyped-def]
        request = route.request
        url = urlsplit(request.url)
        if url.path.endswith("/api/sessions") and request.method == "GET":
            rows = listing()
            return respond(route, {**rows, "projects": orchestrated + rows["projects"]})
        body = request.post_data_json if request.method in ("POST", "PUT", "PATCH") and request.post_data else None
        answered = main.answer(request.method, url.path[url.path.index("/api/"):], body)
        if answered is not None:
            return respond(route, answered[1], status=answered[0])
        return stub(route)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        # The panel beside the chat opens on every project's questions, grouped by project.
        page = desk.new_page()
        page.route("**/api/**", handle)
        shot(page, "main", "orchestration", wait=".questions-panel .q-card", settle=900)
        desk.close()
        # On a phone the Orchestration tab lands on the list, Main first; the chat is a detail of it.
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", handle)
        shot(page, "phone-orchestration", "orchestration/projects", wait=".ph-orch [data-main-entry]", settle=900)
        shot(page, "phone-main", "orchestration", wait=".timeline > .questions-line", settle=900)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_details() -> int:
    """The Details of a project's orchestrator and of a command-line member, on a desktop and on a
    phone (``ONLY=details``): the orchestrator's inspector with the context and the spend in the strip
    over it, and the member's launch, state and what its CLI did and did not report."""
    OUT.mkdir(parents=True, exist_ok=True)

    def member_details(scope: str):  # type: ignore[no-untyped-def]
        def before(page: Page) -> None:
            if scope == ".sheet":
                page.locator(".staff-cli .ph-top .ph-ib").last.tap()
            page.locator(f"{scope} .panel-tab[data-tab='details']").click()
            page.wait_for_selector(f"{scope} [data-staff-details]", timeout=5000)
        return before

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        focus = FocusStub.bakery(LANG)
        page = desk.new_page()
        page.route("**/api/**", focus_stub(focus))
        pid = focus.projects[0]["id"]
        shot(page, "orchestrator-details", f"project/{pid}?panel=details", wait=".panel .details [data-prop='usage']", settle=700)
        page, pid = staff_stand(desk)
        shot(page, "staff-details", f"project/{pid}/staff/st-ira", wait=".staff-aside .panel-tab[data-tab='details']", before=member_details(".staff-aside"), settle=900)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        focus = FocusStub.bakery(LANG)
        page = phone.new_page()
        page.route("**/api/**", focus_stub(focus))
        shot(page, "phone-orchestrator-details", f"project/{pid}?panel=details", wait=".panel-sheet .details [data-prop='usage']", settle=900)
        page, pid = staff_stand(phone)
        shot(page, "phone-staff-details", f"project/{pid}/staff/st-ira", wait=".staff-cli .ph-top", before=member_details(".sheet"), settle=900)
        phone.close()
        browser.close()
    return UNHANDLED.report()


IRA_SCREEN = (
    f"{ESC}1m⏺{ESC}0m Update(src/lib/cart.ts)\r\n"
    f"  {ESC}2m⎿{ESC}0m  Updated with {ESC}32m6 additions{ESC}0m\r\n\r\n"
    f"{ESC}1m⏺{ESC}0m Bash(npm install @stripe/stripe-js)\r\n"
    f"{ESC}2m╭──────────────────────────────────────╮{ESC}0m\r\n"
    f"{ESC}2m│{ESC}0m {ESC}1mBash command{ESC}0m                         {ESC}2m│{ESC}0m\r\n"
    f"{ESC}2m│{ESC}0m   npm install @stripe/stripe-js      {ESC}2m│{ESC}0m\r\n"
    f"{ESC}2m│{ESC}0m Do you want to proceed?              {ESC}2m│{ESC}0m\r\n"
    f"{ESC}2m│{ESC}0m {ESC}36m❯ 1. Yes{ESC}0m                             {ESC}2m│{ESC}0m\r\n"
    f"{ESC}2m│{ESC}0m   2. No, and tell Claude what to do  {ESC}2m│{ESC}0m\r\n"
    f"{ESC}2m╰──────────────────────────────────────╯{ESC}0m\r\n"
)


def phone_terminal_shots(context) -> None:  # type: ignore[no-untyped-def]
    """The phone's terminal (M3, M3б): a shell with the soft keyboard up and Ctrl armed, and a staff
    member's terminal whose request is answered above the keys."""
    from terminal_stub import TerminalStub

    term = TerminalStub(S1)
    term.add("d1tests00000", title="bash · bakery-api", cwd="/home/operator/work/bakery-api")
    term.emit("d1tests00000", "".join(
        f"{line}\r\n" for line in [
            f"{ESC}32mbakery-api{ESC}0m $ docker compose ps", "NAME        STATUS          PORTS", f"api         {ESC}32mUp 2 hours{ESC}0m      8000/tcp",
            f"worker      {ESC}32mUp 2 hours{ESC}0m", f"db          {ESC}32mUp 2 hours{ESC}0m      5432/tcp", f"{ESC}32mbakery-api{ESC}0m $ tail -f logs/orders.log",
            f"{ESC}2m14:23:58{ESC}0m order {ESC}1m#1042{ESC}0m created", f"{ESC}2m14:23:58{ESC}0m notify → baker {ESC}32mok{ESC}0m",
            f"{ESC}2m14:24:05{ESC}0m order {ESC}1m#1043{ESC}0m created", f"{ESC}2m14:24:05{ESC}0m notify → baker {ESC}32mok{ESC}0m",
        ]))
    page = context.new_page()
    page.route("**/api/**", stub)
    term.install(page)
    page.add_init_script("try { localStorage.setItem('daedalus.term.renderer', 'dom'); } catch (e) {}")
    page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={LANG}")
    page.wait_for_selector(".chat-scroll .timeline", timeout=15000)
    phone_tool(page, "terminal")
    page.locator(".term-sheet .term-sheet-row").first.click()
    page.wait_for_selector(".term-phone .term-view[data-state='live']", timeout=15000)
    # The soft keyboard takes the lower 336 px: the picture is what stays visible above it.
    page.locator(".term-phone .term-screen").tap()
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"] - 336})
    page.locator(".term-keys .term-key[data-key='ctrl']").tap()
    page.wait_for_timeout(1000)
    page.screenshot(path=str(OUT / "phone-terminal-keyboard.png"))
    print("wrote phone-terminal-keyboard")
    page.set_viewport_size(PHONE)
    page.close()

    focus = FocusStub.bakery(LANG)
    focus.ask_from_ira(LANG)
    staff_term = TerminalStub(S1)
    staff_term.add("tm-ira", title="claude · Ira", owner_kind="staff", owner_id="st-ira", project_id=focus.projects[0]["id"], owner_label="Ira", cwd="/home/operator/work/bakery-site")
    staff_term.emit("tm-ira", IRA_SCREEN)
    page = context.new_page()
    page.route("**/api/**", focus_stub(focus))
    staff_term.install(page)
    page.add_init_script("try { localStorage.setItem('daedalus.term.renderer', 'dom'); } catch (e) {}")
    page.goto(f"{BASE}/terminals/tm-ira?token=t&scheme=dark&lang={LANG}")
    page.wait_for_selector(".term-phone-actions .ask-answers-row .btn", timeout=15000)
    page.wait_for_selector(".term-phone .term-view[data-state='live']", timeout=15000)
    page.wait_for_timeout(1000)
    page.screenshot(path=str(OUT / "phone-staff-terminal.png"))
    print("wrote phone-staff-terminal")
    page.close()


def phone_project_shots(context) -> None:  # type: ignore[no-untyped-def]
    """A project on the phone (M8, M8б): the team under the request that waits longest, and the board."""
    focus = FocusStub.bakery(LANG)
    focus.ask_from_ira(LANG)
    page = context.new_page()
    page.route("**/api/**", focus_stub(focus))
    pid = focus.projects[0]["id"]
    shot(page, "phone-project", f"project/{pid}/team", wait=".needs-card .needs-row .btn", settle=700)
    shot(page, "phone-board", f"project/{pid}/board", wait=".ph-board .list-row", settle=700)
    shot(page, "phone-orchestrator", f"project/{pid}", wait=".chat.in-project .event-card", settle=900)
    page.close()


def staff_stand(context, *, browse: bool = False, aside: int | None = None):  # type: ignore[no-untyped-def]
    """Ira, a Claude Code member, in her own view: her terminal with a permission dialog on it. With
    ``browse`` her browser's permission waits beside it, and with ``aside`` the column beside the
    terminal was dragged to that width."""
    from terminal_stub import TerminalStub

    focus = FocusStub.bakery(LANG)
    focus.staff_view_of_ira(LANG)
    if browse:
        focus.browser_permission_of_ira()
    pid = focus.projects[0]["id"]
    term = TerminalStub(S1)
    term.add("tm-ira", title="claude · Ira", owner_kind="staff", owner_id="st-ira", project_id=pid, owner_label="Ira", cwd="/home/operator/work/bakery-site")
    term.emit("tm-ira", IRA_SCREEN)
    page = context.new_page()
    page.route("**/api/**", focus_stub(focus))
    term.install(page)
    page.add_init_script("try { localStorage.setItem('daedalus.term.renderer', 'dom'); } catch (e) {}")
    if aside is not None:
        page.add_init_script(f"try {{ localStorage.setItem('daedalus.staff.asideWidth', '{aside}'); }} catch (e) {{}}")
    return page, pid


def open_harness_rows(page: Page) -> None:
    """Claude Code's row opened beside the list: its agents with where each is defined."""
    page.locator(".harness-row[data-harness='claude'] .harness-name").click()
    page.wait_for_selector(".harness-details .harness-agent", timeout=5000)


def run_harnesses() -> int:
    """The Harnesses screen (M7) on a desktop and on a phone (``ONLY=harnesses``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        page.route("**/api/**", stub)
        shot(page, "harnesses", "harnesses", wait=".harness-row", before=open_harness_rows, settle=500)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-harnesses", "harnesses", wait=".harness-row", settle=500)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_atlas() -> int:
    """The Atlas mode's places for ATLAS.md, on a desktop and the stream on a phone (``ONLY=atlas``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        page.route("**/api/**", stub)
        # The mode menu over the agents' list, Atlas in it with its Alpha mark, and Atlas's settings
        # opening with the line that says what alpha means.
        def mode_menu(pg: Page) -> None:
            pg.locator("nav.sidebar .sidebar-head .sb-mode").click()
            pg.wait_for_selector(".menu [role=menuitem] [data-alpha]", timeout=5000)

        shot(page, "atlas-mode-menu", "agents", wait="nav.sidebar .sb-mode", before=mode_menu, settle=500)
        shot(page, "atlas-settings", "atlas/settings", wait=".atlas-settings [data-alpha-note]", settle=900)
        # The conversation opens at its newest end, which cut the day's first card off at the top of
        # the picture; the page is shown from its start, as the docs speak of it card by card.
        def from_top(pg: Page) -> None:
            pg.wait_for_timeout(900)
            pg.evaluate("() => document.querySelectorAll('.atlas-today .chat-scroll').forEach((el) => { el.scrollTop = 0; })")

        shot(page, "atlas-today", "atlas", wait=".atlas-today-day", before=from_top, settle=600)
        for name, route, wait in (("atlas-stream", "atlas/sources/incoming", ".atlas-drop"),
                                  ("atlas-wiki", "atlas/memory/pages/tokyo-trip-2027", ".atlas-article"), ("atlas-graph", "atlas/memory/graph", ".atlas-graph-canvas canvas"),
                                  ("atlas-journal", "atlas/memory/journal", ".atlas-run"), ("atlas-people", "atlas/people", ".atlas-person-pane"),
                                  ("atlas-timeline", "atlas/timeline", ".atlas-episode"), ("atlas-sources", "atlas/sources/telegram", ".atlas-src-card")):
            shot(page, name, route, wait=wait, settle=1200)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-atlas-today", "atlas", wait=".atlas-daycard", before=from_top, settle=600)
        shot(page, "phone-atlas-stream", "atlas/sources/incoming", wait=".atlas-drop", settle=900)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_accounts() -> int:
    """Settings → Models → Providers → Subscription accounts, on a desktop and on a phone (``ONLY=accounts``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        page.route("**/api/**", stub)
        shot(page, "settings-accounts", "settings/accounts", wait="[data-setting='accounts'] .account-row", before=scroll_to_accounts, settle=700)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-settings-accounts", "settings/accounts", wait="[data-setting='accounts'] .account-row", before=scroll_to_accounts, settle=700)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_staff() -> int:
    """A command-line member's own view (M5): the terminal with the column beside it on a desktop,
    the Feed on a desktop, and the Feed with the request above the composer on a phone (``ONLY=staff``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page, pid = staff_stand(desk)
        shot(page, "staff-view", f"project/{pid}/staff/st-ira", wait=".staff-term .term-view[data-state='live']", settle=1200)
        page.locator(".staff-mode button[data-mode='feed']").click()
        page.locator(".feed-turn[data-turn='1'] .feed-tools-head").click()
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "staff-feed.png"))
        print("wrote staff-feed")
        desk.close()
        # The browser's permission, which "Always" may grant for its whole server, and the standing
        # grants listed; then the column beside the terminal dragged wider, the terminal refitted to
        # what is left. Each in a browser of its own: a terminal already shown in one holds its size.
        for name, over, wait in (("staff-permissions", {"browse": True}, ".staff-request [data-answer='always-server']"), ("staff-aside-wide", {"aside": 560}, ".staff-term .term-view[data-state='live']")):
            desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
            page, pid = staff_stand(desk, **over)
            shot(page, name, f"project/{pid}/staff/st-ira", wait=wait, settle=1400)
            desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page, pid = staff_stand(phone)
        shot(page, "phone-staff-feed", f"project/{pid}/staff/st-ira", wait=".staff-request .ph-ask .btn", settle=900)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def pins_shots(browser) -> None:  # type: ignore[no-untyped-def]
    """The pinned block: a project and a chat pinned above both sections on a desktop, at the head of
    the phone's drawer and of its Chats page. The pins are dropped again after, so no other picture
    has the block."""
    PINS.update({P3: ago(days=2), P4: ago(hours=3)})
    try:
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        page.route("**/api/**", stub)
        shot(page, "sidebar-pins", "agents", wait=".sb-pinned .sb-row")
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-drawer-pins", "agents", wait=".ph-home", before=open_drawer)
        shot(page, "phone-chats-pins", "agents?view=chats", wait="[data-pinned] .list-row")
        phone.close()
    finally:
        PINS.clear()


def run_pins() -> int:
    """The pinned block on a desktop and a phone (``ONLY=pins``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        pins_shots(browser)
        browser.close()
    return UNHANDLED.report()


def groups_shots(browser) -> None:  # type: ignore[no-untyped-def]
    """The sidebar's groups: "Work" open with the bakery project and the digest chat in it, "Home" folded,
    one group shown alone with the rest folded under it, a group's menu, and the phone's drawer. The
    groups are dropped again after, so no other picture has them."""
    GROUPS.seed([P1, P4], ["5a8d1c0b6e22", P2])

    def open_work(page: Page) -> None:
        page.locator("[data-group='gwork'] .sb-grow").click()
        page.wait_for_timeout(300)

    def focus_work(page: Page) -> None:
        row = page.locator("[data-group='gwork'] .sb-grow")
        row.hover()
        row.locator(".sb-geye").click()
        page.wait_for_selector("[data-group-card]")

    def work_menu(page: Page) -> None:
        open_work(page)
        row = page.locator("[data-group='gwork'] .sb-grow")
        row.hover()
        row.locator(".sb-acts button[aria-haspopup='menu']").click()
        page.wait_for_selector(".menu[role='menu']")

    try:
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        page.route("**/api/**", stub)
        shot(page, "sidebar-groups", "agents", wait="[data-group] .sb-grow", before=open_work)
        shot(page, "sidebar-group-menu", "agents", wait="[data-group] .sb-grow", before=work_menu)
        shot(page, "sidebar-group-focus", "agents", wait="[data-group] .sb-grow", before=focus_work)
        # The new chat's group, named in the composer beside its project, from "New chat in group".
        shot(page, "start-group-chip", "agents?group=gwork", wait=".start .composer-group")
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)

        def drawer_open_work(page: Page) -> None:
            open_drawer(page)
            page.locator(".ph-drawer-root.open [data-group='gwork'] .sb-grow").click()
            page.wait_for_timeout(300)

        shot(page, "phone-drawer-groups", "agents", wait=".ph-home", before=drawer_open_work)
        shot(page, "phone-start-group-chip", "agents?group=gwork", wait=".ph-hero .ph-group")
        phone.close()
    finally:
        GROUPS.reset()


def run_groups() -> int:
    """The sidebar's groups on a desktop and a phone (``ONLY=groups``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        groups_shots(browser)
        browser.close()
    return UNHANDLED.report()


def run_phone() -> int:
    """The phone's terminal and a project on the phone (``ONLY=phone``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        phone_terminal_shots(phone)
        phone_project_shots(phone)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        desk.add_init_script("try { localStorage.setItem('daedalus.session.panel', 'details'); localStorage.setItem('agents.groupBy', 'workspace'); } catch (e) {}")
        # The agents picture has every project folder open, so the fork under its origin, the
        # subagent under its leader and the loop's cadence are in it; collapsed, as the list opens,
        # it showed folder names and nothing the caption speaks of. Its own context, so the open
        # folders do not crowd every later picture's sidebar.
        opened = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        opened.add_init_script("try { localStorage.setItem('agents.groupBy', 'workspace'); " + " ".join(f"localStorage.setItem('daedalus.folder.{p_['id']}', '1');" for p_ in PROJECTS) + " } catch (e) {}")
        page = opened.new_page()
        page.route("**/api/**", stub)
        shot(page, "bots", "agents")
        opened.close()
        page = desk.new_page()
        page.route("**/api/**", stub)
        stub.settled = True  # type: ignore[attr-defined]
        shot(page, "session", f"agents/{S1}", wait=".chat-scroll .timeline", before=expand_steps, settle=300)
        stub.settled = False  # type: ignore[attr-defined]
        shot(page, "session-panel-files", f"agents/{S1}", wait=".chat-scroll .timeline", before=open_panel_files, settle=800)
        shot(page, "session-panel-preview", f"agents/{S1}", wait=".chat-scroll .timeline", before=open_panel_preview, settle=1200)
        workspace_shots(page)
        shot(page, "session-menu", f"agents/{S1}", wait=".chat-scroll .timeline", before=open_menu, settle=500)
        # The fold is remembered: every desktop picture from here on has the sidebar as the strip.
        shot(page, "session-folded", f"agents/{S1}", wait=".chat-scroll .timeline", before=fold_sidebar, settle=500)
        split_shot(page, wait=".chat-scroll .timeline", settle=1500)
        shot(page, "session-share", f"agents/{S1}", wait=".chat-scroll .timeline", before=open_share, settle=800)
        dock_shots(desk)
        terminals_shots(desk)
        terminals_workspace_shots(desk)
        desk.add_init_script("try { localStorage.setItem('agents.groupBy', 'project'); } catch (e) {}")
        shot(page, "team", f"project/{P1}/team", wait=".staff-row")
        shot(page, "team-hire", f"project/{P1}/team", wait=".staff-row", before=open_hire, settle=700)
        # The start canvas under a folded sidebar has neither a list nor a chat, so waiting for
        # either timed out here and stopped every picture after this one; the sidebar or its corner's
        # button is there either way, and the projects open from the sidebar it unfolds.
        shot(page, "projects", "agents", wait="nav.sidebar, .sidebar-unfold", before=open_projects)
        shot(page, "new-project", "agents", wait="nav.sidebar, .sidebar-unfold", before=open_new_project, settle=600)
        shot(page, "voice", "companion")
        shot(page, "voice-settings", "settings/voice", wait=".cat-row", before=scroll_to_voices, settle=700)
        shot(page, "board", "board")
        shot(page, "inbox", "inbox", wait=INBOX_READY)
        shot(page, "cron", "schedules")
        shot(page, "services", "services")
        shot(page, "usage", "usage", settle=1500)
        shot(page, "health", "health", settle=900)
        shot(page, "memory", "memory")
        # Settings is a popup over the screen it was opened from, on its first section; it has no
        # `.screen` of its own to wait for.
        shot(page, "settings", "settings", wait=".settings-page")
        shot(page, "components", "settings/components", wait=".comp-item .comp-row", settle=500)
        shot(page, "settings-notifications", "settings/notifications", wait=".nmatrix", settle=600)
        # Terminals and the browser are one Environments page; the picture keeps its name for the docs.
        shot(page, "settings-terminals", "settings/environments", wait=".loadbar-track", settle=600)
        shot(page, "settings-tools", "settings/tools", wait=".tgroups .tgroup", settle=500)
        shot(page, "settings-accounts", "settings/accounts", wait="[data-setting='accounts'] .account-row", before=scroll_to_accounts, settle=700)
        shot(page, "settings-rules", "settings/approvals", wait=".action-rules .ar-row[data-category]", before=scroll_to_action_rules, settle=600)
        shot(page, "session-tool-groups", f"agents/{S1}", wait=".chat-scroll .timeline", before=open_tool_groups, settle=300)
        # And the same install where the owner met its absence: under the two lines on the voice card
        # that say the browser is doing the listening and the speaking.
        stub.nospeech = True  # type: ignore[attr-defined]
        shot(page, "voice-needs-speech", "settings/voice", wait=".voice-needs .btn", settle=600)
        stub.nospeech = False  # type: ignore[attr-defined]
        stub.fresh = True  # type: ignore[attr-defined]
        shot(page, "add-model", "agents", wait=".addmodel", before=pick_a_model, settle=600)
        stub.fresh = False  # type: ignore[attr-defined]
        shot(page, "settings-security", "settings/security", wait=".totp-card[data-totp='on']", settle=500)
        stub.signedout = True  # type: ignore[attr-defined]
        shot(page, "login", "agents", wait=".login", settle=500)
        # The second step, after a pairing link, with two-factor sign-in on.
        stub.second_factor = True  # type: ignore[attr-defined]
        shot(page, "login-code", "agents", wait=".login #login-code", settle=500)
        stub.second_factor = False  # type: ignore[attr-defined]
        stub.signedout = False  # type: ignore[attr-defined]
        desk.close()

        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        phone.add_init_script("try { localStorage.setItem('agents.groupBy', 'status'); } catch (e) {}")
        page = phone.new_page()
        page.route("**/api/**", stub)
        shot(page, "phone-bots", "agents")
        shot(page, "phone-session", f"agents/{S1}", wait=".chat-scroll .timeline", settle=300)
        shot(page, "phone-session-panel", f"agents/{S1}", wait=".chat-scroll .timeline", before=open_phone_panel, settle=600)
        dock_shots(phone, "phone-")
        terminals_shots(phone, "phone-")
        terminals_workspace_shots(phone, "phone-")
        shot(page, "phone-voice", "companion")
        shot(page, "phone-memory", "memory")
        shot(page, "phone-health", "health", settle=900)
        shot(page, "phone-more", "agents", before=open_more)
        shot(page, "phone-drawer", "agents", wait=".ph-home", before=open_drawer)
        shot(page, "phone-chats", "agents?view=chats", wait=".list-row")
        shot(page, "phone-new-project", "agents", wait=".ph-page", before=open_phone_new_project, settle=600)
        shot(page, "phone-team", f"project/{P1}/team", wait="[data-staff] .list-row")
        shot(page, "phone-settings-notifications", "settings/notifications", wait=".nrows .nrow", before=open_first_kind, settle=500)
        shot(page, "phone-settings-tools", "settings/tools", wait=".tgroups .tgroup", settle=500)
        shot(page, "phone-session-tool-groups", f"agents/{S1}", wait=".chat-scroll .timeline", before=open_phone_tool_groups, settle=300)
        stub.fresh = True  # type: ignore[attr-defined]
        shot(page, "phone-add-model", "agents", wait=".addmodel", before=pick_a_model, settle=600)
        stub.fresh = False  # type: ignore[attr-defined]
        phone.close()
        pins_shots(browser)
        browser.close()
    # The notification centre needs a stream of its own for the toasts, and focus mode an installation
    # with an orchestrated project; each reports what went unanswered.
    notifications = run_notifications()
    phone = run_phone()
    staff = run_staff()
    harnesses = run_harnesses()
    main = run_main()
    browser = run_browser()
    imports = run_imports()
    selfdev = run_selfdev()
    details = run_details()
    modes = run_modes()
    voice = run_voice()
    notes = run_notes()
    canvas = run_canvas()
    features = run_features()
    candidate = run_candidate()
    atlas = run_atlas()
    return candidate or atlas or run_focus() or canvas or features or notifications or phone or staff or harnesses or main or browser or imports or selfdev or details or modes or voice or notes


def run_notes() -> int:
    """The Notes tab of a project chat: the list under its sub-tabs, a note being written beside its
    drawing, a note read, the files of the list, the conflict prompt; on a desktop and a phone, in the
    dark scheme and the light one."""
    import notes_seed
    from api_stub import NOTES

    def notes_shot(page: Page, name: str, scheme: str, before=None) -> None:  # type: ignore[no-untyped-def]
        page.goto(f"{BASE}/agents/{S1}?token=t&scheme={scheme}&lang={LANG}&panel=notes")
        page.wait_for_selector(".notes-panel .note-card", timeout=15000)
        page.wait_for_timeout(500)
        if before:
            before(page)
        page.wait_for_timeout(900)
        page.screenshot(path=str(OUT / f"{name}.png"))
        print("wrote", name)

    def card(page: Page, key: str, mode: int | None = None) -> None:
        page.locator(f".note-card[data-note='{ids[key]['id']}'] .note-open").click()
        page.wait_for_selector(".ne-dialog")
        if mode is not None:
            page.locator(".ne-modes button").nth(mode).click()
        page.wait_for_timeout(300)
        page.evaluate("document.querySelectorAll('.ne-read .note-img').forEach((el) => el.classList.add('loaded'))")

    def chat_tab(page: Page) -> None:
        page.locator(".notes-subtabs .tab[data-tab='chat']").click()

    def shelf(page: Page) -> None:
        page.locator(".notes-shelf-toggle").click()
        page.locator(".note-card").first.hover()

    def conflict(page: Page) -> None:
        card(page, "launch", 0)
        # The agent ticks the last task meanwhile, in whichever language the list is written.
        head, _, tail = NOTES.notes[ids["launch"]["id"]]["body"].rpartition("- [ ]")
        NOTES.changed_elsewhere(ids["launch"]["id"], body=f"{head}- [x]{tail}", by="agent")
        page.locator(".ne-field").press("Control+End")
        page.keyboard.press("Enter")
        page.keyboard.type("Menu photos on the home page" if LANG != "ru" else "Фото меню на главной")
        page.wait_for_selector(".dialog.wide .ne-diff", timeout=5000)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        for scheme in ("dark", "light"):
            suffix = "" if scheme == "dark" else "-light"
            desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme=scheme)
            desk.add_init_script("try { localStorage.setItem('daedalus.notes.subtab', 'project'); localStorage.setItem('daedalus.notes.mode', 'split'); } catch (e) {}")
            page = desk.new_page()
            page.route("**/api/**", stub)
            ids = notes_seed.seed(NOTES, LANG)
            notes_shot(page, f"notes-panel{suffix}", scheme)
            notes_shot(page, f"notes-editor-split{suffix}", scheme, lambda pg: card(pg, "brand", 1))
            if scheme == "dark":
                notes_shot(page, "notes-panel-chat", scheme, chat_tab)
                notes_shot(page, "notes-editor-read", scheme, lambda pg: (chat_tab(pg), card(pg, "shoot")))
                notes_shot(page, "notes-files", scheme, shelf)
                notes_shot(page, "notes-conflict", scheme, conflict)
                ids = notes_seed.seed(NOTES, LANG)
            desk.close()
            phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme=scheme, is_mobile=True, has_touch=True)
            phone.add_init_script("try { localStorage.setItem('daedalus.notes.subtab', 'project'); } catch (e) {}")
            page = phone.new_page()
            page.route("**/api/**", stub)
            ids = notes_seed.seed(NOTES, LANG)
            notes_shot(page, f"phone-notes{suffix}", scheme)
            notes_shot(page, f"phone-notes-editor{suffix}", scheme, lambda pg: card(pg, "brand"))
            phone.close()
        browser.close()
    NOTES.reset()
    return UNHANDLED.report()

MENU_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Menu</title>
<style>body{margin:0;font:17px Georgia,serif;background:#fbf6ee;color:#3a2a1c}header{padding:40px 48px;background:#6b3f1f;color:#fbf6ee}
h1{margin:0;font-size:40px}header p{margin:8px 0 0;opacity:.85}main{padding:28px 48px;display:grid;grid-template-columns:1fr 1fr;gap:18px}
.item{background:#fff;border:1px solid #ead9c2;border-radius:12px;padding:16px 18px}.item b{display:block;font-size:19px}.price{float:right;color:#8a5a2b}</style></head>
<body><header><h1 id="hero">%(title)s</h1><p>%(lead)s</p></header><main>%(items)s</main></body></html>"""
"""The bakery's menu page as the agent wrote it, served into the canvas's live frame."""


def menu_page() -> str:
    ru = LANG == "ru"
    items = [("Тыквенный пирог", "Корица, мускат, песочное тесто", "€4.20"), ("Яблочный штрудель", "Тонкое тесто, изюм, ваниль", "€3.80"), ("Ржаной хлеб", "Закваска, тмин, 800 г", "€3.10"), ("Круассан", "Масло 82 %, утренняя выпечка", "€2.40"), ("Синнабон", "Тростниковый сахар, сливочный сыр", "€2.90"), ("Хлеб с семенами", "Подсолнух, лён, тыквенные семечки", "€3.40")] if ru else [
        ("Pumpkin pie", "Cinnamon, nutmeg, shortcrust", "€4.20"), ("Apple strudel", "Thin pastry, raisins, vanilla", "€3.80"), ("Rye loaf", "Sourdough, caraway, 800 g", "€3.10"), ("Croissant", "82 % butter, baked at dawn", "€2.40"), ("Cinnamon roll", "Brown sugar, cream cheese", "€2.90"), ("Seeded bread", "Sunflower, flax, pumpkin seeds", "€3.40")]
    cards = "".join(f'<div class="item"><span class="price">{price}</span><b>{name}</b>{note}</div>' for name, note, price in items)
    return MENU_PAGE % {"title": "Осеннее меню" if ru else "Autumn menu", "lead": "Сезонное — сверху, цены из таблицы владельца" if ru else "Seasonal first, prices from the owner's sheet", "items": cards}


def run_canvas() -> int:
    """A canvas (``ONLY=canvas``): the agent's menu page live in a frame beside the cards that plan it,
    with the operator pointing at its heading. Only the desktop: a phone opens a board this wide at a
    size its words can be read, which leaves the page itself off the screen."""
    from canvas_stub import CanvasStub, Door, card, edge, frame_node

    ru = LANG == "ru"
    board = CanvasStub(S1, P1, "Bakery site")
    board.scopes["chat"]["name"] = "Bakery site"
    board.page = menu_page()
    door = Door(board, "/".join(BASE.split("/")[:3]))
    board.door_port = door.port
    nodes = [
        frame_node("menu", 0, 0, path="site/menu.html"),
        card("sheet", -520, 40, "## Таблица владельца\n27 позиций, цены в евро" if ru else "## Owner's sheet\n27 items, prices in euro", "6", width=360, height=120),
        card("season", -520, 260, "## Сезонное сверху\nтыква, яблоко, корица" if ru else "## Seasonal on top\npumpkin, apple, cinnamon", "4", width=360, height=120),
        card("hero", -520, 480, "## Герой меньше\n46 КБ вместо 1,9 МБ" if ru else "## Smaller hero\n46 KB instead of 1.9 MB", "3", width=360, height=120),
        card("phone", 0, 880, "Проверить на телефоне: 98 / 100 / 100 / 100" if ru else "Checked on a phone: 98 / 100 / 100 / 100", "4", width=520, height=80),
    ]
    edges = [edge("e1", "sheet", "right", "menu", "left"), edge("e2", "season", "right", "menu", "left", "сверху" if ru else "on top"), edge("e3", "hero", "right", "menu", "left")]
    site = board.add("Страница меню" if ru else "Menu page", {"nodes": nodes, "edges": edges}, scope="project", source="agent", minutes_ago=12)

    def answer(route) -> None:  # type: ignore[no-untyped-def]
        if not board.handle(route):
            stub(route)

    def open_board(page: Page) -> None:
        page.goto(f"{BASE}/canvas/{site}?session={S1}&token=t&scheme=dark&lang={LANG}")
        page.locator(".cv-node[data-node='menu'] iframe.cv-frame-page").wait_for(timeout=15000)
        page.frame_locator(".cv-node[data-node='menu'] iframe.cv-frame-page").locator("#hero").wait_for(timeout=15000)
        page.wait_for_timeout(600)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=CHROMIUM)
            desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
            page = desk.new_page()
            page.route("**/api/**", answer)
            open_board(page)
            page.get_by_role("radio", name="Комментарий" if ru else "Comment").click()
            frame = page.locator(".cv-node[data-node='menu'] iframe.cv-frame-page")
            inner = page.frame_locator(".cv-node[data-node='menu'] iframe.cv-frame-page")
            hero = inner.locator("#hero").evaluate("(node) => { const box = node.getBoundingClientRect(); return { x: box.left + box.width / 2, y: box.top + box.height / 2 }; }")
            box = frame.bounding_box()
            assert box is not None
            scale = box["width"] / frame.evaluate("(node) => node.offsetWidth")
            page.mouse.click(box["x"] + hero["x"] * scale, box["y"] + hero["y"] * scale)
            note = page.locator(".cv-pick")
            note.wait_for(timeout=5000)
            note.locator("textarea").fill("Крупнее и теплее" if ru else "Larger, and a warmer brown")
            note.get_by_role("button", name="Добавить" if ru else "Add").click()
            toggle = page.locator(".cv-preview-toggle[aria-expanded='true']")
            if toggle.count():
                toggle.click()
            page.locator(".cv-comment textarea").fill("Сделай заголовок как на вывеске" if ru else "Make the heading look like the shop sign")
            # Off the sidebar, whose tooltips would otherwise sit in the picture.
            page.mouse.move(1300, 840)
            page.wait_for_timeout(700)
            page.screenshot(path=str(OUT / "canvas.png"))
            print("wrote canvas")
            desk.close()
            browser.close()
    finally:
        door.close()
    return UNHANDLED.report()


MARKUP_PASTE = """async ([data, name]) => {
  const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
  const dt = new DataTransfer();
  dt.items.add(new File([bytes], name, { type: 'image/png' }));
  const field = document.querySelector('.composer-box .composer-field');
  field.focus();
  field.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
}"""
"""A picture pasted the way a real paste arrives: a clipboard event carrying the file."""


def drag_on(page: Page, box: dict, start: tuple[float, float], end: tuple[float, float]) -> None:
    page.mouse.move(box["x"] + box["width"] * start[0], box["y"] + box["height"] * start[1])
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * end[0], box["y"] + box["height"] * end[1], steps=8)
    page.mouse.up()


def run_features() -> int:
    """What this release added, one picture each (``ONLY=features``): an agent link handed out from a
    chat, the settings search with live controls, a new agent started from the composer with a code
    card in its task, a picture marked up before it is sent, and the MCP page of a chat's inspector."""
    import base64

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        desk.add_init_script("try { localStorage.setItem('daedalus.session.panel', 'details'); localStorage.setItem('agents.groupBy', 'workspace'); } catch (e) {}")
        page = desk.new_page()
        page.route("**/api/**", stub)

        def agent_link(pg: Page) -> None:
            pg.get_by_role("button", name=word("actions"), exact=True).first.click()
            pg.get_by_role("menuitem", name=word("agent.link"), exact=True).click()
            pg.wait_for_selector("[data-guest-sheet] [data-guest-link]", timeout=5000)

        shot(page, "agent-link", f"agents/{S1}", wait=".chat-scroll .timeline", before=agent_link, settle=700)

        def find_setting(pg: Page) -> None:
            pg.locator(".settings-page .settings-search").first.fill(word("settings.find"))

        shot(page, "settings-search", "settings", wait=".settings-page", before=find_setting, settle=900)

        def new_agent(pg: Page) -> None:
            pg.locator(".start-agent-name").fill(word("agent.name"))
            pg.keyboard.press("Enter")
            pg.keyboard.type(word("agent.task"))
            pg.keyboard.press("Shift+Enter")
            pg.keyboard.type("```bash")
            pg.keyboard.press("Enter")
            pg.keyboard.type("grep -c ' ERROR ' logs/shop-$(date -d yesterday +%F).log")

        shot(page, "new-agent", f"agents?agent=1&in={P1}", wait=".start-agent-name", before=new_agent, settle=700)

        def markup(pg: Page) -> None:
            painter = desk.new_page()
            painter.set_viewport_size({"width": 960, "height": 600})
            painter.set_content(menu_page())
            picture = base64.b64encode(painter.screenshot()).decode()
            painter.close()
            pg.wait_for_selector(".composer-box .composer-field", timeout=20000)
            pg.evaluate(MARKUP_PASTE, [picture, "menu.png"])
            pg.wait_for_selector(".composer-box .attachments .attachment .attachment-markup", timeout=5000)
            pg.locator(".composer-box .attachments .attachment .attachment-markup").first.click()
            pg.wait_for_selector(".annotate .annotate-canvas", timeout=5000)
            sheet = pg.locator(".annotate-sheet").bounding_box()
            assert sheet is not None
            pg.keyboard.press("o")
            drag_on(pg, sheet, (0.03, 0.07), (0.42, 0.22))
            pg.keyboard.press("a")
            drag_on(pg, sheet, (0.62, 0.30), (0.44, 0.17))
            pg.keyboard.press("t")
            pg.mouse.click(sheet["x"] + sheet["width"] * 0.63, sheet["y"] + sheet["height"] * 0.33)
            pg.keyboard.type(word("markup.note"))
            pg.keyboard.press("Enter")

        def try_on_host(scope) -> None:  # type: ignore[no-untyped-def]
            # A pasted command tried, then tried again on the host machine, where the phone it drives
            # is paired: the place to run a stdio server is the choice this release added.
            quick = scope.locator("[data-mcp-quick]")
            quick.locator("input.field").first.fill("npx -y @mobilenext/mobile-mcp@latest")
            quick.get_by_role("button", name="Try" if LANG == "en" else "Проверить").click()
            trial = quick.locator("[data-mcp-trial] [data-mcp-location]")
            trial.wait_for(timeout=5000)
            trial.locator("[role='radio']").nth(1).click()
            quick.locator("[data-runs-in='host']").wait_for(timeout=5000)

        def session_mcp(pg: Page) -> None:
            open_inspector(pg, "mcp")
            pg.wait_for_selector("[data-mcp-server]", timeout=5000)
            try_on_host(pg.locator(".panel"))

        shot(page, "session-mcp", f"agents/{S1}", wait=".chat-scroll .timeline", before=session_mcp, settle=600)

        def mcp_settings(pg: Page) -> None:
            # A stdio server's place beside its policy, and the same trial in Settings.
            card = pg.locator("[data-setting='mcp.servers']")
            card.wait_for(timeout=10000)
            try_on_host(card)
            card.locator("[data-mcp-server='files']").evaluate("(row) => row.scrollIntoView({ block: 'start' })")

        shot(page, "settings-mcp", "settings/mcp", wait=".settings-page", before=mcp_settings, settle=700)

        def review_block(pg: Page) -> None:
            pg.wait_for_selector('.composer .approval-card[data-kind="blocked"]', timeout=10000)

        stub.blocked = True  # type: ignore[attr-defined]
        try:
            shot(page, "session-review-block", f"agents/{S1}", wait=".chat-scroll .timeline", before=review_block, settle=900)
        finally:
            stub.blocked = False  # type: ignore[attr-defined]
        # Last: the pasted picture stays in the chat's saved draft, and would sit in every later composer.
        shot(page, "composer-markup", f"agents/{S1}", wait=".chat-scroll .timeline", before=markup, settle=700)
        desk.close()
        browser.close()
    return UNHANDLED.report()


def run_candidate() -> int:
    """The screens the release candidate's last changes made, one picture each (``ONLY=candidate``):
    two helpers' requests answered under the leader's conversation and listed in the panel's
    Approvals tab, the start screen's "New project…", and Settings → About naming the core's version."""
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        desk.add_init_script("try { localStorage.setItem('agents.groupBy', 'workspace'); } catch (e) {}")
        page = desk.new_page()
        page.route("**/api/**", stub)
        stub.helpers_ask = True  # type: ignore[attr-defined]
        try:
            shot(page, "session-approvals", f"agents/{S1}?panel=approvals", wait=".composer .approval-card", before=lambda pg: pg.wait_for_selector(".reqs .req"), settle=900)
        finally:
            stub.helpers_ask = False  # type: ignore[attr-defined]

        def pick_project(pg: Page) -> None:
            pg.locator(".composer-project").first.click()
            pg.wait_for_selector(".project-menu [data-action='new-project']", timeout=5000)

        shot(page, "start-new-project", "agents", wait=".composer-project", before=pick_project, settle=600)

        def about(pg: Page) -> None:
            # The runtime group, where the core's version is, sits under the desktop app's card.
            pg.get_by_text(word("about.core"), exact=True).first.scroll_into_view_if_needed()

        shot(page, "settings-about", "settings/about", wait=".settings-page", before=about, settle=700)
        desk.close()

        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        stub.helpers_ask = True  # type: ignore[attr-defined]
        try:
            shot(page, "phone-session-approvals", f"agents/{S1}", wait=".composer .approval-card", settle=900)
        finally:
            stub.helpers_ask = False  # type: ignore[attr-defined]
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_selfdev() -> int:
    """Capture the Changes screen over the invented proposals: the list, a change set open for review
    in both views, a two-thousand-line diff, a decided one and an empty list."""
    def split(page: Page) -> None:
        page.get_by_role("radio", name="Split" if LANG == "en" else "Рядом").click()
        page.wait_for_selector(".dp-body.split")

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = desk.new_page()
        page.route("**/api/**", stub)
        shot(page, "changes-list", "changes", wait=".proposal.erow")
        shot(page, "changes", "changes/p57", wait=".review .dp-line, .review .dp-pair")
        shot(page, "changes-large", "changes/p58", wait=".review .dp-line, .review .dp-pair")
        shot(page, "changes-decided", "changes/p55", wait=".review .dp-line, .review .dp-pair")
        # The layout is remembered in the browser, so the split view goes last of the ones that read lines.
        shot(page, "changes-split", "changes/p57", wait=".review .dp-line, .review .dp-pair", before=split)
        stub.proposals_empty = True  # type: ignore[attr-defined]
        try:
            shot(page, "changes-empty", "changes", wait=".empty")
        finally:
            stub.proposals_empty = False  # type: ignore[attr-defined]
        desk.close()
        browser.close()
    return UNHANDLED.report()


def run_imports() -> int:
    """Importing a session from another program (``ONLY=imports``): the explorer on a folder that is
    already a project, a large session, the import's stages, the imported chat, and the phone's path."""
    from import_stub import IMPORTED_ID, ImportStub, imported_row, imported_session

    imports = ImportStub()

    def route(r) -> None:  # type: ignore[no-untyped-def]
        rel = urlsplit(r.request.url).path
        rel = rel[rel.index("/api/"):]
        if imports.fulfil(r):
            return None
        if rel == f"/api/sessions/{IMPORTED_ID}" and r.request.method == "GET":
            return respond(r, imported_session(detail(S1)))
        if rel == "/api/sessions" and r.request.method == "GET":
            answer = listing()
            answer["sessions"] = [imported_row(answer["sessions"][0]), *answer["sessions"]]
            return respond(r, answer)
        return stub(r)

    def explorer(page: Page, session: str = "") -> None:
        page.evaluate("window.dispatchEvent(new CustomEvent('daedalus:import-session', { detail: {} }))")
        page.wait_for_selector(".sheet.imp-sheet .fb-place", timeout=10000)
        page.locator(".fb-place[data-place$='/smart-home']").click()
        page.wait_for_selector(".imp-pv[data-preview]", timeout=10000)
        if session:
            page.locator(f".imp-srow[data-session^='{session}']").click()
            page.wait_for_selector(f".imp-pv[data-preview^='{session}']", timeout=10000)

    def progress(page: Page) -> None:
        explorer(page)
        imports.hold = 3
        page.locator(".imp-go").click()
        page.wait_for_selector(".imp-pstep.now[data-stage='write']", timeout=10000)

    def phone_session(page: Page) -> None:
        page.evaluate("window.dispatchEvent(new CustomEvent('daedalus:import-session', { detail: {} }))")
        page.locator(".imp-ph-row[data-harness='claude']").click()
        page.locator(".imp-ph-chips button[data-place$='/smart-home']").click()
        page.locator(".imp-srow").first.click()
        page.wait_for_selector(".imp-pv[data-preview]", timeout=10000)

    def phone_folder(page: Page) -> None:
        page.evaluate("window.dispatchEvent(new CustomEvent('daedalus:import-session', { detail: {} }))")
        page.locator(".imp-ph-row[data-harness='claude']").click()
        page.locator(".imp-ph-chips button[data-place$='/smart-home']").click()
        page.wait_for_selector(".imp-ph-sessions .imp-srow", timeout=10000)

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        desk.add_init_script("try { localStorage.setItem('daedalus.session.panel', 'details'); } catch (e) {}")
        page = desk.new_page()
        page.route("**/api/**", route)
        shot(page, "import-explorer", "agents", wait="nav.sidebar, .sidebar-unfold", before=explorer, settle=600)
        shot(page, "import-large", "agents", wait="nav.sidebar, .sidebar-unfold", before=lambda pg: explorer(pg, "7be05d41"), settle=600)
        shot(page, "import-progress", "agents", wait="nav.sidebar, .sidebar-unfold", before=progress, settle=400)
        imports.hold = None
        shot(page, "import-session", f"agents/{IMPORTED_ID}", wait=".imp-banner", settle=900)
        desk.close()
        phone = browser.new_context(viewport=PHONE, device_scale_factor=2, is_mobile=True, has_touch=True, color_scheme="dark")
        page = phone.new_page()
        page.route("**/api/**", route)
        shot(page, "phone-import-folder", "agents", wait=".ph-page", before=phone_folder, settle=600)
        shot(page, "phone-import-session", "agents", wait=".ph-page", before=phone_session, settle=600)
        shot(page, "phone-import-chat", f"agents/{IMPORTED_ID}", wait=".imp-banner", settle=900)
        phone.close()
        browser.close()
    return UNHANDLED.report()


def run_browser() -> int:
    """The agent's browser (``ONLY=browser``): the corner preview beside the chat, the Browser tab live
    with the agent's cursor, the operator driving, and the phone's sheet and takeover."""
    from api_stub import terminal_load
    from browser_stub import BrowserStub, browser_load, render_scenes, wait_frames

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        # Also at the shape a phone's takeover asks the page to take (its screen under the bar and
        # the keys), so that picture shows the page at the phone's width as the real one does.
        scenes = render_scenes(browser, sizes=((PHONE["width"], PHONE["height"] - 220),))
        bs = BrowserStub(scenes)
        bs.add("g1", scene="shop", owner_id=S1, acting=True)
        bs.act("g1", "click", "size", name="5 kg", element="the 5 kg size option")

        def page_for(context):  # type: ignore[no-untyped-def]
            page = context.new_page()
            page.route("**/api/**", stub)
            bs.install(page)
            return page

        desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
        page = page_for(desk)
        page.goto(f"{BASE}/agents/{S1}?panel=details&token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".bp-pip", timeout=15000)
        wait_frames(page, ".bp-pip", 1)
        page.wait_for_timeout(600)
        bs.act("g1", "click", "add", name="Add to cart", element="the Add to cart button")
        page.wait_for_timeout(260)
        page.screenshot(path=str(OUT / "browser-pip.png"))
        print("wrote browser-pip")

        page.goto(f"{BASE}/agents/{S1}?panel=browser&token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".panel .bp .bv[data-state='live']", timeout=15000)
        wait_frames(page, ".panel .bp", 1)
        page.wait_for_timeout(500)
        bs.act("g1", "type", "search", name="Search", element="the shop's search field", text_len=15, text="whole rye flour")
        page.wait_for_timeout(280)
        page.screenshot(path=str(OUT / "session-browser.png"))
        print("wrote session-browser")

        page.locator(".panel .bp-control.take").click()
        page.wait_for_selector(".panel .bv.driving", timeout=5000)
        # Out of the way of every tooltip: the empty foot of the panel's stage.
        page.mouse.move(1300, 800)
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / "session-browser-takeover.png"))
        print("wrote session-browser-takeover")
        page.locator(".panel .bp-control.give").click()
        page.locator(".bp-give textarea").fill("Signed in; carry on from the cart." if LANG == "en" else "Я вошёл, продолжай с корзины.")
        page.wait_for_timeout(300)
        page.screenshot(path=str(OUT / "session-browser-giveback.png"))
        print("wrote session-browser-giveback")
        page.locator(".bp-give button[type='submit']").click()
        page.wait_for_timeout(300)

        # The recording: a keyframe per action, one of them replayed with its element framed.
        page.locator(".panel .bp-toolbar button[aria-haspopup='menu']").last.click()
        page.locator(".menu [role='menuitemcheckbox']").first.click()
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        added = bs.act("g1", "click", "add", name="Add to cart", element="the Add to cart button")
        bs.act("g1", "click", "size", name="5 kg", element="the 5 kg size option")
        page.wait_for_selector(f".panel .bp-log-row[data-action='{added['id']}'] .bp-log-frame", timeout=10000)
        page.locator(f".panel .bp-log-row[data-action='{added['id']}']").click()
        page.wait_for_selector(".panel .bp-replay .bp-replay-img", timeout=5000)
        page.mouse.move(1300, 850)
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / "session-browser-replay.png"))
        print("wrote session-browser-replay")
        page.locator(".panel .bp-replay-live").click()

        # Settings → Environments, the browser half: what runs, and its limits on the shared load bar.
        bs.running = [{"env": "container", "id": "b1a2b3c4", "profile": f"project-{P1}", "started_at": ago(minutes=12), "rss_bytes": 318 << 20, "cpu_percent": 3.1, "tabs": 2,
                       "memory_basis": "cgroup", "groups": [{"id": "g1", "owner": {"kind": "session", "id": S1, "label": "Bakery site"}, "url": "https://shop.example.com/", "title": "Rye flour"}]}]
        bs.profiles = [
            {"id": f"project-{P1}", "env": "container", "scope": "project", "project_id": P1, "session_id": None, "staff_id": None, "created_at": ago(days=6), "last_used_at": ago(minutes=2), "size_bytes": 21 << 20, "running": True},
            {"id": f"project-{P2}", "env": "container", "scope": "project", "project_id": P2, "session_id": None, "staff_id": None, "created_at": ago(days=4), "last_used_at": ago(days=1), "size_bytes": 9 << 20, "running": False},
        ]
        page.route("**/api/workloads/load", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"terminals": terminal_load(), "browsers": browser_load(running=1), "together": None})))
        page.goto(f"{BASE}/settings/environments?token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".bs-running .bs-row", timeout=15000)
        page.wait_for_selector(".env-load .loadbar.workloads", timeout=15000)
        page.locator("#browser-sessions").evaluate("el => el.scrollIntoView({block: 'start'})")
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / "settings-browser.png"))
        print("wrote settings-browser")
        desk.close()

        # The phone: a login the agent cannot do, so the button and the sheet are amber.
        bs.navigate("g1", "signin")
        bs.needs_you("g1", "login", "Sign in to accounts.example.com")
        phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
        phone.add_init_script("try { localStorage.setItem('daedalus.browser.announced', JSON.stringify(['g1'])); } catch (e) {}")
        page = page_for(phone)
        page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={LANG}")
        page.wait_for_selector(".browser-headbtn", timeout=15000)
        page.wait_for_timeout(800)
        page.screenshot(path=str(OUT / "phone-browser-head.png"))
        print("wrote phone-browser-head")
        page.locator(".browser-headbtn").tap()
        page.wait_for_selector(".panel-sheet .bp .bv[data-state='live']", timeout=15000)
        wait_frames(page, ".panel-sheet .bp", 1)
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "phone-browser.png"))
        print("wrote phone-browser")
        page.locator(".panel-sheet .bp-control.take").tap()
        page.wait_for_selector(".bp-drive .bv.driving", timeout=5000)
        wait_frames(page, ".bp-drive", 1)
        # The page takes the phone's shape a moment after the screen settles.
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUT / "phone-browser-takeover.png"))
        print("wrote phone-browser-takeover")
        phone.close()
        browser.close()
    return UNHANDLED.report()


def open_toggles(page: Page) -> None:
    """The composer's access chip, opened: full access, YAGNI, and the agent's language."""
    if not page.locator(".composer .composer-access").is_visible():
        open_phone_composer(page)
    page.locator(".composer .composer-access").click()
    page.wait_for_selector(".menu.access-menu .menu-row", timeout=5000)


def open_phone_composer(page: Page) -> None:
    # The phone hides its toolbar until there is a draft, so an empty field makes an invisible chip.
    page.locator(".composer .composer-field").fill("Write the delivery page.")
    page.wait_for_selector(".composer .composer-access:visible")


def queued_messages() -> list[dict]:
    return [
        {"id": "q-steered", "kind": "steer", "text": word("steered"), "queued_at": ago(seconds=50)},
        {"id": "q-follow", "kind": "follow_up", "text": word("queued"), "queued_at": ago(seconds=20)},
    ]


def run_modes() -> int:
    """The access chip and its menu, with YAGNI on, on a desktop and on a phone, and the card a message
    written during a run waits in (``ONLY=modes``)."""
    OUT.mkdir(parents=True, exist_ok=True)
    stub.yagni = True  # type: ignore[attr-defined]
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=CHROMIUM)
            desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
            desk.add_init_script("try { localStorage.setItem('daedalus.session.panel', '0'); } catch (e) {}")
            page = desk.new_page()
            page.route("**/api/**", stub)
            shot(page, "composer-modes", f"agents/{S1}", wait=".composer .composer-access", before=open_toggles)
            desk.close()
            phone = browser.new_context(viewport=PHONE, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
            page = phone.new_page()
            page.route("**/api/**", stub)
            shot(page, "phone-composer-modes", f"agents/{S1}", wait=".composer .composer-field", before=open_toggles)
            stub.running = True  # type: ignore[attr-defined]
            shot(page, "phone-composer-yagni", f"agents/{S1}", wait=".composer .composer-field", before=open_phone_composer)
            # A message written during the run waits for the end of the turn as a card above the
            # composer, with Steer to hand it to the agent now; one already steered sits beside it.
            stub.queued = queued_messages()  # type: ignore[attr-defined]
            shot(page, "phone-composer-queued", f"agents/{S1}", wait=".steers .steer .steer-now", before=open_phone_composer)
            phone.close()
            desk = browser.new_context(viewport=DESK, device_scale_factor=2, color_scheme="dark")
            desk.add_init_script("try { localStorage.setItem('daedalus.session.panel', '0'); } catch (e) {}")
            page = desk.new_page()
            page.route("**/api/**", stub)
            shot(page, "composer-queued", f"agents/{S1}", wait=".steers .steer .steer-now")
            desk.close()
            # The narrowest phone, idle, with a model whose name does not fit: the name is cut inside
            # its pill, the effort beside it and the toggles chip keep their words.
            stub.running = False  # type: ignore[attr-defined]
            stub.model = "DeepSeek Flash long-context preview"  # type: ignore[attr-defined]
            narrow = browser.new_context(viewport={"width": 360, "height": 780}, device_scale_factor=3, color_scheme="dark", is_mobile=True, has_touch=True)
            page = narrow.new_page()
            page.route("**/api/**", stub)
            shot(page, "phone-composer-long-model", f"agents/{S1}", wait=".composer .composer-field", before=open_phone_composer)
            narrow.close()
            browser.close()
    finally:
        stub.yagni = False  # type: ignore[attr-defined]
        stub.running = False  # type: ignore[attr-defined]
        stub.queued = []  # type: ignore[attr-defined]
        stub.model = None  # type: ignore[attr-defined]
    return UNHANDLED.report()


if __name__ == "__main__":
    # Before anything is driven: is the address the built app, or whatever else holds the port?
    expect_app(BASE)
    only = os.environ.get("ONLY")
    sys.exit(run_atlas() if only == "atlas" else run_candidate() if only == "candidate" else run_pins() if only == "pins" else run_groups() if only == "groups" else run_imports() if only == "imports" else run_modes() if only == "modes" else run_browser() if only == "browser" else run_harnesses() if only == "harnesses" else run_accounts() if only == "accounts" else run_staff() if only == "staff" else run_details() if only == "details" else run_terminals() if only == "terminals" else run_focus() if only == "focus" else run_phone() if only == "phone" else run_main() if only == "main" else run_notifications() if only == "notifications" else run_composer() if only == "composer" else run_voice() if only == "voice" else run_selfdev() if only == "selfdev" else agents_shots() if only == "agents" else run_workspace() if only == "workspace" else run_notes() if only == "notes" else run_canvas() if only == "canvas" else run_features() if only == "features" else run())
