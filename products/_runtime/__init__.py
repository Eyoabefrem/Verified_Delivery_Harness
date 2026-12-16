"""Runtime for model-written product apps.

A generated app is one Python module with

    CONFIG = {...}                                   # values from the mold
    async def handle(ctx, delivery) -> dict          # {"status", "summary"}

and nothing else is trusted about it. The module only reaches the world
through `ctx`, which gives it

    ctx.kind, ctx.payload, ctx.now (virtual time), ctx.config
    await ctx.read(tool, **args)        reads, retried on transient errors
    await ctx.act(tool, key, **args)    changes, exactly once per key: the key
                                        is sent as idempotency_key, the first
                                        result is stored, a repeat returns it
                                        without calling the world again
    ctx.recall(key) / ctx.remember(key, value)   the app's own durable state
    ctx.log(msg)

so exactly-once, retries and the deferred-before-deadline answer are the
harness's job, not something each generated version has to get right.
`check_source` refuses modules that import or call anything outside a
short allow-list before they are ever loaded.
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("vdh.runtime")

ALLOWED_IMPORTS = {
    "__future__", "datetime", "decimal", "re", "math", "json", "typing", "dataclasses",
    "enum", "collections", "itertools", "functools", "zoneinfo", "asyncio", "string",
}
FORBIDDEN_CALLS = {
    "eval", "exec", "compile", "open", "__import__", "globals", "locals", "vars",
    "input", "breakpoint", "exit", "quit", "setattr", "delattr", "getattr",
}
STATUSES = {"handled", "deferred", "rejected"}

# Builder checks run the runtime with this many tries per call, so a fixture's
# `fail: n` below it is a blip and at or above it a lasting outage.
CHECK_ATTEMPTS = 4
READ_VERBS = ("get", "list", "find", "search", "view", "lookup", "read", "query", "check", "count")


def is_read_tool(tool: str) -> bool:
    """Heuristic used only when the world gives no hint: verbs that read."""
    parts = tool.lower().split("_")
    return any(p in READ_VERBS for p in parts[1:] or parts)


def _plain_getattr(node: ast.Call) -> bool:
    """getattr(x, "name"[, default]) with a literal, non-underscore name is as safe as x.name,
    which the dunder check already covers; a computed name could reach anything, so not that."""
    return (node.func.id == "getattr" and len(node.args) in (2, 3)  # type: ignore[attr-defined]
            and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)
            and not node.args[1].value.startswith("_"))


def check_source(src: str) -> list[str]:
    """Static checks on a generated module. Returns problems; empty = acceptable."""
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"syntax error line {e.lineno}: {e.msg}"]
    problems: list[str] = []
    has_handle = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    problems.append(f"import of {a.name} is not allowed (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS or node.level:
                problems.append(f"import from {node.module} is not allowed (line {node.lineno})")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
            if not _plain_getattr(node):
                problems.append(f"call to {node.func.id}() is not allowed (line {node.lineno})"
                                + (": write the name as a literal, e.g. getattr(x, \"kind\", None)"
                                   if node.func.id == "getattr" else ""))
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            problems.append(f"dunder attribute {node.attr} is not allowed (line {node.lineno})")
        elif isinstance(node, ast.AsyncFunctionDef) and node.name == "handle" and node in tree.body:
            has_handle = True
    if not has_handle:
        problems.append("module must define top-level `async def handle(ctx, delivery)`")
    return problems


def load_module(path: Path, name: str):
    src = path.read_text(encoding="utf-8")
    problems = check_source(src)
    if problems:
        raise ValueError("; ".join(problems))
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class StateStore:
    """Effects and app state. Backed by the harness Store when given, else memory."""

    def __init__(self, store=None, product_id: str = ""):
        self.store = store
        self.pid = product_id
        self._mem: dict[str, Any] = {}

    def get(self, key: str):
        if self.store is not None:
            return self.store.get_effect(f"{self.pid}:{key}")
        return self._mem.get(key)

    def put(self, key: str, value: Any, overwrite: bool = False) -> None:
        value = json.loads(json.dumps(value, default=str))     # world results may hold dates etc.
        if self.store is not None:
            if overwrite:
                self.store.set_effect(f"{self.pid}:{key}", self.pid, "app", value)
            else:
                self.store.put_effect(f"{self.pid}:{key}", self.pid, "app", value)
            return
        if overwrite or key not in self._mem:
            self._mem[key] = value


def _transient(e: BaseException) -> bool:
    from products.halden_trail.app.services import _transient as t   # one definition of "transient"
    return t(e)


class Ctx:
    def __init__(self, delivery: dict, call: Callable[[str, dict], Awaitable[Any]], state: StateStore,
                 config: dict, schemas: dict[str, dict] | None = None,
                 retry_window_s: float = 150.0, base_delay: float = 0.3, max_delay: float = 8.0,
                 max_attempts: int | None = None):
        self.delivery = delivery
        self.kind = delivery.get("kind", "")
        self.payload = delivery.get("payload") or {}
        self.request_id = delivery.get("request_id", "")
        self.config = config
        self.schemas = schemas or {}
        self._call = call
        self._state = state
        self._locks: dict[str, asyncio.Lock] = {}
        self.retry_window_s, self.base_delay, self.max_delay = retry_window_s, base_delay, max_delay
        self.max_attempts = max_attempts      # checks fix it so "lasting outage" means one thing
        self.logs: list[str] = []
        self.now = _parse_time(delivery.get("virtual_now"))

    def log(self, msg: str) -> None:
        self.logs.append(str(msg)[:500])

    async def _with_retry(self, tool: str, args: dict) -> Any:
        start, attempt = time.monotonic(), 0
        while True:
            try:
                return await self._call(tool, args)
            except Exception as e:  # noqa: BLE001
                if not _transient(e) or time.monotonic() - start > self.retry_window_s:
                    raise
                if self.max_attempts is not None and attempt + 1 >= self.max_attempts:
                    raise
                await asyncio.sleep(min(self.max_delay, self.base_delay * 2 ** attempt))
                attempt += 1

    async def read(self, tool: str, **args: Any) -> Any:
        return await self._with_retry(tool, {k: v for k, v in args.items() if v is not None})

    async def act(self, tool: str, key: str, **args: Any) -> Any:
        if not key:
            raise ValueError(f"{tool}: act() needs an idempotency key")
        ekey = f"act:{tool}:{key}"
        lock = self._locks.setdefault(ekey, asyncio.Lock())
        async with lock:
            prior = self._state.get(ekey)
            if prior is not None:
                return prior.get("result")
            sent = {k: v for k, v in args.items() if v is not None}
            sent["idempotency_key"] = _idem(tool, key)
            out = await self._with_retry(tool, sent)
            self._state.put(ekey, {"result": out, "at": time.time()})
            return out

    def recall(self, key: str, default: Any = None) -> Any:
        v = self._state.get(f"mem:{key}")
        return default if v is None else v.get("v")

    def remember(self, key: str, value: Any) -> None:
        self._state.put(f"mem:{key}", {"v": value}, overwrite=True)


def _idem(tool: str, key: str) -> str:
    raw = f"{tool}:{key}"
    return raw if len(raw) <= 120 else f"{tool}:{hashlib.sha1(key.encode()).hexdigest()}"


def _parse_time(v) -> datetime:
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


class GeneratedApp:
    """A model-written module behind the router's ProductApp interface."""

    def __init__(self, version: str, module, call: Callable[[str, dict], Awaitable[Any]],
                 state: StateStore, schemas: dict[str, dict] | None = None, **ctx_opts):
        self.version = version
        self.module = module
        self.call = call
        self.state = state
        self.schemas = schemas or {}
        self.config = dict(getattr(module, "CONFIG", {}) or {})
        self.ctx_opts = ctx_opts

    @classmethod
    def from_file(cls, version: str, path: Path, call, state: StateStore, schemas=None, **ctx_opts):
        name = f"vdh_gen_{hashlib.sha1(f'{path}|{version}|{time.time_ns()}'.encode()).hexdigest()[:12]}"
        return cls(version, load_module(Path(path), name), call, state, schemas, **ctx_opts)

    async def health(self) -> bool:
        if not callable(getattr(self.module, "handle", None)):
            return False
        h = getattr(self.module, "health", None)
        if h is None:
            return True
        try:
            r = h()
            return bool(await r) if asyncio.iscoroutine(r) else bool(r)
        except Exception:  # noqa: BLE001
            return False

    async def handle(self, delivery: dict) -> dict:
        ctx = Ctx(delivery, self.call, self.state, self.config, self.schemas, **self.ctx_opts)
        try:
            out = await self.module.handle(ctx, delivery)
        except Exception as e:  # noqa: BLE001  a crash is kept for a person, never a silent drop
            log.exception("generated app %s failed on %s", self.version, delivery.get("request_id"))
            return {"status": "deferred", "summary": f"kept for a person: {type(e).__name__}: {str(e)[:160]}",
                    "error": f"{type(e).__name__}: {e}"}
        if not isinstance(out, dict) or out.get("status") not in STATUSES:
            return {"status": "deferred", "summary": f"app returned an invalid result: {json.dumps(out, default=str)[:160]}",
                    "error": "invalid result shape"}
        return {"status": out["status"], "summary": str(out.get("summary", ""))[:1000]}
