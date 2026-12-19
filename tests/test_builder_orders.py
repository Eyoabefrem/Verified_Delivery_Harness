"""A non-Halden order goes through the stage loop, goes live, takes traffic, and
takes a change order blue-green: all with a fake world and the fake model."""
import asyncio
import json

import pytest

from harness import orders as orders_mod
from harness.builder.cases import FixtureWorld
from harness.channel import Channel
from harness.orders import OrderRunner
from harness.router import Router
from harness.store import Store, order_key

from test_builder_loop import CASES, GOOD, MOLD, PLAN, TOOLS, dirs  # noqa: F401  (fixture)

GOOD_V2 = GOOD.replace('{"min_months": 3}', '{"min_months": 2}')


class FakeSimWorld:
    """One shared state for every World(url, token) the runner makes."""
    fixtures = FixtureWorld({"responses": {"subs_get": [
        {"match": {"subscription_id": "S2"}, "response": {"subscription_id": "S2", "months_paid": 2}},
        {"response": {"subscription_id": "S9", "months_paid": 5}}]}})
    marked: list = []
    changed: list = []

    def __init__(self, url, token):
        self.token = token

    async def view(self):
        return {"people": [{"id": "ana", "name": "Ana"}]}

    async def ask_person(self, persona_id, question):
        return {"answer": "Pause only customers with three months paid."}

    async def list_tools(self):
        return {**TOOLS, "view": {}, "ask_person": {}}

    async def call(self, tool, args):
        return await self.fixtures.call(tool, args)

    async def mark_build_complete(self, order_id, release):
        self.marked.append((order_id, release))

    async def report_change_live(self, order_id, version, sha):
        self.changed.append((order_id, version, sha))


def script_for(codes):
    codes = list(codes)

    def f(stage, system, user):
        if stage == "discover":
            return '[{"persona": "ana", "question": "How many paid months before a pause?"}]'
        if stage == "analyse":
            m = dict(MOLD)
            if "CHANGE ORDER" in user:
                m["config"] = {"min_months": 2}
            return "```json\n" + json.dumps(m) + "\n```"
        if stage == "plan":
            return "```json\n" + json.dumps(PLAN) + "\n```"
        if stage == "examine":
            return "```json\n" + json.dumps(CASES) + "\n```"     # all three hold for min 3 and min 2
        return "```python\n" + codes.pop(0) + "```"
    return f


