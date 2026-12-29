# PARITY — harness-web (AI Harness web/Docker edition)

Status: **complete.** Every feature in the task brief is implemented and covered by a test, or is an
explicit replacement/skip listed at the bottom with its reason. Nothing outside `harness-web/` was
created or modified. Source commit: `7125752a788431753b3b91b0e0e1e370fc27d2c2` (see VENDORED.md).

Tests: **137** unit/API (`tests/test_*.py`), **12** browser e2e (`tests/e2e/`, Playwright — the
combined `discover -s tests` command reports 149 because it also picks up the e2e package), and the
**container smoke test** (`tests/smoke.sh`). All pass on linux/arm64; the image also builds for
linux/amd64.

Where the README and the code disagreed the code won: tool rounds default **16**, slider to **32**,
server cap **64** (not the README's 8).

## Feature checklist

| # | Feature | Source | Status | Tests |
|---|---|---|---|---|
| 1 | Header + banners: status dot, engine/profile/busy, host; "settings changed → restart"; watchdog-release banner + `/api/release` | `server.py` status/release routes, `app.js` `refreshStatus`/`showBanner` | done | `test_modes.test_status_and_profiles`, `test_modes.test_ssh_controls_refused_with_explanation` (release 409 in API mode), e2e `test_login_and_all_tabs` (dashboard renders). The release *action* needs a running Strata + watchdog on a real host — verified by the status/watchdog shape, not e2e (see gaps). |
| 2 | Dashboard: grouped profile picker (llama.cpp + Strata), Start/Restart/Stop/Preflight/Skip, preflight table, Backend/Performance/Memory/Watchdog cards, watchdog install/remove, **preflight-before-stop on Restart** | `index.html`, `app.js`, `server.py` `/api/restart`, `ops.py` | done | `test_modes.test_start_stop_restart`, `test_modes.test_restart_checks_preflight_before_stopping` (failed preflight leaves the running profile alone), `test_profiles_settings.test_settings_view_shape` (grouped profiles), e2e `test_login_and_all_tabs`. |
| 3 | Per-profile settings: every `ops.SETTINGS` + `strata.SETTINGS` field, help, defaults, "custom" badges, validation, masked secrets, Save/Reset | `ops.py`, `strata.py`, `app.js` `renderSettings` | done | `test_profiles_settings` (save/reset/validation/masking for **both** engines), e2e `SshModeProfileSettingsE2ETest.test_profile_settings_save_and_reset` (custom badge + reset). |
| 4 | Connection settings (SSH host, harness home, Strata home) — **replaced by two modes** | `server.py` `State`, `/api/config` | done (replaced) | `test_config` (mode switch, validation, env seeding, saved-wins, secret masking), `test_modes` (both modes end to end). |
| 5 | Web search settings: Tavily/SearXNG/DuckDuckGo order, Tavily key (write-only, removable), SearXNG URL+engines, browser-reader toggle, Save / Save-and-test | `webtools.py`, `server.py` `/api/search*` | done | `test_websearch` (order, fallback, key privacy), `test_config.SearchSettingsTest` (key never returned, removal, LAN SearXNG allowed, bad config refused). |
| 6 | Chat: streaming, collapsible thinking, working indicator, Markdown w/ copy+tables+images, live tool lines, stats line, Stop, max-tokens message, follow-scroll | `app.js`, `server.py` `_chat`/`_sse` | done | `test_tool_loop` (streaming, tool events, length cut-off, client disconnect), `test_modes.test_chat_works`, e2e `test_streamed_chat_with_tool_call`, `test_stop_button`. |
| 7 | Chat parameters: thinking effort (Medium hidden for Qwen 4) + presets, code mode (Hybrid/Code only/Off), web, skills, temperature/top-p/top-k/presence/max-tokens/max-rounds, system prompt | `app.js` `PRESETS`/`syncEffortOptions`, side panel | done | rounds: `test_tool_loop.test_round_limit_is_enforced`; code mode: `test_codemode_sandbox`, `test_tool_loop.CodeModeTest`; web/skills tools: `test_tool_loop`, `test_skills`; effort→sampling is front-end JS, exercised by e2e chat + the browser walkthrough (see gaps). |
| 8 | History: 20 chats, open/delete/new, reply keeps running in background, folder per chat, resizable panels with saved widths | `chats.py`, `server.py` `/api/chats*`, `/api/layout`, `app.js` | done | `test_chats_images` (store, pruning, folder, titles), `test_modes`/`test_config` (layout), e2e `test_history_after_reload`, `test_switch_chats_during_reply` (replying marker + Send waits). |
| 9 | Images: attach by button/paste/drop, browser shrink, vision-gated, GC of unused files | `images.py`, `server.py` `/api/images*`, `app.js` | done | `test_chats_images` (content-addressed store, GC, to_model, API + auth), e2e `test_image_attach`. |
| 10 | Tools: web_search, image_search, fetch_url, list_files, search_files, read_file, write_file, make_directory, load_skill, run_skill_script, execute_code — all limits + safety | `webtools.py`, `filetools.py`, `skills.py`, `codemode.py`, `server.py` `run_tool` | done | `test_address_blocking` (private/loopback/link-local/Tailscale refused, redirects, render), `test_workspace` (folder escapes, symlinks, deny list), `test_skills` (minimal env), `test_codemode_sandbox` (fetch/fs/child all blocked), `test_tool_loop`, `test_websearch`. |
| 11 | Benchmark tab + Logs tab with all options | `index.html`, `server.py` `_bench`, `ops.py` `op_logs`, `harness/bench.py` | done | `test_modes.test_bench_works` (API mode), `test_modes` (logs op via fake ssh, SSH-only gating in API mode), e2e `test_login_and_all_tabs` (both tabs render). |

## Replacements and skips (per the brief)

- **Voice — skipped entirely.** No dictation, spoken replies, Voice settings card, `voice.js`,
  `speech.js`, `Voice.swift`, or any `Voice.*` hook in `app.js`. Confirmed: no `Voice`/`speech`/`voice`
  references remain in `app.js` or `index.html`.
- **Mac-only — skipped.** No Swift window, menus, icon, `build-app.sh`, or `osascript`.
- **Two connection modes** replace "leave the host empty = this machine": **SSH** (full control) and
  **API-only** (base URL + optional key; chat/benchmark work; health/model/vision from `/health`,
  `/v1/models`, `/slots`, `/metrics`, `/props`; SSH-only controls disabled with an on-page
  explanation). `test_modes`, `test_config`.
- **In-page folder browser** replaces the native folder picker: limited to the configured workspace
  roots (default `/workspace`), enforced server-side through symlinks; `/data`, SSH keys and system
  paths are never selectable. `test_workspace`, e2e `test_folder_picker_navigation`.
- **`/skills` read-only mount + `HARNESS_SKILLS_DIRS`** replace the home-folder skill locations; with
  nothing mounted, Skills is disabled with an explanation. `test_skills`. Skills needing macOS or a
  visible browser are documented as non-working (README).
- **No implicit sync.** `ensure_synced()` is gone; nothing copies to the host unless the
  **Install or update harness on host** button is pressed, and its confirmation states exactly what
  runs. `test_modes.test_nothing_syncs_implicitly`, `test_install_button_syncs_explicitly`,
  `test_install_syncs_when_host_lacks_the_commit`, `test_missing_host_shows_install_hint`.
- **"this Mac" wording** → server/container throughout (`filetools.py`, `strata.py`, `webtools.py`,
  `pagereader.py`, `index.html`, `app.js`).

## Known gaps (explained, not silent)

- **Front-end JS has no unit-test framework** (the stack is deliberately plain JS, no build step).
  Browser behaviour is covered by the 12 Playwright e2e tests plus a manual browser walkthrough of
  every tab. Pure-JS logic that e2e does not assert on — the thinking-effort sampling presets,
  hiding Medium for Qwen 4, the settings-changed / watchdog-release banner *actions* — is verified by
  the walkthrough and by the server-side contracts those UIs call (`/api/status` `settings_changed`,
  `/api/release`, the chat body's `chat_template_kwargs`), not by a dedicated JS test.
- **Watchdog install/remove and the Strata release banner** need a real macOS host with the harness
  watchdog installed; the container tests cover their API contracts and API-mode gating, not the
  live `launchctl` flow (which only the SSH mode on a real host can do).
- **Benchmark/Logs against a live backend** are covered by the fake backend and fake ssh; the real
  inference server (192.168.1.49) was **not** contacted, per the brief.
