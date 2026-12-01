"""What a live link's visitors have spent, and whether the link's limit is reached.

Every model call is recorded through one sink (:class:`LinkUsageSink`); a call made by a session that is
running a visitor's turn (:meth:`SessionManager.link_of`) is also added to that link's row in
``session_shares``: its price into ``spent_usd`` for a metered model, its estimated share of the weekly
window into ``spent_weekly_pct`` for a subscription one. The operator's own runs carry no link and are
never counted.

The weekly share is an estimate, and how it is made matters to anyone trusting the limit. The key proxy
reports a window's used percentage for the whole account; other sessions spend the same account at the
same time, so the window's growth over a visitor's turn is not the visitor's. What is known per call is
its tokens. So the account's price of a token in window points is read from the whole of its current
window: how far the percentage has grown since the window last reset, divided by every token that went
through the account in that time, all sessions together. A call is charged its tokens at that price, and
the charge is kept per account (``spent_weekly``): a link moved to another subscription starts that
subscription's share from nothing, since a point of one plan is not a point of another.

The price was first read from the last two readings between which the percentage grew. The provider rounds
the percentage to whole points, so that pair is where a point that took hours to earn ticked over, and the
whole point was laid on the tokens of the minute or two between the readings: a visitor's dozen calls were
charged fifteen points on an account whose week showed a third of a point for them.

It is still wrong where:

- the account is spent outside this installation (the provider's own app or command line on the same
  login): that growth is laid on the tokens counted here, so the price errs dear;
- a window has grown less than a point since it reset and no earlier window is retained: no price is known
  and the call is charged at the declared, deliberately dear :data:`FALLBACK_POINTS_PER_TOKEN`;
- the provider weighs a dearer model on the same plan more: tokens are weighed by kind (a cached read a
  tenth of fresh input, output five times) but not by model.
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
"""Weekly points a weighed token (:func:`weighed`) costs when no readings price it: one point per 400 000. Measured on this installation's own week of readings, a
point of Claude's weekly window bought 12–14 million such tokens on average and 1.6–2.1 million in the
median interval between two readings; the dearest tenth of the intervals was 360–520 thousand (OpenCode's
200 thousand). So the rate overcharges nearly every turn several times over, which is the side a limit the
operator set has to err on: a visitor stopped early can be given more, one let past cannot be undone."""
SAMPLES_LOOKED_AT = 50
CACHE_READ_WEIGHT = 0.1
OUTPUT_WEIGHT = 5.0
"""What a cached read and an output token weigh beside a fresh input token, as the providers price them. A
conversation with a long history sends it again cached on every call: counted as fresh input, twelve short
tool calls weighed like four million tokens of work."""
ENOUGH_GROWTH = 3.0
"""Window points the price is read over at least, reaching into the window before when the current one has
grown less: over one whole point the rounding alone is half the answer."""
RESET_DROP = 2.0
"""A fall of the percentage by this much is the window starting again; a reading wavers by one point."""
WEIGHED_SQL = (f"max(input_tokens - coalesce(cache_read_tokens, 0), 0) + {CACHE_READ_WEIGHT} * coalesce(cache_read_tokens, 0)"
               f" + {OUTPUT_WEIGHT} * output_tokens")


def weighed(normalized: dict[str, Any]) -> float:
    """A call's tokens as one number a window's points are divided over (the same sum as :data:`WEIGHED_SQL`)."""
    taken, cached = int(normalized.get("input_tokens", 0) or 0), int(normalized.get("cache_read_tokens", 0) or 0)
    return max(taken - cached, 0) + CACHE_READ_WEIGHT * cached + OUTPUT_WEIGHT * int(normalized.get("output_tokens", 0) or 0)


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
    """Window points per weighed token on this account, or None when its readings do not say.

    Read over the account's current window, from its reset to the last reading that moved, and over the
    window before as well while that is under :data:`ENOUGH_GROWTH` points."""
    name = quota_account(upstream, account)
    rows = await db.fetchall(
        "SELECT window_name, sampled_at, used_percent, window_seconds FROM quota_samples WHERE account = ?"
        " ORDER BY sampled_at DESC LIMIT ?", (name, SAMPLES_LOOKED_AT * 4))
    if not rows:
        return None
    weekly = weekly_window(rows)
    if weekly is None:
        return None
    providers = [pid for pid, conf in config.providers.items() if keyproxy_upstream(conf.base_url) == upstream]
    if not providers:
        return None
    # Only the readings where the percentage moved: a week holds thousands of readings and a few dozen moves.
    moves = await db.fetchall(
        "SELECT sampled_at, used_percent FROM (SELECT sampled_at, used_percent, lag(used_percent) OVER (ORDER BY sampled_at) earlier"
        " FROM quota_samples WHERE account = ? AND window_name = ?) WHERE earlier IS NULL OR used_percent != earlier ORDER BY sampled_at",
        (name, weekly))
    windows: list[list[Any]] = []
    for move in moves:
        if windows and float(move["used_percent"]) > float(windows[-1][-1]["used_percent"]) - RESET_DROP:
            windows[-1].append(move)
        else:
            windows.append([move])
    marks = ",".join("?" for _ in providers)
    accounts = ("", "default") if not account or account == "default" else (account,)
    account_marks = ",".join("?" for _ in accounts)
    grown = work = 0.0
    for window in reversed(windows):
        first, last = window[0], window[-1]
        growth = float(last["used_percent"]) - float(first["used_percent"])
        if growth > 0:
            row = await db.fetchone(
                f"SELECT coalesce(sum({WEIGHED_SQL}), 0) t FROM usage_events WHERE provider_id IN ({marks})"
                f" AND coalesce(account, '') IN ({account_marks}) AND at > ? AND at <= ?",
                (*providers, *accounts, first["sampled_at"], last["sampled_at"]))
            grown += growth
            work += float(row["t"] or 0) if row is not None else 0.0
        if grown >= ENOUGH_GROWTH:
            break
    return grown / work if grown > 0 and work > 0 else None


def _path(account: str) -> str:
    return '$."' + account.replace('"', "") + '"'


async def charge(db: Database, config: Any, share_id: str, record: UsageRecord) -> tuple[float, float]:
    """Add one call to the link's spend; ``(dollars, weekly points)`` it was charged."""
    usd = pct = 0.0
    name = ""
    if billing_of(config, record.provider_id) == "subscription":
        conf = config.providers.get(record.provider_id)
        upstream = keyproxy_upstream(conf.base_url) if conf is not None else ""
        price = await weekly_price(db, config, upstream, record.account) if upstream else None
        tokens = weighed(record.normalized)
        name = quota_account(upstream, record.account) if upstream else record.provider_id
        if price is None:
            # No readings to price it from: counted at the declared rate rather than at nothing, which is
            # what this did before, and a weekly limit then did not hold at all.
            price = FALLBACK_POINTS_PER_TOKEN
            logger.info("live link %s: no weekly readings for %s, so a call of %d weighed tokens is counted at the declared rate",
                        share_id, name, tokens)
        pct = tokens * price
    elif record.cost_usd is not None:
        usd = float(record.cost_usd)
    if pct:
        await db.execute(
            "UPDATE session_shares SET spent_weekly = json_set(spent_weekly, ?, coalesce(json_extract(spent_weekly, ?), 0) + ?) WHERE id = ?",
            (_path(name), _path(name), pct, share_id))
    if usd:
        await db.execute("UPDATE session_shares SET spent_usd = spent_usd + ? WHERE id = ?", (usd, share_id))
    return usd, pct


