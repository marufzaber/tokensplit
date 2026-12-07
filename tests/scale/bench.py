#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Time one tokensplit report on make_scale.py output (#23). Test-only.

    python3 -I tests/scale/bench.py OUT isomux|otel|openai [--profile]

Runs in this process and prints one JSON line: source, calls, seconds, peak RSS (MB), report.json
and report.html sizes (MB). Run each source in its own process so peak memory is its own.
"""
import argparse, cProfile, json, os, pstats, resource, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tokensplit import attribute, openai_agents, otel  # noqa: E402
from tokensplit.report_html import write_html  # noqa: E402


JOBS = None


def build(out, source):
    if source == "isomux":
        home = os.path.join(out, "isomux")
        with open(os.path.join(home, "agents.json")) as fh:
            agents = json.load(fh)
        return attribute.build_report(days=7, home=home, agents=agents, scope="all", jobs=JOBS)
    if source == "otel":
        return otel.build_report_otel([os.path.join(out, "otel")])
    return otel.build_report_otel([os.path.join(out, "openai")], loader=openai_agents.load_spans,
                                  source="openai_agents")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("source", choices=["isomux", "otel", "openai"])
    ap.add_argument("--profile", action="store_true", help="print the top functions by cumulative time")
    ap.add_argument("--jobs", type=int, help="worker processes (default: tokensplit's own default)")
    a = ap.parse_args()
    global JOBS
    JOBS = a.jobs
    t = time.perf_counter()
    if a.profile:
        prof = cProfile.Profile()
        report = prof.runcall(build, a.out, a.source)
    else:
        report = build(a.out, a.source)
    with tempfile.TemporaryDirectory() as d:
        js, ht = os.path.join(d, "r.json"), os.path.join(d, "r.html")
        attribute.write_json(report, js)
        write_html(json.loads(json.dumps(report, default=list)), ht)
        sizes = os.path.getsize(js) / 1e6, os.path.getsize(ht) / 1e6
    secs = time.perf_counter() - t
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # KB on Linux
    rss_worker = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024  # the largest worker
    cpu = sum(getattr(resource.getrusage(w), f) for w in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)
              for f in ("ru_utime", "ru_stime"))
    print(json.dumps({"source": a.source, "calls": report["quality"].get("calls"), "seconds": round(secs, 1), "cpu_seconds": round(cpu, 1),
                      "peak_rss_mb": round(rss), "worker_peak_rss_mb": round(rss_worker), "json_mb": round(sizes[0], 2), "html_mb": round(sizes[1], 2)}))
    if a.profile:
        pstats.Stats(prof, stream=sys.stderr).sort_stats("cumulative").print_stats(25)


if __name__ == "__main__":
    main()
