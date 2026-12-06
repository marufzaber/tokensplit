#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Deprecated wrapper: use `tokensplit render report.json report.html`."""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tokensplit.report_html import render_file  # noqa: E402

if __name__ == "__main__":
    dst = sys.argv[2] if len(sys.argv) > 2 else "report.html"
    render_file(*sys.argv[1:])
    print("wrote", dst)
