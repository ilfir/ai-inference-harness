"""One generation prompt through harness-ui's /api/chat in each Code mode, exactly as the chat UI sends it.

    python3 docs/code-mode/html_bench.py http://127.0.0.1:8799 [runs=2] [label]

Thinking off with the UI's no-thinking sampling preset, web and skills on, no folder (the UI defaults). Saves each
reply's HTML to ~/Downloads/car-animation-test/car-<mode>-run<N>.html and the stats to docs/code-mode/results-html.json.
"""

import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path.home() / "Downloads" / "car-animation-test"
PROMPT = (HERE / "html_prompt.txt").read_text()
MODES = {"off": False, "code": True, "hybrid": "hybrid"}
MAX_TOKENS = 32768


def chat(base, code_mode):
    body = {"messages": [{"role": "user", "content": PROMPT}], "temperature": 0.7, "top_p": 0.8, "top_k": 20,
            "presence_penalty": 1.5, "max_tokens": MAX_TOKENS, "max_tool_rounds": 16,
            "chat_template_kwargs": {"enable_thinking": False}, "web": True, "skills": True,
            "code_mode": code_mode, "folder": ""}
    req = urllib.request.Request(base + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    t0, first = time.time(), None
    content, tools, rounds, finish = "", [], [], None
    with urllib.request.urlopen(req, timeout=3600) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                continue
            ch = json.loads(line[5:])
            if ch.get("error"):
                raise RuntimeError(ch["error"])
            if ch.get("tool_event"):
                if ch["tool_event"].get("status") == "done":
                    tools.append(ch["tool_event"])
                continue
            if ch.get("timings"):
                rounds.append(ch["timings"])
            for c in ch.get("choices") or []:
                d = c.get("delta") or {}
                if d.get("content"):
                    first = first or time.time()
                    content += d["content"]
                finish = c.get("finish_reason") or finish
    total = time.time() - t0
    gen = sum(t.get("predicted_n", 0) for t in rounds)
    dec_ms = sum(t.get("predicted_ms", 0) for t in rounds)
    return content, {
        "total_s": round(total, 1), "first_content_s": round(first - t0, 1) if first else None,
        "rounds": len(rounds), "tool_calls": len(tools), "tools": [t["name"] for t in tools],
        "gen_tokens": gen, "decode_tps": round(gen / dec_ms * 1000, 1) if dec_ms else None,
        "prompt_tokens_last": rounds[-1].get("prompt_n") if rounds else None,
        "prefill_s": round(sum(t.get("prompt_ms", 0) for t in rounds) / 1000, 1), "finish": finish,
        "_events": tools}


def check(html):
    """Static checks against the prompt's requirements."""
    low = html.lower()
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S | re.I)
    js_ok = None
    if scripts:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write("\n;\n".join(scripts))
        js_ok = subprocess.run(["node", "--check", f.name], capture_output=True).returncode == 0
    ext = re.findall(r"""(?:src|href)\s*=\s*["']https?://""", html, re.I) + re.findall(r"@import|url\(\s*['\"]?https?:", html, re.I)
    return {
        "doctype_first": html.lstrip().lower().startswith("<!doctype html>"),
        "complete": low.rstrip().endswith("</html>"),
        "js_syntax_ok": js_ok,
        "raf": "requestanimationframe" in low,
        "reduced_motion": "prefers-reduced-motion" in low,
        "pause_control": bool(re.search(r"<button[^>]*(aria-label|aria-pressed)", html, re.I)),
        "inline_svg": "<svg" in low,
        "no_external": not ext,
        "no_scrollbars": "overflow" in low and "hidden" in low,
    }


def main():
    base = sys.argv[1].rstrip("/")
    runs = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    label = sys.argv[3] if len(sys.argv) > 3 else ""
    out = OUT.with_name(OUT.name + ("-" + label if label else ""))
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for i in range(1, runs + 1):
        for mode, value in MODES.items():   # interleaved
            try:
                content, m = chat(base, value)
            except Exception as e:
                content, m = "", {"error": "%s: %s" % (type(e).__name__, e)}
            mm = re.search(r"<!DOCTYPE html>.*?(</html>|$)", content, re.S | re.I)
            html = mm.group(0) if mm else ""
            (out / ("car-%s-run%d.html" % (mode, i))).write_text(html)
            (out / ("car-%s-run%d.reply.md" % (mode, i))).write_text(content)
            events = m.pop("_events", [])
            (out / ("car-%s-run%d.tools.json" % (mode, i))).write_text(json.dumps(events, indent=1))
            row = dict(mode=mode, run=i, html_chars=len(html), extra_chars=len(content) - len(html), **m,
                       **(check(html) if html else {}))
            results.append(row)
            print(json.dumps(row), flush=True)
            json.dump(results, open(HERE / ("results-html%s.json" % ("-" + label if label else "")), "w"), indent=1)


if __name__ == "__main__":
    main()
