"""Model access for the builder stages: one interface, several providers.

    provider "anthropic"  Claude through the official SDK (`pip install anthropic`)
    provider "openai"     any OpenAI-compatible /chat/completions endpoint: the
                          Sim Hours model gateway, Groq, Gemini's OpenAI endpoint,
                          OpenAI, a local server
    provider "fake"       scripted replies, for tests and dry runs (no network)

Where the key comes from, first match wins:
  1. the order's `model_gateway` (Sim Hours meters that one itself)
  2. SIMHOURS_MODEL_* variables (the sandbox run sets these)
  3. VDH_MODEL_PROVIDER / VDH_MODEL_BASE_URL / VDH_MODEL_API_KEY / VDH_MODEL

Every call goes through a RunBudget: a per-run dollar and token cap and a kill
switch (VDH_KILL=1, or a file data/KILL or data/KILL_<run_id>), checked before
the call is made.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import httpx

log = logging.getLogger("vdh.models")
ROOT = Path(__file__).resolve().parents[2]

# USD per million tokens (input, output). Unknown models are recorded as unpriced.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "gpt-4o-mini": (0.15, 0.60),
    "gemini-2.5-flash": (0.30, 2.50),
}
# Claude models that accept the server-side refusal fallback
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5"}


class BudgetExceeded(RuntimeError):
    pass


class Killed(RuntimeError):
    pass


class ModelError(RuntimeError):
    pass


class RateLimited(ModelError):
    def __init__(self, msg: str, wait_s: float):
        super().__init__(msg)
        self.wait_s = wait_s


class QuotaGone(ModelError):
    """A paid key is at its spending guard (or the service says payment is required): use the
    fallback model now, without waiting."""


class Unavailable(ModelError):
    """The provider is down or overloaded (5xx): wait it out, then try the fallback model."""


class TooLarge(ModelError):
    """The request alone exceeds the provider's tokens-per-minute window."""

    def __init__(self, msg: str, over: int):
        super().__init__(msg)
        self.over = over


def _over_limit(text: str) -> int:
    """Groq-style 'Limit 8000, Requested 9175' -> 1175; 0 when it fits or is not stated."""
    m = re.search(r"Limit\s+(\d+),\s*Requested\s+(\d+)", text or "")
    return max(0, int(m.group(2)) - int(m.group(1))) if m else 0


def _wait_from(r: httpx.Response) -> float:
    for h in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        v = r.headers.get(h)
        if not v:
            continue
        try:
            return min(65.0, max(1.0, float(v)))
        except ValueError:                     # Groq style "7.66s" / "1m2.5s"
            import re
            m = re.fullmatch(r"(?:(\d+)m)?([\d.]+)s", v.strip())
            if m:
                return min(65.0, max(1.0, int(m.group(1) or 0) * 60 + float(m.group(2))))
    return 20.0


def strip_think(text: str) -> str:
    """Reasoning models (qwen3, deepseek) may put <think>...</think> before the answer."""
    import re
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


@dataclass
class ModelReply:
    text: str
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    priced: bool = True
    seconds: float = 0.0
    cut_off: bool = False             # the reply stopped at its length limit


@dataclass
class ModelConfig:
    provider: str                     # anthropic | openai | fake
    model: str
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    source: str = "env"               # gateway | simhours_env | env | fake

    @property
    def usable(self) -> bool:
        return self.provider == "fake" or bool(self.api_key)


def cost_of(model: str, tin: int, tout: int) -> tuple[float, bool]:
    p = PRICES.get(model)
    if not p:
        return 0.0, False
    return round(tin / 1e6 * p[0] + tout / 1e6 * p[1], 6), True


def _first(d: dict, *keys: str) -> str:
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v:
            return v
    return ""


