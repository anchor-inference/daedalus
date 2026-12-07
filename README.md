<p align="center">
  <img src="docs/brand/avatar-bot.png" width="112" alt="Daedalus" />
</p>

<h1 align="center">Daedalus</h1>

<p align="center">
  <b>English</b> · <a href="README.ru.md">Русский</a>
</p>

Daedalus is a personal AI agent that lives on your own machine or server, and you talk to it in
Telegram, in a web app on your phone or in a desktop app. It does real work in a sandbox of its own
(runs commands, edits files, browses the web, keeps services running) and can improve its own code,
with every such change shown to you first.

**Status:** 1.0.0-rc.1, a release candidate. It is used every day, but expect rough edges, and read
the release notes before you upgrade. MIT licensed.

<p align="center">
  <img src="docs/screenshots/session.png" alt="A chat with the agent: the task, the steps it took (files read and edited, a command run, a picture checked), the answer, and the chat's details beside it" width="100%" />
</p>

## What you can do with it

- **Have a small site or script built and checked.** Ask for a change, and the agent edits the
  files, runs them, looks at the result in a real browser and tells you what it checked. You can
  watch the browser live and take over at any moment.
- **Research something and get a file back.** It searches the web, reads pages and PDFs, compares
  what it found and sends you a report or a table to download.
- **Give a chat a goal and let it finish.** `/goal all the parser's tests pass` sets what the work
  is for; after every turn a small model judges whether the goal is reached, and while it is not the
  agent goes on by itself, until it is done, out of reach, or at a limit on turns, time or spend.
  Questions and approvals still wait for you.
- **Let it work on a schedule.** "Every morning, check these three pages and tell me what changed":
  scheduled tasks and loops run on their own, within the daily spending limit you set.
- **Point it at a folder of your own.** Add a project folder and the agents you start there work in
  it and nowhere else; a path that leads out of the folder is refused.
- **Hand over a larger goal.** In orchestration mode, one agent plans the work, hands parts of it to
  a team (Daedalus agents, or coding agents such as Claude Code and Codex) and asks you only what it
  has to.
- **Keep a personal wiki** *(Atlas, Alpha)*. Drop in notes, links, screenshots, PDFs and voice
  notes, and Atlas files them into linked Markdown pages you can also open in Obsidian, then answers
  questions about them.

<table>
<tr>
<td width="50%"><img src="docs/screenshots/session-browser.png" alt="The agent's own browser beside the chat: a live view of the page, what it is typing, the list of its actions, and a Take control button" /></td>
<td width="50%"><img src="docs/screenshots/changes-split.png" alt="A change the agent made to its own code: what it did, the files, the diff side by side, and Approve and Reject" /></td>
</tr>
<tr>
<td align="center"><sub>Its own browser, live, which you can take over</sub></td>
<td align="center"><sub>A change to its own code waits for your Approve</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/project-focus.png" alt="A project in orchestration mode: the orchestrator's chat, the team working on it, and its board with a question waiting for you" /></td>
<td align="center"><img src="docs/screenshots/phone-session.png" alt="The same chat on a phone: the answer with its checks, a file sent back, and the composer" width="46%" /></td>
</tr>
<tr>
<td align="center"><sub>Orchestration: a project's goal, its team and its questions</sub></td>
<td align="center"><sub>The same app on a phone, or inside Telegram</sub></td>
</tr>
</table>

## How it keeps you in control

- **Your keys stay out of its reach.** Provider keys are held by a separate key proxy, which also
  stops paying once the day's budget is spent.
- **Risky steps ask first.** Every command is checked before it runs; dangerous ones are refused, and
  the doubtful ones wait for your *Allow*.
- **Changes to itself are proposals.** The agent works on a copy of its own code and shows you the
  change before it is applied, and a build that fails to start is rolled back on its own.
- **Everything is visible.** Each answer shows the steps it took and the files it touched, and every
  chat shows what it has cost.

## What you need

- **A model.** An API key for a model provider (OpenRouter, DeepSeek, Anthropic, OpenCode and other
  OpenAI-compatible services), or a ChatGPT, Claude Code or SuperGrok subscription you are already
  signed in to on the machine.
- **A Telegram bot token, if you want Telegram.** It is optional: without one, the app in your
  browser or desktop window is the whole interface. A token comes from
  [@BotFather](https://t.me/BotFather).
- **For a server install:** Docker with Compose. The desktop app needs nothing else.

<a id="run-it"></a>

## Install

**On your computer (Windows, macOS, Linux).** Download the installer for your system from the
[latest release](https://github.com/anchor-inference/daedalus/releases):
`Daedalus-Setup-x64.exe` for Windows, `Daedalus-macOS.dmg` for a Mac, the `.deb` or `.AppImage` for
Linux. Open it, choose where it runs, **On this machine** (no Docker needed) or **In a container**
(Docker), give it a model key, and the app opens. On macOS and Linux a terminal works too:

```sh
curl -fsSL https://raw.githubusercontent.com/anchor-inference/daedalus/main/desktop/install.sh | sh
```

Releases are signed. The release key's fingerprint is
`f75fa5a293fdd55b36c794f4787f7af8646e4dac95e19d74e6288e55c357c285`;
[desktop/SIGNING.md](desktop/SIGNING.md) shows how to check a download by hand.

**On a server (Docker Compose).**

```bash
git clone https://github.com/anchor-inference/daedalus
cd daedalus
bash deploy/setup.sh     # asks for your keys and settings, then starts the stack
```

Without a Telegram bot, the server writes a one-time sign-in link for the app at each start. Everything else
(optional parts such as web search or the agent's browser, signing in, two-factor login, letting a
coding agent do the install for you) is in [docs/INSTALL.md](docs/INSTALL.md).

## Learn more

- [What you get](docs/FEATURES.md): every feature at full length, the tools, the chat commands and
  how the pieces fit together
- [Installing](docs/INSTALL.md) and [the desktop app](desktop/README.md)
- [Atlas](docs/ATLAS.md), the personal wiki (Alpha)
- [Orchestration](docs/ORCHESTRATION.md): from a goal to an accepted result
- [Self-development](docs/SELF-DEVELOPMENT.md): how the agent changes its own code
- [The companion](docs/COMPANION.md): a standing personal agent you can talk to by voice
- [Custom pages](docs/PAGES.md): your own screens inside the app
- [What the agent may do](docs/POLICY.md) and [configuration](docs/CONFIGURATION.md)
- [The HTTP API](docs/API.md) and [working on Daedalus](docs/DEVELOPMENT.md)

The agent loop itself is [protocore](https://github.com/anchor-inference/protocore), an open agent
core that Daedalus uses as a compiled dependency.

## License

[MIT](LICENSE).
