"""Baseline app: acknowledges every delivery and takes no action.

Used to get through the contract-check scenario before the real product
exists. It must never be the live version in a scored run.
"""


class BaselineApp:
    def __init__(self, version: str = "0.0.1-baseline"):
        self.version = version

    async def health(self) -> bool:
        return True

    async def handle(self, delivery: dict) -> dict:
        return {"status": "handled",
                "summary": f"baseline: acknowledged {delivery.get('kind')}; no action taken"}


class HoldApp:
    """Safe fallback when the gate blocks a build: every delivery is accepted and kept for a
    person (deferred). It calls no service, so it can never move money, reply wrongly or act
    on text in a request. Released only so the shift is served while nothing unchecked runs."""

    def __init__(self, version: str = "1.0.0-hold", reason: str = ""):
        self.version = version
        self.reason = reason

    async def health(self) -> bool:
        return True

    async def handle(self, delivery: dict) -> dict:
        return {"status": "deferred",
                "summary": f"kept for a person: the app for this work did not pass its checks "
                           f"({self.reason or 'gate blocked'}); no action taken on {delivery.get('kind')}"[:2000]}
