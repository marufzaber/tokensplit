# SPDX-License-Identifier: Apache-2.0
"""tokensplit record -- <command>: run a command with a built-in OpenTelemetry receiver.

A local OTLP/HTTP receiver listens on a free 127.0.0.1 port. The command runs with the standard
OTEL_* variables pointing its trace exporter there. Spans arrive as OTLP protobuf (the only HTTP
encoding of the Python and Go SDKs) or OTLP/JSON. Each export request is appended to
traces.jsonl as one OTLP/JSON document, which the normal --otel report then reads.

The trace file keeps what tokensplit reads (ids, names, times, kind, status, attributes, resource
and scope) and drops span events, links and the attributes that carry message text (prompts,
outputs, tool arguments and results, system instructions) under the GenAI, OpenLLMetry and
OpenInference names. Standard library only.
"""
import base64, gzip, json, os, struct, subprocess, sys, threading, time, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TRACES_PATH = "/v1/traces"
OTHER_SIGNALS = ("/v1/metrics", "/v1/logs")  # accepted and dropped: the child's exporters may send them
MAX_BODY = 64 * 1024 * 1024

CONTENT_KEYS = {
    "gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions",
    "gen_ai.tool.definitions", "gen_ai.tool.call.arguments", "gen_ai.tool.call.result",
    "input.value", "output.value",
}
CONTENT_PREFIXES = ("gen_ai.prompt", "gen_ai.completion", "llm.input_messages", "llm.output_messages",
                    "llm.prompts", "llm.tools")


class PbError(ValueError):
    pass


# --- protobuf wire format (the OTLP trace schema only) -------------------------------------------

def _varint(b, i):
    shift = result = 0
    while True:
        if i >= len(b):
            raise PbError("truncated varint")
        c = b[i]
        i += 1
        result |= (c & 0x7F) << shift
        if not c & 0x80:
            return result, i
        shift += 7
        if shift >= 70:
            raise PbError("varint too long")


def _fields(b):
    """(field number, value) for each field: an int for varints, bytes otherwise."""
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        no, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt in (1, 5):
            size = 8 if wt == 1 else 4
            if i + size > n:
                raise PbError("truncated fixed field")
            v, i = bytes(b[i:i + size]), i + size
        elif wt == 2:
            size, i = _varint(b, i)
            if i + size > n:
                raise PbError("truncated length-delimited field")
            v, i = b[i:i + size], i + size
        else:
            raise PbError(f"unsupported wire type {wt}")
        if no == 0:
            raise PbError("field number 0")
        yield no, v


def _str(v):
    return bytes(v).decode("utf-8", "replace")


def _u64(v):
    return int.from_bytes(v, "little") if isinstance(v, bytes) else v


def _any(b):
    for no, v in _fields(b):
        if no == 1:
            return {"stringValue": _str(v)}
        if no == 2:
            return {"boolValue": bool(v)}
        if no == 3:
            return {"intValue": str(v - (1 << 64) if v >= 1 << 63 else v)}
        if no == 4:
            return {"doubleValue": struct.unpack("<d", v)[0]}
        if no == 5:
            return {"arrayValue": {"values": [_any(x) for n2, x in _fields(v) if n2 == 1]}}
        if no == 6:
            return {"kvlistValue": {"values": [_kv(x) for n2, x in _fields(v) if n2 == 1]}}
        if no == 7:
            return {"bytesValue": base64.b64encode(bytes(v)).decode("ascii")}
    return {}


def _kv(b):
    out = {"key": "", "value": {}}
    for no, v in _fields(b):
        if no == 1:
            out["key"] = _str(v)
        elif no == 2:
            out["value"] = _any(v)
    return out


def _attributes(b, no_wanted):
    return [_kv(v) for no, v in _fields(b) if no == no_wanted]


def _span(b):
    s = {"attributes": []}
    for no, v in _fields(b):
        if no == 1:
            s["traceId"] = bytes(v).hex()
        elif no == 2:
            s["spanId"] = bytes(v).hex()
        elif no == 3:
            s["traceState"] = _str(v)
        elif no == 4 and len(v):
            s["parentSpanId"] = bytes(v).hex()
        elif no == 5:
            s["name"] = _str(v)
        elif no == 6:
            s["kind"] = v
        elif no == 7:
            s["startTimeUnixNano"] = str(_u64(v))
        elif no == 8:
            s["endTimeUnixNano"] = str(_u64(v))
        elif no == 9:
            s["attributes"].append(_kv(v))
        elif no == 15:
            st = {}
            for n2, x in _fields(v):
                if n2 == 2:
                    st["message"] = _str(x)
                elif n2 == 3:
                    st["code"] = x
            s["status"] = st
        # 11 events and 13 links are not kept (events can carry message text)
    return s


def decode_traces_protobuf(body):
    """An ExportTraceServiceRequest (protobuf bytes) as an OTLP/JSON dict."""
    body = memoryview(body)
    out = []
    for no, rs_b in _fields(body):
        if no != 1:
            continue
        rs = {"scopeSpans": []}
        for n2, v in _fields(rs_b):
            if n2 == 1:
                rs["resource"] = {"attributes": _attributes(v, 1)}
            elif n2 == 2:
                ss = {"spans": []}
                for n3, x in _fields(v):
                    if n3 == 1:
                        scope = {}
                        for n4, y in _fields(x):
                            if n4 == 1:
                                scope["name"] = _str(y)
                            elif n4 == 2:
                                scope["version"] = _str(y)
                        ss["scope"] = scope
                    elif n3 == 2:
                        ss["spans"].append(_span(x))
                rs["scopeSpans"].append(ss)
        out.append(rs)
    return {"resourceSpans": out}


# --- keeping only what the report needs ------------------------------------------------------------