def _simhours_env() -> dict[str, str]:
    """The sandbox's model service. The brief names SIMHOURS_MODEL_ANTHROPIC_BASE_URL,
    SIMHOURS_MODEL_OPENAI_BASE_URL and SIMHOURS_MODEL_API_KEY. When both bases are given the
    Anthropic one is used: the routing table has distinct Claude models for builder and examiner.
    Other SIMHOURS_MODEL_* names are still read, tolerantly."""
    out: dict[str, str] = {}
    ant, oai = os.environ.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL", ""), os.environ.get("SIMHOURS_MODEL_OPENAI_BASE_URL", "")
    if os.environ.get("SIMHOURS_MODEL_API_KEY") and (ant or oai):
        out["api_key"] = os.environ["SIMHOURS_MODEL_API_KEY"]
        prefer = os.environ.get("VDH_SIMHOURS_PROVIDER", "anthropic" if ant else "openai").lower()
        if prefer == "anthropic" and ant:
            out.update(provider="anthropic", base_url=ant)
        else:
            out.update(provider="openai", base_url=oai or ant)
        if os.environ.get("SIMHOURS_MODEL"):
            out["model"] = os.environ["SIMHOURS_MODEL"]
        return out
    for k, v in os.environ.items():
        if not k.startswith("SIMHOURS_MODEL") or not v:
            continue
        s = k[len("SIMHOURS_MODEL"):].lstrip("_").upper()
        if "URL" in s or "BASE" in s or "ENDPOINT" in s:
            out["base_url"] = v
        elif "KEY" in s or "TOKEN" in s:
            out["api_key"] = v
        elif "PROVIDER" in s or "KIND" in s:
            out["provider"] = v
        elif s in ("", "NAME", "ID", "MODEL", "DEFAULT"):
            out.setdefault("model", v)
    return out


# OpenAI-compatible services known by name: provider alias -> default base URL
ALIASES = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}


_KEY_ENV = {"openrouter": "OPENROUTER_API_KEY", "gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY",
            "openai": "OPENAI_API_KEY"}


def _prefixed(spec: str) -> ModelConfig | None:
    """'openrouter:anthropic/claude-x' -> that service with its own key; None if not prefixed."""
    pre, sep, model = spec.partition(":")
    if not sep or pre.lower() not in ALIASES or not model:
        return None
    pre = pre.lower()
    key = os.environ.get(f"VDH_{pre.upper()}_API_KEY") or os.environ.get(_KEY_ENV.get(pre, ""), "")
    if pre == os.environ.get("VDH_MODEL_PROVIDER", "").lower():
        key = key or os.environ.get("VDH_MODEL_API_KEY", "")
    base = os.environ.get(f"VDH_{pre.upper()}_BASE_URL") or os.environ.get(f"{pre.upper()}_BASE_URL") or ALIASES[pre]
    return ModelConfig("openai", model, base, key, f"route:{pre}")


