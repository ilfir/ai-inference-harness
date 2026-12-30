# harness-web — AI Harness as a Docker container

A self-contained web version of the AI Harness Mac app: the same Python-standard-library server and
plain-JS front end, packaged as a Docker container so it can run anywhere and be reached over the
network. It drives an inference backend (llama.cpp or Strata) that runs on **another machine** — a
Linux container cannot run the Metal backend itself.

Everything lives in this folder and builds with nothing from the parent repository. See
[VENDORED.md](VENDORED.md) for what was copied from `harness-ui/` and `harness/` and what changed, and
[PARITY.md](PARITY.md) for the feature checklist.

## Quick start

```bash
cd harness-web
cp .env.example .env          # then edit .env: at minimum set HARNESS_PASSWORD
docker compose up -d --build
# open http://localhost:8765  (or your HARNESS_PORT) and sign in
```

To stop (the data in the named volumes survives):

```bash
docker compose down
```

The server listens on `0.0.0.0:8765` inside the container. `HARNESS_PORT` chooses the published port
on the host. **Set a password** — the server refuses to start without one unless you explicitly set
`HARNESS_AUTH=off`, which is only sensible on an isolated network.

## The two connection modes

A container cannot run the backend, so it always reaches one over the network. Pick the mode in
**Settings → Connection** (or seed it with `HARNESS_MODE`):

### SSH mode — full control

The server runs `ops.py` on the inference host over SSH, exactly like the Mac app: start/stop/restart
profiles, preflight, per-profile settings, logs, the watchdog, and chat/benchmark proxied to the
backend. Set `HARNESS_SSH_HOST` (e.g. `user@192.168.1.49`), the harness home and the Strata home.

The host needs the `harness/`, `inference/` and `client/` folders. **Nothing syncs implicitly** — the
old Mac app rsynced before every status poll, which in a container could overwrite newer code on the
host. Instead, the Dashboard has an **Install or update harness on host** button. Its confirmation
states exactly what runs on the host (`mkdir -p`, a `git pull --ff-only` to check whether the host
already has this build's commit, and otherwise an `rsync -az --delete` of those three folders,
excluding `__pycache__`, `.DS_Store` and `*.local.env`). Press it when the host has no harness or when
you changed the code.

### API-only mode — chat and benchmark

The server talks directly to an OpenAI-compatible backend: a base URL and an optional key. Chat and
the benchmark work; status (health, model, slots, vision) is assembled from the backend's `/health`,
`/v1/models`, `/slots`, `/metrics` and `/props` where it serves them. The controls that need SSH
(start/stop, profile settings, logs, watchdog) are disabled with an explanation.

Use this when you only want to chat against a backend that is already running, or when you cannot
give the container SSH access. To reach a backend on the Docker host, use
`http://host.docker.internal:<port>` (the compose file adds that host).

## Configuration

Copy `.env.example` to `.env`. Every variable:

