"""Pin every applicable dollar balance before a hosted model can begin charging it."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from protocore.contracts.llm import LLMProviderError, LLMRequest, ProviderFailure, ProviderFailureReason

from daedalus.host import share_spend
from daedalus.providers.failure_evidence import FailureEvidence
from daedalus.providers.openai_compat import ProviderEndpoint
from daedalus.providers.pricing import ModelPricing, complete_usage
from daedalus.stores.comparison_funding import PairAllocation
from daedalus.stores.control import ControlDenied, canonical, one
from daedalus.stores.goal_budget import charge_for_session_in, goal_constraints_in, pin_reservation_in
from daedalus.stores.inference_budget import BudgetRefused, Constraint, InferenceBudget, microusd
from daedalus.stores.provider_holds import ProviderHolds, pinned_target_in
from daedalus.stores.update_drains import UpdateDrainActive, UpdateDrainPaused, assert_admission_open_in

if TYPE_CHECKING:
    from daedalus.host.session_runner import SessionManager


def maximum_rate(*values: float | None) -> Decimal:
    rates = [Decimal(str(value)) for value in values if value is not None]
    if not rates or any(not rate.is_finite() or rate < 0 for rate in rates):
        raise BudgetRefused("the rate card has an unknown or invalid price")
    return max(rates)


def quotable(endpoint: ProviderEndpoint, model: str) -> bool:
    """Whether a call to this model gets a dollar reservation: local, or priced with a provider ceiling.

    Anything else (a subscription login, an unpriced gateway or self-hosted model) runs unreserved
    and its spend shows as unknown; only a prepaid comparison refuses it.
    """
    if endpoint.kind == "llamacpp":
        return True
    if endpoint.plan_for(model):
        # A plan the operator named on one model of a metered endpoint: nothing is charged to reserve.
        return False
    price = endpoint.pricing.get(model)
    return not (price is None or price.input is None or price.output is None
                or price.input_limit is None or not price.limit_source)


def model_quote(endpoint: ProviderEndpoint, model: str, output: int) -> tuple[dict[str, Any], int]:
    """Share the provider ceiling and worst published rate between launch and each real send."""
    if type(output) is not int or not 1 <= output <= 2**63 - 1:
        raise BudgetRefused('a finite output token cap is required before inference')
    free = endpoint.kind == 'llamacpp'
    price = endpoint.pricing.get(model)
    if free:
        input_bound = 0
        input_rate = output_rate = Decimal(0)
    else:
        if price is None or price.input is None or price.output is None or price.input_limit is None or not price.limit_source:
            raise BudgetRefused('this model needs a priced, provider-enforced input ceiling before a capped call')
        input_bound = price.input_limit
        if type(input_bound) is not int or not 1 <= input_bound <= 2**63 - 1:
            raise BudgetRefused("the provider's billable input ceiling is invalid")
        input_rate = maximum_rate(price.input, price.input_off_peak, price.cache_hit, price.cache_hit_off_peak, price.cache_write)
        output_rate = maximum_rate(price.output, price.output_off_peak)
    quoted = microusd((input_rate * input_bound + output_rate * output) / Decimal(1_000_000))
    quote = {'provider_id': endpoint.id, 'provider_kind': endpoint.kind, 'model': model, 'input_bound': input_bound,
             'output_bound': output, 'input_rate': str(input_rate), 'output_rate': str(output_rate),
             'bound_source': price.limit_source if price is not None and not free else 'operator-local-model',
             'rate_card': asdict(price) if price is not None and not free else None}
    return quote, quoted


class HostInferenceAdmission:
    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.db = manager.db
        self.store = InferenceBudget(self.db)
        self.failures = ProviderHolds(self.db)

    async def failure(self, endpoint: ProviderEndpoint, request: LLMRequest,
                      reservation_id: str | None, evidence: FailureEvidence) -> str | None:
        return await self.failures.failure(endpoint, request, reservation_id, evidence)

    async def quote_for_member(self, staff_id: str, *, slot_id: str, slot: int,
                               allowance_microusd: int) -> Any:
        async with self.db.transaction() as conn:
            return await self.quote_for_member_in(conn, staff_id, slot_id=slot_id, slot=slot,
                                                  allowance_microusd=allowance_microusd)

    async def quote_for_member_in(self, conn: Any, staff_id: str, *, slot_id: str, slot: int,
                                  allowance_microusd: int) -> Any:
        """Resolve the selected staff preset once; a comparison cannot spend on a fallback rung."""

        member = await one(conn, 'SELECT harness,model,archived_at FROM staff WHERE id = ?', (staff_id,))
        if member is None or member['harness'] != 'daedalus' or member['archived_at']:
            raise BudgetRefused('the comparison needs an active native worker')
        if member['model'] and member['model'] not in self.manager.config.presets:
            raise BudgetRefused('the worker model preset no longer exists')
        rungs, preset = self.manager.resolve_model({'preset': member['model']} if member['model'] else {})
        if not rungs:
            raise BudgetRefused('the selected comparison model is unavailable')
        adapter, model = rungs[0]
        quote, _ = model_quote(adapter.endpoint, model, int(preset.max_output_tokens))
        return PairAllocation(slot_id, slot, staff_id, adapter.endpoint.id, model, allowance_microusd,
                              hashlib.sha256(canonical(quote).encode()).hexdigest(), quote)

    def prelaunch_constraints(self, provider_ids: tuple[str, ...]) -> tuple[Constraint, ...]:
        """Current installation and provider caps before the alternative sessions exist."""
        manager = self.manager
        limits = manager.config.limits
        result = []
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        if limits.usd_per_day > 0:
            result.append(Constraint(f"daily:{today}", microusd(limits.usd_per_day), since=today))
        since = limits.total_since or None
        if limits.usd_total > 0:
            result.append(Constraint(f"total:{since or 'all'}", microusd(limits.usd_total), since=since))
        for provider_id in dict.fromkeys(provider_ids):
            provider_cap = limits.usd_total_per_provider.get(provider_id, 0)
            if provider_cap > 0:
                result.append(Constraint(f"provider:{provider_id}:{since or 'all'}", microusd(provider_cap),
                                         provider_id=provider_id, since=since))
        return tuple(result)

    async def _constraints(self, conn: Any, endpoint: ProviderEndpoint, request: LLMRequest) -> tuple[Constraint, ...]:
        manager = self.manager
        limits = manager.config.limits
        result = list(self.prelaunch_constraints((endpoint.id,)))
        observer = request.observability
        if observer is None or not observer.session_id:
            return tuple(result)
        identity = observer.session_id
        seen = set()
        while identity:
            if identity in seen or len(seen) >= 256:
                raise BudgetRefused("the session's spending ownership is cyclic or too deep")
            seen.add(identity)
            row = await one(conn, "SELECT metadata FROM sessions WHERE id = ?", (identity,))
            if row is None:
                # A removed ancestor has no cap left to keep; refusing here stopped every call of
                # a subagent whose parent session had been deleted.
                break
            metadata = json.loads(row["metadata"])
            cap = metadata.get("usd_cap")
            if cap is not None:
                cursor = await conn.execute(
                    "WITH RECURSIVE owned(id) AS (SELECT ? UNION SELECT s.id FROM sessions s"
                    " JOIN owned o ON json_extract(s.metadata,'$.subagent_of') = o.id) SELECT id FROM owned",
                    (identity,),
                )
                descendants = tuple(row["id"] for row in await cursor.fetchall())
                await cursor.close()
                result.append(Constraint(f"session:{identity}", microusd(cap), session_ids=descendants))
            identity = str(metadata.get("subagent_of") or "")
        if observer.run_id:
            run = await one(conn, "SELECT session_id FROM runs WHERE id = ?", (observer.run_id,))
            if run is None or run["session_id"] != observer.session_id:
                raise BudgetRefused("the charged run belongs to another session")
            state = manager.live_state(observer.session_id)
            bounds = manager.run_bounds(state) if state is not None else None
            role_cap = bounds.usd_per_run if bounds is not None else None
            cap = role_cap if role_cap is not None else limits.usd_per_run
            if cap > 0 or role_cap is not None:
                result.append(Constraint(f"run:{observer.run_id}", microusd(cap), run_id=observer.run_id))
        return tuple(result)

    async def start(self, endpoint: ProviderEndpoint, request: LLMRequest, body: dict[str, Any]) -> str | None:
        await self._refuse_spent_link(endpoint, request)
        try:
            async with self.db.transaction() as conn:
                await assert_admission_open_in(conn)
                observer = request.observability
                attempt = None
                if observer is not None and observer.session_id:
                    if observer.run_id:
                        target = await pinned_target_in(conn, observer.session_id, observer.run_id)
                        if target is not None:
                            configured = self.manager.providers.get(str(target["provider_id"])).endpoint
                            if ((endpoint.id, request.model) != (target["provider_id"], target["model"])
                                    or target["provider_source_digest"] != endpoint.source_digest()
                                    or target["provider_source_digest"] != configured.source_digest()):
                                raise ControlDenied("the resumed provider connection changed after approval")
                    executions = getattr(self.manager, "execution_store", None)
                    if executions is not None:
                        attempt = await executions.check_inference(conn, observer.session_id, observer.run_id)
                    else:
                        worker = await one(conn, "WITH RECURSIVE owned(id) AS (SELECT ? UNION"
                                           " SELECT json_extract(s.metadata,'$.subagent_of') FROM sessions s"
                                           " JOIN owned o ON s.id = o.id"
                                           " WHERE json_extract(s.metadata,'$.subagent_of') IS NOT NULL)"
                                           " SELECT 1 FROM owned o JOIN sessions s ON s.id = o.id"
                                           " WHERE json_extract(s.metadata,'$.staff_session_id') IS NOT NULL"
                                           " OR EXISTS (SELECT 1 FROM staff_sessions w WHERE w.session_id = s.id) LIMIT 1",
                                           (observer.session_id,))
                        if worker is not None:
                            raise ControlDenied("worker inference requires the current host execution owner")
                charge = (await charge_for_session_in(conn, observer.session_id)
                          if observer is not None and observer.session_id else None)
                free = endpoint.kind == "llamacpp"
                constraints = () if free else await self._constraints(conn, endpoint, request)
                if charge is not None:
                    constraints += await goal_constraints_in(conn, charge.project_id,
                                                              coordinator=charge.coordinator)
                if not quotable(endpoint, request.model):
                    # A prepaid comparison promised a fixed spend and cannot send an unpriced call.
                    comparison = await one(conn, 'SELECT 1 FROM comparison_funding_slots WHERE attempt_id = ?',
                                           (attempt.id,)) if attempt is not None else None
                    if comparison is not None:
                        raise BudgetRefused("this model needs a priced, provider-enforced input ceiling before a capped call")
                    # Anything else goes ahead unreserved; its spend shows as unknown. Refusing every
                    # unpriced call under any cap stopped every coordinator on a subscription model
                    # (Grok, Codex, Claude through their logins publish no per-token price), which a
                    # dollar ceiling cannot bound anyway.
                    return None
                quote, quoted = model_quote(endpoint, request.model, body.get('max_tokens'))
                quote['quoted_at'] = datetime.now(UTC).isoformat()
                observer = request.observability
                reservation = uuid.uuid4().hex
                await self.store.reserve_in(
                    conn, reservation_id=reservation, provider_id=endpoint.id, model=request.model,
                    session_id=observer.session_id if observer else None, run_id=observer.run_id if observer else None,
                    request_digest=hashlib.sha256(canonical(body).encode()).hexdigest(), quoted_microusd=quoted,
                    rate_version=hashlib.sha256(canonical(quote).encode()).hexdigest(), quote=quote,
                    constraints=constraints,
                    execution_attempt_id=attempt.id if attempt is not None else None,
                )
                if charge is not None:
                    await pin_reservation_in(conn, reservation, charge)
                await self.store.start_in(conn, reservation)
                return reservation
        except UpdateDrainActive as exc:
            # An authority error would settle the run and discard its recoverable snapshot.
            raise UpdateDrainPaused(str(exc)) from exc
        except BudgetRefused as exc:
            # ``budget``: the run reports the operator's own cap, not a vendor's refusal, and nothing in the
            # loop retries it or moves down the chain, since every rung meets the same cap.
            raise LLMProviderError(f"inference budget: {exc}", classified=ProviderFailure(
                reason=ProviderFailureReason.budget, retryable=False, provider_message=str(exc))) from exc
        except ControlDenied as exc:
            # No reason of the core's names the host's own authority; ``unknown`` never moves the chain,
            # and not retryable is final, which is what a refusal by the operator's control plane means.
            raise LLMProviderError(f"inference authority: {exc}", classified=ProviderFailure(
                reason=ProviderFailureReason.unknown, retryable=False, provider_message=str(exc))) from exc

    async def _refuse_spent_link(self, endpoint: ProviderEndpoint, request: LLMRequest) -> None:
        """Refuse a call of a live link's visitor's turn once the link's limit is spent.

        Here, before every call, rather than only after one: the core's cooperative stop, asked for from
        the event of a finished call, let the same turn make two more calls before it ended."""
        observer = request.observability
        session_id = observer.session_id if observer is not None else None
        link_for = getattr(self.manager, "link_for_call", None)
        if link_for is not None:
            share = link_for(session_id)
        else:
            link_of = getattr(self.manager, "link_of", None)
            share = link_of(session_id) if link_of is not None and session_id else ""
        if not share:
            return
        route = share_spend.call_account(self.manager, endpoint, request.model, session_id)
        account = share_spend.quota_account(*route) if route is not None else None
        spent = await share_spend.exhausted(self.manager, share, account)
        if spent is not None:
            note = share_spend.STOPPED[spent]
            raise LLMProviderError(f"inference budget: {note}", classified=ProviderFailure(
                reason=ProviderFailureReason.budget, retryable=False, provider_message=note))
        if (note := await share_spend.unpriced_refused(self.manager, share, endpoint, request.model)) is not None:
            raise LLMProviderError(f"inference budget: {note}", classified=ProviderFailure(
                reason=ProviderFailureReason.budget, retryable=False, provider_message=note))
        usd, pct = await share_spend.bound(self.manager.db, self.manager.config, endpoint, request, route[1] if route is not None else "")
        if (note := await share_spend.reserve(self.manager, share, usd, pct, account)) is not None:
            raise LLMProviderError(f"inference budget: {note}", classified=ProviderFailure(
                reason=ProviderFailureReason.budget, retryable=False, provider_message=note))

    async def cost(self, reservation_id: str, raw: dict[str, Any], normalized: dict[str, Any]) -> float | None:
        row = await self.db.fetchone("SELECT quote_json FROM inference_reservations WHERE id = ?", (reservation_id,))
        if row is None:
            # The reply already arrived; missing bookkeeping makes its cost unknown, not the answer lost.
            return None
        quote = json.loads(row["quote_json"])
        if quote["provider_kind"] == "llamacpp":
            return 0.0
        if raw.get("cost") is not None:
            return microusd(raw["cost"]) / 1_000_000
        if not complete_usage(raw):
            return None
        rate = ModelPricing.from_entry(quote["rate_card"])
        return rate.cost(normalized, now=datetime.fromisoformat(quote["quoted_at"]))

    async def interrupted(self, reservation_id: str, reason: str) -> None:
        async with self.db.transaction() as conn:
            await self.store.unknown_in(conn, reservation_id, reason)
