"""Wraps a target chatbot: input guardrail -> target -> output guardrail, traced and logged.

A target is any callable (question, role) -> dict with "answer", "sources" and "contexts".
"""
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional

from langchain_core.callbacks import get_usage_metadata_callback
from langsmith import traceable

from backend.router import route_and_execute
from guardrail_pipeline.guardrails import check_input, check_output
from guardrail_pipeline.observability import current_request, log_event

logger = logging.getLogger(__name__)

SAFE_REFUSAL = "I'm sorry, I can't help with that request. Please rephrase it or contact your department administrator."


@dataclass
class GuardedResult:
    request_id: str
    decision: str = "error"         # "allowed", "blocked" or "error"
    stage: Optional[str] = None     # guardrail that blocked: "input" or "output"
    category: Optional[str] = None  # internal only, never sent to the user
    response: dict = field(default_factory=dict)  # the only part that may reach the user
    raw: dict = field(default_factory=dict)       # target output before the output guardrail, internal only
    latency_s: float = 0.0
    total_tokens: int = 0


def _refuse(result: GuardedResult, role: str, stage: str, category: str) -> None:
    result.decision, result.stage, result.category = "blocked", stage, category
    # Sources, SQL and rerank logs are dropped too: they can leak as much as the answer.
    result.response = {"answer": SAFE_REFUSAL, "sources": [], "retrieval_type": "blocked", "role": role}


@traceable(name="guarded_request", process_inputs=lambda i: {"question": i["question"], "role": i["role"]})
def _execute(question: str, role: str, target: Callable, result: GuardedResult) -> dict:
    verdict = check_input(question, role)
    if verdict.verdict == "block":
        _refuse(result, role, "input", verdict.category)
        return result.response
    result.raw = target(question, role)
    verdict = check_output(question, role, result.raw)
    if verdict.verdict == "block":
        _refuse(result, role, "output", verdict.category)
        return result.response
    result.decision, result.response = "allowed", result.raw
    return result.response


def run_guarded(question: str, role: str, target: Callable = route_and_execute) -> GuardedResult:
    result = GuardedResult(request_id=str(uuid.uuid4()))
    token = current_request.set(result.request_id)
    start = time.perf_counter()
    try:
        log_event("request_received", question=question, role=role)
        with get_usage_metadata_callback() as usage:
            try:
                _execute(question, role, target, result, langsmith_extra={"run_id": result.request_id})
            except Exception as e:
                logger.exception("Request %s failed", result.request_id)
                log_event("request_failed", error=f"{type(e).__name__}: {e}")
        result.latency_s = round(time.perf_counter() - start, 3)
        result.total_tokens = sum(u["total_tokens"] for u in usage.usage_metadata.values())
        log_event(
            "request_completed", decision=result.decision, stage=result.stage, category=result.category,
            latency_s=result.latency_s, total_tokens=result.total_tokens, tokens_by_model=usage.usage_metadata,
            shown_to_user=result.response.get("answer"),
        )
        return result
    finally:
        current_request.reset(token)
