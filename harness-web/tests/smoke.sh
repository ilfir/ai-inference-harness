#!/usr/bin/env bash
# Container smoke test for harness-web.
#
#   ./tests/smoke.sh            # build, run, exercise, recreate, confirm data survived, clean up
#
# It builds the image, starts the app next to a fake OpenAI-compatible backend (a second container
# on a shared network), waits for healthy, then through the real HTTP interface: logs in, chats,
# and checks that a code-mode snippet and a Chromium page render run inside the container. It
# recreates the container and confirms the chat survived in the /data volume, then cleans up.
#
# Needs Docker (here: Colima) and nothing else on the host. The fake backend is tests/fake_backend.py.
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=harness-web:smoke
NET=harness-smoke-net
VOL=harness-smoke-data
FB_NAME=harness-smoke-fb
APP_NAME=harness-smoke
PUB_PORT=${HARNESS_SMOKE_PORT:-18765}
FB_PORT=8123
PASS=smoke-password
# Debian's Chromium ships no setuid sandbox helper and will not fall back to user namespaces, so
# the page reader runs Chromium with --no-sandbox (the container isolation below — cap_drop ALL,
# no-new-privileges, read-only rootfs, and the page reader's private-address-refusing proxy — is
# what contains rendered pages). Set HARNESS_SMOKE_NO_SANDBOX=0 only on a runtime that provides a
# working Chromium sandbox; see README "Chromium sandbox".
NO_SANDBOX=${HARNESS_SMOKE_NO_SANDBOX:-1}

cleanup() {
  docker rm -f "$APP_NAME" "$FB_NAME" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT

step() { printf '\n=== %s ===\n' "$1"; }
fail() { printf 'SMOKE FAILED: %s\n' "$1" >&2; exit 1; }

step "build"
DOCKER_BUILDKIT=0 docker build -t "$IMAGE" . >/tmp/harness-smoke-build.log 2>&1 \
  || { tail -30 /tmp/harness-smoke-build.log; fail "docker build"; }
printf 'built %s\n' "$IMAGE"

step "network, volume, fake backend"
docker network create "$NET" >/dev/null
docker volume create "$VOL" >/dev/null
docker run -d --name "$FB_NAME" --network "$NET" \
  --entrypoint python3 \
  -v "$PWD/tests/fake_backend.py:/fake_backend.py:ro" \
  "$IMAGE" /fake_backend.py --host 0.0.0.0 --port "$FB_PORT" --vision >/dev/null

start_app() {
  local args=()
  [ -n "$NO_SANDBOX" ] && args+=(-e HARNESS_CHROMIUM_NO_SANDBOX=1)
  docker run -d --name "$APP_NAME" --network "$NET" -p "${PUB_PORT}:8765" \
    -e HARNESS_PASSWORD="$PASS" -e HARNESS_MODE=api \
    -e HARNESS_API_URL="http://${FB_NAME}:${FB_PORT}" \
    -e HARNESS_WORKSPACE_ROOTS=/workspace \
    -v "${VOL}:/data" \
    --cap-drop ALL --security-opt no-new-privileges:true \
    --read-only --tmpfs /tmp --shm-size 256m \
    "${args[@]}" "$IMAGE" >/dev/null
}

step "start the app and wait for healthy"
start_app
for i in $(seq 1 60); do
  health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$APP_NAME" 2>/dev/null || echo missing)
  [ "$health" = healthy ] && break
  [ "$health" = missing ] && { docker logs "$APP_NAME"; fail "container missing"; }
  docker inspect -f '{{.State.Status}}' "$APP_NAME" 2>/dev/null | grep -q running || { docker logs "$APP_NAME"; fail "container not running"; }
  sleep 2
done
[ "$health" = healthy ] || { docker logs "$APP_NAME"; fail "not healthy within 120s (last: $health)"; }
printf 'healthy\n'

BASE="http://127.0.0.1:${PUB_PORT}"
JAR=$(mktemp)
step "log in"
HDR=$(mktemp)
code=$(curl -s -o /dev/null -D "$HDR" -w '%{http_code}' -c "$JAR" -X POST "$BASE/login" \
  -H 'Content-Type: application/json' -d "{\"password\":\"$PASS\"}")
[ "$code" = 200 ] || fail "login returned $code"
# The session cookie must be HttpOnly + SameSite=Strict (checked on the response header; the
# curl cookie jar does not record SameSite).
grep -qi 'HttpOnly' "$HDR" || fail "session cookie is not HttpOnly"
grep -qi 'SameSite=Strict' "$HDR" || fail "session cookie is not SameSite=Strict"
grep -qi 'aih_session=' "$HDR" || fail "no session cookie set"
rm -f "$HDR"
printf 'logged in\n'

step "unauthenticated routes are refused"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/chats")" = 401 ] || fail "api answered without a session"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/healthz")" = 200 ] || fail "healthz should be open"
printf 'refused / served correctly\n'