def link_account(config: Any, policy: dict[str, Any]) -> str | None:
    """The subscription account a link's turns run on by its policy, as the readings name it; None when the
    policy names no model or the model is not a plan's."""
    roles = policy.get("roles")
    rule = roles.get("main") if isinstance(roles, dict) else None
    if not isinstance(rule, dict) or config is None:
        return None
    preset = getattr(config, "presets", {}).get(str(rule.get("preset") or ""))
    conf = config.providers.get(preset.provider) if preset is not None else None
    upstream = keyproxy_upstream(conf.base_url) if conf is not None else ""
    return quota_account(upstream, str(rule.get("account") or "")) if upstream else None


def weekly_on(spent: dict[str, float], account: str | None) -> float:
    """The weekly points a link has spent on ``account``; with no account known, the most it has spent on
    any, so that a limit never reads as unspent for want of a name."""
    return spent.get(account, 0.0) if account is not None else max(spent.values(), default=0.0)


def weekly_shown(config: Any, policy: Any, raw: Any) -> float:
    """The one number a link's screens show against its weekly limit: what it has spent on the subscription
    its policy names now."""
    if not isinstance(policy, dict):
        try:
            policy = json.loads(policy or "{}")
        except (TypeError, ValueError):
            policy = {}
    return weekly_on(weekly_spent(raw), link_account(config, policy if isinstance(policy, dict) else {}))


