# Contributing

Daedalus is one person's agent that changes itself; contributions from people are welcome on the same terms
the agent gets.

## How a change lands

1. Fork, branch, change. Keep the hand-written style: long lines are fine, formatters are not run.
2. `uv run pytest -q` must pass; `uv run ruff check daedalus tests launcher` must be clean; `cd miniapp && npm run build` for app changes.
   `uv run pytest -q -n 8 --dist worksteal tests/unit tests/smoke` runs the unit suite on eight processes (pytest-xdist, in the `dev` extra), several times faster than one;
   every test builds its own state in its own temporary folder, so the processes share only the read-only source tree.
3. A change to the host must sit on an execution path: a module nothing imports is refused by the preflight
   (`tests/unit/test_reachability.py`). Say in the pull request which tool, hook, extension or startup step runs the code.
4. Describe the change on its own terms. No session ids, no tool trailers, no references to private planning.
5. One pull request, one change. A large change says what it replaces.

## Where things are

- `daedalus/host/` — the session runner, the engine factory, prompts, skills, the policy.
- `daedalus/tools/` — every tool the agent can call; a new tool is a module with a `TOOLS` list.
- `daedalus/extensions/` — subsystems installed at start-up, named in `EXTENSIONS`.
- `miniapp/` — the app (Vite + React + TypeScript). A row added to Settings gets an entry in
  `miniapp/src/screens/settings-index.json` (titles in both languages, the words people use for it, its
  configuration path, its anchor): the page's sections and search and the agent's `DocsSearch` read it, and
  the agent answers "where do I turn this on" with the row's address.
- `skills/` — skills (`<id>/SKILL.md`); `personas/` — stances a subagent can take.
- `bench/` — recorded tasks for `daedalus-server bench`; `daedalus/bench/harbor.py` — the Harbor adapter.
- `launcher/` — the supervisor; it is outside the agent's reach in the container.
- The agent loop itself is not here: it is the core, [`protocore-rust`](https://github.com/anchor-inference/protocore-rust),
  a pinned dependency installed from its release (`pyproject.toml` names the wheel for each platform). A change
  to the loop goes to that repository first and reaches Daedalus as a new pinned version.

## Tests

Unit tests live in `tests/unit`, smoke tests in `tests/smoke` (the preflight runs them). A test that passes when the
feature is broken is worse than none: assert the behaviour, not the configuration.

For bugs, use the GitHub bug report form and the evidence and state definitions in [issue triage](docs/ISSUE_TRIAGE.md).
Report security vulnerabilities privately as described in [the security policy](SECURITY.md).
