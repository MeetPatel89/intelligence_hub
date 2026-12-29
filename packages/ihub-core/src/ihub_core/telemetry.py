"""Content is passed to a telemetry sink only when capture is explicitly enabled."""

from typing import Protocol

from .models import Usage


class Span(Protocol):
    def finish(self, *, usage: Usage | None = None, error: str | None = None, output: object = None) -> None: ...


class Telemetry(Protocol):
    capture_content: bool

    def start_call(self, operation: str, model_id: str, *, input: object = None) -> Span: ...


class _NoOpSpan:
    def finish(self, *, usage=None, error=None, output=None) -> None:
        pass


class NoOpTelemetry:
    capture_content = False
    _span = _NoOpSpan()

    def start_call(self, operation: str, model_id: str, *, input=None) -> Span:
        return self._span
