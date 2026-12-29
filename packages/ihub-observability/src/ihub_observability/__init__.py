"""Local call telemetry. Prompt and result capture is opt-in for each sink."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, dataclass
import json
import logging
from threading import Lock
from time import monotonic

from ihub_core import Span, Usage


@dataclass(frozen=True)
class CallRecord:
    operation: str
    model_id: str
    duration_s: float
    usage: Usage | None
    error: str | None
    content: dict | None


class _Span:
    def __init__(self, operation, model_id, content, emit: Callable[[CallRecord], None]):
        self._operation = operation
        self._model_id = model_id
        self._content = content
        self._emit = emit
        self._start = monotonic()
        self._finished = False
        self._lock = Lock()

    def finish(self, *, usage: Usage | None = None, error: str | None = None, output: object = None) -> None:
        with self._lock:
            if self._finished:
                return
            if self._content is not None:
                self._content["output"] = deepcopy(output)
            self._emit(CallRecord(self._operation, self._model_id, monotonic() - self._start,
                                  usage, error, self._content))
            self._finished = True


class _Telemetry(ABC):
    def __init__(self, *, capture_content: bool = False):
        self.capture_content = capture_content

    def start_call(self, operation: str, model_id: str, *, input: object = None) -> Span:
        content = {"input": deepcopy(input)} if self.capture_content else None
        return _Span(operation, model_id, content, self._emit)

    @abstractmethod
    def _emit(self, record: CallRecord) -> None: ...


class LoggingTelemetry(_Telemetry):
    def __init__(self, logger: logging.Logger | None = None, *, capture_content: bool = False):
        super().__init__(capture_content=capture_content)
        self.logger = logger or logging.getLogger("ihub.calls")

    def _emit(self, record: CallRecord) -> None:
        event = asdict(record)
        if record.content is None:
            del event["content"]
        self.logger.info("%s", json.dumps(event, default=str, ensure_ascii=False))


class RecordingTelemetry(_Telemetry):
    def __init__(self, *, capture_content: bool = False):
        super().__init__(capture_content=capture_content)
        self._records: list[CallRecord] = []
        self._lock = Lock()

    @property
    def records(self) -> tuple[CallRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def _emit(self, record: CallRecord) -> None:
        with self._lock:
            self._records.append(record)
