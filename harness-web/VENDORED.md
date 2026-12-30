# VENDORED — what harness-web is built from, and what changed

**Source commit:** `7125752a788431753b3b91b0e0e1e370fc27d2c2` (the `harness/` tree at that commit;
`BUILD_COMMIT` carries it so the host's "already has this commit" check works). At copy time the
working tree had uncommitted edits only to `client/goose/qwen_flash_next.json` and two untracked
`harness-ui/` files (`codemode_mcp.py`, `claude-codemode.sh`); **none of those are vendored** —
`client/` was taken from the committed HEAD, and the MCP code-mode helper is out of scope for the
web app.

harness-web is a self-contained Docker edition of `harness-ui/` (the Mac app's Python stdlib server +
plain-JS front end) plus the `harness/` package it drives. The build context is `harness-web/` alone:
nothing is imported, symlinked or `COPY`ed from outside it. The stack is unchanged — Python standard
library, no framework, no JS build step.

## Copied verbatim (byte-identical to the source)

| Path | Source |
|---|---|
| `app/harness/` | `harness/` — the whole package (`remote.py`, `bench.py`, `client.py`, `config.py`, `agent.py`, `backend.py`, `preflight.py`, `system.py`, `gguf.py`, `watchdog.py`, `launchd/`, `__main__.py`). `ops.py` runs on the host from a synced copy of this package. |
| `app/inference/` | `inference/` — `profiles/*.env`, `templates/`, `serve.sh`, `start.sh`, `build.sh`, `download.sh`, `LLAMA_CPP_COMMIT`. Synced to the host by the install button; the host runs its own copy. |
| `app/client/` | `client/` from the committed HEAD ( Goose/example client configs; synced to the host like the rest). |
| `app/strata-profiles/` | `harness-ui/strata-profiles/` — the three Strata profile `.env` files. |
| `app/codemode.py` | `harness-ui/codemode.py` — unchanged. Its `node --permission` sandbox needs a recent Node; the image pins Node 26 (see below). |
| `app/chats.py` | `harness-ui/chats.py` — unchanged (20-chat store). |
| `app/images.py` | `harness-ui/images.py` — unchanged (content-addressed chat images). |
| `app/static/markdown.js` | `harness-ui/static/markdown.js` — unchanged (the Markdown renderer). |

## Copied and adapted

Every change is listed. Where the README and the code disagreed, the code won (e.g. tool rounds:
default 16, slider to 32, server cap 64 — not the README's 8).

### `app/server.py` (from `harness-ui/server.py`)
The largest change. Kept: the routing shape, `run_op`/ops.py protocol, `_chat`/`_tool_loop` (tool
rounds, length cut-off, disconnect handling, round-limit warning), the bench proxy, chats/images/
layout/skills routes, the cross-origin guard, and the localhost→network bind change. Added or changed:
- **Auth** (`auth.py`): every route except `/login`, its page, the two icon files and `/healthz` needs a session; login,
  logout, rate limiting, `HttpOnly`/`SameSite=Strict`/`Secure`-over-HTTPS cookie. Refuses to start
  without a password unless `HARNESS_AUTH=off`.
- **Two connection modes** (`State.mode`): `ssh` (as the Mac app) and `api` (base URL + optional key;
  status assembled from `/health`, `/v1/models`, `/slots`, `/metrics`, `/props`; SSH-only controls
  return 409 with an explanation).
- **No implicit sync**: `ensure_synced()` is gone. Nothing copies code to the host unless the
  **`/api/install`** button is pressed (the only caller of `remote.sync`). `/api/status` reports
  `no_harness` so the UI can offer the install button.
- **Storage under `/data`** (`storage.py`): settings, chats, images, Strata overrides, layout,
  known_hosts and the SSH key copy all live in one directory; secret-bearing files are mode 600.
- **Folder browser** replaces the native picker: `/api/folder/roots|browse|check`, limited to the
  configured workspace roots and enforced server-side through symlinks (`workspace.py`).
- **Request body caps** (1 MB default, 8 MB chat/history, 20 MB image upload).
- **Streaming behind a proxy**: `X-Accel-Buffering: no` on the SSE response.
- **SSH hardening**: `UserKnownHostsFile` under `/data`, `StrictHostKeyChecking=accept-new` (accept a
  new host key once, refuse a changed one), `BatchMode`; a `/api/fingerprint` endpoint for the UI.
  The private key is never accepted through the web page.
- Binds `0.0.0.0:8765` (configurable), handles SIGTERM for a clean shutdown, logs to stdout.
- Wording: "this Mac" → server/container.

### `app/ops.py` (from `harness-ui/ops.py`) — 3 lines
Only the trailing `main()` is now guarded by `if __name__ == "__main__":` so the tests can import its
real `_validate`/`SETTINGS`. Over SSH it is still piped to `python3 -` and run as `__main__`, so host
behaviour is identical. Everything else (status, profiles, start/stop, preflight, settings, Strata,
logs, watchdog, api_key) is unchanged.

### `app/webtools.py` (from `harness-ui/webtools.py`)
- **`fetch_url` closes the DNS re-resolution gap**: the old code checked the first resolution and the
  post-redirect final URL but let `urlopen` re-resolve in between. `_public_get` now follows redirects
  by hand, checks every hop's host, and connects to the checked address itself
  (`pagereader.public_connect`), so a DNS answer that changes between check and connect cannot reach a
  private, loopback, link-local or Tailscale address.
- The search sources (Tavily/SearXNG/DuckDuckGo) and their fallback order are unchanged. The SearXNG
  URL is the user's own configured server, so it is **not** public-address checked (it may be on the
  LAN) — same as upstream.

### `app/pagereader.py` (from `harness-ui/pagereader.py`)
- Browser lookup: `HARNESS_BROWSER` override, then `chromium`/`chromium-browser`/`google-chrome` on
  `PATH`, then the macOS application folders (for local runs). The Mac app only looked in `/Applications`.
- `--disable-dev-shm-usage` (containers ship a small `/dev/shm`); macOS-only flags gated to darwin;
  `HARNESS_CHROMIUM_NO_SANDBOX=1` adds `--no-sandbox` (see README — Debian's Chromium has no usable
  sandbox helper under `no-new-privileges`).
- `public_connect` exposed for `webtools.fetch_url`. Wording: "this Mac" → container.
- The proxy that refuses private/loopback/link-local/Tailscale addresses is unchanged.

### `app/skills.py` (from `harness-ui/skills.py`)
- Discovery roots: `/skills` (the read-only container mount) + `HARNESS_SKILLS_DIRS`, replacing the
  three home-folder roots. With nothing mounted, Skills is disabled with an explanation.
- **Minimal script environment**: `run_skill_script` no longer passes `dict(os.environ, …)`; it passes
  only `PATH`, `HOME` (a writable dir under `/data`), `PYTHONIOENCODING`, `TMPDIR`, `LANG` — no
  password, API keys or SSH details. (Scripts still run as the server's user and can read the mounts
  and `/data`; that boundary is documented in the README.)

### `app/filetools.py`, `app/strata.py` (wording only)
- "the user's Mac" → "the server"; Strata overrides "kept on this Mac" → "kept by this server (under
  /data)", noting the Mac app and harness-web keep separate copies. No logic changed.