step "chat streams a reply from the fake backend"
reply=$(curl -s -b "$JAR" -N -X POST "$BASE/api/chat" -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"hello"}]}' --max-time 30)
printf '%s' "$reply" | grep -q 'fake backend reply' || { printf '%s\n' "$reply" | head -5; fail "no reply in the chat stream"; }
printf '%s' "$reply" | grep -q 'reasoning_content' || fail "no reasoning_content in the stream"
printf 'streamed\n'

step "a chat is saved and survives recreation"
curl -s -b "$JAR" -X POST "$BASE/api/chats/smoke-chat" -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"remember this"}],"folder":""}' >/dev/null
docker rm -f "$APP_NAME" >/dev/null
start_app
for i in $(seq 1 60); do
  [ "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$APP_NAME" 2>/dev/null)" = healthy ] && break
  sleep 2
done
rm -f "$JAR"
curl -s -o /dev/null -c "$JAR" -X POST "$BASE/login" -H 'Content-Type: application/json' -d "{\"password\":\"$PASS\"}"
survived=$(curl -s -b "$JAR" "$BASE/api/chats/smoke-chat")
printf '%s' "$survived" | grep -q 'remember this' || { printf '%s\n' "$survived"; fail "the chat did not survive recreation"; }
printf 'data survived\n'

step "code mode runs inside the container (node --permission sandbox)"
docker exec "$APP_NAME" python3 -c '
import sys; sys.path.insert(0, "/app")
import codemode
out = codemode.run(
    "console.log(\"sum\", 2+2); const r = await tools.ping({}); console.log(JSON.stringify(r));",
    lambda name, args: {"pong": True}, {"ping"})
assert out.get("output") and "sum 4" in out["output"], out
assert not out.get("error"), out
print("code-mode ok:", out["output"].replace(chr(10), " | "))
' || fail "code-mode snippet"

step "Chromium renders a page inside the container"
docker exec "$APP_NAME" python3 -c '
import sys; sys.path.insert(0, "/app")
import pagereader
exe = pagereader.browser()
assert exe, "no browser found in the container"
html = pagereader.render("data:text/html,<h1>smoke-ok</h1>")
assert "smoke-ok" in html, html[:200]
print("chromium ok:", exe)
' || fail "chromium render"

step "the page reader refuses a private address"
docker exec "$APP_NAME" python3 -c '
import sys; sys.path.insert(0, "/app")
import pagereader
# public_addresses returns [] for anything not on the public internet (no exception).
for host in ("127.0.0.1", "192.168.1.1", "10.0.0.1", "169.254.169.254", "100.64.0.1", "::1", "fd00::1"):
    assert not pagereader.public_addresses(host), host + " was allowed"
assert pagereader.public_addresses("1.1.1.1"), "1.1.1.1 should be public"
print("private addresses refused, public allowed")
' || fail "address blocking"

rm -f "$JAR"
printf '\nSMOKE PASSED\n'