def weekly_spent(raw: Any) -> dict[str, float]:
    try:
        found = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return {str(name): float(value) for name, value in found.items() if isinstance(value, int | float)} if isinstance(found, dict) else {}


async def spent_of(db: Database, share_id: str) -> tuple[dict[str, Any], float, dict[str, float]] | None:
    """``(policy, dollars, weekly points by account)`` of the link, None when it is gone or not yet able to say."""
    try:
        row = await db.fetchone("SELECT policy, spent_usd, spent_weekly FROM session_shares WHERE id = ?", (share_id,))
    except Exception:  # noqa: BLE001 — a database without the columns has links with no limits
        return None
    if row is None:
        return None
    try:
        policy = json.loads(row["policy"] or "{}")
    except ValueError:
        policy = {}
    return (policy if isinstance(policy, dict) else {}), float(row["spent_usd"] or 0), weekly_spent(row["spent_weekly"])


async def exhausted(app: Application, share_id: str, account: str | None = None) -> str | None:
    """Which limit of the link is spent: ``usd``, ``weekly_pct``, or None while there is room.

    The weekly limit is a share of one subscription, so it is read against ``account``, the one the call goes
    out on, or else the one the link's policy names."""
    db = app.db if hasattr(app, "db") else app
    found = await spent_of(db, share_id)
    if found is None:
        return None
    policy, usd, spent = found
    money, weekly = policy.get("budget_usd"), policy.get("budget_weekly_pct")
    if isinstance(money, int | float) and not isinstance(money, bool) and usd >= float(money):
        return "usd"
    if isinstance(weekly, int | float) and not isinstance(weekly, bool):
        account = account if account is not None else link_account(getattr(app, "config", None), policy)
        if weekly_on(spent, account) >= float(weekly):
            return "weekly_pct"
    return None


def call_account(manager: Any, endpoint: Any, model: str, session_id: str | None) -> tuple[str, str] | None:
    """``(upstream, account)`` a call is about to go out on, None for an endpoint behind no key proxy."""
    upstream = keyproxy_upstream(getattr(endpoint, "base_url", "") or "")
    if not upstream:
        return None
    router = getattr(getattr(manager, "providers", None), "accounts", None)
    chain = router.chain(endpoint, model, session_id) if router is not None else []
    return upstream, (chain[0] if chain else "")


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


async def bound(db: Database, config: Any, endpoint: Any, request: Any, account: str = "") -> tuple[float, float]:
    """The most one call may spend before it is made: its input (guessed dear) and every output token it
    may write, at the model's price in dollars or at the weekly share's price in points. Unpriced and free
    calls bound nothing a limit counts."""
    output = int(getattr(request, "max_tokens", 0) or 0)
    tokens = _request_tokens(request) + output
    provider = str(getattr(endpoint, "id", "") or "")
    if provider and billing_of(config, provider) == "subscription":
        conf = config.providers.get(provider)
        upstream = keyproxy_upstream(conf.base_url) if conf is not None else ""
        price = await weekly_price(db, config, upstream, account) if upstream else None
        return 0.0, (tokens - output + OUTPUT_WEIGHT * output) * (price if price is not None else FALLBACK_POINTS_PER_TOKEN)
    if endpoint.kind == "llamacpp" or endpoint.plan_for(request.model):
        return 0.0, 0.0
    price = endpoint.pricing_for(request.model)
    if price is None or price.input is None or price.output is None:
        return 0.0, 0.0
    return ((tokens - output) * price.input + output * price.output) / 1_000_000, 0.0


async def reserve(app: Any, share_id: str, usd: float, pct: float, account: str | None = None) -> str | None:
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
    policy, spent_usd, spent = found
    held_usd, held_pct = held(app, share_id)
    money, weekly = policy.get("budget_usd"), policy.get("budget_weekly_pct")
    spent_pct = weekly_on(spent, account if account is not None else link_account(getattr(app, "config", None), policy))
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


__all__ = ["FALLBACK_POINTS_PER_TOKEN", "HELD", "STOPPED", "UNPRICED", "LinkUsageSink", "billing_of", "bound", "call_account", "charge", "exhausted", "link_account", "held", "release", "reserve", "quota_account", "spent_of", "unpriced", "weekly_on", "weekly_shown", "weekly_spent", "weekly_window", "weighed", "unpriced_refused", "weekly_price"]
