"""Which model compiles the wiki's drops, what each one cost, and the caps that hold the queue.

The first real import compiled on a metered Claude Opus because an empty ``[atlas] compile_preset`` took
the helpers' middle preset, which is ranked by strength and knows nothing of price; 39 calls cost $0.71
and were booked as plain "text". These tests pin the choice by price, the booking under Atlas's own
purposes, the per-drop record, and the daily and per-import caps that pause rather than fail."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.atlas import spend
from daedalus.atlas.extract import Extractors
from daedalus.atlas.ingest import AtlasIngest, CompileRequest, NoCompilerChosen, Proposal, parse_proposal
from daedalus.config import RuntimeConfig, Settings
from daedalus.extensions.atlas import AtlasService
from daedalus.providers.pricing import ModelPricing
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database


class Endpoint:
    def __init__(self, *, plan: bool = False, price: tuple[float, float] | None = None) -> None:
        self.plan = plan
        self.price = price

    def plan_for(self, model: str) -> bool:
        return self.plan

    def pricing_for(self, model: str) -> ModelPricing | None:
        return ModelPricing(input=self.price[0], output=self.price[1]) if self.price else None


class Providers:
    def __init__(self, endpoints: dict[str, Endpoint]) -> None:
        self.endpoints = endpoints

    def get(self, provider_id: str) -> Any:
        return SimpleNamespace(endpoint=self.endpoints[provider_id])


def manager(atlas: dict[str, Any] | None = None, *, translation: str = "", vision: str = "") -> Any:
    """A table of the operator's shape: a metered Opus and Sonnet, a cheap metered DeepSeek, a plan, a local model."""
    config = RuntimeConfig.model_validate({
        "providers": {
            "anthropic": {"base_url": "https://api.example.invalid/v1"},
            "deepseek": {"kind": "deepseek", "base_url": "https://api.example.invalid/ds"},
            "plan": {"base_url": "https://plan.example.invalid", "billing": "subscription"},
            "home": {"kind": "vllm", "base_url": "http://127.0.0.1:9000/v1"},
        },
        "presets": {
            "anthropic.opus": {"provider": "anthropic", "model": "claude-opus-5-5", "reasoning_effort": "high", "context_window": 1_000_000},
            "anthropic.sonnet": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
            "deepseek.flash": {"provider": "deepseek", "model": "deepseek-flash", "images": True},
            "plan.glm": {"provider": "plan", "model": "glm-5"},
            "home.qwen": {"provider": "home", "model": "qwen"},
        },
        "atlas": atlas or {},
        "translation": {"preset": translation},
        "vision": {"preset": vision},
    })
    endpoints = {"anthropic": Endpoint(price=(15.0, 75.0)), "deepseek": Endpoint(price=(0.14, 0.28)), "plan": Endpoint(plan=True), "home": Endpoint()}
    return SimpleNamespace(config=config, providers=Providers(endpoints))


def test_the_default_bound_takes_a_flash_model_and_keeps_out_an_opus() -> None:
    m = manager(translation="deepseek.flash")
    m.providers.endpoints["deepseek"].price = (0.3, 1.2)
    choice = spend.compiler_choice(m)
    assert choice is not None and choice.preset == "deepseek.flash" and m.config.atlas.auto_usd_per_mtok == 2.0
    m = manager(translation="anthropic.opus")
    for pid in ("deepseek.flash", "plan.glm", "home.qwen"):
        del m.config.presets[pid]
    assert spend.compiler_choice(m) is None, "the live stand's choice: a metered Opus at $25 per million is never chosen silently"


def test_an_empty_compile_preset_takes_the_translator_when_it_is_cheap() -> None:
    choice = spend.compiler_choice(manager(translation="deepseek.flash"))
    assert choice is not None and (choice.preset, choice.chosen_by, choice.billing) == ("deepseek.flash", "translation", "metered")
    assert choice.usd_per_mtok == 0.28


def test_an_expensive_translator_is_passed_over_for_the_cheapest_safe_model() -> None:
    # Before, this table compiled on the middle preset by strength: a metered Claude.
    choice = spend.compiler_choice(manager(translation="anthropic.opus"))
    assert choice is not None and choice.chosen_by == "cheapest"
    # A plan is not free: it spends a quota, weighed at the model's published API price, and nobody publishes
    # one for this plan's model, so it is never chosen unasked. The local model costs nothing.
    assert choice.preset == "home.qwen", "the cheapest capable model under the bound"


