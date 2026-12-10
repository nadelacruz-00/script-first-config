#!/usr/bin/env python3
"""PreToolUse hook for the Read tool (script-first mode).

Reads the hook JSON from stdin. Exit 2 blocks the Read and sends stderr to
Claude. Each other exit code lets the Read continue. On its own errors the
script exits 0, so that a fault in the guard cannot stop work.
"""
import json
import os
import sys

MAX_BYTES = 50 * 1024
MAX_LIMIT = 500
BINARY_DATA = {".npy", ".npz", ".parquet"}
TEXT_DATA = {".csv", ".tsv", ".jsonl", ".ndjson"}
NATIVE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tif", ".tiff", ".pdf", ".ipynb"}
ANALYZE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "analyze.py")


def human(n):
    return "%d bytes" % n if n < 1024 else ("%.1f KB" % (n / 1024.0) if n < 1024 ** 2 else "%.1f MB" % (n / 1024.0 ** 2))


def block(path, size, reason, kind):
    """kind: 'binary' (no partial read), 'data' (analyze first) or 'large' (partial read first)."""
    q = "'" + path.replace("'", "'\\''") + "'"
    analyze = "  - Summary: <PY> %s %s   (<PY> is the interpreter that env_probe.py printed. python3 also works.)" % (ANALYZE, q)
    partial = "  - Part of the file: Read with offset, and with limit of %d or less. Use Grep first to find the lines." % MAX_LIMIT
    msg = ["Read blocked by script-first mode: %s (%s). %s" % (path, human(size), reason), "Use one of these:"]
    msg += {"binary": [analyze], "data": [analyze, partial], "large": [partial, analyze]}[kind]
    sys.stderr.write("\n".join(msg) + "\n")
    sys.exit(2)


def main():
    data = json.load(sys.stdin)
    tool_input = data.get("tool_input") or {}
    path = tool_input.get("file_path")
    if not isinstance(path, str) or not path:
        return
    if not os.path.isabs(path):
        path = os.path.join(data.get("cwd") or os.getcwd(), path)
    if not os.path.isfile(path):
        return
    size = os.path.getsize(path)
    ext = os.path.splitext(path)[1].lower()
    if ext in BINARY_DATA:
        block(path, size, "Read cannot show this binary data format.", "binary")
    if ext in NATIVE:
        return
    limit = tool_input.get("limit")
    if isinstance(limit, (int, float)) and not isinstance(limit, bool) and 0 < limit <= MAX_LIMIT:
        return
    if ext in TEXT_DATA:
        block(path, size, "Data files go through a script that prints a summary.", "data")
    if size > MAX_BYTES:
        block(path, size, "The file is larger than %d KB and the Read has no small limit." % (MAX_BYTES // 1024), "large")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        sys.exit(0)
    sys.exit(0)
