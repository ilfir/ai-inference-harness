"""A/B benchmark: the same agentic tasks with ordinary function calling and with code mode (execute_code).

    python3 docs/code-mode/bench.py http://192.168.1.49:8080 [--runs 2] [--modes baseline,codemode,hybrid]
                                    [--only test1,test2] [--label name] [--first-run 1]

Each run gets a fresh copy of a generated fixture folder. The tool loop mirrors harness-ui's _tool_loop (same
tools, system hints and run_tool dispatch) but is non-streaming, so llama-server's per-request timings can be
summed: prefill tokens actually processed (after prompt cache), prefill/decode time, tool time, model rounds.
Results go to docs/code-mode/results-<label>.json (transcripts to /tmp/cm-bench/transcripts); summarize all
result files with report.py. Modes: baseline (function calling), codemode (execute_code only), hybrid (both).
"""

import argparse
import datetime
import json
import random
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "harness-ui"))
sys.path.insert(0, str(REPO))
import codemode  # noqa: E402
import filetools  # noqa: E402
import server  # noqa: E402  (run_tool)
import webtools  # noqa: E402

BENCH = Path("/tmp/cm-bench")
FIXTURE = BENCH / "fixture"
MAX_ROUNDS = 16
SAMPLING = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0, "max_tokens": 8192,
            "chat_template_kwargs": {"enable_thinking": True}}

# ---------------------------------------------------------------- fixture (deterministic)
R = random.Random(42)
STATUSES = ["shipped", "pending", "cancelled", "refunded"]
ENDPOINTS = ["/api/login", "/api/orders", "/api/search", "/api/cart", "/api/profile", "/api/pay"]
REGIONS = ["North", "South", "East", "West"]


def build_fixture():
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    truth = {}
    (FIXTURE / "config").mkdir(parents=True)
    (FIXTURE / "config" / "app.env").write_text("APP_NAME=shopfront\nLOG_LEVEL=info\nPORT=8443\nWORKERS=6\n")
    truth["port"] = "8443"

    (FIXTURE / "orders").mkdir()
    shipped_total, by_status = 0, {s: 0 for s in STATUSES}
    for i in range(40):
        st = R.choice(STATUSES)
        items = [{"sku": "SKU-%03d" % R.randint(1, 300), "qty": R.randint(1, 5),
                  "unit_price": round(R.uniform(2, 250), 2)} for _ in range(R.randint(1, 4))]
        by_status[st] += 1
        if st == "shipped":
            shipped_total += sum(it["qty"] * it["unit_price"] for it in items)
        (FIXTURE / "orders" / ("ord-%03d.json" % (i + 1))).write_text(json.dumps(
            {"id": "ORD-%03d" % (i + 1), "status": st, "currency": "EUR", "customer": "C%04d" % R.randint(1, 999),
             "items": items}, indent=2))
    truth["shipped_total"] = round(shipped_total, 2)
    truth["by_status"] = by_status

    (FIXTURE / "logs").mkdir()
    fives = {e: 0 for e in ENDPOINTS}
    weights = [1, 3, 1, 1, 1, 2]
    for d in range(6):
        rows = []
        for n in range(320):
            ep = R.choices(ENDPOINTS, weights)[0]
            code = R.choices([200, 201, 304, 404, 500, 502, 503], [60, 8, 6, 6, 3, 2, 2])[0]
            if code >= 500:
                fives[ep] += 1
            rows.append("2026-12-%02dT%02d:%02d:%02dZ %s %s %d %dms req=%06x" % (
                d + 1, n // 14, n % 60, R.randint(0, 59), R.choice(["GET", "POST"]), ep, code, R.randint(3, 900),
                R.getrandbits(24)))
        (FIXTURE / "logs" / ("access-2026-12-%02d.log" % (d + 1))).write_text("\n".join(rows) + "\n")
    top = max(fives, key=fives.get)
    assert sorted(fives.values())[-1] != sorted(fives.values())[-2], "tie in 5xx counts"
    truth["top5xx"] = (top, fives[top])

    (FIXTURE / "data").mkdir()
    rows, north_march = ["date,region,sku,quantity,unit_price"], 0
    for _ in range(2500):
        day = datetime.date(2026, 1, 1) + datetime.timedelta(days=R.randint(0, 180))
        reg, q = R.choice(REGIONS), R.randint(1, 40)
        if reg == "North" and day.month == 3:
            north_march += q
        rows.append("%s,%s,SKU-%03d,%d,%.2f" % (day.isoformat(), reg, R.randint(1, 300), q, R.uniform(1, 99)))
    (FIXTURE / "data" / "sales.csv").write_text("\n".join(rows) + "\n")
    truth["north_march"] = north_march

    (FIXTURE / "src").mkdir()
    todo, total = {}, 0
    for i in range(25):
        k = R.choice([0, 0, 1, 1, 2, 3])
        if i == 17:
            k = 6
        name = "src/module_%02d.py" % i
        body = ["\"\"\"Module %d.\"\"\"" % i, ""]
        for j in range(12):
            body.append("def f%d_%d(x):" % (i, j))
            if j < k:
                body.append("    # TODO: handle edge case %d" % j)
            body.append("    return x * %d" % (j + 1))
            body.append("")
        (FIXTURE / name).write_text("\n".join(body))
        todo[name], total = k, total + k
    truth["todo"] = ("src/module_17.py", 6, total)

    (FIXTURE / "docs").mkdir()
    (FIXTURE / "docs" / "incident.md").write_text(
        "# Incident 2026-11-30: checkout failures\n\n## Timeline\n- 09:02 error rate on /api/pay rises to 38%\n"
        "- 09:10 on-call paged; database and cache look healthy\n- 09:41 payments gateway rejects TLS handshakes\n"
        "- 09:55 renewed certificate deployed, errors stop\n\n## Notes\nThe database failover alarm at 09:05 was a "
        "false positive caused by a dashboard bug and is unrelated. The gateway's TLS certificate had expired at "
        "09:00 because the renewal job had been disabled during the October migration.\n")
    return truth


