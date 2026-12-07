# SPDX-License-Identifier: Apache-2.0
"""tokensplit record (issue #41): the OTLP receiver, the protobuf decoder and the command. Synthetic traces only."""
import gzip, io, json, os, re, socket, sys, textwrap, urllib.error, urllib.request
from datetime import datetime, timezone
from contextlib import redirect_stderr, redirect_stdout

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from tokensplit import cli, otel, record  # noqa: E402
from otlp_pb import encode_request  # noqa: E402
from test_otel import Trace, agent_tool_trace, doc, office_trace  # noqa: E402

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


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
    """Spans that carry message text under many instrumentations' names; none of it may be written."""
    t = Trace("c" * 32)
    a = t.agent("agent-a", 0, 10, pydantic_ai__all_messages="CANARY")
    t.chat(1, a, gen_ai__input__messages='[{"role":"user","content":"CANARY"}]',
           gen_ai__prompt__0__content="CANARY", input__value="CANARY", gen_ai__system_instructions="CANARY",
           traceloop__entity__input="CANARY", traceloop__entity__output="CANARY",
           llm__prompt_template__template="CANARY", tool__parameters="CANARY",
           retrieval__documents__0__document__content="CANARY", my_framework__whatever="CANARY")
    d = doc(t)
    rs = d["resourceSpans"][0]
    rs["resource"]["attributes"].append({"key": "process.command_args",
                                         "value": {"arrayValue": {"values": [{"stringValue": "CANARY"}]}}})
    rs["scopeSpans"][0]["scope"]["attributes"] = [{"key": "x", "value": {"stringValue": "CANARY"}}]
    sp = rs["scopeSpans"][0]["spans"][1]
    sp["events"] = [{"name": "gen_ai.content.prompt", "attributes": [{"key": "p", "value": {"stringValue": "CANARY"}}]}]
    sp["links"] = [{"traceId": "e" * 32, "spanId": "f" * 16, "attributes": [{"key": "l", "value": {"stringValue": "CANARY"}}]}]
    sp["status"] = {"code": 2, "message": "CANARY"}
    sp["traceState"] = "k=CANARY"
    sp["attributes"].append({"key": "gen_ai.agent.name", "value": {"arrayValue": {"values": [{"stringValue": "CANARY"}]}}})
    sp["attributes"].append({"key": "gen_ai.tool.name", "value": {"kvlistValue": {"values": []}}})
    return d


def canary_doc_attrs():
    return sum(len(s["attributes"]) for s in content_doc()["resourceSpans"][0]["scopeSpans"][0]["spans"])


# --- protobuf decoding --------------------------------------------------------------------------