def test_a_table_with_only_expensive_metered_models_chooses_nothing() -> None:
    m = manager()
    for pid in ("deepseek.flash", "plan.glm", "home.qwen"):
        del m.config.presets[pid]
    assert spend.compiler_choice(m) is None


def test_a_metered_model_with_no_known_price_is_never_chosen_silently() -> None:
    m = manager()
    m.providers.endpoints["deepseek"].price = None
    for pid in ("plan.glm", "home.qwen"):
        del m.config.presets[pid]
    assert spend.compiler_choice(m) is None


def test_the_operator_s_own_choice_stands_whatever_it_costs() -> None:
    choice = spend.compiler_choice(manager({"compile_preset": "anthropic.opus", "compile_effort": "low"}))
    assert choice is not None and (choice.preset, choice.chosen_by, choice.effort, choice.usd_per_mtok) == ("anthropic.opus", "setting", "low", 75.0)


def test_the_bound_is_the_operator_s_setting() -> None:
    m = manager({"auto_usd_per_mtok": 0.1}, translation="deepseek.flash")
    choice = spend.compiler_choice(m)
    assert choice is not None and choice.preset != "deepseek.flash"


def test_the_picture_reader_is_named_too() -> None:
    choice = spend.vision_choice(manager(vision="deepseek.flash"))
    assert choice is not None and choice.preset == "deepseek.flash"


def test_atlas_calls_are_booked_under_their_own_purpose(tmp_path: Any) -> None:
    """The provider books a call of category ``atlas`` under its purpose, as memory's and the assist's are."""
    import inspect

    from daedalus.providers import openai_compat

    source = inspect.getsource(openai_compat.OpenAICompatibleProvider._record_usage)
    assert '"atlas"' in source


# -- the pipeline and the service -------------------------------------------------------------------


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish)


class Metered:
    """A compiler that spends like a model: each call is noted on the drop's meter and booked in Usage."""

    def __init__(self, db: Database, *, cost: float = 0.01) -> None:
        self.db = db
        self.cost = cost
        self.calls = 0

    async def compile(self, request: CompileRequest) -> Proposal:
        self.calls += 1
        spend.note_call(spend.PURPOSE_COMPILE, preset="deepseek.flash", model="deepseek-flash", input_tokens=3000, output_tokens=600,
                        cost_usd=self.cost, billing="metered")
        await self.db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, input_tokens, output_tokens, cost_usd, raw)"
                              " VALUES (?, 'deepseek', 'deepseek-flash', ?, 3000, 600, ?, '{}')",
                              (datetime.now(UTC).isoformat(), spend.PURPOSE_COMPILE, self.cost))
        title = request.text.strip().splitlines()[0][:60] or "note"
        return parse_proposal({"summary": title, "sensitivity": "normal", "confidence": 0.95, "create": [{"ref": "n", "title": title, "kind": "thought", "body_md": request.text}]}, [])


def service(store: AtlasStore, compiler: Any, **config: Any) -> AtlasService:
    ingest = AtlasIngest(store, extractors=Extractors(), compiler=compiler, today=lambda: date(2026, 11, 28))
    atlas = SimpleNamespace(usd_per_day=0.0, usd_per_import=0.0, confirm_import_usd=0.5, stale_days=180, serendipity_count=2, nightly=False, nightly_hour=3)
    for key, value in config.items():
        setattr(atlas, key, value)
    choice = spend.Choice("deepseek.flash", "DeepSeek Flash", "deepseek-flash", "deepseek", "metered", 0.28, "translation")
    # One worker: with two, a drop already past the gate when the cap is reached still finishes, so a cap
    # can be passed by up to one drop per further worker; the check is before each call, not a reservation.
    return AtlasService(store, ingest, config=lambda: atlas, watch=False, chooser=lambda: choice, concurrency=1)


async def wait_until(check: Any, timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not await check():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.05)


