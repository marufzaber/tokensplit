# SPDX-License-Identifier: Apache-2.0
"""tokensplit record -- <command>: run a command with a built-in OpenTelemetry receiver.

A local OTLP/HTTP receiver listens on a free 127.0.0.1 port. The command runs with the standard
OTEL_* variables pointing its trace exporter there. Spans arrive as OTLP protobuf (the only HTTP
encoding of the Python and Go SDKs) or OTLP/JSON. Each export request is appended to
traces.jsonl as one OTLP/JSON document, which the normal --otel report then reads.

The trace file is built from an allowlist: per span its ids, name, kind and times, and only the
attributes tokensplit reads (otel.KEEP_ATTRS: operation, agent, model, tool name, hand-off and token
counts); per resource only service.name. Everything else (other attributes, events, links, status
messages, scope, trace state) is never written, so prompts, outputs and tool arguments cannot reach
the file whatever names an instrumentation uses. Standard library only.
"""
import gzip, json, os, struct, subprocess, sys, threading, time, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .otel import keep_attr
from .words import plural

TRACES_PATH = "/v1/traces"
OTHER_SIGNALS = ("/v1/metrics", "/v1/logs")  # accepted and dropped: the child's exporters may send them
MAX_BODY = 64 * 1024 * 1024
RESOURCE_KEYS = {"service.name"}
SPAN_FIELDS = ("traceId", "spanId", "parentSpanId", "name", "kind", "startTimeUnixNano", "endTimeUnixNano")


class PbError(ValueError):
    pass


# --- protobuf wire format (the OTLP trace schema only) -------------------------------------------

VARINT, I64, LEN, I32 = 0, 1, 2, 5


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
    """(field number, wire type, value) for each field: an int for varints, bytes otherwise."""
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        no, wt = key >> 3, key & 7
        if wt == VARINT:
            v, i = _varint(b, i)
        elif wt in (I64, I32):
            size = 8 if wt == I64 else 4
            if i + size > n:
                raise PbError("truncated fixed field")
            v, i = bytes(b[i:i + size]), i + size
        elif wt == LEN:
            size, i = _varint(b, i)
            if i + size > n:
                raise PbError("truncated length-delimited field")
            v, i = b[i:i + size], i + size
        else:
            raise PbError(f"unsupported wire type {wt}")
        if no == 0:
            raise PbError("field number 0")
        yield no, wt, v


def _want(no, wt, want):
    if wt != want:
        raise PbError(f"field {no} has wire type {wt}, expected {want}")


def _str(v):
    return bytes(v).decode("utf-8", "replace")


def _any(b):
    """A scalar AnyValue as OTLP/JSON; arrays, maps and bytes come back as None (never kept)."""
    for no, wt, v in _fields(b):
        if no == 1:
            _want(no, wt, LEN)
            return {"stringValue": _str(v)}
        if no == 2:
            _want(no, wt, VARINT)
            return {"boolValue": bool(v)}
        if no == 3:
            _want(no, wt, VARINT)
            return {"intValue": str(v - (1 << 64) if v >= 1 << 63 else v)}
        if no == 4:
            _want(no, wt, I64)
            return {"doubleValue": struct.unpack("<d", v)[0]}
        if no in (5, 6, 7):
            _want(no, wt, LEN)
            return None
    return None


def _kv(b):
    key, value = "", None
    for no, wt, v in _fields(b):
        if no == 1:
            _want(no, wt, LEN)
            key = _str(v)
        elif no == 2:
            _want(no, wt, LEN)
            value = v
    return key, value


def _attributes(b, field, keep):
    """The attributes in `field` of message b whose key passes keep(key), as OTLP/JSON."""
    out = []
    for no, wt, v in _fields(b):
        if no == field:
            _want(no, wt, LEN)
            key, raw = _kv(v)
            if keep(key):
                value = _any(raw) if raw is not None else None
                if value is not None:
                    out.append({"key": key, "value": value})
    return out


def _span(b):
    s = {}
    attrs = []
    for no, wt, v in _fields(b):
        if no in (1, 2, 4):
            _want(no, wt, LEN)
            if len(v):
                s[{1: "traceId", 2: "spanId", 4: "parentSpanId"}[no]] = bytes(v).hex()
        elif no == 5:
            _want(no, wt, LEN)
            s["name"] = _str(v)
        elif no == 6:
            _want(no, wt, VARINT)
            s["kind"] = v
        elif no in (7, 8):
            _want(no, wt, I64)
            s["startTimeUnixNano" if no == 7 else "endTimeUnixNano"] = str(int.from_bytes(v, "little"))
        elif no == 9:
            _want(no, wt, LEN)
            key, raw = _kv(v)
            value = _any(raw) if raw is not None and keep_attr(key) else None
            attrs.append({"key": key, "value": value} if value is not None else None)
    s["attributes"] = attrs  # None marks an attribute that is not kept; keep() counts and drops them
    return s


def decode_traces_protobuf(body):
    """An ExportTraceServiceRequest (protobuf bytes) as OTLP/JSON, already reduced to the allowlist
    (values of attributes outside it are never decoded)."""
    out = []
    for no, wt, rs_b in _fields(memoryview(body)):
        if no != 1:
            continue
        _want(no, wt, LEN)
        rs = {"scopeSpans": []}
        for n2, w2, v in _fields(rs_b):
            if n2 == 1:
                _want(n2, w2, LEN)
                rs["resource"] = {"attributes": _attributes(v, 1, RESOURCE_KEYS.__contains__)}
            elif n2 == 2:
                _want(n2, w2, LEN)
                spans = []
                for n3, w3, x in _fields(v):
                    if n3 == 2:
                        _want(n3, w3, LEN)
                        spans.append(_span(x))
                rs["scopeSpans"].append({"spans": spans})
        out.append(rs)
    return {"resourceSpans": out}


