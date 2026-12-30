"""A fake OpenAI-compatible backend for harness-web's tests and smoke test.

Serves what llama-server / Strata serve, so the UI's API-only mode has something to talk to:

    GET  /health                 {"status": "ok"}            (also {"loaded": true} with ?strata=1)
    GET  /v1/models              one model, id from FAKE_MODEL or "fake-model"
    GET  /slots                  ?busy=N marks N slots processing
    GET  /metrics                JSON totals (the Strata shape) or Prometheus text with ?prom=1
    GET  /props                  {"vision": ..., "n_ctx": ..., "version": ...}; vision from FAKE_VISION or POST /_control
    POST /_control               {"vision": bool, "model": str, "llama_props": bool} — for tests that flip behaviour
    POST /v1/chat/completions    streaming SSE or plain JSON, driven by the conversation:

      - the last user message containing "USE TOOL <name>" makes the model call that tool once,
        then answer with the tool result after the round trip (the server runs the tool loop);
      - "CUT SHORT" finishes with finish_reason "length" (the max-tokens message);
      - image parts in the message are acknowledged ("I see an image");
      - every reply streams reasoning_content first, then content, and ends with llama-style timings.

Run:  python3 fake_backend.py --port 8123 [--vision] [--strata]
"""

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

STATE = {"vision": False, "model": "fake-model", "strata": False, "requests": 0, "llama_props": False}
LOCK = threading.Lock()

REPLY = ("This is a fake backend reply. The question was: {q}\n\n"
         "- point one\n- point two\n\n```python\nprint('hello')\n```\n")
THINKING = "Let me think about this for a moment. "


def _chunks(messages, stream, tool_plan, cut_short=False):
    """Yield the SSE chunk dicts (or one plain dict) for a conversation."""
    last_user = ""
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            last_user = c if isinstance(c, str) else " ".join(
                p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
    has_image = any(isinstance(m, dict) and isinstance(m.get("content"), list)
                    and any(p.get("type") == "image_url" for p in m["content"] if isinstance(p, dict))
                    for m in messages)
    if tool_plan:
        name = tool_plan
        args = json.dumps({"query": "fake search", "url": "https://example.com/"})
        finish = "length" if cut_short else "tool_calls"
        if stream:
            yield {"choices": [{"delta": {"role": "assistant", "tool_calls": [
                {"index": 0, "id": "call_fake_1", "type": "function",
                 "function": {"name": name, "arguments": args}}]}, "finish_reason": finish}]}
            yield {"choices": [{"delta": {}, "finish_reason": None}]}
            yield b"[DONE]"
        else:
            yield {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_fake_1", "type": "function", "function": {"name": name, "arguments": args}}]},
                "finish_reason": finish}]}
        return
    text = REPLY.format(q=last_user[:120] or "(nothing)")
    if has_image:
        text = "I see an image. " + text
    finish = "length" if cut_short else "stop"
    if stream:
        for i in range(0, len(THINKING), 7):
            yield {"choices": [{"delta": {"reasoning_content": THINKING[i:i + 7]}}]}
        words = text.split(" ")
        for i in range(0, len(words), 3):
            yield {"choices": [{"delta": {"content": " ".join(words[i:i + 3]) + (" " if i + 3 < len(words) else "")}}]}
        yield {"choices": [{"delta": {}, "finish_reason": finish}], "timings": _timings(len(text))}
        yield b"[DONE]"
    else:
        yield {"choices": [{"message": {"role": "assistant", "content": text,
                                        "reasoning_content": THINKING}, "finish_reason": finish}],
               "timings": _timings(len(text)),
               "usage": {"prompt_tokens": 10, "completion_tokens": len(text.split())}}


