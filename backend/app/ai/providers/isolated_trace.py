"""Opt-in, per-replay completion diagnostics. No prompt, identifiers or exception text."""

from contextlib import contextmanager
from contextvars import ContextVar

from app.ai.providers.errors import (
    AIProviderError, AIResponseTruncatedError, AIResponseValidationError,
)

from app.ai.providers.vlm_budget import VLMBudgetHold, VLMBudgetSession

_active = ContextVar("isolated_completion", default=None)
_vlm_budget = ContextVar("isolated_vlm_budget", default=None)
_REASONS = ("length", "stop", "content_filter", "tool_calls", "function_call")


def _number(value):
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def capture_completion(meta):
    record = _active.get()
    if record is None:
        return
    reason = meta.get("finish_reason")
    record["finish_reason"] = reason if type(reason) is str and reason in _REASONS else "unknown"
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        record[key] = _number(meta.get(key))


def isolated_completion_active(phase=None):
    record = _active.get()
    return record is not None and (phase is None or record.get("phase") == phase)


def active_vlm_budget():
    return _vlm_budget.get()


def record_vlm_plan(plan):
    record = _active.get()
    if record is None or record.get("phase") != "vlm" or _vlm_budget.get() is None:
        raise VLMBudgetHold("VLM_BUDGET_SCOPE")
    record["planned_prompt_tokens"] = plan.prompt_tokens
    record["planned_max_completion_tokens"] = plan.max_tokens
    record["planned_safety_margin"] = plan.safety_margin
    record["planned_context_window"] = plan.route.context_window
    record["planned_required_output_tokens"] = plan.required_output


def _validate_completion(record):
    """Only a verified terminal Chat response may leave the isolated call.

    Transport success or nonempty text alone is not completion evidence.
    This is a transport/output check, not proof of semantic source coverage.
    """
    reason = record.get("finish_reason")
    if reason == "length":
        raise AIResponseTruncatedError()
    if reason != "stop":
        raise AIResponseValidationError("ISOLATED_FINISH_UNVERIFIED")
    prompt, completion, total = (
        record.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
    )
    if (
        prompt is None or prompt <= 0 or completion is None or completion <= 0
        or total != prompt + completion
    ):
        raise AIResponseValidationError("ISOLATED_USAGE_UNVERIFIED")
    planned_prompt = record.get("planned_prompt_tokens")
    planned_limit = record.get("planned_max_completion_tokens")
    if planned_prompt is not None and prompt != planned_prompt:
        raise AIResponseValidationError("ISOLATED_PROMPT_COUNT_MISMATCH")
    if planned_limit is not None and completion > planned_limit:
        raise AIResponseValidationError("ISOLATED_OUTPUT_LIMIT_EXCEEDED")


def validate_captured_completion():
    record = _active.get()
    if record is not None and record.get("phase") in ("core", "projects", "vlm"):
        _validate_completion(record)


class IsolatedProviderStop(RuntimeError):
    """Terminal even for service paths which would normally recover on length."""


class IsolatedTrace:
    def __init__(self, emit, *, vlm_budget: VLMBudgetSession | None = None):
        if vlm_budget is not None and type(vlm_budget) is not VLMBudgetSession:
            raise TypeError("VLM_BUDGET_SCOPE")
        self.vlm_budget = vlm_budget
        self.emit = emit
        self.first = None
        self.sequence = 0
        self.closed = False

    def close(self):
        """Latch a non-provider HOLD without inventing a provider exception."""
        self.closed = True
        if self.vlm_budget is not None:
            self.vlm_budget.close()

    def wrap(self, phase, provider):
        def invoke(**kwargs):
            with self.call(phase, kwargs.get("log_context") or {}):
                return provider(**kwargs)
        return invoke

    @contextmanager
    def call(self, phase, context):
        if self.closed or self.first is not None or _active.get() is not None:
            raise IsolatedProviderStop("PROVIDER_CLOSED")
        if phase not in ("core", "projects", "vlm", "capabilities", "token_count"):
            raise ValueError("UNKNOWN_PHASE")
        self.sequence += 1
        record = dict(sequence=self.sequence, phase=phase)
        for key in ("chunk_index", "split_depth", "page_no", "max_completion_tokens",
                    "safety_margin", "prompt_tokens"):
            record["planned_" + key] = _number(context.get(key))
        self.emit("ISOLATED_CALL_BEGIN", record.copy())
        token = _active.set(record)
        budget = self.vlm_budget if phase == "vlm" else None
        budget_token = _vlm_budget.set(budget)
        previous_attempts = budget.attempts if budget is not None else 0
        try:
            yield
            if budget is not None and (
                budget.attempts != previous_attempts + 1 or not budget.completed_attempt
            ):
                raise VLMBudgetHold("VLM_GUARD_HANDOFF_UNVERIFIED")
            if phase in ("core", "projects", "vlm"):
                _validate_completion(record)
        except Exception as exc:
            # Only fixed categories. Even a class name can be externally supplied.
            kind = next((cls.__name__ for cls in (
                AIResponseTruncatedError, AIResponseValidationError, VLMBudgetHold, AIProviderError,
                TimeoutError, ValueError, TypeError, RuntimeError,
            ) if isinstance(exc, cls)), "OTHER")
            self.first = dict(record, error_type=kind)
            if budget is not None:
                self.first["vlm_attempts"] = budget.attempts
                if isinstance(exc, VLMBudgetHold):
                    self.first["budget_reason"] = exc.safe_code
            self.close()
            self.emit("ISOLATED_FIRST_FAILURE", self.first.copy())
            raise IsolatedProviderStop(kind) from exc
        else:
            if budget is not None:
                record["vlm_attempts"] = budget.attempts
            self.emit("ISOLATED_CALL_OK", record.copy())
        finally:
            _vlm_budget.reset(budget_token)
            _active.reset(token)
