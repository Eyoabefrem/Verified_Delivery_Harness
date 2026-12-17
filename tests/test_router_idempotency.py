import asyncio

from harness.router import Router
from harness.store import Store


class SlowApp:
    def __init__(self, version, delay=0.05):
        self.version, self.delay, self.calls = version, delay, 0

    async def health(self):
        return True

    async def handle(self, d):
        self.calls += 1
        await asyncio.sleep(self.delay)
        return {"status": "handled", "summary": "ok"}


async def test_blue_green_pins_in_flight_to_old_version():
    r = Router()
    old, new = SlowApp("v1", 0.1), SlowApp("v2", 0.0)
    await r.stage("p", old)
    await r.switch("p", "v1")
    inflight = asyncio.create_task(r.dispatch({"product_id": "p", "request_id": "a"}))
    await asyncio.sleep(0.01)
    await r.stage("p", new)
    assert await r.switch("p", "v2") == "v1"
    after = await r.dispatch({"product_id": "p", "request_id": "b"})
    assert (await inflight)["served_by_version"] == "v1"
    assert after["served_by_version"] == "v2"
    await r.retire("p", "v1")


async def test_unknown_product_rejected():
    out = await Router().dispatch({"product_id": "nope", "request_id": "x"})
    assert out["status"] == "rejected"


def test_effect_key_written_once():
    s = Store(":memory:")
    assert s.put_effect("refund:T1:L1", "p", "refund", {"amount": "412.00"}) is True
    assert s.put_effect("refund:T1:L1", "p", "refund", {"amount": "412.00"}) is False
    assert s.get_effect("refund:T1:L1") == {"amount": "412.00"}


def test_delivery_first_result_wins():
    s = Store(":memory:")
    d = {"request_id": "r1", "product_id": "p", "kind": "ticket.created", "payload": {}}
    s.record_delivery(d, {"request_id": "r1", "status": "handled"}, 0)
    s.record_delivery(d, {"request_id": "r1", "status": "rejected"}, 0)
    assert s.get_delivery_result("r1", "p")["status"] == "handled"
    assert s.get_delivery_result("r1", "other-run-product") is None


async def test_kill_switch_stops_traffic_and_lifts_cleanly(tmp_path, monkeypatch):
    """Guiderail: a per-run kill switch. Stopped deliveries reach no app and are not stored,
    so the same request is processed normally once the switch is off."""
    import harness.channel as ch
    from harness.router import Router
    from harness.store import Store
    monkeypatch.setenv("VDH_DATA_DIR", str(tmp_path))
    calls = []

    class App:
        version = "1.0.0"

        async def health(self):
            return True

        async def handle(self, d):
            calls.append(d["request_id"])
            return {"status": "handled", "summary": "ok"}
    store, router = Store(":memory:"), Router()
    await router.stage("p1", App())
    await router.switch("p1", "1.0.0")
    channel = ch.Channel(store, router)
    d = {"product_id": "p1", "request_id": "r1", "kind": "x", "virtual_now": "", "payload": {}}
    (tmp_path / "KILL_p1").write_text("")
    out = await channel.deliver(dict(d))
    assert out["status"] == "deferred" and "kill switch" in out["summary"] and calls == []
    (tmp_path / "KILL_p1").unlink()
    out = await channel.deliver(dict(d))
    assert out["status"] == "handled" and calls == ["r1"]
