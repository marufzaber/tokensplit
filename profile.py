#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Deprecated wrapper: use `tokensplit report --json report.json`. Kept for the prototype's command line."""
import argparse, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokensplit.attribute import build_report, write_json  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--out", default="report.json")
    a = ap.parse_args()
    report = build_report(days=a.days)
    write_json(report, a.out)
    print("wrote", a.out, report["quality"])


if __name__ == "__main__":
    main()