async def test_each_drop_records_the_model_tokens_and_cost_that_read_it(store: AtlasStore, db: Database) -> None:
    s = service(store, Metered(db, cost=0.0123))
    await s.start()
    try:
        drop_id = await s.submit_drop(text="Заметка о поездке в Казань")
        await s.drain()
        drop = await store.get_drop(drop_id)
        assert drop is not None and drop["status"] == "done"
        done = drop["trace"][-1]
        assert done["spend"] == {"preset": "deepseek.flash", "model": "deepseek-flash", "billing": "metered", "calls": 1, "input_tokens": 3000,
                                 "output_tokens": 600, "cost_usd": 0.0123, "vision": None}
        view = await s.compile_view()
        assert view["compiler"]["preset"] == "deepseek.flash"
        assert view["today"]["usd"] == pytest.approx(0.0123) and view["today"]["calls"] == 1
    finally:
        await s.stop()


async def test_the_daily_cap_pauses_compiling_and_continue_resumes_it(store: AtlasStore, db: Database) -> None:
    compiler = Metered(db, cost=0.4)
    s = service(store, compiler, usd_per_day=1.0)
    await s.start()
    try:
        ids = [await s.submit_drop(text=f"Заметка номер {n} о ремонте кухни") for n in range(6)]

        async def three_done() -> bool:
            return compiler.calls >= 3 and s.pause is not None

        await wait_until(three_done)
        await asyncio.sleep(0.2)
        # $0.40 a drop against $1 a day: the third call reaches $1.20, the fourth is never made.
        assert compiler.calls == 3
        assert s.pause is not None and s.pause["reason"] == "daily_cap"
        statuses = [(await store.get_drop(i))["status"] for i in ids]  # type: ignore[index]
        assert statuses.count("done") == 3 and statuses.count("queued") == 3, "held drops stay queued, never failed"
        view = await s.compile_view()
        assert view["paused"]["reason"] == "daily_cap" and view["queue"]["waiting"] == 3
        await s.continue_compiling()

        async def all_done() -> bool:
            return [(await store.get_drop(i))["status"] for i in ids] == ["done"] * len(ids)  # type: ignore[index]

        await wait_until(all_done)
        # Continue allows one more cap's worth from what is spent ($1.20 → $2.20): the three left fit, no more.
        assert compiler.calls == 6
        assert (await s.pause_reason(None)) == {"reason": "daily_cap", "spent_usd": 2.4, "cap_usd": 2.2}
    finally:
        await s.stop()


async def test_the_operator_pause_holds_compiling_until_continue(store: AtlasStore, db: Database) -> None:
    compiler = Metered(db)
    s = service(store, compiler)
    await s.start()
    try:
        await s.pause_compiling()
        drop_id = await s.submit_drop(text="Мысль о графах знаний")
        await asyncio.sleep(0.3)
        assert compiler.calls == 0 and (await store.get_drop(drop_id))["status"] == "queued"  # type: ignore[index]
        assert (await s.compile_view())["paused"] == {"reason": "operator"}
        await s.continue_compiling()
        await s.drain()
        assert compiler.calls == 1
    finally:
        await s.stop()


async def test_the_import_cap_holds_that_import_alone(store: AtlasStore, db: Database) -> None:
    compiler = Metered(db, cost=0.5)
    s = service(store, compiler, usd_per_import=1.0)
    await s.start()
    try:
        when = datetime(2025, 5, 1, tzinfo=UTC)
        imported = [await s.submit_telegram(f"Сообщение {n} из избранного", [], "tg", f"tg:1:{n}", when, job="job-1") for n in range(4)]

        async def held() -> bool:
            return s.pause is not None and s.pause.get("reason") == "import_cap"

        await wait_until(held)
        assert compiler.calls == 2
        assert (await store.import_drops_spend("job-1"))["usd"] == pytest.approx(1.0)
        assert [(await store.get_drop(i))["status"] for i in imported].count("queued") == 2  # type: ignore[index]
    finally:
        await s.stop()


async def test_no_compiling_model_keeps_the_drops_queued(store: AtlasStore, db: Database) -> None:
    compiler = Metered(db)
    ingest = AtlasIngest(store, extractors=Extractors(), compiler=compiler)
    atlas = SimpleNamespace(usd_per_day=0.0, usd_per_import=0.0, confirm_import_usd=0.5)
    s = AtlasService(store, ingest, config=lambda: atlas, watch=False, chooser=lambda: None)
    await s.start()
    try:
        drop_id = await s.submit_drop(text="Что-то брошенное")
        await asyncio.sleep(0.3)
        assert compiler.calls == 0 and (await store.get_drop(drop_id))["status"] == "queued"  # type: ignore[index]
        assert (await s.compile_view())["paused"] == {"reason": "no_model"}
    finally:
        await s.stop()