### `app/static/index.html`, `app.js`, `style.css` (from `harness-ui/static/`)
- **Voice removed entirely**: the Voice settings card, the mic button, `voice-status`, the
  `speech.js`/`voice.js` tags, and every `Voice.*` hook in `app.js` (`addButton`, `silence`,
  `holdSend`, `follow`, `feed`, `end`).
- **Mac-only removed**: the native folder panel bridge (`window.webkit…pickFolder`, `onFolderPicked`).
- **Added**: a login page and 401→`/login` handling; a Log out button; the connection-mode selector
  (SSH / API-only) with its fields; the in-page folder browser modal; the "Install or update harness
  on host" button with a confirmation that states exactly what runs on the host; API-mode gating of
  the SSH-only controls with an on-page explanation; the host-key fingerprint line.
- Clipboard copy keeps its `execCommand` fallback (navigator.clipboard is absent on plain-HTTP LAN).
- Wording: "this Mac" → server/container; "Install Google Chrome" → the container's Chromium.
- Kept: dark mode, the responsive layout, the resizable panels, streaming chat, thinking effort
  (Medium hidden for Qwen 4), code mode, the stats line, history, images.

## New files (not in the source)

- `app/auth.py` — password login, sessions, rate limiting, cookie flags.
- `app/workspace.py` — workspace roots, symlink-aware containment, the deny list (`/data`, SSH keys,
  system paths).
- `app/storage.py` — the `/data` layout and permissions.
- `app/static/login.html` — the sign-in page.
- `app/BUILD_COMMIT` — the source commit, for the host commit check.
- `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.env.example`, `.gitignore`, `entrypoint.sh`,
  `README.md`, `VENDORED.md`, `PARITY.md`, `BUILD-NOTES.md`.
- `tests/` — unit + API tests, the fake OpenAI-compatible backend, the fake `ssh`/`rsync`/keytools,
  the Playwright e2e suite, and `smoke.sh`.
- `secrets/README.md`, `skills/README.md` — placeholder docs for the optional mounts.

## Pinned versions in the image

- Base: `python:3.12-slim-trixie` (Debian 13), pinned by digest.
- Node **v26.15.1** (sha256-pinned per architecture). `codemode.py` relies on `node --permission`
  blocking files, child processes **and network**; network blocking arrived in Node 25, and the distro
  packages are older, so Node is installed from nodejs.org and verified at build time.
- `uv` **0.14.0** (runs skill scripts' declared dependencies).
- Chromium, openssh-client, rsync, tini, ca-certificates, curl, xz-utils and fonts from Debian.