# ---------------------------------------------------------------- tests
END = "\n\nEnd your reply with a single line of the form `ANSWER: %s`."


def num(text):
    m = re.findall(r"ANSWER:\s*\**\s*(.+)", text)
    return m[-1].strip().strip("*`").strip() if m else None


def g_port(text, t, d):
    a = num(text)
    return a is not None and a.strip() == t["port"], a


def g_shipped(text, t, d):
    a = num(text)
    try:
        v = float(re.sub(r"[^\d.\-]", "", a.replace(",", "")))
    except (AttributeError, ValueError):
        return False, a
    return abs(v - t["shipped_total"]) < 0.015, a


def g_5xx(text, t, d):
    a = num(text) or ""
    ep, n = t["top5xx"]
    return ep in a and re.search(r"\b%d\b" % n, a) is not None, a


def g_north(text, t, d):
    a = num(text) or ""
    return re.search(r"\b%d\b" % t["north_march"], a.replace(",", "")) is not None, a


def g_todo(text, t, d):
    a = num(text) or ""
    f, k, total = t["todo"]
    return "module_17" in a and re.search(r"\b%d\b" % total, a) is not None, a


def g_report(text, t, d):
    p = d / "report.md"
    if not p.exists():
        return False, "no report.md"
    got = {}
    for line in p.read_text().splitlines():
        cells = [c.strip().strip("*`") for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0].lower() in t["by_status"] and cells[1].isdigit():
            got[cells[0].lower()] = int(cells[1])
    return got == t["by_status"], json.dumps(got)


def g_incident(text, t, d):
    a = (num(text) or "").lower()
    return "certificate" in a and ("expir" in a or "renew" in a), a[:120]


def g_versions(text, t, d):
    a = num(text) or ""
    want = t.get("versions") or {}
    ok = bool(want) and all(re.search(r"%s\s*[=:]\s*v?%s\b" % (k, re.escape(v)), a, re.I) for k, v in want.items())
    return ok, a


PRODUCTS = ["python", "nodejs", "django", "postgresql"]

TESTS = [
    ("lookup", "What is the PORT value configured in config/app.env?" + END % "<port>", g_port),
    ("orders_total", "The orders/ folder has one JSON file per order. What is the total value (sum of quantity x "
     "unit_price over all items) of all orders with status \"shipped\", in EUR, rounded to 2 decimals?"
     + END % "<number>", g_shipped),
    ("logs_5xx", "The logs/ folder has access logs (one request per line: time, method, endpoint, status, latency). "
     "Across all the log files, which endpoint returned the most 5xx responses, and how many?"
     + END % "<endpoint> <count>", g_5xx),
    ("csv_north_march", "data/sales.csv lists sales (date, region, sku, quantity, unit_price). What is the total "
     "quantity sold in region North during March 2026? Use every row of the file." + END % "<integer>", g_north),
    ("todo_scan", "Look at the Python files in src/. Which file has the most TODO comments, and how many TODO "
     "comments are there in src/ in total?" + END % "<file path> <total>", g_todo),
    ("write_report", "Count the orders in orders/ by status and save the result as report.md: a Markdown table with "
     "the columns Status and Orders, one row per status, sorted by status name." + END % "done", g_report),
    ("incident_rca", "Read docs/incident.md. What was the root cause of the checkout failures? One sentence."
     + END % "<one sentence>", g_incident),
    ("web_versions", "Using fetch_url on https://endoflife.date/api/<product>.json, find the latest released version "
     "(the `latest` field of the newest cycle) of python, nodejs, django and postgresql."
     + END % "python=<v> nodejs=<v> django=<v> postgresql=<v>", g_versions),
]


def web_truth():
    out = {}
    for p in PRODUCTS:
        with urllib.request.urlopen("https://endoflife.date/api/%s.json" % p, timeout=15) as r:
            out[p] = json.load(r)[0]["latest"]
    return out


