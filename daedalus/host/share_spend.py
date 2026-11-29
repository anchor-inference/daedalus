"""What a live link's visitors have spent, and whether the link's limit is reached.

Every model call is recorded through one sink (:class:`LinkUsageSink`); a call made by a session that is
running a visitor's turn (:meth:`SessionManager.link_of`) is also added to that link's row in
``session_shares``: its price into ``spent_usd`` for a metered model, its estimated share of the weekly
window into ``spent_weekly_pct`` for a subscription one. The operator's own runs carry no link and are
never counted.

The weekly share is an estimate, and how it is made matters to anyone trusting the limit. The key proxy
reports a window's used percentage for the whole account; other sessions spend the same account at the
same time, so the window's growth over a visitor's turn is not the visitor's. What is known per call is
its tokens. So the account's recent price of a token in window points is read from the last two readings
of the window between which the account did any work: the growth between them divided by every token
that went through the account in that interval, all sessions together. A call is charged its tokens at
that price. It is wrong where:

- readings are taken while something polls the key proxy (the Usage screen, the sampler) and at the start
  and end of every visitor's turn of a link with a weekly limit (at most once a minute); with no two
  readings in the retained week no price is known and the call is charged at the declared, deliberately
  dear :data:`FALLBACK_POINTS_PER_TOKEN`;
- the provider weighs tokens unequally (output against input, cached reads, a dearer model on the same
  plan): a token is a token here, so a visitor on output-heavy work is undercharged against a cache-heavy
  neighbour and the other way round;
- the price comes from the interval before the call, not the call's own; a provider that rounds its
  percentage to whole points makes a short interval's growth coarse.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from daedalus.config import keyproxy_upstream, login_route
from daedalus.providers.openai_compat import UsageRecord, UsageSink

if TYPE_CHECKING:
    from daedalus.app import Application
    from daedalus.stores.database import Database

logger = logging.getLogger(__name__)

STOPPED = {
    "usd": "This link's spending limit is reached; the turn stopped. The person who shared it can raise the limit.",
    "weekly_pct": "This link's share of the subscription's weekly limit is used up; the turn stopped. The person who shared it can raise the limit.",
}
"""What the visitor reads when their turn is stopped, by the limit that stopped it."""

WEEK_SECONDS = 7 * 24 * 3600
FALLBACK_POINTS_PER_TOKEN = 1 / 400_000
"""Weekly points a token costs when no readings price it: one point per 400 000 tokens (input, cache reads
and output alike, as everything here counts them). Measured on this installation's own week of readings, a
point of Claude's weekly window bought 12–14 million such tokens on average and 1.6–2.1 million in the
median interval between two readings; the dearest tenth of the intervals was 360–520 thousand (OpenCode's
200 thousand). So the rate overcharges nearly every turn several times over, which is the side a limit the
operator set has to err on: a visitor stopped early can be given more, one let past cannot be undone."""
SAMPLES_LOOKED_AT = 50


def billing_of(config: Any, provider_id: str) -> str:
    """``subscription`` for a plan (the provider says so, or it is a CLI login behind the key proxy), else ``metered``."""
    conf = config.providers.get(provider_id)
    if conf is None:
        return "metered"
    return "subscription" if conf.billing == "subscription" or login_route(conf.base_url) else "metered"


def quota_account(upstream: str, account: str | None) -> str:
    """The name the quota readings keep an account's windows under (:func:`daedalus.stores.quota.record_subscriptions`)."""
    return upstream if not account or account == "default" else f"{upstream}@{account}"


