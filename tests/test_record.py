# SPDX-License-Identifier: Apache-2.0
"""tokensplit record (issue #41): the OTLP receiver, the protobuf decoder and the command. Synthetic traces only."""
import copy, gzip, io, json, os, subprocess, sys, textwrap, urllib.error, urllib.request
from contextlib import redirect_stderr, redirect_stdout

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from tokensplit import cli, otel, record  # noqa: E402
from otlp_pb import encode_request  # noqa: E402
from test_otel import Trace, doc, office_trace  # noqa: E402


def post(url, body, ctype="application/x-protobuf", **headers):
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype, **headers})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read(), r.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type")


def spans_of(path):
    return sorted(otel.load_spans([path]), key=lambda s: s["id"])


def content_doc():
    """A model call whose span carries message text the recorder must not keep."""
    t = Trace("c" * 32)
    a = t.agent("agent-a", 0, 10)
    t.chat(1, a, gen_ai__input__messages='[{"role":"user","content":"CANARY"}]',
           gen_ai__prompt__0__content="CANARY", input__value="CANARY", gen_ai__system_instructions="CANARY")
    d = doc(t)
    d["resourceSpans"][0]["scopeSpans"][0]["spans"][1]["events"] = [{"name": "gen_ai.content.prompt"}]
    return d


# --- protobuf decoding --------------------------------------------------------------------------

def test_golden_bytes_from_the_spec():
    """Hand-built from the field numbers, independent of the test encoder."""
    kv_neg = b"\x0a\x01n" + b"\x12\x0b" + b"\x18" + b"\xff" * 9 + b"\x01"          # n = int -1
    kv_dbl = b"\x0a\x01d" + b"\x12\x09" + b"\x21" + bytes.fromhex("000000000000f83f")
    sp = (b"\x0a\x10" + bytes(range(16)) + b"\x12\x08" + bytes(range(8)) + b"\x2a\x04chat" + b"\x30\x03"
          + b"\x39" + (5).to_bytes(8, "little") + b"\x41" + (7).to_bytes(8, "little")
          + b"\x4a" + bytes([len(kv_neg)]) + kv_neg + b"\x4a" + bytes([len(kv_dbl)]) + kv_dbl
          + b"\x7a\x02\x18\x02")                                                   # status code 2
    svc = b"\x0a\x0cservice.name\x12\x05\x0a\x03svc"
    rs = b"\x0a" + bytes([len(svc) + 2]) + b"\x0a" + bytes([len(svc)]) + svc
    ss = b"\x0a\x03\x0a\x01s" + b"\x12" + bytes([len(sp)]) + sp
    rs += b"\x12" + bytes([len(ss)]) + ss
    got = record.decode_traces_protobuf(b"\x0a" + bytes([len(rs)]) + rs)
    assert got == {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "svc"}}]},
        "scopeSpans": [{"scope": {"name": "s"}, "spans": [{
            "traceId": bytes(range(16)).hex(), "spanId": bytes(range(8)).hex(), "name": "chat", "kind": 3,
            "startTimeUnixNano": "5", "endTimeUnixNano": "7", "status": {"code": 2},
            "attributes": [{"key": "n", "value": {"intValue": "-1"}}, {"key": "d", "value": {"doubleValue": 1.5}}]}]}]}]}


def test_protobuf_and_json_load_the_same(tmp_path):
    d = doc(office_trace())
    d["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"] += [
        {"key": "flag", "value": {"boolValue": True}},
        {"key": "list", "value": {"arrayValue": {"values": [{"stringValue": "x"}, {"intValue": "2"}]}}},
        {"key": "map", "value": {"kvlistValue": {"values": [{"key": "k", "value": {"stringValue": "v"}}]}}},
        {"key": "raw", "value": {"bytesValue": "AAE="}}]
    pb = tmp_path / "pb.json"
    pb.write_text(json.dumps(record.decode_traces_protobuf(encode_request(d))))
    js = tmp_path / "js.json"
    js.write_text(json.dumps(d))
    assert spans_of(str(pb)) == spans_of(str(js))
    assert spans_of(str(pb))[0]["attrs"]["list"] == ["x", 2]


