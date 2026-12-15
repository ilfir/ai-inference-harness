"""Summarize every docs/code-mode/results-*.json as a Markdown table: python3 docs/code-mode/report.py"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
data = [r for f in sorted(HERE.glob(sys.argv[1] if len(sys.argv) > 1 else "results-r[12]*.json")) for r in json.load(open(f))["results"]]
ORDER = ["baseline", "codemode-v1", "codemode", "hybrid"]
modes = [m for m in ORDER if any(r["mode"] == m for r in data)]
COLS = ["wall_s", "rounds", "inner_calls", "prefill_tokens", "gen_tokens", "final_context"]


def agg(rows):
    n = len(rows)
    return dict({"correct": "%d/%d" % (sum(r["correct"] for r in rows), n)},
                **{k: sum(r.get(k, 0) for r in rows) / n for k in COLS})


def line(t, m, a):
    return "| %s | %s | %s | %.1f | %.1f | %.1f | %.0f | %.0f | %.0f |" % (
        t, m, a["correct"], a["wall_s"], a["rounds"], a["inner_calls"], a["prefill_tokens"], a["gen_tokens"],
        a["final_context"])


print("| test | mode | correct | wall s | rounds | tool calls | prefill tok | gen tok | final ctx |")
print("|---|---|---|---|---|---|---|---|---|")
for t in dict.fromkeys(r["test"] for r in data):
    for m in modes:
        rows = [r for r in data if r["test"] == t and r["mode"] == m]
        if rows:
            print(line(t, m, agg(rows)))
print()
print("| all tests | mode | correct | wall s | rounds | tool calls | prefill tok | gen tok | final ctx |")
print("|---|---|---|---|---|---|---|---|---|")
for m in modes:
    print(line("", m, agg([r for r in data if r["mode"] == m])))
print()
for m in modes:
    rows = [r for r in data if r["mode"] == m]
    per_pass = sum(r.get("wall_s", 0) for r in rows) / len(rows) * len({r["test"] for r in rows})
    print("- %s: %d runs, %.0f s per pass over the tests, %d snippet errors" % (
        m, len(rows), per_pass, sum(r.get("code_errors", 0) for r in rows)))