def _parse(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return found if found.tzinfo is not None else found.replace(tzinfo=UTC)


def _seconds(row: Any) -> int:
    """A window's length: the one the key proxy gave, else what its name says, else unknown (0)."""
    if row["window_seconds"]:
        return int(row["window_seconds"])
    name = str(row["window_name"]).lower()
    return WEEK_SECONDS if "week" in name or name == "7d" else 0


def weekly_window(rows: Any) -> str | None:
    """The name of the account's weekly window among its readings, None when it reports none.

    Not simply the longest: Claude's windows come with no length and are named ``weekly``, and the longest
    was taken from whichever row came first (a model's own five-hour window); Codex and OpenCode report a
    monthly window too, and a month's percentage counted as the week's undercharged a visitor fourfold."""
    named = {str(r["window_name"]): _seconds(r) for r in rows}
    weekly = [name for name, seconds in named.items() if seconds == WEEK_SECONDS]
    if weekly:
        return sorted(weekly, key=lambda name: ("week" not in name.lower(), name))[0]
    return None


async def weekly_price(db: Database, config: Any, upstream: str, account: str | None) -> float | None:
    """Window points per token on this account lately, or None when no two readings say.

    The longest window the account reports is its weekly one. Pairs of readings are walked from the
    newest; a pair across a reset (the share fell) or with no work between them says nothing."""
    name = quota_account(upstream, account)
    rows = await db.fetchall(
        "SELECT window_name, sampled_at, used_percent, window_seconds FROM quota_samples WHERE account = ?"
        " ORDER BY sampled_at DESC LIMIT ?", (name, SAMPLES_LOOKED_AT * 4))
    if not rows:
        return None
    weekly = weekly_window(rows)
    if weekly is None:
        return None
    samples = [r for r in rows if r["window_name"] == weekly][:SAMPLES_LOOKED_AT]
    providers = [pid for pid, conf in config.providers.items() if keyproxy_upstream(conf.base_url) == upstream]
    if not providers:
        return None
    marks = ",".join("?" for _ in providers)
    accounts = ("", "default") if not account or account == "default" else (account,)
    account_marks = ",".join("?" for _ in accounts)
    for newer, older in zip(samples, samples[1:], strict=False):
        grown = float(newer["used_percent"]) - float(older["used_percent"])
        if grown <= 0:
            continue
        row = await db.fetchone(
            f"SELECT coalesce(sum(input_tokens + output_tokens), 0) t FROM usage_events WHERE provider_id IN ({marks})"
            f" AND coalesce(account, '') IN ({account_marks}) AND at > ? AND at <= ?",
            (*providers, *accounts, older["sampled_at"], newer["sampled_at"]))
        tokens = int(row["t"] or 0) if row is not None else 0
        if tokens > 0:
            return grown / tokens
    return None


async def charge(db: Database, config: Any, share_id: str, record: UsageRecord) -> tuple[float, float]:
    """Add one call to the link's spend; ``(dollars, weekly points)`` it was charged."""
    usd = pct = 0.0
    if billing_of(config, record.provider_id) == "subscription":
        conf = config.providers.get(record.provider_id)
        upstream = keyproxy_upstream(conf.base_url) if conf is not None else ""
        price = await weekly_price(db, config, upstream, record.account) if upstream else None
        tokens = int(record.normalized.get("input_tokens", 0)) + int(record.normalized.get("output_tokens", 0))
        if price is None:
            # No two readings to price it from: counted at the declared rate rather than at nothing, which is
            # what this did before, and a weekly limit then did not hold at all.
            price = FALLBACK_POINTS_PER_TOKEN
            logger.info("live link %s: no weekly readings for %s, so a call of %d tokens is counted at the declared rate",
                        share_id, quota_account(upstream, record.account), tokens)
        pct = tokens * price
    elif record.cost_usd is not None:
        usd = float(record.cost_usd)
    if usd or pct:
        await db.execute("UPDATE session_shares SET spent_usd = spent_usd + ?, spent_weekly_pct = spent_weekly_pct + ? WHERE id = ?",
                         (usd, pct, share_id))
    return usd, pct


async def spent_of(db: Database, share_id: str) -> tuple[dict[str, Any], float, float] | None:
    """``(policy, dollars, weekly points)`` of the link, None when it is gone or not yet able to say."""
    try:
        row = await db.fetchone("SELECT policy, spent_usd, spent_weekly_pct FROM session_shares WHERE id = ?", (share_id,))
    except Exception:  # noqa: BLE001 — a database without the columns has links with no limits
        return None
    if row is None:
        return None
    try:
        policy = json.loads(row["policy"] or "{}")
    except ValueError:
        policy = {}
    return (policy if isinstance(policy, dict) else {}), float(row["spent_usd"] or 0), float(row["spent_weekly_pct"] or 0)


async def exhausted(app: Application, share_id: str) -> str | None:
    """Which limit of the link is spent: ``usd``, ``weekly_pct``, or None while there is room."""
    db = app.db if hasattr(app, "db") else app
    found = await spent_of(db, share_id)
    if found is None:
        return None
    policy, usd, pct = found
    money, weekly = policy.get("budget_usd"), policy.get("budget_weekly_pct")
    if isinstance(money, int | float) and not isinstance(money, bool) and usd >= float(money):
        return "usd"
    if isinstance(weekly, int | float) and not isinstance(weekly, bool) and pct >= float(weekly):
        return "weekly_pct"
    return None


HOLD_SECONDS = 600.0
"""How long a hold outlives a call whose usage never came back (a failed or cut request): long enough for
the longest call to finish, short enough that a lost one does not keep a link refusing for long."""

HELD = ("This link's limit is close, and calls already under way may spend what is left of it; this one was "
        "not started. It can be sent again once they finish.")

HOLDS = "_link_holds"
"""The session manager's attribute that keeps, per link, ``(until, dollars, weekly points)`` of each call
admitted and not yet counted: kept on the manager so that it lives and dies with the installation's runs."""


def _links(manager: Any) -> dict[str, list[tuple[float, float, float]]]:
    found = getattr(manager, HOLDS, None)
    if found is None:
        found = {}
        setattr(manager, HOLDS, found)
    return found


def _live_holds(manager: Any, share_id: str) -> list[tuple[float, float, float]]:
    links = _links(manager)
    now = time.monotonic()
    kept = [hold for hold in links.get(share_id, []) if hold[0] > now]
    if kept:
        links[share_id] = kept
    else:
        links.pop(share_id, None)
    return kept


def held(manager: Any, share_id: str) -> tuple[float, float]:
    """What the calls under way of a link may still spend: ``(dollars, weekly points)``."""
    found = _live_holds(manager, share_id)
    return sum(hold[1] for hold in found), sum(hold[2] for hold in found)


def release(manager: Any, share_id: str) -> None:
    """A call of the link was counted: its hold goes. The oldest goes first, since calls are not told apart
    here; what matters is the sum, and every admitted call is counted once or times out."""
    found = _live_holds(manager, share_id)
    if found:
        found.pop(0)


def _request_tokens(request: Any) -> int:
    """A dear guess at a request's input tokens: its serialized text at four characters a token, which
    counts pictures and markup as text and so errs on the side a limit must."""
    try:
        return len(request.model_dump_json()) // 4
    except Exception:  # noqa: BLE001 — a request that cannot be measured is held at its output alone
        return 0


async def bound(db: Database, config: Any, endpoint: Any, request: Any) -> tuple[float, float]:
    """The most one call may spend before it is made: its input (guessed dear) and every output token it
    may write, at the model's price in dollars or at the weekly share's price in points. Unpriced and free
    calls bound nothing a limit counts."""
    tokens = _request_tokens(request) + int(getattr(request, "max_tokens", 0) or 0)
    provider = str(getattr(endpoint, "id", "") or "")
    if provider and billing_of(config, provider) == "subscription":
        conf = config.providers.get(provider)
        upstream = keyproxy_upstream(conf.base_url) if conf is not None else ""
        price = await weekly_price(db, config, upstream, "") if upstream else None
        return 0.0, tokens * (price if price is not None else FALLBACK_POINTS_PER_TOKEN)
    if endpoint.kind == "llamacpp" or endpoint.plan_for(request.model):
        return 0.0, 0.0
    price = endpoint.pricing_for(request.model)
    if price is None or price.input is None or price.output is None:
        return 0.0, 0.0
    output = int(getattr(request, "max_tokens", 0) or 0)
    return ((tokens - output) * price.input + output * price.output) / 1_000_000, 0.0


async def reserve(app: Any, share_id: str, usd: float, pct: float) -> str | None:
    """Admit one call of a link and hold what it may spend, or say why not.

    The limit is checked before every call, but spend is known only after one, so calls running side by
    side (the leader's and its helpers') were each admitted against the same remainder and could all cross
    it together. Holding each admitted call's bound makes the next one see the remainder as already
    promised: a call starts only while what is spent and what is held stays under the limit. A lone call
    is always admitted while anything is left, so the most a link can pass its limit by is one call's
    bound, never one per call in flight."""
    db = app.db if hasattr(app, "db") else app
    found = await spent_of(db, share_id)
    if found is None:
        return None
    policy, spent_usd, spent_pct = found
    held_usd, held_pct = held(app, share_id)
    money, weekly = policy.get("budget_usd"), policy.get("budget_weekly_pct")
    if held_usd and isinstance(money, int | float) and not isinstance(money, bool) and spent_usd + held_usd >= float(money):
        return HELD
    if held_pct and isinstance(weekly, int | float) and not isinstance(weekly, bool) and spent_pct + held_pct >= float(weekly):
        return HELD
    if (usd or pct) and (money is not None or weekly is not None):
        _links(app).setdefault(share_id, []).append((time.monotonic() + HOLD_SECONDS, usd, pct))
    return None


UNPRICED = ("This link has a spending limit, and the model {model} has no known price, so what it spends could not be "
            "counted; the call was refused. The person who shared it can allow unpriced models or choose another one.")


def unpriced(endpoint: Any, model: str) -> bool:
    """Whether a call to ``model`` here costs money nobody can count: per token, with no price known.

    Free, local and plan models cost the link nothing a dollar limit counts, so they are not this; nor is
    OpenRouter, which reports each call's cost itself."""
    if endpoint.kind in ("llamacpp", "openrouter") or endpoint.plan_for(model) or model.endswith((":free", "-free")):
        return False
    price = endpoint.pricing_for(model)
    return price is None or price.input is None or price.output is None


async def unpriced_refused(app: Any, share_id: str, endpoint: Any, model: str) -> str | None:
    """The visitor-readable refusal of an unpriced call under a link with a money limit, None to let it go.

    Refused rather than counted at an invented price: a guess low enough not to block a cheap model lets a
    dear one past the limit, and one high enough to hold for a dear one stops a cheap one at its first call.
    The operator can tick ``allow_unpriced``; a link saved before the field existed keeps what it meant then
    (unpriced calls run and count nothing), since that is what its holder was given."""
    db = app.db if hasattr(app, "db") else app
    found = await spent_of(db, share_id)
    if found is None:
        return None
    policy = found[0]
    if policy.get("budget_usd") is None or policy.get("allow_unpriced", True) is not False:
        return None
    return UNPRICED.format(model=model) if unpriced(endpoint, model) else None


class LinkUsageSink(UsageSink):
    """The usage sink, also counting a visitor's turn's calls against its link.

    ``manager`` is the session runner, read at each call: it answers which link a session runs for
    (``link_of``), and its database and configuration price the call. A failure to count is logged and
    never fails the call, which was already made and paid for."""

    def __init__(self, inner: UsageSink, manager: Any) -> None:
        self.inner = inner
        self.manager = manager

    async def record(self, record: UsageRecord) -> None:
        await self.inner.record(record)
        # Not only the calls that name a session running a visitor's turn: the action review, a page read and
        # the translation of the visitor's message before their turn name none, and went uncounted.
        found = getattr(self.manager, "link_for_call", None)
        share = found(record.session_id) if found is not None else (self.manager.link_of(record.session_id) if record.session_id else "")
        if not share:
            return
        try:
            await charge(self.manager.db, self.manager.config, share, record)
        except Exception:  # noqa: BLE001
            logger.warning("could not count a call against live link %s", share, exc_info=True)
        finally:
            release(self.manager, share)


__all__ = ["FALLBACK_POINTS_PER_TOKEN", "HELD", "STOPPED", "UNPRICED", "LinkUsageSink", "billing_of", "bound", "charge", "exhausted", "held", "release", "reserve", "quota_account", "spent_of", "unpriced", "weekly_window", "unpriced_refused", "weekly_price"]
