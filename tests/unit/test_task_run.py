import io
import json
import logging
import urllib.error
import urllib.request
import urllib.response

import pytest
from opentelemetry.instrumentation.urllib import URLLibInstrumentor
from opentelemetry.sdk.trace import TracerProvider

import task_run
from tests.unit.fakes import ACCESS_TOKEN, SynapseServer, traceparents

TASK_ID, RUN_ID = 42, 7
RUN = "/curation/task/42/run/7"


@pytest.fixture
def synapse(monkeypatch):
    server = SynapseServer({})
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    monkeypatch.setattr(task_run.time, "sleep", lambda seconds: None)
    return server


@pytest.mark.parametrize(
    "first", [503, 429, urllib.error.URLError("timed out")], ids=["503", "429", "no answer"]
)
def test_complete_with_a_failure_synapse_retries_tries_again(synapse, monkeypatch, first):
    answer, failures, tries = synapse.urlopen, [first], []

    def once_failing(request, timeout):
        tries.append(request)
        failure = failures.pop() if failures else None
        if isinstance(failure, Exception):
            raise failure
        synapse.complete_status = failure
        return answer(request, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", once_failing)

    # call under test
    task_run.complete(ACCESS_TOKEN, TASK_ID, RUN_ID, "SUCCEEDED", "fh1")

    assert len(tries) == 2
    assert synapse.completions == [(RUN, {"outcome": "SUCCEEDED", "resultFileHandleId": "fh1"})]


@pytest.mark.parametrize("status", [400, 403, 404])
def test_complete_with_an_error_synapse_will_not_change_raises_at_once(synapse, status):
    synapse.complete_status = status

    with pytest.raises(task_run.SynapseError, match=f"Synapse answered {status}"):
        # call under test
        task_run.complete(ACCESS_TOKEN, TASK_ID, RUN_ID, "FAILED")

    assert len(synapse.requests) == 1


def test_status_that_fails_is_logged_and_the_run_goes_on(synapse, caplog):
    caplog.set_level(logging.INFO)

    # call under test: with a token Synapse refuses
    task_run.status("not-the-runs-token", TASK_ID, RUN_ID, 10, "prepared: 3 files")

    [line] = [json.loads(m) for m in caplog.messages if "heartbeat_failed" in m]
    assert line == {
        "event": "heartbeat_failed",
        "taskId": TASK_ID,
        "taskRunId": RUN_ID,
        "error": f"SynapseError: Synapse answered 401 to PUT {RUN}/status",
    }
    assert synapse.statuses == []


def test_a_call_to_synapse_carries_one_traceparent_when_urllib_is_traced_too(monkeypatch):
    # synapseclient's tracing instruments urllib (telemetry._instrument), whose instrumentor adds
    # its own client span's traceparent to the same request
    sent = []

    class Synapse(urllib.request.BaseHandler):
        handler_order = 100  # before urllib's own HTTPSHandler

        def https_open(self, request):
            sent.append(request)
            response = urllib.response.addinfourl(io.BytesIO(b"{}"), {}, request.full_url, 200)
            response.msg = "OK"
            return response

    monkeypatch.setattr(urllib.request, "_opener", urllib.request.build_opener(Synapse))
    provider = TracerProvider()
    instrumentor = URLLibInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        with provider.get_tracer("test").start_as_current_span("finalize") as span:
            # call under test
            task_run.synapse(ACCESS_TOKEN, "GET", RUN)
    finally:
        instrumentor.uninstrument()

    (request,) = sent
    [traceparent] = traceparents(request)
    assert traceparent.split("-")[1] == format(span.context.trace_id, "032x")


def test_a_call_to_synapse_outside_any_trace_carries_no_traceparent(synapse):
    synapse.contexts[RUN] = {"run": {"runId": RUN_ID}}

    # call under test
    task_run.synapse(ACCESS_TOKEN, "GET", RUN)

    (request,) = synapse.requests
    assert traceparents(request) == []
