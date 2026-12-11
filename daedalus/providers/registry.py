"""Build provider adapters from configuration."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from protocore.contracts.llm import LLMRequest
from protocore.providers.openai_compat import ReasoningReplay

from daedalus.config import (
    ProviderConfig,
    RuntimeConfig,
    Settings,
    first_byte_timeout_for,
    keyproxy_upstream,
    login_route,
    native_vendor,
    reasoning_replay_for,
)
from daedalus.host.setting_refs import provider_key
from daedalus.providers.accounts import AccountRouter
from daedalus.providers.admission import InferenceAdmission
from daedalus.providers.context_window import windows_from_catalog
from daedalus.providers.image_fit import FittedImages
from daedalus.providers.native import NATIVE_SCHEME, NativeProvider
from daedalus.providers.openai_compat import (
    ImageLoader,
    OpenAICompatibleProvider,
    ProviderEndpoint,
    UnreachableNotice,
    UsageSink,
)
from daedalus.providers.pricing import (
    ANTHROPIC_HOUR_WRITE,
    BUILTIN,
    ModelPricing,
    matching_key,
    pricing_table,
    with_cache_write,
)
from daedalus.providers.tls import shared_context

if TYPE_CHECKING:
    from daedalus.stores.subscription_accounts import SubscriptionAccounts

logger = logging.getLogger(__name__)

VENDOR_HOSTS = {"deepseek": "api.deepseek.com", "openrouter": "openrouter.ai", "opencode": "opencode.ai"}


def _is_vendor_host(kind: str, base_url: str) -> bool:
    host = (urlsplit(base_url if "://" in base_url else "//" + base_url).hostname or "").lower()
    return host == VENDOR_HOSTS.get(kind, "")


class ProviderUnavailable(KeyError):
    """A provider endpoint is not configured or has no key. A ``KeyError``, as it always was, and it
    names the endpoint's key row so a refusal can take the operator there."""

    def __init__(self, provider_id: str, available: Sequence[str]) -> None:
        self.message = f"provider {provider_id!r} is not configured or has no API key; available: {list(available)}"
        super().__init__(self.message)
        self.setting = provider_key(provider_id)

    def __str__(self) -> str:
        # A KeyError's own str() is the repr of its argument, quotes and all.
        return self.message


