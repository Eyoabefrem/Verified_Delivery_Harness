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