@pytest.mark.parametrize("body", [b"\x0a\x05abc", b"\x0b", b"\x0a", b"\x09\x00", b"\x00\x00",
                                  b"\x80" * 11, b"\x0d\x00\x00"])
def test_bad_protobuf_raises(body):
    with pytest.raises(record.PbError):
        record.decode_traces_protobuf(body)


def test_unknown_fields_are_skipped():
    d = doc(office_trace())
    extra = b"\x18\x07" + b"\x25\x00\x00\x00\x00"           # field 3 varint, field 4 fixed32 at the top level
    got = record.decode_traces_protobuf(encode_request(d) + extra)
    assert len(got["resourceSpans"][0]["scopeSpans"][0]["spans"]) == len(office_trace().spans)
    assert record._any(b"") == {}


# --- the receiver -------------------------------------------------------------------------------

@pytest.fixture
def receiver(tmp_path):
    r = record.Receiver(str(tmp_path / "traces.jsonl")).start()
    yield r
    r.stop()


def test_receiver_json_protobuf_gzip(receiver):
    url = receiver.endpoint + record.TRACES_PATH
    d = doc(office_trace())
    assert post(url, json.dumps(d).encode(), "application/json") == (200, b"{}", "application/json")
    assert post(url, encode_request(d)) == (200, b"", "application/x-protobuf")
    assert post(url, gzip.compress(encode_request(d)), **{"Content-Encoding": "gzip"})[0] == 200
    receiver.stop()
    n = len(office_trace().spans)
    assert (receiver.requests, receiver.spans) == (3, 3 * n)
    lines = open(receiver.trace_path).read().splitlines()
    assert len(lines) == 3 and all(json.loads(x)["resourceSpans"] for x in lines)
    report = otel.build_report_otel([receiver.trace_path])
    assert report["groups"]["office"]["calls"] == 9
    receiver.stop = lambda: None  # already stopped


def test_receiver_other_paths_and_errors(receiver):
    base = receiver.endpoint
    assert post(base + "/v1/metrics", b"x")[0] == 200
    assert post(base + "/v1/logs", b"{}", "application/json")[:2] == (200, b"{}")
    assert post(base + "/v2/traces", b"")[0] == 404
    assert post(base + "/v1/traces", b"\x0a\x05abc")[0] == 400
    assert post(base + "/v1/traces", b"[1]", "application/json")[0] == 400
    assert post(base + "/v1/traces", b"x", **{"Content-Encoding": "br"})[0] == 400
    assert post(base + "/v1/traces", b"\x00" * 10, **{"Content-Length": str(record.MAX_BODY + 1)})[0] == 413
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + "/v1/traces", timeout=10)
    assert e.value.code == 405
    assert (receiver.requests, receiver.other_signals, receiver.rejected) == (0, 2, 3)
    assert "PbError" in receiver.last_error or "ValueError" in receiver.last_error


def test_message_text_is_not_kept(receiver):
    url = receiver.endpoint + record.TRACES_PATH
    assert post(url, encode_request(content_doc()))[0] == 200
    assert post(url, json.dumps(content_doc()).encode(), "application/json")[0] == 200
    text = open(receiver.trace_path).read()
    assert "CANARY" not in text and "events" not in text and "gen_ai.content.prompt" not in text
    assert receiver.dropped_attributes == 8
    assert "gen_ai.usage.input_tokens" in text and "gen_ai.request.model" in text


def test_content_keys():
    for k in ("gen_ai.input.messages", "gen_ai.prompt", "gen_ai.prompt.0.content", "gen_ai.completion.1.role",
              "llm.input_messages.0.message.content", "input.value", "gen_ai.tool.call.arguments"):
        assert record.is_content_key(k), k
    for k in ("gen_ai.usage.prompt_tokens", "gen_ai.usage.input_tokens", "gen_ai.request.model",
              "gen_ai.tool.name", "gen_ai.agent.name", "llm.token_count.prompt", "service.name"):
        assert not record.is_content_key(k), k