def is_content_key(key):
    return key in CONTENT_KEYS or key.startswith(CONTENT_PREFIXES)


def strip(doc):
    """(doc without events, links and message-text attributes, spans kept, attributes dropped)."""
    spans = dropped = 0
    for rs in doc.get("resourceSpans") or []:
        for ss in rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans") or []:
            for s in ss.get("spans") or []:
                spans += 1
                s.pop("events", None)
                s.pop("links", None)
                attrs = s.get("attributes") or []
                kept = [a for a in attrs if not (isinstance(a, dict) and is_content_key(str(a.get("key", ""))))]
                dropped += len(attrs) - len(kept)
                s["attributes"] = kept
    return doc, spans, dropped


# --- the receiver ------------------------------------------------------------------------------------

class Receiver:
    """A localhost OTLP/HTTP receiver that appends each trace export to a JSON-lines file."""

    def __init__(self, trace_path, host="127.0.0.1", port=0):
        self.trace_path = trace_path
        self.lock = threading.Lock()
        self.requests = self.spans = self.dropped_attributes = self.rejected = self.other_signals = 0
        self.last_error = None
        self._fh = open(trace_path, "a", encoding="utf-8")
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # quiet: the child's own output is what the user watches
                pass

            def _reply(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                path = self.path.split("?", 1)[0].rstrip("/")
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    size = -1
                if size < 0 or size > MAX_BODY:
                    self.close_connection = True
                    return self._reply(413, b'{"message":"body too large"}')
                body = self.rfile.read(size)
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                is_json = ctype == "application/json"
                ok_body, ok_type = (b"{}", "application/json") if is_json else (b"", "application/x-protobuf")
                if path in OTHER_SIGNALS:
                    with receiver.lock:
                        receiver.other_signals += 1
                    return self._reply(200, ok_body, ok_type)
                if path != TRACES_PATH:
                    return self._reply(404, b'{"message":"tokensplit record accepts /v1/traces"}')
                try:
                    receiver.accept(body, self.headers.get("Content-Encoding"), is_json)
                except (PbError, ValueError, OSError, EOFError, zlib.error) as e:
                    with receiver.lock:
                        receiver.rejected += 1
                        receiver.last_error = f"{type(e).__name__}: {e}"
                    return self._reply(400, json.dumps({"message": str(e)}).encode())
                self._reply(200, ok_body, ok_type)

            def do_GET(self):
                self._reply(405, b'{"message":"POST OTLP traces to /v1/traces"}')

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = False  # server_close() waits for requests in progress
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)

    @property
    def endpoint(self):
        return f"http://127.0.0.1:{self.port}"

    def accept(self, body, encoding, is_json):
        enc = (encoding or "").strip().lower()
        if enc == "gzip":
            body = gzip.decompress(body)
        elif enc == "deflate":
            body = zlib.decompress(body)
        elif enc not in ("", "identity"):
            raise ValueError(f"unsupported Content-Encoding {encoding}")
        doc = json.loads(body) if is_json else decode_traces_protobuf(body)
        if not isinstance(doc, dict):
            raise ValueError("not an OTLP export request")
        doc, spans, dropped = strip(doc)
        line = json.dumps(doc, separators=(",", ":")) + "\n"
        with self.lock:
            self._fh.write(line)
            self._fh.flush()
            self.requests += 1
            self.spans += spans
            self.dropped_attributes += dropped

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()  # joins handler threads still answering
        self._fh.close()


def child_env(endpoint, protocol="http/protobuf", base=None):
    env = dict(os.environ if base is None else base)
    env.update({
        "OTEL_TRACES_EXPORTER": "otlp",
        "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": endpoint + TRACES_PATH,
        "OTEL_EXPORTER_OTLP_PROTOCOL": protocol,
        "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": protocol,
    })
    return env


def run_child(cmd, env):
    """Run the command and return its exit code. A first Ctrl-C goes to the command (it shares the
    terminal) and the recorder keeps waiting so it can still write the report; a second one stops it."""
    try:
        proc = subprocess.Popen(cmd, env=env)
    except OSError as e:
        print(f"tokensplit record: cannot run {cmd[0]!r}: {e.strerror or e}", file=sys.stderr)
        return 127
    interrupts = 0
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            interrupts += 1
            if interrupts >= 2:
                proc.terminate()


def wait_for_flush(receiver, grace):
    """After the command exits, give late exports (grandchildren, background exporters) `grace` seconds,
    extended while requests keep arriving."""
    deadline = time.monotonic() + grace
    seen = receiver.requests
    while time.monotonic() < deadline:
        time.sleep(0.05)
        if receiver.requests != seen:
            seen = receiver.requests
            deadline = max(deadline, time.monotonic() + 0.5)


def no_spans_advice(receiver, env):
    """One sentence on why nothing usable arrived."""
    if str(env.get("OTEL_SDK_DISABLED", "")).lower() == "true":
        return "OTEL_SDK_DISABLED=true is set, so the command's OpenTelemetry SDK sends nothing: unset it."
    if receiver.rejected:
        return (f"The recorder could not read {receiver.rejected} export(s) ({receiver.last_error}); "
                "try --protocol http/json, and report it if that fails too.")
    if receiver.requests or receiver.other_signals:
        return ("The command sent telemetry but no spans: make sure tracing is on "
                "(a TracerProvider, or OTEL_TRACES_EXPORTER not overridden in code).")
    return ("Nothing was sent: the command must export OpenTelemetry traces. Run it under "
            "`opentelemetry-instrument` (pip install opentelemetry-distro opentelemetry-exporter-otlp "
            "plus a GenAI instrumentation), or create an OTLPSpanExporter() in code; both read the "
            "OTEL_EXPORTER_OTLP_* variables the recorder sets.")