# --- keeping only what the report reads ------------------------------------------------------------

def _scalar(v):
    """An OTLP/JSON scalar AnyValue, normalized, or None."""
    if not isinstance(v, dict) or len(v) != 1:
        return None
    (kind, x), = v.items()
    if kind == "stringValue" and isinstance(x, str):
        return v
    if kind == "boolValue" and isinstance(x, bool):
        return v
    if kind == "intValue" and isinstance(x, (int, str)) and not isinstance(x, bool):
        try:
            return {"intValue": str(int(x))}
        except ValueError:
            return None
    if kind == "doubleValue" and isinstance(x, (int, float)) and not isinstance(x, bool):
        return {"doubleValue": float(x)}
    return None


def _as(value, kind, what):
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise ValueError(f"{what} is not a JSON {kind.__name__.replace('dict', 'object').replace('list', 'array')}")
    return value


def _kept_attrs(attrs, keep):
    kept = []
    for a in _as(attrs, list, "attributes"):
        if a is None:  # from the protobuf decoder: an attribute outside the allowlist
            continue
        a = _as(a, dict, "an attribute")
        key = a.get("key")
        value = _scalar(a.get("value")) if isinstance(key, str) and keep(key) else None
        if value is not None:
            kept.append({"key": key, "value": value})
    return kept


def keep(doc):
    """(an OTLP/JSON export reduced to the allowlist, spans, attributes not kept).
    Raises ValueError for a shape that is not an OTLP export request."""
    doc = _as(doc, dict, "the export request")
    out, spans, dropped = [], 0, 0
    for rs in _as(doc.get("resourceSpans"), list, "resourceSpans"):
        rs = _as(rs, dict, "a resourceSpans entry")
        resource = _as(rs.get("resource"), dict, "resource")
        new = {"resource": {"attributes": _kept_attrs(resource.get("attributes"), RESOURCE_KEYS.__contains__)},
               "scopeSpans": []}
        for ss in _as(rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans"), list, "scopeSpans"):
            kept_spans = []
            for s in _as(_as(ss, dict, "a scopeSpans entry").get("spans"), list, "spans"):
                s = _as(s, dict, "a span")
                ns = {}
                for f in SPAN_FIELDS:
                    v = s.get(f)
                    if v is None or v == "":
                        continue
                    if f == "kind":
                        if not isinstance(v, int) or isinstance(v, bool):
                            raise ValueError("span kind is not an integer")
                    elif f.endswith("UnixNano"):
                        if isinstance(v, bool) or not isinstance(v, (int, str)):
                            raise ValueError(f"span {f} is not a number")
                        try:
                            v = str(int(v))
                        except ValueError:
                            raise ValueError(f"span {f} is not a number") from None
                    elif not isinstance(v, str):
                        raise ValueError(f"span {f} is not a string")
                    ns[f] = v
                attrs = _as(s.get("attributes"), list, "attributes")
                ns["attributes"] = _kept_attrs(attrs, keep_attr)
                dropped += len(attrs) - len(ns["attributes"])
                kept_spans.append(ns)
            spans += len(kept_spans)
            new["scopeSpans"].append({"spans": kept_spans})
        out.append(new)
    return {"resourceSpans": out}, spans, dropped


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
                except Exception as e:  # any bad input is the sender's problem: answer 400, never crash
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
        doc, spans, dropped = keep(doc)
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


def run_child(cmd, env, every=None, on_tick=None):
    """Run the command and return its exit code. A first Ctrl-C goes to the command (it shares the
    terminal) and the recorder keeps waiting so it can still write the report; a second one stops it.
    With `every` (seconds) and `on_tick`, on_tick() runs every `every` seconds while the command runs
    (record --watch)."""
    try:
        proc = subprocess.Popen(cmd, env=env)
    except OSError as e:
        print(f"tokensplit record: cannot run {cmd[0]!r}: {e.strerror or e}", file=sys.stderr)
        return 127
    interrupts = 0
    while True:
        try:
            if on_tick is None:
                return proc.wait()
            try:
                return proc.wait(timeout=every)
            except subprocess.TimeoutExpired:
                try:
                    on_tick()
                except Exception as e:  # the live view must never cost the run or its report
                    print(f"tokensplit record: live view stopped ({type(e).__name__}: {e}); the command goes on",
                          file=sys.stderr)
                    on_tick = None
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
        return (f"The recorder could not read {plural(receiver.rejected, 'export')} ({receiver.last_error}); "
                "try --protocol http/json, and report it if that fails too.")
    if receiver.requests or receiver.other_signals:
        return ("The command sent telemetry but no spans: make sure tracing is on "
                "(a TracerProvider, or OTEL_TRACES_EXPORTER not overridden in code).")
    return ("Nothing was sent: the command must export OpenTelemetry traces. Run it under "
            "`opentelemetry-instrument` (pip install opentelemetry-distro opentelemetry-exporter-otlp "
            "plus a GenAI instrumentation), or create an OTLPSpanExporter() in code; both read the "
            "OTEL_EXPORTER_OTLP_* variables the recorder sets.")
