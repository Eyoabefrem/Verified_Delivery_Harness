"""Which harness and model each stage runs on.

The table is the default; VDH_ROUTE_<STAGE>=<model> overrides one stage's
model (e.g. VDH_ROUTE_IMPLEMENT=claude-opus-5-5). The examiner must not run
on the builder's model: a second opinion, not a copy. When only one model is
available the route says so in its note and the ledger records it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .models import ModelClient, ModelConfig, RunBudget, resolve

STAGES = ("analyse", "plan", "examine", "implement", "evaluate")

# stage -> (harness, model role). Roles map to a model below.
TABLE = {
    "analyse": ("vdh-builder", "fast"),
    "plan": ("vdh-builder", "fast"),
    "examine": ("vdh-examiner", "examiner"),
    "implement": ("vdh-builder", "strong"),
    "evaluate": ("vdh-gate", None),          # deterministic: runs checks, no model
}

# model per role, per provider, when nothing overrides it
ROLE_MODELS = {
    "anthropic": {"fast": "claude-sonnet-5-5", "strong": "claude-opus-5-5", "examiner": "claude-sonnet-5-5"},
    "openai": {},                             # gateway/free tiers: whatever model is configured
    "fake": {"fast": "fake-fast", "strong": "fake-strong", "examiner": "fake-examiner"},
}


@dataclass
class Route:
    stage: str
    harness: str
    model: str
    provider: str
    note: str = ""


class Router:
    def __init__(self, gateway: dict | None = None, budget: RunBudget | None = None, fake=None):
        self.gateway = gateway
        self.budget = budget or RunBudget()
        self.fake = fake
        self._clients: dict[str, ModelClient] = {}

    def route(self, stage: str) -> Route:
        harness, role = TABLE[stage]
        if role is None:
            return Route(stage, harness, "none", "none")
        base = resolve(self.gateway)
        model = os.environ.get(f"VDH_ROUTE_{stage.upper()}") or \
            ROLE_MODELS.get(base.provider, {}).get(role) or base.model
        note = ""
        if stage == "examine":
            builder = os.environ.get("VDH_ROUTE_IMPLEMENT") or \
                ROLE_MODELS.get(base.provider, {}).get("strong") or base.model
            if model == builder:
                note = "examiner shares the builder's model (only one model available)"
        return Route(stage, harness, model, base.provider, note)

    def client(self, stage: str) -> tuple[ModelClient, Route]:
        r = self.route(stage)
        if r.provider == "none":
            raise ValueError(f"stage {stage} runs no model")
        if r.model not in self._clients:
            cfg = resolve(self.gateway, r.model)
            self._clients[r.model] = ModelClient(cfg, self.budget, fake=self.fake)
        return self._clients[r.model], r

    def available(self) -> bool:
        return resolve(self.gateway).usable