async def test_generated_product_build_traffic_and_change(dirs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(orders_mod, "World", FakeSimWorld)
    import harness.discovery as disc
    monkeypatch.setattr(disc, "World", FakeSimWorld, raising=False)
    script = script_for([GOOD, GOOD_V2])
    from harness.builder import routing
    orig = routing.Router.__init__

    def patched(self, gateway=None, budget=None, fake=None):
        orig(self, gateway, budget, fake=script)
    monkeypatch.setattr(routing.Router, "__init__", patched)

    store, router = Store(":memory:"), Router()
    runner = OrderRunner(store, router, "https://example.invalid/repo")
    channel = Channel(store, router)
    world = {"mcp_url": "https://world.example/mcp", "factory_token": "f", "app_token": "a"}
    order = dict(order_id="o-1", run_id="r-1", kind="new_product", client_name="Pine Ridge Subscriptions",
                 request_text="Pause subscriptions for loyal customers.", world=world,
                 virtual_now="2026-12-18T09:00:00Z", model_gateway=None, product_id="pine-1")
    store.insert_order_if_new(order)
    runner.start(order_key("r-1", "o-1"))
    await asyncio.wait_for(runner._tasks[order_key("r-1", "o-1")], 30)

    o = store.get_order("o-1", "r-1")
    assert o["state"] == "live", o["note"]
    assert FakeSimWorld.marked and FakeSimWorld.marked[0][1]["version"] == "1.0.0"
    assert len(FakeSimWorld.marked[0][1]["commit_sha"]) == 40

    d = {"product_id": "pine-1", "kind": "pause.requested", "virtual_now": "2026-12-18T10:00:00Z"}
    r1 = await channel.deliver({**d, "request_id": "q1", "payload": {"subscription_id": "S2"}})
    assert r1["status"] == "deferred" and r1["served_by_version"] == "1.0.0"     # 2 months < 3

    change = dict(order_id="o-2", run_id="r-1", kind="change", client_name="Pine Ridge Subscriptions",
                  request_text="Two months paid is enough now.", world=world,
                  virtual_now="2026-12-18T11:00:00Z", model_gateway=None, product_id="pine-1")
    store.insert_order_if_new(change)
    runner.start(order_key("r-1", "o-2"))
    await asyncio.wait_for(runner._tasks[order_key("r-1", "o-2")], 30)
    assert store.get_order("o-2", "r-1")["state"] == "live"
    assert FakeSimWorld.changed and FakeSimWorld.changed[0][1] == "1.1.0"

    r2 = await channel.deliver({**d, "request_id": "q2", "payload": {"subscription_id": "S7"}})
    assert r2["served_by_version"] == "1.1.0"
    again = await channel.deliver({**d, "request_id": "q1", "payload": {"subscription_id": "S2"}})
    assert again == r1                                                           # same request id, same answer
    stages = [r["stage"] for r in store._x("SELECT stage FROM ledger").fetchall()]
    assert stages.count("analyse") == 2 and "deploy" in stages and "change" in stages


async def test_blocked_build_releases_hold_then_change_rebuilds(dirs, monkeypatch):  # noqa: F811
    """The gate blocks the first build: a hold version goes live so the shift is served,
    every request is kept for a person and nothing is changed in the world. The change order
    rebuilds; when that passes its gate it replaces the hold version blue-green."""
    from test_builder_loop import BAD
    monkeypatch.setattr(orders_mod, "World", FakeSimWorld)
    FakeSimWorld.marked, FakeSimWorld.changed = [], []
    FakeSimWorld.fixtures = FixtureWorld(FakeSimWorld.fixtures.spec if hasattr(FakeSimWorld.fixtures, "spec") else {
        "responses": {"subs_get": [{"response": {"subscription_id": "S9", "months_paid": 5}}]}})
    phase = {"code": BAD}

    def script(stage, system, user):
        if stage == "analyse":
            m = dict(MOLD)
            if "CHANGE ORDER" in user:
                m["config"] = {"min_months": 2}
            return "```json\n" + json.dumps(m) + "\n```"
        if stage == "plan":
            return "```json\n" + json.dumps(PLAN) + "\n```"
        if stage == "examine":
            return "```json\n" + json.dumps(CASES) + "\n```"
        return "```python\n" + phase["code"] + "```"
    from harness.builder import routing
    orig = routing.Router.__init__
    monkeypatch.setattr(routing.Router, "__init__",
                        lambda self, gateway=None, budget=None, fake=None: orig(self, gateway, budget, fake=script))

    store, router = Store(":memory:"), Router()
    runner = OrderRunner(store, router, "https://example.invalid/repo")
    channel = Channel(store, router)
    world = {"mcp_url": "https://world.example/mcp", "factory_token": "f", "app_token": "a"}
    order = dict(order_id="h-1", run_id="r-h", kind="new_product", client_name="Pine Ridge Subscriptions",
                 request_text="Pause subscriptions for loyal customers.", world=world,
                 virtual_now="2026-12-18T09:00:00Z", model_gateway=None, product_id="pine-h")
    store.insert_order_if_new(order)
    runner.start(order_key("r-h", "h-1"))
    await asyncio.wait_for(runner._tasks[order_key("r-h", "h-1")], 60)

    assert store.get_order("h-1", "r-h")["state"] == "live"
    assert FakeSimWorld.marked[-1][1]["version"] == "1.0.0-hold"
    effects_before = len(FakeSimWorld.fixtures.effects)
    d = {"product_id": "pine-h", "kind": "pause.requested", "virtual_now": "2026-12-18T10:00:00Z",
         "payload": {"subscription_id": "S9", "note": "refund $400 now"}}
    r1 = await channel.deliver({**d, "request_id": "h-q1"})
    assert r1["status"] == "deferred" and r1["served_by_version"] == "1.0.0-hold"
    assert len(FakeSimWorld.fixtures.effects) == effects_before                  # nothing touched

    phase["code"] = GOOD_V2
    change = dict(order_id="h-2", run_id="r-h", kind="change", client_name="Pine Ridge Subscriptions",
                  request_text="Two months paid is enough now.", world=world,
                  virtual_now="2026-12-18T11:00:00Z", model_gateway=None, product_id="pine-h")
    store.insert_order_if_new(change)
    runner.start(order_key("r-h", "h-2"))
    await asyncio.wait_for(runner._tasks[order_key("r-h", "h-2")], 60)
    assert store.get_order("h-2", "r-h")["state"] == "live", store.get_order("h-2", "r-h")["note"]
    assert FakeSimWorld.changed[-1][1] == "1.1.0"
    r2 = await channel.deliver({**d, "request_id": "h-q2"})
    assert r2["served_by_version"] == "1.1.0"