def test_golden_bytes_from_the_spec():
    """Hand-built from the field numbers, independent of the test encoder."""
    k_in, k_out = b"gen_ai.usage.input_tokens", b"gen_ai.usage.output_tokens"
    kv_neg = b"\x0a" + bytes([len(k_in)]) + k_in + b"\x12\x0b" + b"\x18" + b"\xff" * 9 + b"\x01"   # int -1
    kv_dbl = b"\x0a" + bytes([len(k_out)]) + k_out + b"\x12\x09" + b"\x21" + bytes.fromhex("000000000000f83f")
    kv_no = b"\x0a\x01n\x12\x03\x0a\x01x"                                       # not read: not kept
    sp = (b"\x0a\x10" + bytes(range(16)) + b"\x12\x08" + bytes(range(8)) + b"\x2a\x04chat" + b"\x30\x03"
          + b"\x39" + (5).to_bytes(8, "little") + b"\x41" + (7).to_bytes(8, "little")
          + b"\x4a" + bytes([len(kv_neg)]) + kv_neg + b"\x4a" + bytes([len(kv_dbl)]) + kv_dbl
          + b"\x4a" + bytes([len(kv_no)]) + kv_no + b"\x7a\x02\x18\x02")           # status: not kept
    svc = b"\x0a\x0cservice.name\x12\x05\x0a\x03svc"
    rs = b"\x0a" + bytes([len(svc) + 2]) + b"\x0a" + bytes([len(svc)]) + svc
    assert 127 < len(sp) < 16384                                                  # a two-byte length
    ss = b"\x0a\x03\x0a\x01s" + b"\x12" + bytes([len(sp) & 0x7F | 0x80, len(sp) >> 7]) + sp
    rs += b"\x12" + bytes([len(ss) & 0x7F | 0x80, len(ss) >> 7]) + ss
    got, spans, dropped = record.keep(record.decode_traces_protobuf(
        b"\x0a" + bytes([len(rs) & 0x7F | 0x80, len(rs) >> 7]) + rs))
    assert (spans, dropped) == (1, 1)
    assert got == {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "svc"}}]},
        "scopeSpans": [{"spans": [{
            "traceId": bytes(range(16)).hex(), "spanId": bytes(range(8)).hex(), "name": "chat", "kind": 3,
            "startTimeUnixNano": "5", "endTimeUnixNano": "7",
            "attributes": [{"key": "gen_ai.usage.input_tokens", "value": {"intValue": "-1"}},
                           {"key": "gen_ai.usage.output_tokens", "value": {"doubleValue": 1.5}}]}]}]}]}


@pytest.mark.parametrize("make", [lambda: doc(office_trace()), lambda: doc(agent_tool_trace()), content_doc])
def test_the_allowlist_keeps_everything_the_report_reads(tmp_path, make):
    """The report from the recorded file (protobuf or JSON) equals the report from the original traces."""
    d = make()
    d["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"] += [
        {"key": "flag", "value": {"boolValue": True}},
        {"key": "list", "value": {"arrayValue": {"values": [{"stringValue": "x"}, {"intValue": "2"}]}}},
        {"key": "map", "value": {"kvlistValue": {"values": [{"key": "k", "value": {"stringValue": "v"}}]}}},
        {"key": "raw", "value": {"bytesValue": "AAE="}}]
    paths = {}
    for name, body in (("orig", d), ("pb", record.keep(record.decode_traces_protobuf(encode_request(d)))[0]),
                       ("js", record.keep(json.loads(json.dumps(d)))[0])):
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(body))
    reports = {k: otel.build_report_otel([str(p)], now=NOW) for k, p in paths.items()}
    assert reports["pb"] == reports["orig"] == reports["js"]
    assert reports["orig"]["groups"]["office"]["calls"] > 0
    assert "CANARY" not in paths["pb"].read_text() + paths["js"].read_text()


def _wrap_span(span_bytes):
    ss = b"\x12" + bytes([len(span_bytes)]) + span_bytes
    rs = b"\x12" + bytes([len(ss)]) + ss
    return b"\x0a" + bytes([len(rs)]) + rs


@pytest.mark.parametrize("body", [
    b"\x0a\x05abc", b"\x0b", b"\x0a", b"\x09\x00", b"\x00\x00", b"\x80" * 11, b"\x0d\x00\x00",
    b"\x08\x05",                                    # resourceSpans as a varint
    _wrap_span(b"\x28\x05"),                         # span name as a varint (was bytes(5))
    _wrap_span(b"\x0a\x02\x00\x01\x32\x01x"),         # kind as a string
    _wrap_span(b"\x38\x05"),                         # start time as a varint
    _wrap_span(b"\x4a\x02\x08\x01"),                   # attribute key as a varint
    _wrap_span(b"\x4a\x1b\x0a\x15gen_ai.operation.name\x12\x02\x08\x01"),  # stringValue as a varint... in AnyValue
])
def test_bad_protobuf_raises(body):
    with pytest.raises(record.PbError):
        record.decode_traces_protobuf(body)