async def test_a_compiler_with_no_model_chosen_puts_the_drop_back_in_the_queue(store: AtlasStore) -> None:
    class Unchosen:
        async def compile(self, request: CompileRequest) -> Proposal:
            raise NoCompilerChosen("none")

    ingest = AtlasIngest(store, extractors=Extractors(), compiler=Unchosen())
    captured = await ingest.submit(text="Заметка")
    drop = await ingest.process(captured.drop["id"])
    assert drop["status"] == "queued" and drop["step"] == "queued"


async def test_the_estimate_uses_the_measured_cost_of_a_drop(store: AtlasStore, db: Database) -> None:
    s = service(store, Metered(db, cost=0.02), confirm_import_usd=1.0)
    await s.start()
    try:
        first = await s.estimate(1000)
        assert not first["measured"] and first["usd"] == pytest.approx(spend.DEFAULT_COST_PER_DROP * 1000)
        await s.submit_drop(text="Первая заметка")
        await s.drain()
        measured = await s.estimate(4655)
        assert measured["measured"] and measured["usd"] == pytest.approx(0.02 * 4655)
        assert measured["confirm"] and measured["compiler"]["preset"] == "deepseek.flash"
    finally:
        await s.stop()


async def test_drops_left_waiting_on_a_question_are_filed_at_start(store: AtlasStore, db: Database) -> None:
    """The first real import left 61 drops asking; the next start files each as proposed, its question kept on the page."""
    note = await store.register_raw("Координаты базы -201 64 -1934".encode(), "tg", "tg:1:9", "text/plain", "message.txt", ocr_json={"form": "text"},
                                    extracted_text="Координаты базы -201 64 -1934")
    proposal = {"summary": "координаты", "sensitivity": "normal", "confidence": 0.6, "question": "Из какой это игры?",
                "create": [{"ref": "n", "title": "Координаты базы", "kind": "thought", "body_md": "-201 64 -1934"}]}
    waiting = await store.create_drop(raw_id=note.id, status="needs_clarification", step="clarify",
                                      trace=[{"step": "queued", "files": [], "source": "tg:1:9", "untrusted": "tg", "at": "2025-05-01T00:00:00+00:00"}],
                                      clarification={"reasons": ["low_confidence"], "question": "Из какой это игры?", "proposal": proposal, "raw_refs": [note.path]})
    by_hand = await store.create_drop(raw_id=note.id, status="needs_clarification", step="clarify",
                                      trace=[{"step": "queued", "files": [], "source": "app", "at": "2025-05-01T00:00:00+00:00"}],
                                      clarification={"reasons": ["low_confidence"], "question": "?", "proposal": proposal, "raw_refs": [note.path]})
    s = service(store, Metered(db))
    await s.start()
    try:
        filed = await store.get_drop(waiting["id"])
        assert filed is not None and filed["status"] == "done" and filed["clarification"] is None
        page = await store.get_node(filed["created_nodes"][0], include_sensitive=True)
        assert page is not None and page["frontmatter"]["settled"] is False and page["frontmatter"]["doubt"]["question"] == "Из какой это игры?"
        assert (await store.get_drop(by_hand["id"]))["status"] == "done", "a question held back by hand is converted by the same rule"  # type: ignore[index]
    finally:
        await s.stop()


async def test_a_calendar_question_closes_itself_once_its_date_has_gone_by(store: AtlasStore, db: Database) -> None:
    s = service(store, Metered(db))
    s.ingest.questions_open = 5

    class Dated:
        async def compile(self, request: CompileRequest) -> Proposal:
            return parse_proposal({"summary": "встреча", "sensitivity": "normal", "confidence": 0.9,
                                   "create": [{"ref": "n", "title": "Встреча", "kind": "event"}], "dates": [{"date": "2026-12-01", "what": "встреча", "page": "n"}]}, [])

    s.ingest.compiler = Dated()
    captured = await s.ingest.submit(text="встреча 2026-12-01")
    asked = await s.ingest.process(captured.drop["id"])
    assert asked["status"] == "needs_clarification"
    assert await s.close_moot_questions(date(2026, 11, 30)) == 0, "a date still to come keeps its question"
    assert await s.close_moot_questions(date(2026, 12, 2)) == 1
    closed = await store.get_drop(asked["id"])
    assert closed is not None and closed["status"] == "done" and closed["created_nodes"], "the page stays; only the question goes"