def test_child_env():
    env = record.child_env("http://127.0.0.1:9", "http/json", base={"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "x", "A": "1"})
    assert env["A"] == "1" and env["OTEL_TRACES_EXPORTER"] == "otlp"
    assert env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == "http://127.0.0.1:9/v1/traces"
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://127.0.0.1:9"
    assert env["OTEL_EXPORTER_OTLP_PROTOCOL"] == env["OTEL_EXPORTER_OTLP_TRACES_PROTOCOL"] == "http/json"


# --- the command ----------------------------------------------------------------------------------

FAKE_EXPORTER = textwrap.dedent("""
    import json, os, sys, urllib.request
    sys.path.insert(0, {here!r})
    from otlp_pb import encode_request
    from test_otel import Trace, doc, office_trace
    mode = sys.argv[1]
    if mode == "tools-only":
        t = Trace("d" * 32); t.tool("search", 1, t.agent("agent-a", 0, 5)); d = doc(t)
    else:
        d = doc(office_trace())
    if mode != "silent":
        proto = os.environ["OTEL_EXPORTER_OTLP_TRACES_PROTOCOL"]
        body, ctype = ((json.dumps(d).encode(), "application/json") if proto == "http/json"
                       else (encode_request(d), "application/x-protobuf"))
        req = urllib.request.Request(os.environ["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"], data=body,
                                     headers={{"Content-Type": ctype}})
        urllib.request.urlopen(req, timeout=10).read()
    sys.exit(int(sys.argv[2]))
""")


def run_record(tmp_path, *args, mode="ok", code=0):
    script = tmp_path / "fake_exporter.py"
    script.write_text(FAKE_EXPORTER.format(here=HERE))
    out_dir = tmp_path / "out"
    o, e = io.StringIO(), io.StringIO()
    exit_code = 0
    with redirect_stdout(o), redirect_stderr(e):
        try:
            cli.main(["record", "--out-dir", str(out_dir), "--no-config", "--wait", "0", *args,
                      "--", sys.executable, str(script), mode, str(code)])
        except SystemExit as x:
            exit_code = x.code
    return exit_code, o.getvalue(), e.getvalue(), out_dir


@pytest.mark.parametrize("protocol", ["http/protobuf", "http/json"])
def test_record_writes_traces_report_and_summary(tmp_path, protocol):
    code, out, err, out_dir = run_record(tmp_path, "--protocol", protocol)
    assert code == 0, err
    assert sorted(os.listdir(out_dir)) == ["report.html", "report.json", "traces.jsonl"]
    report = json.loads((out_dir / "report.json").read_text())
    assert report["groups"]["office"]["calls"] == 3 and report.get("source") in (None, "otel")
    lines = out.splitlines()
    assert lines[0] == f"wrote {out_dir / 'report.html'}" and lines[1] == f"wrote {out_dir / 'report.json'}"
    assert len(lines) == 2 + 5
    assert f"({protocol})" in err and f"{len(office_trace().spans)} span(s) in 1 export(s)" in err


def test_record_keeps_the_commands_exit_code(tmp_path):
    code, out, err, out_dir = run_record(tmp_path, code=3)
    assert code == 3 and (out_dir / "report.html").exists() and len(out.splitlines()) == 7


def test_record_no_spans(tmp_path):
    code, out, err, out_dir = run_record(tmp_path, mode="silent")
    assert code == 1 and "no spans. Nothing was sent" in err and "opentelemetry-instrument" in err
    assert os.listdir(out_dir) == ["traces.jsonl"] and out == ""
    code, *_ = run_record(tmp_path, mode="silent", code=4)
    assert code == 4


def test_record_spans_without_model_calls(tmp_path):
    code, out, err, out_dir = run_record(tmp_path, mode="tools-only")
    assert code == 1 and "no GenAI model calls" in err and "https://" in err
    assert (out_dir / "report.html").exists()


def test_record_command_not_found_and_usage(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["record", "--out-dir", str(tmp_path / "o"), "--no-config", "--wait", "0", "--",
                  str(tmp_path / "no-such-command")])
    assert e.value.code == 127
    assert "cannot run" in capsys.readouterr().err
    for argv in (["record"], ["record", "--"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 2
    assert "record needs a command" in capsys.readouterr().err


def test_default_out_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    script = tmp_path / "fake_exporter.py"
    script.write_text(FAKE_EXPORTER.format(here=HERE))
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        cli.main(["record", "--no-config", "--wait", "0", "--", sys.executable, str(script), "ok", "0"])
    (folder,) = os.listdir(tmp_path / "tokensplit-reports")
    assert folder.startswith("record-") and folder.endswith("Z")


def test_advice():
    class R:
        requests = other_signals = rejected = 0
        last_error = None
    r = R()
    assert "OTEL_SDK_DISABLED" in record.no_spans_advice(r, {"OTEL_SDK_DISABLED": "TRUE"})
    assert "Nothing was sent" in record.no_spans_advice(r, {})
    r.other_signals = 1
    assert "no spans" in record.no_spans_advice(r, {})
    r.rejected, r.last_error = 2, "PbError: x"
    assert "could not read 2" in record.no_spans_advice(r, {}) and "--protocol http/json" in record.no_spans_advice(r, {})


def test_flush_wait_extends_while_exports_arrive():
    class R:
        requests = 0
    r = R()
    import threading, time
    def late():
        time.sleep(0.1)
        r.requests = 1
    threading.Thread(target=late).start()
    t0 = time.monotonic()
    record.wait_for_flush(r, 0.15)
    assert time.monotonic() - t0 >= 0.55


def test_second_interrupt_stops_the_command(monkeypatch):
    class P:
        calls, terminated = 0, False
        def wait(self):
            P.calls += 1
            if P.calls <= 2:
                raise KeyboardInterrupt
            return -15
        def terminate(self):
            P.terminated = True
    monkeypatch.setattr(record.subprocess, "Popen", lambda cmd, env: P())
    assert record.run_child(["x"], {}) == -15 and P.terminated


# --- end to end with the real OpenTelemetry SDK (CI installs it; skipped otherwise) ----------------

SDK_APP = textwrap.dedent("""
    from opentelemetry import trace
    tracer = trace.get_tracer("fake-agents")
    with tracer.start_as_current_span("invoke_agent planner", attributes={
            "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "planner"}):
        with tracer.start_as_current_span("chat claude-opus-5-5", attributes={
                "gen_ai.operation.name": "chat", "gen_ai.request.model": "claude-opus-5-5",
                "gen_ai.usage.input_tokens": 1200, "gen_ai.usage.output_tokens": 80,
                "gen_ai.input.messages": "CANARY"}):
            pass
""")


@pytest.mark.parametrize("protocol", ["http/protobuf", "http/json"])
def test_real_sdk_with_opentelemetry_instrument(tmp_path, protocol):
    pytest.importorskip("opentelemetry.sdk")
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http")
    instrument = os.path.join(os.path.dirname(sys.executable), "opentelemetry-instrument")
    if not os.path.exists(instrument):
        pytest.skip("opentelemetry-distro not installed")
    app = tmp_path / "app.py"
    app.write_text(SDK_APP)
    o, e = io.StringIO(), io.StringIO()
    code = 0
    with redirect_stdout(o), redirect_stderr(e):
        try:
            cli.main(["record", "--out-dir", str(tmp_path / "out"), "--no-config", "--protocol", protocol,
                      "--", instrument, sys.executable, str(app)])
        except SystemExit as x:
            code = x.code
    if protocol == "http/json":
        # the Python SDK has no OTLP/JSON exporter: record says what happened instead of failing silently
        assert code != 0 or "2 span(s)" in e.getvalue(), e.getvalue()
        return
    assert code == 0, e.getvalue()
    assert "2 span(s)" in e.getvalue() and "1 message-text attribute(s) not kept" in e.getvalue()
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert report["groups"]["office"]["calls"] == 1
    assert "CANARY" not in (tmp_path / "out" / "traces.jsonl").read_text()