class ProviderRegistry:
    """Configured endpoints → live adapters (one shared HTTP client each)."""

    def __init__(
        self,
        settings: Settings,
        config: RuntimeConfig,
        *,
        usage_sink: UsageSink | None = None,
        image_loader: ImageLoader | None = None,
        admission: InferenceAdmission | None = None,
        fitted_images: FittedImages | None = None,
        accounts: SubscriptionAccounts | None = None,
    ) -> None:
        self._settings = settings
        self._fitted_images = fitted_images
        self._usage_sink = usage_sink
        self._image_loader = image_loader
        self._admission = admission
        self.accounts = AccountRouter(accounts, self._account_for) if accounts is not None else None
        """Which subscription account each call goes out on; None where accounts are not kept (a bare registry in a test)."""
        self._providers: dict[str, OpenAICompatibleProvider] = {}
        self._retired: list[OpenAICompatibleProvider] = []
        self._users: dict[OpenAICompatibleProvider, int] = {}
        self._fetched: dict[str, dict[str, ModelPricing]] = {}
        """Prices fetched from models.dev, by provider kind; under the operator's own entries."""
        self.catalog_windows: dict[str, int] = {}
        """Context windows from the same models.dev catalogue, by model id (see ``context_window``)."""
        self.on_context_refusal: Callable[[str, str, int], None] | None = None
        """Told of every refusal that states a model's real window; set by the context-window service."""
        self.on_route_refusal: Callable[[str, str], None] | None = None
        """Told when none of a model's chosen OpenRouter providers could serve it; set by the routes service."""
        self.on_model_refusal: Callable[[str, str, int, str], None] | None = None
        """Told of every refusal but a routing one, with its status and body; set by the model health marks."""
        self.on_unreachable: UnreachableNotice | None = None
        """Told of every pause a request spends waiting for an endpoint that refused the connection, and of
        its end; set by the session runner, which shows the wait on the run's screen."""
        self.reload(config)

    def _images_for(self, provider_id: str, model: str) -> bool:
        config = getattr(self, "_config", None)
        if config is None:
            return False
        return any(p.provider == provider_id and p.model == model and p.images for p in config.presets.values())

    def _account_for(self, provider_id: str, model: str) -> str:
        """The account the operator chose for this model, "" for the upstream's default.

        One choice per endpoint and model, as for the OpenRouter route: the adapter sees only those two, so the
        settings write it to every preset of the pair."""
        config = getattr(self, "_config", None)
        if config is None:
            return ""
        return next((p.account for p in config.presets.values() if p.provider == provider_id and p.model == model and p.account), "")

    def _context_refusal(self, provider_id: str, model: str, window: int) -> None:
        # Looked up on every call rather than bound at construction: the service that listens is
        # installed after the registry has built its adapters.
        if self.on_context_refusal is not None:
            self.on_context_refusal(provider_id, model, window)

    def _route_of(self, provider_id: str, model: str) -> tuple[str, ...]:
        config = getattr(self, "_config", None)
        return config.openrouter_route(provider_id, model) if config is not None else ()

    def _route_refusal(self, provider_id: str, model: str) -> None:
        # Late for the same reason as the window's: this service is installed after the adapters are built.
        if self.on_route_refusal is not None:
            self.on_route_refusal(provider_id, model)

    def _model_refusal(self, provider_id: str, model: str, status: int, text: str) -> None:
        if self.on_model_refusal is not None:
            self.on_model_refusal(provider_id, model, status, text)

    async def _unreachable(self, provider_id: str, request: LLMRequest, retry_in: float | None) -> None:
        # Late as well: the runner that listens is built around this registry.
        if self.on_unreachable is not None:
            await self.on_unreachable(provider_id, request, retry_in)

    def reload(self, config: RuntimeConfig) -> None:
        fresh: dict[str, OpenAICompatibleProvider] = {}
        for provider_id, pc in config.providers.items():
            endpoint = self._endpoint(provider_id, pc)
            if endpoint is None:
                continue
            existing = self._providers.get(provider_id)
            if existing is not None and existing.endpoint == endpoint:
                fresh[provider_id] = existing
                continue
            if existing is not None:
                self._retired.append(existing)
            # A native provider is no endpoint: its place here is a stand-in that refuses single requests.
            adapter = NativeProvider if pc.kind == "native" else OpenAICompatibleProvider
            fresh[provider_id] = adapter(
                endpoint,
                client=httpx.AsyncClient(
                    timeout=httpx.Timeout(endpoint.timeout_seconds, connect=30.0), verify=shared_context()
                ),
                usage_sink=self._usage_sink,
                image_loader=self._image_loader,
                images_for=lambda model, pid=provider_id: self._images_for(pid, model),
                routing_for=lambda model, pid=provider_id: self._route_of(pid, model),
                route_refusal=self._route_refusal,
                on_unreachable=self._unreachable,
                admission=self._admission,
                context_refusal=self._context_refusal,
                fitted_images=self._fitted_images,
                accounts=self.accounts,
                model_refusal=self._model_refusal,
            )
        self._config = config
        self._retired.extend(p for pid, p in self._providers.items() if pid not in fresh)
        self._providers = fresh

    async def close_retired(self) -> None:
        """Close replaced adapters only after their whole run releases them, including pauses."""
        retired, self._retired = self._retired, []
        for provider in retired:
            if self._users.get(provider, 0):
                self._retired.append(provider)
            else:
                await provider.aclose()

    @contextmanager
    def hold(self, providers: Sequence[OpenAICompatibleProvider]) -> Iterator[None]:
        """Keep a run's adapters alive between requests while settings can replace the registry."""
        held = set(providers)
        for provider in held:
            self._users[provider] = self._users.get(provider, 0) + 1
        try:
            yield
        finally:
            for provider in held:
                remaining = self._users[provider] - 1
                if remaining:
                    self._users[provider] = remaining
                else:
                    del self._users[provider]

    def _endpoint(self, provider_id: str, pc: ProviderConfig) -> ProviderEndpoint | None:
        base_url = pc.base_url
        headers: dict[str, str] = {}
        env_keys = {
            "deepseek": self._settings.deepseek_api_key,
            "openrouter": self._settings.openrouter_api_key,
            "vllm": self._settings.vllm_api_key,
        }
        if pc.kind == "openrouter":
            headers = {"HTTP-Referer": "https://github.com/anchor-inference/daedalus", "X-Title": "Daedalus"}
        elif pc.kind == "vllm":
            # The environment pair is the deployment-time default; the operator may point
            # any of these at a different endpoint (base_url, api_key) in config.toml.
            base_url = base_url or self._settings.vllm_base_url
        # A per-endpoint key stored in config.toml wins; otherwise fall back to the
        # environment key of the built-in kinds. Self-hosted endpoints need no key at all.
        api_key = pc.api_key or env_keys.get(pc.kind, "")
        if pc.kind == "native":
            vendor = native_vendor(provider_id)
            if not vendor:
                return None  # a native provider under any other id names no client
            # A plan whatever the entry says: the client spends the operator's subscription, and a price
            # here would turn its token counts into money nobody was charged.
            return ProviderEndpoint(id=provider_id, kind=pc.kind, base_url=NATIVE_SCHEME + vendor, timeout_seconds=pc.timeout_seconds, subscription=True)
        if not base_url:
            return None
        if pc.kind in ("deepseek", "openrouter", "opencode") and not api_key and _is_vendor_host(pc.kind, base_url):
            return None  # the vendor itself needs a key; a key proxy in front of it does not
        # A llama.cpp process runs the operator's own model. It has no billable token price, so
        # neither a similarly named hosted model nor a stale hand-written price may make its
        # calls consume a session, provider, total or daily spending cap.
        # A prepaid plan is not charged per token either: a list price under it would read as money spent.
        pricing = {} if pc.kind == "llamacpp" or pc.billing == "subscription" else {**self._fetched.get(pc.kind, {}), **pricing_table(pc.kind, pc.pricing)}
        if keyproxy_upstream(base_url) == "anthropic":
            pricing = with_cache_write(pricing, ANTHROPIC_HOUR_WRITE)
        return ProviderEndpoint(
            id=provider_id,
            kind=pc.kind,
            base_url=base_url,
            api_key=api_key,
            timeout_seconds=pc.timeout_seconds,
            extra_headers=headers,
            pricing=pricing,
            temperature=pc.temperature,
            subscription=pc.billing == "subscription",
            first_byte_timeout_seconds=first_byte_timeout_for(pc),
            first_byte_retries=pc.first_byte_retries,
            reasoning_replay=ReasoningReplay(reasoning_replay_for(pc)),
        )

    def price_view(self, provider_id: str, model: str, *, routed: bool = False) -> dict[str, Any]:
        """What a model costs and where each part of that comes from, for the model's settings.

        ``default`` is what applies without the operator's own entry: the OpenRouter providers chosen for it
        (``route``), another entry in the configuration (``config``), the built-in table (``builtin``) or the
        models.dev catalogue (``catalog``). ``states_bill`` marks an endpoint whose answer carries the real
        charge of each call; that charge is what is booked whenever it comes, over any table or entry.
        """
        config = getattr(self, "_config", None)
        pc = config.providers.get(provider_id) if config is not None else None
        if pc is None:
            return {}
        own = pc.pricing.get(model) if isinstance(pc.pricing.get(model), dict) and pc.pricing[model].get("manual") else None
        configured = {key: entry for key, entry in pc.pricing.items() if not (isinstance(entry, dict) and entry.get("manual"))}
        fetched = self._fetched.get(pc.kind, {})
        table = {**fetched, **pricing_table(pc.kind, configured)}
        key = matching_key(table, model)
        found = table[key] if key is not None else None
        source = None if key is None else ("route" if routed else "config") if key in configured else "builtin" if key in BUILTIN.get(pc.kind, {}) else "catalog"
        if pc.kind == "llamacpp":
            plan_source = "local"
        elif pc.billing == "subscription":
            plan_source = "provider"
        elif login_route(pc.base_url):
            plan_source = "login"
        else:
            plan_source = ""
        price = ModelPricing.from_entry(own) if own is not None else found

        def rates(entry: ModelPricing | None) -> dict[str, float | None]:
            return {name: (getattr(entry, name) if entry is not None else None) for name in ("input", "output", "cache_hit")}

        plan = bool(plan_source)
        if pc.billing != "subscription" and pc.kind != "llamacpp" and own is not None and own.get("billing") in ("subscription", "metered"):
            plan = own["billing"] == "subscription"
        return {
            **rates(price), "manual": own is not None, "plan": plan, "plan_default": bool(plan_source), "plan_source": plan_source,
            "plan_locked": plan_source in ("provider", "local"), "states_bill": pc.kind == "openrouter",
            "default": {**rates(found), "source": source},
        }

    async def refresh_prices(self, db: Any | None = None, *, force: bool = False) -> int:
        """Bring the fetched price tables up to date and put them under every live endpoint of their kind.

        The catalogue is read from the database when it is younger than a day, from models.dev otherwise; a
        fetch that fails leaves whatever table was there. Returns how many models got a price this way.
        """
        from daedalus.providers import modelsdev  # Lazy: keeps the catalogue client out of every registry import

        cached = await db.kv_get(modelsdev.KV_KEY, None) if db is not None else None
        now = time.time()
        tables: dict[str, dict[str, ModelPricing]] = {}
        # A cache written before the windows were kept beside the prices is as good as stale.
        fresh = isinstance(cached, dict) and now - float(cached.get("at") or 0) < modelsdev.REFRESH_SECONDS and "windows" in cached
        if fresh and not force:
            tables = {kind: modelsdev.table_from_entries(entries) for kind, entries in (cached.get("tables") or {}).items() if isinstance(entries, dict)}
            self.catalog_windows = modelsdev.windows_from_entries(cached.get("windows"))
        else:
            try:
                catalog = await modelsdev.fetch_catalog()
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("models.dev prices not refreshed: %s", exc)
                if isinstance(cached, dict):
                    tables = {kind: modelsdev.table_from_entries(entries) for kind, entries in (cached.get("tables") or {}).items() if isinstance(entries, dict)}
                    self.catalog_windows = modelsdev.windows_from_entries(cached.get("windows"))
            else:
                tables = {kind: modelsdev.prices_from_catalog(catalog, ids) for kind, ids in modelsdev.SOURCES.items()}
                self.catalog_windows = windows_from_catalog(catalog)
                if db is not None:
                    await db.kv_set(modelsdev.KV_KEY, {"at": now, "tables": {kind: modelsdev.entries_from_table(table) for kind, table in tables.items()}, "windows": self.catalog_windows})
        if not tables:
            return 0
        self._fetched = tables
        config = getattr(self, "_config", None)
        for provider_id, provider in self._providers.items():
            table = tables.get(provider.endpoint.kind)
            if not table or provider.endpoint.subscription:
                continue
            configured = set(config.providers[provider_id].pricing if config and provider_id in config.providers else {})
            for model, price in table.items():
                if model not in configured:
                    provider.endpoint.pricing[model] = price
        return sum(len(table) for table in tables.values())

    def get(self, provider_id: str) -> OpenAICompatibleProvider:
        try:
            return self._providers[provider_id]
        except KeyError as exc:
            raise ProviderUnavailable(provider_id, sorted(self._providers)) from exc

    def available(self) -> Sequence[str]:
        return tuple(sorted(self._providers))

    def rungs_for(self, config: RuntimeConfig, preset_id: str | None = None) -> list[tuple[OpenAICompatibleProvider, str]]:
        """``(adapter, model)`` pairs, with fallbacks only when the operator enabled them."""
        first_id, first = config.preset(preset_id)
        order = [first_id]
        if config.model.auto_fallback and not first.free_only:
            order.extend(c for c in config.model.chain if c != first_id)
            if config.model.preset not in order:
                order.append(config.model.preset)
        rungs: list[tuple[OpenAICompatibleProvider, str]] = []
        for pid in order:
            preset = config.presets.get(pid)
            provider = self._providers.get(preset.provider) if preset else None
            if preset is None or provider is None or not preset.model:
                continue
            rungs.append((provider, preset.model))
        if not rungs:
            # A preset outlives its endpoint when the operator removes a provider and keeps its models; the
            # bare sentence below sent him looking at every preset for the one that was chosen.
            chosen = config.presets.get(first_id)
            if chosen is not None and chosen.provider not in self._providers:
                raise RuntimeError(
                    f"no usable model: {chosen.display(first_id)!r} runs on the provider {chosen.provider!r}, which is not configured or has no key; choose another model"
                )
            raise RuntimeError("no usable model: every preset points at a client without a URL or key")
        return rungs

    @staticmethod
    def room_for(config: RuntimeConfig) -> dict[tuple[str, str], tuple[int, int]]:
        """``(provider id, model) → (context_window, max_output_tokens)`` for every preset, for the chain's fit check."""
        return {(p.provider, p.model): (int(p.context_window), int(p.max_output_tokens)) for p in config.presets.values() if p.model}

    def rungs_for_pair(self, config: RuntimeConfig, provider_id: str, model: str) -> list[tuple[OpenAICompatibleProvider, str]]:
        """An ad-hoc provider/model pair first, with the opted-in chain behind it."""
        target = self._providers.get(provider_id)
        if target is None or not model:
            return self.rungs_for(config)
        if not config.model.auto_fallback:
            return [(target, model)]
        rest = [(p, m) for p, m in self.rungs_for(config) if not (p.endpoint.id == provider_id and m == model)]
        return [(target, model), *rest]

    async def aclose(self) -> None:
        retired, self._retired = self._retired, []
        for provider in set([*retired, *self._providers.values()]):
            await provider.aclose()


__all__ = ["ProviderRegistry", "ProviderUnavailable"]
