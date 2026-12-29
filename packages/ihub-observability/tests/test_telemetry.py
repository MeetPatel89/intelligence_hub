from concurrent.futures import ThreadPoolExecutor
import json
import logging

from ihub_core import Usage
from ihub_observability import LoggingTelemetry, RecordingTelemetry


def test_default_logging_has_usage_and_no_content(caplog):
    sink = LoggingTelemetry()
    with caplog.at_level(logging.INFO, logger="ihub.calls"):
        span = sink.start_call("chat", "fake:x", input="private query")
        span.finish(usage=Usage(2, 5, cached_input_tokens=1, reasoning_tokens=3), output="private completion")
        span.finish(error="duplicate")
    event = json.loads(caplog.messages[0])
    assert len(caplog.records) == 1 and "private" not in caplog.text and "content" not in event
    assert event["usage"] == {"input_tokens": 2, "output_tokens": 5, "cached_input_tokens": 1,
                              "cache_write_tokens": 0, "reasoning_tokens": 3, "unattributed_tokens": 0, "reported": True}
    assert event["model_id"] == "fake:x" and event["duration_s"] >= 0


def test_recording_is_concurrent_and_content_requires_opt_in():
    recorder = RecordingTelemetry()

    def record(i):
        recorder.start_call("embedding", "fake:y", input=i).finish(error="RateLimitError")

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(record, range(10)))
    assert len(recorder.records) == 10
    assert all(r.content is None and r.error == "RateLimitError" for r in recorder.records)
    capture = RecordingTelemetry(capture_content=True)
    request = ["before"]
    span = capture.start_call("chat", "fake:x", input=request)
    request.clear()
    span.finish(output="after")
    assert capture.records[0].content == {"input": ["before"], "output": "after"}