| Variable | Meaning |
|---|---|
| `HARNESS_PASSWORD` | Login password (or use `HARNESS_PASSWORD_FILE`). Required unless `HARNESS_AUTH=off`. |
| `HARNESS_PASSWORD_FILE` | A file holding the password. |
| `HARNESS_AUTH` | `off` runs without a login (not recommended on a network port). |
| `HARNESS_MODE` | `ssh` (default) or `api`. |
| `HARNESS_SSH_HOST` | SSH target, e.g. `user@192.168.1.49`. |
| `HARNESS_REMOTE_HOME` | Harness home on the host (default `~/ai-harness`). |
| `HARNESS_STRATA_HOME` | Strata trial directory on the host (default `~/ai-inference-strata`). |
| `HARNESS_API_URL` | API-only mode: the backend's base URL. |
| `HARNESS_API_KEY` | API-only mode: the backend's API key (stored mode 600, never sent to the page). |
| `HARNESS_WORKSPACE_ROOTS` | Colon-separated folders the in-page folder browser may offer (default `/workspace`). |
| `HARNESS_SKILLS_DIRS` | Extra skill folders (colon-separated), on top of the `/skills` mount. |
| `HARNESS_SKILLS_DIR` | Host folder mounted read-only at `/skills` (compose). |
| `HARNESS_SSH_KEY` | Host SSH private key mounted read-only (compose). |
| `HARNESS_PORT` | Published port on the host (default 8765). |
| `HARNESS_BROWSER` | Path to a browser for page rendering (default: the image's Chromium). |
| `HARNESS_CHROMIUM_NO_SANDBOX` | `1` (default) runs the page reader's Chromium with `--no-sandbox`; see below. |

**Which wins:** environment variables only *seed* a setting. Once you save a value in the UI it is
written to `/data/settings.json` and the saved value wins — changing the variable later does not
override what the UI saved. The password is the exception: it always comes from the environment and
is never stored by the UI.

## Mounts

| Mount | Mode | Purpose |
|---|---|---|
| `/data` | read-write | All state: settings, chats, chat images, Strata overrides, layout, `known_hosts`, the SSH key copy, skill-script HOME. A **named volume** by default; it survives recreating the container. |
| `/workspace` | read-write | The folders chats may read and write; the folder browser is limited to the workspace roots (default `/workspace`). |
| `/skills` | read-only | Skill folders (each with a `SKILL.md`). Nothing mounted = the Skills checkbox is disabled with an explanation. |
| SSH key | read-only | Your private key, mounted at `/run/secrets/id_key`; the entrypoint copies it to `/data/ssh/id_key` at mode 600. |

`/data` must be writable by the container's user (`harness`, uid 10001). A **named volume** inherits
that ownership automatically. If you **bind-mount** a host folder instead, fix its ownership once:

```bash
docker run --rm -v "$PWD/data:/data" alpine chown -R 10001:10001 /data
```

## SSH key setup (SSH mode)

1. Put the private key you use for the inference host in `secrets/` (e.g. `secrets/id_ed25519`) and
   point `HARNESS_SSH_KEY` at it, or uncomment the volume line in `docker-compose.yml`.
2. The key is mounted read-only and copied to `/data/ssh/id_key` at mode 600 when the container
   starts (ssh refuses a key the container user does not own or that is group/world readable).
3. `known_hosts` lives in `/data/ssh/known_hosts`. A **new** host key is accepted once
   (`StrictHostKeyChecking=accept-new`); a **changed** key is refused and the connection fails —
   Settings → Connection shows the host's fingerprint so you can check it before trusting a new one.
4. The server never accepts a private key through the web page; there is no route for key material.

## Reverse proxy and HTTPS

The app streams chat replies as Server-Sent Events. Behind a reverse proxy, **disable buffering** or
the stream will not arrive live:

```nginx
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_buffering off;          # essential for the chat stream
    proxy_cache off;
    proxy_read_timeout 3600s;     # a long generation must not be cut off
    proxy_set_header Host $http_host;   # keeps the port; $host drops it and login fails with "cross-origin request refused"
    # If the proxy terminates TLS, tell the app so it sets the Secure cookie flag:
    proxy_set_header X-Forwarded-Proto https;
}
```

The server sets `X-Accel-Buffering: no` on the stream and marks the session cookie `Secure` when it
sees `X-Forwarded-Proto: https`. On a plain-HTTP LAN there is no secure context, so the UI's
clipboard-copy falls back to `execCommand` (it does not require `navigator.clipboard`).

## Backup and upgrade

**Backup** — everything is under `/data` (a named volume by default):

```bash
docker run --rm -v harness-web_harness-data:/data -v "$PWD:/backup" alpine \
  tar czf /backup/harness-web-data.tgz -C /data .
```

**Upgrade** — rebuild and recreate; the volume carries your settings, chats and history:

```bash
docker compose pull        # if you use a registry image
docker compose up -d --build
```

The image carries `BUILD_COMMIT` (the source commit). The host's "already has this commit" check uses
it; note that check may run `git pull --ff-only` on the host to find out.

## Troubleshooting

- **`.local` hostnames do not resolve inside the container.** Docker's resolver does not see the
  host's mDNS. Use the host's IP address, or add it to `extra_hosts` in the compose file.
- **`all predefined address pools have been fully subnetted`** when `docker compose up` creates its
  network: the daemon's default address pools are exhausted (typically many leftover networks). Run
  `docker network prune -f` and retry. If those networks are still in use, enlarge
  `default-address-pools` in the Docker daemon config and restart Docker, or pin an explicit subnet
  for this project's network in `docker-compose.yml`.
- **Strata overrides are per app.** The Mac app and harness-web each keep their own
  `strata-overrides.json`; changing settings in one does not change the other.
- **Chromium sandbox.** The page reader runs Chromium with `--no-sandbox` by default
  (`HARNESS_CHROMIUM_NO_SANDBOX=1`). Debian's Chromium ships no setuid sandbox helper, and
  `no-new-privileges` (recommended below) blocks one anyway, so Chromium's own sandbox cannot run in
  this image. The trade-off: a malicious page is rendered by a Chromium process without its internal
  sandbox — but that process is already inside a container with `cap_drop: ALL`,
  `no-new-privileges`, a read-only root filesystem, and the page reader's proxy refuses
  private/loopback/link-local/Tailscale addresses (so a page cannot reach your LAN or the container
  metadata). Page rendering is opt-in (only for pages a plain download cannot read) and `fetch_url`
  — the primary tool — does not use Chromium at all. If your runtime provides a working Chromium
  sandbox, set `HARNESS_CHROMIUM_NO_SANDBOX=0`.
- **The host has no harness.** The Dashboard says so and offers the install button; pressing it runs
  the sync described above. Until then, SSH-mode controls report the missing harness.
- **Health check.** `GET /healthz` answers without a session (it is how the container health check
  and orchestrators probe liveness). `docker compose ps` shows the health status.

## Security notes

- Every route except the login page, its assets and `/healthz` needs a session — images included.
- The cross-origin check (Origin must match Host) is kept for all state-changing requests.
- Request bodies are capped (1 MB default, 8 MB for chat/history, 20 MB for an image upload).
- Stored secrets (API keys, the Tavily key, profile `API_KEY`) are never returned to the page and the
  files holding them are mode 600.
- `fetch_url` and the page reader refuse private, loopback, link-local and Tailscale addresses, on
  every redirect hop and connecting to the checked address (no DNS re-resolution gap). The SearXNG
  URL you configure is your own server and may be on your LAN.
- **Isolation gap, stated plainly:** skill scripts run as the same non-root user as the server. They
  get a minimal environment (no password, API keys or SSH details), but they can still read anything
  that user can read — the `/workspace` and `/skills` mounts and all of `/data`. Only install skills
  you trust. Skills that need macOS (AppleScript, `say`, LaunchAgents) or a visible browser with a
  saved profile (some sign-in flows) will not work in the container.

## Tests

```bash
# unit + API tests (stdlib only, no dependencies)
python3 -m unittest discover -s tests -p "test_*.py" -v

# browser end-to-end tests (development-only dependency)
pip install playwright && python3 -m playwright install chromium
python3 -m unittest discover -s tests/e2e -t . -v

# container smoke test (builds the image, runs it against the fake backend)
./tests/smoke.sh
```

The tests never touch your inference server: they use a fake OpenAI-compatible backend
(`tests/fake_backend.py`) and a fake `ssh` (`tests/fake_ssh`).