# ---------------------------------------------------------------- tool loop
def post(url, body):
    req = urllib.request.Request(url + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.load(r)


def run_task(url, prompt, folder, mode):
    tools = webtools.TOOLS + filetools.TOOLS
    hints = [webtools.SYSTEM_HINT.format(date=datetime.date.today().isoformat()),
             filetools.SYSTEM_HINT.format(folder=folder)]
    inner = None
    if mode in ("codemode", "hybrid"):
        inner = {t["function"]["name"] for t in tools}
        hints.append(codemode.system_hint(tools, hybrid=mode == "hybrid"))
        tools = tools + codemode.TOOLS if mode == "hybrid" else codemode.TOOLS
    msgs = [{"role": "system", "content": "\n\n".join(hints)}, {"role": "user", "content": prompt}]
    m = {"rounds": 0, "tool_calls": 0, "inner_calls": 0, "prompt_tokens": 0, "prefill_tokens": 0, "prefill_s": 0.0,
         "gen_tokens": 0, "decode_s": 0.0, "tool_s": 0.0, "code_errors": 0, "final_context": 0}
    t0, text = time.time(), ""
    body = dict(SAMPLING, messages=msgs, tools=tools)
    for rnd in range(MAX_ROUNDS + 1):
        r = post(url, body)
        m["rounds"] += 1
        u, tm = r.get("usage", {}), r.get("timings", {})
        m["prompt_tokens"] += u.get("prompt_tokens", 0)
        m["gen_tokens"] += u.get("completion_tokens", 0)
        m["prefill_tokens"] += tm.get("prompt_n", 0)
        m["prefill_s"] += tm.get("prompt_ms", 0) / 1000
        m["decode_s"] += tm.get("predicted_ms", 0) / 1000
        m["final_context"] = u.get("prompt_tokens", 0) + u.get("completion_tokens", 0)
        msg = r["choices"][0]["message"]
        text = msg.get("content") or ""
        calls = msg.get("tool_calls") or []
        if not calls or rnd == MAX_ROUNDS:
            break
        am = {"role": "assistant", "content": text, "tool_calls": calls}
        if msg.get("reasoning_content"):
            am["reasoning_content"] = msg["reasoning_content"]
        msgs.append(am)
        for c in calls:
            m["tool_calls"] += 1
            ts = time.time()
            result, parsed, _ = server.run_tool(c["function"]["name"], c["function"]["arguments"], folder, inner)
            m["tool_s"] += time.time() - ts
            if c["function"]["name"] == "execute_code":
                m["inner_calls"] += parsed.get("tool_calls", 0)
                m["code_errors"] += bool(parsed.get("error"))
            else:
                m["inner_calls"] += 1
            msgs.append({"role": "tool", "tool_call_id": c.get("id") or "call_%d" % rnd, "content": result})
        if rnd + 1 == MAX_ROUNDS:
            body.pop("tools", None)
            msgs.append({"role": "user", "content": "You have reached the limit for tool calls. Write the final "
                                                    "answer now with what you have."})
    m["wall_s"] = round(time.time() - t0, 1)
    for k in ("prefill_s", "decode_s", "tool_s"):
        m[k] = round(m[k], 1)
    msgs.append({"role": "assistant", "content": text})
    return text, m, msgs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--first-run", type=int, default=1)
    ap.add_argument("--modes", default="baseline,codemode")
    ap.add_argument("--only", default="")
    ap.add_argument("--label", default="run")
    a = ap.parse_args()
    url, modes, only = a.url.rstrip("/"), a.modes.split(","), set(filter(None, a.only.split(",")))
    truth = build_fixture()
    try:
        truth["versions"] = web_truth()
    except Exception as e:
        print("web truth unavailable:", e)
    print("truth:", json.dumps(truth))
    results = []
    out = HERE / ("results-%s.json" % a.label)
    tdir = BENCH / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    for name, prompt, grade in TESTS:
        if only and name not in only:
            continue
        for i in range(a.first_run, a.first_run + a.runs):
            for mode in modes:   # interleaved so drift hits all modes alike
                folder = BENCH / ("run-%s-%s-%d" % (name, mode, i))
                if folder.exists():
                    shutil.rmtree(folder)
                shutil.copytree(FIXTURE, folder)
                msgs = []
                try:
                    text, m, msgs = run_task(url, prompt, str(folder), mode)
                    ok, got = grade(text, truth, folder)
                except Exception as e:
                    text, m, ok, got = "", {}, False, "ERROR %s: %s" % (type(e).__name__, e)
                row = dict(test=name, mode=mode, run=i, correct=ok, got=got, **m)
                results.append(row)
                print(json.dumps(row), flush=True)
                json.dump({"truth": truth, "results": results}, open(out, "w"), indent=1)
                json.dump({"row": row, "messages": msgs}, open(tdir / ("%s-%s-%d.json" % (name, mode, i)), "w"),
                          indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