def resolve(gateway: dict | None = None, stage_model: str = "") -> ModelConfig:
    """The model service to use for one stage. stage_model overrides the model name; a
    prefixed stage_model ('openrouter:<model>') also picks the service and its key."""
    g = gateway or {}
    pre = _prefixed(stage_model) if stage_model and not (isinstance(g, dict) and g) else None
    if pre:
        return pre
    if isinstance(g, dict) and _first(g, "api_key", "key", "token"):
        models = g.get("models")
        model = stage_model or _first(g, "model", "default_model") or \
            (models[0] if isinstance(models, list) and models else "")
        base = _first(g, "base_url", "url", "endpoint", "openai_base_url")
        prov = (_first(g, "provider", "kind", "api") or "openai").lower()
        prov = "anthropic" if "anthropic" in prov else "openai"
        return ModelConfig(prov, model, base, _first(g, "api_key", "key", "token"), "gateway")
    sh = _simhours_env()
    if sh.get("api_key"):
        prov = "anthropic" if "anthropic" in sh.get("provider", "").lower() or \
            "anthropic.com" in sh.get("base_url", "") else "openai"
        model = stage_model or sh.get("model", "") or os.environ.get("VDH_MODEL", "") or \
            ("claude-sonnet-5-5" if prov == "anthropic" else "")
        return ModelConfig(prov, model, sh.get("base_url", ""),
                           sh["api_key"], "simhours_env")
    prov = os.environ.get("VDH_MODEL_PROVIDER", "").lower() or \
        ("anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "openai")
    if prov == "fake":
        return ModelConfig("fake", stage_model or "fake", source="fake")
    key = os.environ.get("VDH_MODEL_API_KEY") or \
        (os.environ.get("ANTHROPIC_API_KEY", "") if prov == "anthropic" else os.environ.get(_KEY_ENV.get(prov, ""), ""))
    model = stage_model or os.environ.get("VDH_MODEL") or ("claude-opus-5-5" if prov == "anthropic" else "")
    base = os.environ.get("VDH_MODEL_BASE_URL", "")
    if prov != "anthropic":
        base = base or os.environ.get(f"{prov.upper()}_BASE_URL", "") or ALIASES.get(prov, "")
        prov = "openai"                        # every other service speaks the OpenAI API
    return ModelConfig(prov, model, base, key, "env")


# Spend per run id, shared by every order of the run (the build and its change order draw on
# one budget, as SIMHOURS_BUDGET_USD is one budget for the whole sandbox run).
_SPENT: dict[str, list[float]] = {}


def budget_cap() -> float:
    """SIMHOURS_BUDGET_USD less a 10% reserve for the run's last calls, else VDH_BUDGET_USD."""
    sh = os.environ.get("SIMHOURS_BUDGET_USD")
    try:
        if sh:
            return round(float(sh) * 0.9, 4)
    except ValueError:
        pass
    return float(os.environ.get("VDH_BUDGET_USD", "3.0"))


# ---- OpenRouter spending guard (a key with a small weekly allowance) -----------------
_OR_SPENT: dict[str, float] = {}
_OR_KEY_CACHE: dict[str, tuple[float, float | None]] = {}


async def openrouter_left(api_key: str) -> float | None:
    """The key's remaining allowance in USD (None when the key has no limit or it is unknown)."""
    hit = _OR_KEY_CACHE.get(api_key)
    if hit and time.monotonic() - hit[0] < 30:
        return hit[1]
    left: float | None = None
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {api_key}"})
        d = (r.json() or {}).get("data") or {}
        if d.get("limit_remaining") is not None:
            left = float(d["limit_remaining"])
        elif d.get("limit") is not None:
            left = float(d["limit"]) - float(d.get("usage") or 0)
    except Exception as e:  # noqa: BLE001  unknown: the per-run cap still applies
        log.warning("OpenRouter key check failed: %s", e)
    _OR_KEY_CACHE[api_key] = (time.monotonic(), left)
    return left


async def openrouter_guard(api_key: str, run_id: str) -> None:
    """Refuse a call that would break the per-run cap or eat into the key's reserve."""
    run_cap = float(os.environ.get("VDH_OPENROUTER_RUN_USD", "0.60"))
    reserve = float(os.environ.get("VDH_OPENROUTER_RESERVE_USD", "0.30"))
    spent = _OR_SPENT.get(run_id, 0.0)
    if spent >= run_cap:
        raise QuotaGone(f"OpenRouter per-run cap ${run_cap:.2f} reached (${spent:.4f})")
    left = await openrouter_left(api_key)
    if left is not None and left <= reserve:
        raise QuotaGone(f"OpenRouter key down to ${left:.2f} (reserve ${reserve:.2f})")


def fallback_chain() -> list[str]:
    """VDH_MODEL_FALLBACK, comma separated, tried in order (e.g. a cheap paid model, then a free one)."""
    return [x.strip() for x in os.environ.get("VDH_MODEL_FALLBACK", "").split(",") if x.strip()]


def _paid_openrouter(cfg: "ModelConfig") -> bool:
    return "openrouter.ai" in (cfg.base_url or "")


class RunBudget:
    """Per-run spend cap and kill switch, shared by every stage and order of a run."""

    def __init__(self, run_id: str = "", usd: float | None = None, tokens: int | None = None):
        self.run_id = run_id
        self.usd_cap = budget_cap() if usd is None else usd
        self.token_cap = int(os.environ.get("VDH_BUDGET_TOKENS", "2000000")) if tokens is None else tokens
        self._spent = _SPENT.setdefault(run_id, [0.0, 0]) if run_id else [0.0, 0]

    @property
    def usd(self) -> float:
        return self._spent[0]

    @property
    def tokens(self) -> int:
        return int(self._spent[1])

    def killed(self) -> bool:
        if os.environ.get("VDH_KILL") == "1":
            return True
        from ..config import data_dir
        data = data_dir()
        return (data / "KILL").exists() or bool(self.run_id and (data / f"KILL_{self.run_id}").exists())

    def check(self) -> None:
        if self.killed():
            raise Killed(f"kill switch is on for run {self.run_id or '-'}")
        if self.usd >= self.usd_cap:
            raise BudgetExceeded(f"run budget ${self.usd_cap:.2f} spent (${self.usd:.4f})")
        if self.tokens >= self.token_cap:
            raise BudgetExceeded(f"run token cap {self.token_cap} reached")

    def add(self, r: ModelReply) -> None:
        self._spent[0] += r.cost_usd
        self._spent[1] += r.tokens_in + r.tokens_out


class ModelClient:
    """complete(system, user) -> ModelReply, for one configured model service."""

    def __init__(self, cfg: ModelConfig, budget: RunBudget | None = None,
                 fake: Callable[[str, str, str], str] | None = None, timeout_s: float | None = None):
        self.cfg = cfg
        self.budget = budget or RunBudget()
        self.fake = fake
        # one request; a healthy model answers a build stage well inside this
        self.timeout_s = timeout_s or float(os.environ.get("VDH_MODEL_TIMEOUT_S", "180"))

    async def complete(self, system: str, user: str, *, stage: str = "", max_tokens: int = 16000,
                       retries: int = 3) -> ModelReply:
        self.budget.check()
        if self.cfg.provider != "fake" and not self.cfg.model:
            raise ModelError("no model name configured: set VDH_MODEL (or VDH_ROUTE_<STAGE>)")
        cap = int(os.environ.get("VDH_MODEL_MAX_TOKENS", "0") or 0)
        if cap:
            max_tokens = min(max_tokens, cap)
        t0 = time.monotonic()
        last: Exception | None = None
        attempt = 0
        outage_s = float(os.environ.get("VDH_MODEL_OUTAGE_S", "240"))
        down_since, outage_tries = 0.0, 0
        chain = fallback_chain()

        def next_fallback(skip_openrouter: bool = False) -> "ModelConfig | None":
            """The next model in the chain that differs from the current one; None when used up.
            After a spending guard, OpenRouter models are skipped: only a free service can help."""
            while chain:
                spec = chain.pop(0)
                cfg = _prefixed(spec) or replace(self.cfg, model=spec)
                if cfg.model == self.cfg.model and cfg.base_url == self.cfg.base_url:
                    continue
                if skip_openrouter and _paid_openrouter(cfg):
                    continue
                if not cfg.usable:
                    continue
                return cfg
            return None
        while attempt < retries:
            attempt += 1
            try:
                if self.cfg.provider == "fake":
                    r = self._fake(system, user, stage)
                elif self.cfg.provider == "anthropic":
                    r = await self._anthropic(system, user, max_tokens)
                else:
                    r = await self._openai(system, user, max_tokens)
                r.seconds = round(time.monotonic() - t0, 3)
                self.budget.add(r)
                return r
            except TooLarge as e:             # input + max_tokens above the window: ask for less output
                if isinstance(last, TooLarge) and last.over == e.over:
                    raise e                   # less output changed nothing: the input itself is too big
                last = e
                smaller = max_tokens - e.over - 300
                if smaller < 1024:
                    raise e
                log.info("%s request too large; max_tokens %d -> %d", self.cfg.model, max_tokens, smaller)
                max_tokens = smaller
                continue
            except Unavailable as e:          # overload spikes last minutes: wait, then fall back once
                last = e
                down_since = down_since or time.monotonic()
                if time.monotonic() - down_since < outage_s:
                    wait = min(60.0, 5.0 * 2 ** outage_tries)
                    outage_tries += 1
                    log.info("%s unavailable; waiting %.0fs (%s)", self.cfg.model, wait, str(e)[:60])
                    await asyncio.sleep(wait)
                    attempt -= 1              # an outage is not the request's fault
                    continue
                nxt = next_fallback()
                if nxt:
                    log.warning("%s down for %.0fs; falling back to %s", self.cfg.model,
                                time.monotonic() - down_since, nxt.model)
                    self.cfg, down_since, outage_tries = nxt, 0.0, 0
                    attempt -= 1
                    continue
                break
            except QuotaGone as e:            # a paid key at its guard: fall back now, never wait
                last = e
                nxt = next_fallback(skip_openrouter=True)
                if nxt:
                    log.warning("%s: %s; falling back to %s", self.cfg.model, e, nxt.model)
                    self.cfg = nxt
                    continue
                break
            except RateLimited as e:          # free tiers: wait for the window, it does not count as a try
                last = e
                daily = bool(re.search(r"per ?day|PerDay|daily", str(e), re.I))
                if daily or time.monotonic() - t0 > 180:
                    # a daily quota will not reset in time, and a long limit costs the build its window
                    nxt = next_fallback()
                    if nxt:
                        log.warning("%s quota exhausted (%s); falling back to %s", self.cfg.model,
                                    "daily" if daily else "limited >180s", nxt.model)
                        self.cfg = nxt
                        continue
                if daily or time.monotonic() - t0 > 600:
                    break
                log.info("%s rate limited; waiting %.0fs", self.cfg.model, e.wait_s)
                await asyncio.sleep(e.wait_s)
                continue
            except (ModelError, httpx.HTTPError, asyncio.TimeoutError) as e:
                last = e
                if isinstance(e, ModelError) and "refus" in str(e):
                    break
                await asyncio.sleep(2 * (attempt + 1))
        if isinstance(last, TooLarge):
            raise last
        raise ModelError(f"{self.cfg.provider}/{self.cfg.model} failed: {last}")

    # ---- providers ------------------------------------------------------
    def _fake(self, system: str, user: str, stage: str) -> ModelReply:
        if self.fake is None:
            raise ModelError("fake provider has no script")
        text = self.fake(stage, system, user)
        tin, tout = len(system + user) // 4, len(text) // 4
        return ModelReply(text, "fake", self.cfg.model, tin, tout, 0.0, True)

    async def _anthropic(self, system: str, user: str, max_tokens: int) -> ModelReply:
        try:
            import anthropic
        except ImportError as e:  # optional dependency
            raise ModelError("provider anthropic needs `pip install anthropic`") from e
        kw: dict[str, Any] = {"api_key": self.cfg.api_key, "timeout": self.timeout_s, "max_retries": 2}
        if self.cfg.base_url:
            kw["base_url"] = self.cfg.base_url
        client = anthropic.AsyncAnthropic(**kw)
        req: dict[str, Any] = dict(model=self.cfg.model, max_tokens=max_tokens, system=system,
                                   messages=[{"role": "user", "content": user}])
        try:
            msg = None
            if self.cfg.model in FALLBACK_MODELS:
                # on a policy decline the API re-runs the request on a fallback model
                try:
                    msg = await client.beta.messages.create(**req, betas=["server-side-fallback-2026-07-01"],
                                                            fallbacks="default")
                except TypeError:             # an SDK release without the parameter
                    msg = None
            if msg is None:
                msg = await client.messages.create(**req)
        except anthropic.APIConnectionError as e:
            raise ModelError(f"connection: {e}") from e
        except anthropic.RateLimitError as e:
            raise ModelError(f"rate limited: {e.message}") from e
        except anthropic.APIStatusError as e:
            if e.status_code >= 500:
                raise ModelError(f"server error {e.status_code}") from e
            raise ModelError(f"refused request {e.status_code}: {e.message}") from e
        if msg.stop_reason == "refusal":
            raise ModelError("model refused the request")
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        u = msg.usage
        tin = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) + \
            (getattr(u, "cache_creation_input_tokens", 0) or 0)
        tout = u.output_tokens or 0
        cost, priced = cost_of(self.cfg.model, tin, tout)
        if msg.stop_reason == "max_tokens":
            log.warning("%s hit max_tokens; output may be cut", self.cfg.model)
        return ModelReply(text, "anthropic", msg.model or self.cfg.model, tin, tout, cost, priced,
                          cut_off=msg.stop_reason == "max_tokens")

    async def _openai(self, system: str, user: str, max_tokens: int) -> ModelReply:
        base = (self.cfg.base_url or "https://api.openai.com/v1").rstrip("/")
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        body = {"model": self.cfg.model, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if "openrouter.ai" in base:
            await openrouter_guard(self.cfg.api_key, self.budget.run_id)
            body["usage"] = {"include": True}     # OpenRouter reports the call's real cost
            # Seen live: Claude Sonnet 5.5 thinks by default and its thinking shares max_tokens, so
            # four implement replies stopped at 16 000 tokens with no code. Keep thinking small.
            effort = os.environ.get("VDH_REASONING_EFFORT", "low")
            if effort and effort != "default":
                body["reasoning"] = {"effort": effort, "exclude": True}
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as c:
                r = await c.post(url, json=body, headers={"Authorization": f"Bearer {self.cfg.api_key}"})
        except httpx.TimeoutException as e:   # an overloaded model often just stops answering
            raise Unavailable(f"no answer within {self.timeout_s:.0f}s ({type(e).__name__})") from e
        over = _over_limit(r.text) if r.status_code in (413, 429) else 0
        if over:                          # bigger than the whole per-minute window: waiting never helps
            raise TooLarge(f"HTTP {r.status_code}: request {over} tokens over the per-minute limit", over)
        if r.status_code == 429 or (r.status_code == 413 and "rate" in r.text.lower()):
            raise RateLimited(f"HTTP {r.status_code}: {r.text[:200]}", _wait_from(r))
        if r.status_code >= 500:
            raise Unavailable(f"HTTP {r.status_code}: {r.text[:200]}")
        if r.status_code == 402:
            raise QuotaGone(f"payment required: {r.text[:200]}")
        if r.status_code >= 400:
            raise ModelError(f"refused request HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        try:
            text = strip_think(data["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError) as e:
            raise ModelError(f"unexpected reply shape: {str(data)[:200]}") from e
        u = data.get("usage") or {}
        tin, tout = int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))
        cost, priced = cost_of(self.cfg.model, tin, tout)
        if "cost" in u:                       # gateways that report their own cost win
            cost, priced = float(u["cost"]), True
        if "openrouter.ai" in base:
            _OR_SPENT[self.budget.run_id] = _OR_SPENT.get(self.budget.run_id, 0.0) + cost
        cut = (data["choices"][0].get("finish_reason") or "") in ("length", "max_tokens")
        if cut:
            log.warning("%s reply cut off at its length limit", self.cfg.model)
        return ModelReply(text, "openai", data.get("model") or self.cfg.model, tin, tout, cost, priced,
                          cut_off=cut)