def _timings(chars):
    n = max(1, chars // 4)
    return {"prompt_n": 10, "prompt_ms": 25.0, "predicted_n": n,
            "predicted_ms": n * 20.0, "predicted_per_second": 50.0,
            "draft_n": 0, "draft_n_accepted": 0}


def _tool_plan(messages, has_tools):
    """Which tool to call this round, or None to answer.

    - no tools offered (the server removed them on the last round): answer;
    - "LOOP TOOL" anywhere in a user message: keep calling web_search until the tools are gone
      (exercises the server's round limit);
    - "USE TOOL <name>" in the last user message: call it once;
    - a tool result already in the conversation: answer.
    """
    if not has_tools:
        return None
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str) and "LOOP TOOL" in c.upper():
                return "web_search"
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "tool":
            return None   # already ran a tool: answer now
        if isinstance(m, dict) and m.get("role") == "user":
            text = m.get("content") if isinstance(m.get("content"), str) else ""
            i = text.upper().find("USE TOOL ")
            if i >= 0:
                rest = text[i + 9:].split()
                if rest:
                    return rest[0]
            return None
    return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/health":
            if q.get("strata") or STATE["strata"]:
                return self._send(200, {"loaded": True})
            return self._send(200, {"status": "ok"})
        if u.path == "/v1/models":
            return self._send(200, {"object": "list", "data": [{"id": STATE["model"], "object": "model"}]})
        if u.path == "/slots":
            busy = int((q.get("busy") or ["0"])[0])
            return self._send(200, [{"is_processing": i < busy, "id": i} for i in range(4)])
        if u.path == "/metrics":
            if q.get("prom"):
                body = ("# HELP llama:predicted_n tokens predicted\n"
                        "# TYPE llama:predicted_n counter\n"
                        'llama:predicted_n{model="m"} 1200\n'
                        'llama:predicted_seconds{model="m"} 24\n'
                        'llama:prompt_n{model="m"} 300\n'
                        'llama:prompt_seconds{model="m"} 1.5\n').encode()
                return self._send(200, body, "text/plain")
            return self._send(200, {"totals": {"requests": 3, "output_tokens": 900, "decode_ms": 18000,
                                               "drafts_offered": 100, "drafts_accepted": 60},
                                    "engine": {"version": "fake-1.0"}, "requests": []})
        if u.path == "/props" and STATE["llama_props"]:   # the shape llama.cpp's llama-server sends
            return self._send(200, {"default_generation_settings": {"n_ctx": 4096},
                                    "modalities": {"vision": STATE["vision"], "video": False, "audio": False}})
        if u.path == "/props":
            return self._send(200, {"vision": STATE["vision"], "n_ctx": 4096, "version": "fake-1.0",
                                    "model_path": "/models/fake.gguf"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        if u.path == "/_control":
            with LOCK:
                if "vision" in body:
                    STATE["vision"] = bool(body["vision"])
                if "llama_props" in body:
                    STATE["llama_props"] = bool(body["llama_props"])
                if "model" in body:
                    STATE["model"] = str(body["model"])
            return self._send(200, {"ok": True, "state": STATE})
        if u.path == "/v1/chat/completions":
            messages = body.get("messages") or []
            with LOCK:
                STATE["requests"] += 1
            plan = _tool_plan(messages, bool(body.get("tools")))
            texts = [m.get("content") for m in messages
                     if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str)]
            cut_short = any("CUT SHORT" in t for t in texts)
            slow = any("SLOW" in t for t in texts)   # e2e: keep a reply open long enough to Stop
            stream = bool(body.get("stream"))
            if not stream:
                for out in _chunks(messages, False, plan, cut_short):
                    return self._send(200, out)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                for out in _chunks(messages, True, plan, cut_short):
                    if out == b"[DONE]":
                        self.wfile.write(b"data: [DONE]\n\n")
                    else:
                        self.wfile.write(b"data: " + json.dumps(out).encode() + b"\n\n")
                    self.wfile.flush()
                    time.sleep(0.25 if slow else 0.01)
            except (BrokenPipeError, ConnectionResetError):
                pass   # the client stopped the generation
            return
        return self._send(404, {"error": "not found"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8123)
    ap.add_argument("--host", default="127.0.0.1", help="bind address; 0.0.0.0 when run as a container")
    ap.add_argument("--vision", action="store_true")
    ap.add_argument("--strata", action="store_true")
    ap.add_argument("--model", default="fake-model")
    args = ap.parse_args()
    STATE["vision"] = args.vision
    STATE["strata"] = args.strata
    STATE["model"] = args.model
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("fake backend on http://%s:%d" % (args.host, srv.server_address[1]), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
