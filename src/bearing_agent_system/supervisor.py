"""Finite Supervisor decisions; numerical facts always remain program-owned."""
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict

SUPERVISOR_PROMPT = """You coordinate a DGB design workflow. Return the supplied structured schema.
For launch, RUN_DESIGN only if the current user explicitly requests actual computation now.
Questions, hypotheticals, refusals or parameter updates alone mean ASK_USER or FINISH.
You cannot confirm fields, change parameters, invent calculations or bypass admission checks.
For exceptions choose ASK_USER or PAUSE, never automatically retry/redesign.
For final results choose FINISH or ASK_USER. Explain evidence limits in Chinese; never claim
engineering approval, convergence or verified temperature from parsed numerical thresholds alone.
Only actions in the schema are legal. Never output code or arbitrary node names."""


class SupervisorDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["RUN_DESIGN", "ASK_USER", "PAUSE", "FINISH"]
    reason: str
    question: str | None = None


class SupervisorAgent:
    def __init__(self, model):
        self.decider = model.with_structured_output(SupervisorDecision, method="function_calling")

    def decide(self, context: dict) -> SupervisorDecision:
        return SupervisorDecision.model_validate(self.decider.invoke([
            {"role": "system", "content": SUPERVISOR_PROMPT},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ]))
