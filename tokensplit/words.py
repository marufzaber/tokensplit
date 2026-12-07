# SPDX-License-Identifier: Apache-2.0
"""Counts in output text: "1 model call", "2 model calls" (#71)."""


def plural(n, word, many=None):
    """'<n> <word>' with thousands separators; `many` is the plural when it is not word + 's'."""
    return f"{n:,} {word if n == 1 else many or word + 's'}"
