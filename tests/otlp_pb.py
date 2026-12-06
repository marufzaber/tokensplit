# SPDX-License-Identifier: Apache-2.0
"""A minimal OTLP protobuf encoder for tests: OTLP/JSON dict -> ExportTraceServiceRequest bytes.

Field numbers from opentelemetry-proto (trace/v1/trace.proto, common/v1/common.proto).
"""
import base64, struct


def varint(n):
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def tag(no, wt):
    return varint(no << 3 | wt)


def ld(no, b):
    return tag(no, 2) + varint(len(b)) + b


def s(no, text):
    return ld(no, text.encode())


def fixed64(no, n):
    return tag(no, 1) + int(n).to_bytes(8, "little")


def any_value(v):
    if "stringValue" in v:
        return s(1, v["stringValue"])
    if "boolValue" in v:
        return tag(2, 0) + varint(int(v["boolValue"]))
    if "intValue" in v:
        return tag(3, 0) + varint(int(v["intValue"]))
    if "doubleValue" in v:
        return tag(4, 1) + struct.pack("<d", v["doubleValue"])
    if "arrayValue" in v:
        return ld(5, b"".join(ld(1, any_value(x)) for x in v["arrayValue"]["values"]))
    if "kvlistValue" in v:
        return ld(6, b"".join(ld(1, kv(x)) for x in v["kvlistValue"]["values"]))
    if "bytesValue" in v:
        return ld(7, base64.b64decode(v["bytesValue"]))
    return b""


def kv(a):
    return s(1, a["key"]) + ld(2, any_value(a["value"]))


def span(sp):
    out = ld(1, bytes.fromhex(sp["traceId"])) + ld(2, bytes.fromhex(sp["spanId"]))
    if sp.get("parentSpanId"):
        out += ld(4, bytes.fromhex(sp["parentSpanId"]))
    out += s(5, sp["name"]) + tag(6, 0) + varint(sp.get("kind", 0))
    out += fixed64(7, sp["startTimeUnixNano"]) + fixed64(8, sp["endTimeUnixNano"])
    out += b"".join(ld(9, kv(a)) for a in sp.get("attributes", []))
    for ev in sp.get("events", []):
        out += ld(11, fixed64(1, 0) + s(2, ev["name"]))
    if "status" in sp:
        st = sp["status"]
        out += ld(15, (s(2, st["message"]) if st.get("message") else b"") + tag(3, 0) + varint(st.get("code", 0)))
    return out


def encode_request(doc):
    out = b""
    for rs in doc["resourceSpans"]:
        body = ld(1, b"".join(ld(1, kv(a)) for a in rs.get("resource", {}).get("attributes", [])))
        for ss in rs["scopeSpans"]:
            scope = ss.get("scope", {})
            sb = ld(1, s(1, scope.get("name", "")) + (s(2, scope["version"]) if scope.get("version") else b""))
            sb += b"".join(ld(2, span(sp)) for sp in ss["spans"])
            body += ld(2, sb)
        out += ld(1, body)
    return out