def test_unknown_fields_are_skipped():
    d = doc(office_trace())
    extra = b"\x18\x07" + b"\x25\x00\x00\x00\x00"           # field 3 varint, field 4 fixed32 at the top level
    got = record.decode_traces_protobuf(encode_request(d) + extra)
    assert len(got["resourceSpans"][0]["scopeSpans"][0]["spans"]) == len(office_trace().spans)
    assert record._any(b"") is None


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
    for bad in (b"[1]", b'{"resourceSpans": 5}', b'{"resourceSpans": [1]}', b'{"resourceSpans": [{"scopeSpans": "x"}]}',
                b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"attributes": {}}]}]}]}',
                b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"kind": "a"}]}]}]}',
                b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"startTimeUnixNano": "soon"}]}]}]}',
                b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"name": 5}]}]}]}',
                b'{"resourceSpans": [{"resource": [], "scopeSpans": []}]}', b"not json"):
        assert post(base + "/v1/traces", bad, "application/json")[0] == 400, bad
    assert post(base + "/v1/traces", _wrap_span(b"\x28\x05"))[0] == 400
    assert post(base + "/v1/traces", b"x", **{"Content-Encoding": "br"})[0] == 400
    # announce a too-large body but send none, so the early 413 is not raced by a connection reset
    with socket.create_connection(("127.0.0.1", receiver.port), timeout=10) as sock:
        sock.sendall(f"POST /v1/traces HTTP/1.1\r\nHost: x\r\nContent-Length: {record.MAX_BODY + 1}\r\n\r\n".encode())
        assert sock.recv(64).startswith(b"HTTP/1.1 413")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + "/v1/traces", timeout=10)
    assert e.value.code == 405
    assert (receiver.requests, receiver.other_signals, receiver.rejected) == (0, 2, 13)
    assert receiver.last_error
    assert post(base + "/v1/traces", encode_request(doc(office_trace())))[0] == 200   # still serving


def test_message_text_is_not_kept(receiver):
    url = receiver.endpoint + record.TRACES_PATH
    assert post(url, encode_request(content_doc()))[0] == 200
    assert post(url, json.dumps(content_doc()).encode(), "application/json")[0] == 200
    text = open(receiver.trace_path).read()
    assert "CANARY" not in text
    for gone in ("events", "links", "status", "traceState", "\"scope\"", "process.command_args", "traceloop", "pydantic_ai"):
        assert gone not in text, gone
    assert "gen_ai.usage.input_tokens" in text and "gen_ai.request.model" in text and "service.name" in text
    kept_per_doc = sum(len(s["attributes"]) for s in json.loads(text.splitlines()[0])["resourceSpans"][0]["scopeSpans"][0]["spans"])
    assert receiver.dropped_attributes == 2 * (canary_doc_attrs() - kept_per_doc)


def test_allowlist_matches_what_the_code_reads():
    """Every attribute name otel.py and doctor.py read is kept, and every kept name is read somewhere."""
    code = ""
    for mod in ("otel", "doctor"):
        with open(os.path.join(os.path.dirname(HERE), "tokensplit", mod + ".py")) as fh:
            code += fh.read()
    body = code[code.index("READ_PREFIXES = "):]  # after the allowlist itself
    names = set(re.findall(r'"((?:gen_ai|openinference|llm)\.[a-z_.]+)"', body))
    for name in names:
        assert otel.is_read_key(name) or otel.is_read_key(name + "."), name
    for key in otel.READ_KEYS:
        assert f'"{key}"' in body, f"{key} is kept but never read"
    for k in ("gen_ai.input.messages", "gen_ai.prompt.0.content", "traceloop.entity.input", "input.value",
              "pydantic_ai.all_messages", "llm.input_messages.0.message.content", "tool.parameters"):
        assert not otel.is_read_key(k), k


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
    assert "2 span(s)" in e.getvalue() and "kept only the attributes tokensplit reads" in e.getvalue()
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert report["groups"]["office"]["calls"] == 1
    assert "CANARY" not in (tmp_path / "out" / "traces.jsonl").read_text()
