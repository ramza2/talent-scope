"""Opt-in, per-replay completion diagnostics. No prompt, identifiers or exception text."""

from contextlib import contextmanager
from contextvars import ContextVar

from app.ai.providers.errors import (
    AIProviderError, AIResponseTruncatedError, AIResponseValidationError,
)

_active = ContextVar("isolated_completion", default=None)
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


class IsolatedProviderStop(RuntimeError):
    """Terminal even for service paths which would normally recover on length."""


class IsolatedTrace:
    def __init__(self, emit):
        self.emit = emit
        self.first = None
        self.sequence = 0

    def wrap(self, phase, provider):
        def invoke(**kwargs):
            with self.call(phase, kwargs.get("log_context") or {}):
                return provider(**kwargs)
        return invoke

    @contextmanager
    def call(self, phase, context):
        if self.first is not None or _active.get() is not None:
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
        try:
            yield
        except Exception as exc:
            # Only fixed categories. Even a class name can be externally supplied.
            kind = next((cls.__name__ for cls in (
                AIResponseTruncatedError, AIResponseValidationError, AIProviderError,
                TimeoutError, ValueError, TypeError, RuntimeError,
            ) if isinstance(exc, cls)), "OTHER")
            self.first = dict(record, error_type=kind)
            self.emit("ISOLATED_FIRST_FAILURE", self.first.copy())
            raise IsolatedProviderStop(kind) from exc
        else:
            self.emit("ISOLATED_CALL_OK", record.copy())
        finally:
            _active.reset(token)
