# Qwen4-35B-A3B: discovery notes

Status: discovery, research and decisions done (2026-12-08); nothing implemented yet. Branch:
`feature/qwen4-upgrade`. Decisions are in section 6; the step-by-step handoff is section 7.

Goal: add Qwen4-35B-A3B (id `qwen4-35b-a3b`, display name "Qwen 4 35B A3B") as an extra, selectable model.
The default model, the existing profiles and the way clients call the API today must not change.

## 1. How models work in this repo

- **A model is a profile.** Each profile is a shell `KEY=VALUE` file in `inference/profiles/<name>.env`. It names
  the Hugging Face repo and GGUF file, the served name (`ALIAS`), context (`CTX`), port, GPU budget and thinking
  defaults. `inference/serve.sh`, `inference/download.sh`, `harness/config.py` and harness-ui all read the same
  file. Per-machine overrides go in `<name>.local.env` (git-ignored, mode 600, written by harness-ui; secrets such
  as `API_KEY` live there).
- **One model at a time.** One `llama-server` process serves one profile on its port (8080 for every profile).
  "Selecting a model" means starting a profile: `python3 -m harness serve <profile>` / `restart <profile>`,
  `inference/start.sh <profile>`, or the profile dropdown in harness-ui (Dashboard → Start/Restart).
- **Listing.** `config.list_profiles()` globs the folder. It feeds `python3 -m harness profiles` and harness-ui's
  `GET /api/profiles`. A new `.env` file appears there automatically.
- **Default.** `DEFAULT_PROFILE = "default"` in `harness/config.py` (also the fallback in `serve.sh`,
  `download.sh`, `start.sh`). A new profile does not touch it.
- **Unknown profile.** `config.load_profile()` fails with `unknown profile 'x' (have: …)`; `serve.sh` and
  `download.sh` exit with `no such profile: x`. That is the existing error path to reuse.
- **Second engine: Strata.** `harness-ui/strata-profiles/*.env`, started through the sibling
  ai-inference-strata project. It is tied to Qwen3.8-Flash-Next (its pack and `strata.py` name the model), so the
  new model can only run on llama.cpp. Only one engine holds the GPU at a time; starting a profile of the other
  engine stops the running one.
- **Tests.** The repo has none. Checks (a)–(d) from the task need a new `tests/` folder (stdlib `unittest`, no new
  dependency).

## 2. Calling the backend without a model name

How each existing client picks (or skips) the `model` field:

| Client | Sends `model`? | Source |
|---|---|---|
| harness-ui chat proxy (`POST /api/chat` → `/v1/chat/completions`) | No | `harness-ui/server.py` `_chat` / `_upstream` |
| harness-ui benchmark | Yes: first id from `GET /v1/models` | `harness/bench.py` (`model=None`) |
| iOS app | No; shows the first id of `GET /v1/models` | `harness-ios/Sources/ChatEngine.swift`, `API.swift` |
| `harness chat` / `harness bench` (CLI) | Yes: the profile's `ALIAS` | `harness/__main__.py` |
| `client/examples/curl.sh`, `openai_sdk.py` | Yes: `$MODEL`, default `qwen3.8-flash-next` | `client/examples/` |
| Goose provider | Yes: `qwen3.8-flash-next` | `client/goose/qwen_flash_next.json` |
| Other clients (n8n, opencode, …) | Whatever they are configured with | — |

What that means:

- A single-model `llama-server` (the mode `serve.sh` uses; no router, no `--models-dir`) serves whatever it
  loaded and does not route on the request's `model` field. So `http://192.168.1.49:8080/v1` keeps working with no
  `model`, and with the old name, whichever profile runs. This is expected llama.cpp behaviour but has **not been
  checked at the pinned commit** (`inference/LLAMA_CPP_COMMIT`, no local checkout here).
- The flip side: a client that asks for `qwen3.8-flash-next` while the Qwen4 profile runs will quietly get Qwen4.
  The task's rule "unknown model id fails, no silent fallback" cannot be enforced in single-model mode without
  new code (a router, or a check in a proxy).
- `GET /v1/models` reports the running profile's `ALIAS`, so giving the new profile its own alias
  (`qwen4-35b-a3b`) is how clients and the iOS app can tell which model is live.
- **Memory decides the port question.** The Flash-Next profiles need ~50–57 GB and Strata ~36–59 GB on the 64 GB
  Studio, so Qwen4 cannot run next to them. Keeping `PORT=8080` keeps the base URL the same for every client;
  switching models is then a restart. A separate port only helps if both never need to run at once.
- Per the README, the Studio currently serves **Strata** on 8080, not llama.cpp. Starting the Qwen4 profile
  stops Strata, and its `/settings` server-wide thinking defaults (`low`, 4096-token cap) stop applying until
  Strata is started again.
- Live check: from this Mac on 2026-12-08, `192.168.1.49:8080` reset the connection and did not answer ping, so
  nothing above was confirmed against the running server.

Recommended for the implementation: same port (8080), distinct `ALIAS`, `FALLBACK_PROFILE=""` (the watchdog must
not swap in another model after an OOM). A real per-request model switch (llama.cpp router mode or a proxy such as
llama-swap) is a larger change and out of scope for "minimal diff".

## 3. Parameters supported today

### Server side, llama.cpp profile (editable in harness-ui Settings; `harness-ui/ops.py` `SETTINGS`)

| Key | Values | Effect in `serve.sh` | Model-specific? |
|---|---|---|---|
| `CTX` | 8192 / 16384 / 32768 / 65536 / 131072 / 262144 (524288 / 1048576 planned, section 4 item 6) | `-c` | No |
| `PARALLEL` | 1–4 | `--parallel`, with `-kvu` unified KV | No |
| `MTP_ENABLED`, `DRAFT_N_MAX` | on/off, 1–4 | `-md … --spec-type draft-mtp` | Yes: needs an MTP head GGUF; leave off unless one exists for Qwen4 |
| `REASONING_EFFORT` | xhigh / medium / low / off | `off` → `enable_thinking:false`; `low`/`medium` → `reasoning_effort` kwarg; `xhigh` adds nothing | **Yes**: `reasoning_effort` is a Qwen3.8 chat-template variable |
| `REASONING_BUDGET` | -1–65536 | `--reasoning-budget` | llama.cpp flag; works if llama.cpp parses the model's thinking |
| `CACHE_TYPE` | f16 / q8_0 / q4_0 | `-ctk/-ctv` | No |
| `CACHE_RAM_MB` | 0–16384 | `--cache-ram` | No |
| `PORT`, `HOST`, `THREADS` | | `--port`, `--host`, `-t/-tb` | No |
| `API_KEY` | secret | `--api-key` | No |
| `GPU_BUDGET_GB` | 1–128 | preflight only | Must be measured for Qwen4 |
| `EXTRA_ARGS` | free text | appended verbatim | Place for server-side sampler defaults (`--temp`, `--top-k`, …) |

Profile-only keys (not in the UI): `MODEL_REPO/INCLUDE/FILE`, `MODELS_DIR`, `ALIAS`, `MTP_REPO/FILE`,
`MMPROJ_REPO/FILE`, `IMAGE_MIN_TOKENS`, `FALLBACK_PROFILE`, `DESCRIPTION`.

Flags `serve.sh` applies to **every** profile and that were tuned for Flash-Next (`qwen4exp`): `-ngl 99 -fit off`,
`-kvu`, `-fa on`, `-lm mmap -lzm on`, `--slot-save-path`, `--jinja --metrics`. `baseline-27b` (a different
architecture) runs with them too, but each needs a check with Qwen4.

### Server side, Strata (`harness-ui/strata.py` and `POST /settings`)

Engine knobs (CTX, PARALLEL, MTP, SPEC, SUFFIX_DRAFT, STREAM, KV_TYPE, CONV_CACHE_MIB, BATCH_MTP, PORT, HOST,
STRATA_API_KEY, EXTRA_ARGS) plus runtime defaults via `/settings`: `reasoning_effort` (none/low/medium/high) and
`reasoning_budget_tokens`. All Flash-Next only; nothing to change for Qwen4.

### Per request (what the clients send)

| Parameter | harness-ui | iOS | CLI (`harness/client.py`) | Examples |
|---|---|---|---|---|
| `temperature`, `top_p`, `top_k` | ✅ sliders | ✅ | ✅ presets | ✅ |
| `min_p` | – | – | ✅ (0) | ✅ |
| `presence_penalty` | ✅ | – | ✅ (non-thinking) | ✅ |
| `max_tokens` | ✅ (64–8192) | – | bench only | – |
| `chat_template_kwargs.enable_thinking` | ✅ | ✅ | ✅ | ✅ |
| `chat_template_kwargs.reasoning_effort` | ✅ low/medium/xhigh | ✅ | – | – |
| `tools` / tool calls | ✅ web, files, skills | ✅ web | – | ✅ curl |
| `stream` | ✅ | ✅ | ✅ | ✅ |
| images (`image_url`) | – | – | – | README curl, `vision` profile only |
| harness-ui only (stripped before upstream) | `web`, `skills`, `folder`, `max_tool_rounds` | | | |

Defaults wired into code, not config (all from the Qwen3.8 model card):

- `harness/client.py`: thinking `temp 1.0, top_p 0.95, top_k 20, min_p 0`; non-thinking `temp 0.7, top_p 0.8,
  top_k 20, presence_penalty 1.5`.
- `harness-ui/static/app.js` `PRESETS`: the same, plus `max_tokens` 8192 / 2048.
- `harness-ios/Sources/Models.swift` `Config`: `temp 1.0, top_p 0.95, top_k 20`, effort `xhigh`.

So per-model sampling is not configurable today. Options for Qwen4: (1) keep the same client defaults and add a
TODO to check them against the Qwen4 model card (no code change); (2) set server defaults in the profile's
`EXTRA_ARGS`, which only helps clients that send nothing, because request values win; (3) add per-profile
sampler keys and have the UI read them (code change; conflicts with "minimal diff"). Resolved: the Qwen4 card
recommends exactly these values, so option (1) needs no change (section 5.4).

### Thinking output

All clients read `reasoning_content` / `delta.reasoning_content`, which llama.cpp produces from the chat template
(`--jinja`). No client parses `<think>` tags. So Qwen4 goes through the same path only if llama.cpp recognises its
reasoning format. It does from b12969, not at the current pin (section 5.2).

## 4. Planned change (smallest set)

Values below come from section 5.

1. **Move the llama.cpp pin** (`inference/LLAMA_CPP_COMMIT`) to **`1579b02545274244eb159d204218d8dfab37baf0`**
   (release v1.1.1, 2026-12-04; 8 commits after b12969 `74e7f446`, the Qwen4 merge, adding only UI/rpc/vulkan/
   hexagon fixes). Build it first without touching the pin file: `python3 -m harness build --commit 1579b025…`.
   Re-check the Flash-Next profiles after the rebuild (section 5.3).
2. New `inference/profiles/qwen4-35b-a3b.env`:
   ```sh
   DESCRIPTION="Qwen 4 35B A3B Q4_K_M + MTP, 512k ctx"
   MODELS_DIR="$HOME/models/qwen4-35b-a3b"
   MODEL_REPO="ggml-org/Qwen4-35B-A3B-GGUF"
   MODEL_INCLUDE="Qwen4-35B-A3B-Q4_K_M-*"
   MODEL_FILE="Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
   MTP_REPO="ggml-org/Qwen4-35B-A3B-GGUF"
   MTP_FILE="mtp-Qwen4-35B-A3B-Q8_0.gguf"
   MMPROJ_REPO=""   # mmproj-Qwen4-35B-A3B-Q8_0.gguf (0.6 GB) for image input; text only like `default`
   MMPROJ_FILE=""
   DRAFT_N_MAX=1
   ALIAS="qwen4-35b-a3b"
   CTX=524288       # 512K (decision 6.6; 1M later if needed); clients use 128k-256k of it (section 5.6)
   PARALLEL=2
   PORT=8080
   CACHE_TYPE=q8_0  # K and V; best quality/space balance for Qwen4 on Metal (section 5.8)
   CACHE_RAM_MB=2048
   GPU_BUDGET_GB=36 # preflight only (section 5.6); estimate at 512K, measure and correct
   FALLBACK_PROFILE=""
   EXTRA_ARGS=""
   CHAT_TEMPLATE_FILE="$HERE/templates/qwen4-35b-a3b.jinja"   # maps effort "medium" to "low" (item 3)
   # TODO: sampling/thinking were checked against the model card on 2026-12-08 (section 5.4); recheck on updates.
   # REASONING_EFFORT: Qwen4 levels are xhigh | high | low | off; "medium" acts as "low" through the template.
   ```
3. **Medium → Low for every client** (decision 6.3). llama-server rejects levels the chat template raises on, and
   nothing between the client and llama-server can be relied on to rewrite them (iOS and outside clients call the
   backend directly). So the fix goes into the template:
   - New `inference/templates/qwen4-35b-a3b.jinja`: a copy of the template **embedded in the GGUF** (the
     2026-12-07 version on Hugging Face, which differs from llama.cpp's `models/templates/Qwen4-35B-A3B.jinja` in
     how assistant history is rendered), with one change before the level check:
     ```jinja
     {%- set reasoning_effort = reasoning_effort | default(none) -%}
     {%- if reasoning_effort == 'medium' -%}{%- set reasoning_effort = 'low' -%}{%- endif -%}
     ```
     Extract the embedded template on the host with `harness/gguf.py` (`read_header(shard1)[0]["tokenizer.chat_template"]`).
   - `serve.sh`: one line, `[ -n "${CHAT_TEMPLATE_FILE:-}" ] && ARGS+=(--chat-template-file "$CHAT_TEMPLATE_FILE")`.
     (Config-only alternative: put the flag in `EXTRA_ARGS`, but a UI edit of Extra arguments would drop it.)
   - This also makes `REASONING_EFFORT=medium` in the profile safe, and covers the top-level OpenAI
     `reasoning_effort` field, since llama-server hands both to the template.
   - Verify after start: `GET /props` → `chat_template_caps.reasoning_effort_rejected` must not list `medium`, and
     a request with `chat_template_kwargs: {"reasoning_effort": "medium"}` returns 200 and thinks about as briefly
     as one with `"low"`.
4. `README.md`: rows in the Profiles table and the "Connect" model table; one line on selecting it; a note that
   Qwen4's levels are xhigh/high/low/off and "medium" acts as "low"; a note that whatever model name a client
   sends, it gets the running profile's model. `inference/README.md`: row in its Profiles table, new pin.
5. Optional: `client/goose/` entry for the new alias (its `context_limit` must match `CTX`).
6. **harness-ui context list to 512K and 1M** (decision 6.6). Today a `CTX` outside the list renders as a blank select and
   every Settings save for that profile fails. Two small edits (drafted and checked on 2026-12-08 against a test
   profile with `CTX=1048576` (the same code path as 524288): the value shows, an unchanged save writes nothing, `CTX=262144` saves as an
   override, the five existing profiles are unchanged):
   - `harness-ui/ops.py`, `SETTINGS["CTX"]`: list becomes
     `[8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576]`.
   - `harness-ui/static/app.js`, `renderSettings`, after the `for (const o of s.choices)` line:
     ```js
     // A value set in the profile file but missing from the list: show it rather than a blank select.
     if (!s.choices.map(String).includes(String(s.value))) input.add(new Option(String(s.value) + " (from profile file)", s.value));
     ```
     Saving such a value is then refused with a clear "Context size must be one of …" instead of `int("")`.
   - `harness-ui/README.md`: "Context size | 8k to 1M tokens (llama.cpp profiles; Strata 8k to 256k)".
   - Leave Strata's list (`strata.py`) as is: its pack is Flash-Next at 128k.
   - Note: `ops.py` calls `main()` at import, so a test must exec its source without that last line.
7. New `tests/test_profiles.py` (stdlib): new profile listed; `load_profile("qwen4-35b-a3b")` gives its alias and
   files; every existing profile loads with its current alias/model; `DEFAULT_PROFILE == "default"`; unknown name
   raises.

## 5. Research results (2026-12-08)

Sources: the Hugging Face API and model cards (read through Chrome; huggingface.co is blocked for scripted
fetches on this network), and the llama.cpp repository on GitHub.

### 5.1 Model and files: resolved

- Official repo `Qwen/Qwen4-35B-A3B`, Apache 2.0, released December 2026. 35B total / 3B active MoE (256 experts,
  8 routed + 1 shared), **plus a 20B n-gram embedding table and a 2B MTP layer**, 40 layers, hybrid Gated DeltaNet
  + Qwen Sparse Attention, 1,048,576-token native context, vision encoder (image and video input). The card says
  it is built on the same "Qwen4 architecture" as Qwen3.8-Flash-Next.
- GGUF: `ggml-org/Qwen4-35B-A3B-GGUF` exists (created 2026-12-04, updated 2026-12-07), GGUF architecture
  **`qwen4exp`** (the same as Flash-Next), context_length 1048576. Files:

  | File | Size |
  |---|---|
  | `Qwen4-35B-A3B-Q4_K_M-0000{1,2,3}-of-00003.gguf` | 0.01 + 27.99 + 4.90 GB = 32.9 GB |
  | `Qwen4-35B-A3B-Q8_0-…` (3 shards) | 0.01 + 42.62 + 6.37 GB = 49.0 GB |
  | `Qwen4-35B-A3B-Q2_K-…` (3 shards) | 0.01 + 23.46 + 4.39 GB = 27.9 GB |
  | `mtp-Qwen4-35B-A3B-{Q8_0,Q4_0,BF16}.gguf` | 2.01 / 1.09 / 3.76 GB |
  | `mmproj-Qwen4-35B-A3B-Q8_0.gguf` | 0.61 GB |

  (`Q4_K-…` files are byte-identical to `Q4_K_M-…`.) Shard 1 is metadata only. The n-gram table is kept at IQ4_NL
  in every quant (~11.5 GB), and small non-expert tensors at Q8_0.
- Qwen's card notes the MTP module was updated on 2026-12-07. The ggml-org repo was also updated that day; whether
  its MTP sidecars include that update is not stated.

### 5.2 llama.cpp support: resolved, needs a pin move

- Qwen4 support is PR #33626 ("model: qwen4"), merged 2026-12-03 as `74e7f446`, released as **b12969**. It maps
  `Qwen4MoeFor*` to the existing `qwen4exp` architecture, adds the 40-layer `35B_A3B` type, a `qwen4` tokenizer
  pre-type, and the compact `<think>…</think>` reasoning parser.
- The current pin `12e9084d` (2026-11-07) is **773 commits behind** b12969. It cannot load this model, and it would
  leak Qwen4's thinking into `content`. Moving the pin is unavoidable, and it is the one dependency upgrade the
  task's constraints need you to approve.
- Every flag `serve.sh` uses (`-fit`, `-kvu`, `-lm`, `-lzm`, `--cache-ram`, `--reasoning-budget`,
  `--chat-template-kwargs`, `--mmproj`, `--image-min-tokens`, `--spec-type`, `--spec-draft-n-max`, `-ngld`) exists
  at the pin, at b12969 and at master (2026-12-08).

### 5.3 Flags and preflight with this model: mostly resolved, one real issue

- Because the architecture is `qwen4exp`, the Flash-Next flags are the right ones: `-fit off` (auto-fit mis-sizes
  `qwen4exp`), `-kvu`, `-lm mmap`, and `-lzm on` ("read the rows of such tensors [per-layer embeddings] from disk
  on demand"; the ggml-org card says the table is lazy-loaded and not resident).
- **Preflight will fail on the ggml-org files.** The table (`per_layer_token_embd.weight`, 128 × 160,003,584) is
  tensor 4 of 882 and sits in shard 2 with 117 other tensors (the expert weights). `harness/preflight.py` fails
  any shard that mixes the table with other tensors ("it would be wired and OOM"), a rule written for the
  Flash-Next build, where the table has its own shard. Whether this still matters with per-tensor lazy mode at
  b12969 needs one live start while watching wired memory. Options: (a) start with `--force` and measure; if wired
  memory stays ~25 GB, relax the check to a warning when lazy mode is on (small code change); (b) re-split the
  GGUF so the table has its own shard.
- After the pin move, re-run `harness bench` on `default` and compare with the README numbers (decode speed, MTP
  acceptance, wired memory), so the Flash-Next profiles are known to behave as before.

### 5.4 Chat template, thinking and sampling: resolved

- Thinking is on by default with `reasoning_effort="high"`. Levels: **`xhigh`, `high`, `low`, `off`**.
  `enable_thinking=false` equals `off`. A new kwarg `preserve_thinking` (default true) keeps earlier reasoning in
  the history.
- The template **raises an error for any other level**. At b12969 llama-server answers that with HTTP 400
  (`reasoning_effort_rejected`). It also raises on `enable_thinking=true` + `reasoning_effort=off` and the
  reverse. Effects on today's setup:
  - harness-ui and iOS: their "Medium" choice sends `reasoning_effort: "medium"` → 400 on Qwen4. Off / Low /
    High (`xhigh`) work. They never send `high`, the Qwen4 default.
  - `REASONING_EFFORT=medium` in the profile (UI setting) would make **every** request fail. `xhigh` (default) and
    `low`/`off` are fine.
  - The CLI (`enable_thinking` only), the examples and Goose (no effort) are unaffected.
  - Fix options: hide/map "medium" for this profile (code change) or document it in the profile and README
    (config only). Recommend documenting now and treating a UI change as a follow-up.
- Reasoning arrives as `<think>…</think>` with no newlines. The b12969 parser handles it and fills
  `reasoning_content`, so every client works unchanged.
- The template puts its own system line ("Reasoning effort is set to X.") before the caller's system message.
  No client change is needed.
- Recommended sampling (model card) is **identical to the Qwen3.8 values already hard-coded** in
  `harness/client.py`, `app.js` `PRESETS` and the iOS app: thinking `temp 1.0, top_p 0.95, top_k 20, min_p 0,
  presence_penalty 0`; non-thinking `temp 0.7, top_p 0.8, top_k 20, min_p 0, presence_penalty 1.5`;
  `repetition_penalty 1.0` for both. No per-model sampler config is needed.
- The card suggests up to 262,144 reasoning tokens and 131,072 answer tokens for agentic work. The UI's `max_tokens`
  slider tops out at 8192, as it does for Flash-Next today.

### 5.5 Video input: resolved (not for this harness)

- The template accepts `image(_url)`, `video(_url)` and `audio(_url)` parts. llama-server at b12969 accepts
  `input_video` (via ffmpeg, `--video-fps`), but there is no Qwen4-specific video template in `mtmd.h`, so video
  with this model is unverified. None of the harness clients send media; images work through the API when the
  mmproj is loaded. Treat video as out of scope and do not claim it in the docs.

### 5.6 Memory: estimated, needs measurement

- Q4_K_M: 32.9 GB on disk − 11.5 GB lazy n-gram table ≈ **21.4 GB resident weights**, + 2.0 GB MTP (Q8_0)
  (+ 0.6 GB if the mmproj is loaded).
- KV cache is small: only 10 of 40 layers keep KV, with 2 KV heads × 256 dims, plus an indexer cache in those 10
  layers (raw + pooled 128-dim key per token, stored at the same type as K) → ~13.6 KB per token at q8_0. The MTP
  draft context keeps its own cache for the MTP layer at the draft type (default f16, ~2.6 KB per token). So about
  **16 KB per token** with `CACHE_TYPE=q8_0` (details and other types in section 5.8). DeltaNet state is fixed
  (~65 MB per slot). With `-kvu`, `CTX` is shared by all slots, so `PARALLEL` does not multiply it.

  | `CTX` | KV cache (q8_0) | Estimated total (Q4_K_M + MTP Q8_0, text only) |
  |---|---|---|
  | 32,768 | ~0.5 GB | ~26 GB |
  | 131,072 | ~2.1 GB | ~28 GB |
  | 262,144 | ~4.2 GB | ~30 GB |
  | 524,288 (**planned**) | ~8.5 GB | **~35 GB** |
  | 1,048,576 (native max; possible later) | ~17 GB | ~43 GB |

  Totals = 21.4 GB weights + 2.0 GB MTP + KV + ~2–3 GB compute buffers (estimate). Add 0.6 GB with the mmproj.
  These are arithmetic estimates from the model card and file sizes, not measurements.
- **What `GPU_BUDGET_GB` does:** nothing in llama-server. Only `harness/preflight.py` reads it: (1) the GPU wired
  limit (`iogpu.wired_limit_mb`) must be at least the budget, and (2) free memory must be at least budget + 2 GB
  before a start. Without it, `Profile.gpu_budget_gb` is 0 and both checks pass on any Mac, so preflight would no
  longer catch "not enough memory" before a load. The UI shows and edits it like the other profiles. Set it to the
  measured peak wired memory at the chosen `CTX` plus a little margin; raise it when `CTX` goes up.
- At 128k it is still too big to run next to Flash-Next (~54 GB) or Strata on 64 GB, so section 2's "same port,
  one model at a time" stands. Q8_0 (~37.5 GB resident + KV) also fits on its own.
- **Running at 512K (`CTX=524288`)**, as decided (6.6; 1M possible later):
  - llama.cpp allocates the KV cache for the whole `CTX` at start, so the ~8.5 GB is taken even when clients only
    send 128k–256k. It fits because only one model runs at a time.
  - `GPU_BUDGET_GB=36`, so preflight checks the real need (~35 GB). Raise it to ~44 if `CTX` goes to 1M.
  - harness-ui: `CTX` is a fixed list ending at 262144. A profile value outside it renders as a blank select,
    and every Settings save for that profile then fails (`int("")`). The fix is planned in section 4, item 6; it
    adds both 524288 and 1048576, so moving to 1M later is a Settings change, not a code change.
  - Clients set their own window: VS Code agents typically 128k, others 256k. Each request uses what the client
    sends; the server's 512K is a ceiling.
  - Prefill is the real cost: at Flash-Next's ~350 tok/s a full 512K prompt takes ~25 min (Qwen4 has half the
    active parameters, so maybe faster; unmeasured). Prefix caching means later turns only prefill new tokens,
    but a cold start or slot switch re-reads everything, and client timeouts (Goose 600 s, the harness-ui proxy
    1800 s) can expire first. `CACHE_RAM_MB=2048` cannot hold an idle 512K-token slot (~8.5 GB of KV).
  - With `-kvu` both slots share the 512K, and the agent must be told the limit (Goose `context_limit`).
  - To go to 1M later: `CTX=1048576` and `GPU_BUDGET_GB=44` (Settings page once item 6 is in), then re-measure.
- Long context also costs prefill time (unmeasured for this model on the M1 Ultra); the sparse attention reads a
  fixed budget of 2048 tokens per step, so decode speed should drop less with context than on dense models.

### 5.8 KV cache type (`CACHE_TYPE`): recommendation q8_0

What exists (llama.cpp v1.1.1, `common/arg.cpp`, `src/`, `ggml-metal-device.m`):

- `-ctk`/`-ctv` accept f32, f16 (default), bf16, f8_e4m3, q8_0, q4_0, q4_1, iq4_nl, q5_0, q5_1. `serve.sh`
  passes one `CACHE_TYPE` to both; harness-ui offers f16 / q8_0 / q4_0. All existing profiles use q8_0.
- **For Qwen4 on Metal, only f16, q8_0, q5_1, q5_0, q4_1, q4_0 work fully on the GPU.** Qwen Sparse Attention reads
  selected cache rows (flash attention with a row list), and the Metal kernel for that accepts only those K types.
  bf16, f8_e4m3, iq4_nl and f32 drop that operation off the GPU (CPU fallback, very slow). Do not use them.
- **K and V must be the same type on Metal** (`src[1]->type == src[2]->type`), so mixed settings such as
  K q8_0 + V q4_0 also fall back. `serve.sh` already ties them together; keep it that way.
- Quantized V requires flash attention; `serve.sh` already passes `-fa on`.
- The indexer cache (which picks the 2048 tokens each step attends to) is stored at the same type as K, so a low
  K precision also affects which tokens get selected.
- Quantized K/V are **rotated automatically** (Hadamard transform, llama.cpp PR #21038, merged 2026-04-01), which
  removes most of the quality loss. It applies when the head size divides by 64: Qwen4's 256 (attention) and
  128 (indexer) both do. `LLAMA_ATTN_ROT_DISABLE=1` would turn it off; leave it on.
- The MTP draft cache has its own type: `-ctkd`/`-ctvd` (default f16). The draft only proposes tokens that the
  main model then verifies, so its cache type affects speed (acceptance), never output quality.

Quality and memory (memory: estimate at 512K incl. the f16 MTP draft cache; quality: perplexity change vs f16
from PR #21038 with rotation, Qwen3-8B / Qwen3.5-4B / Gemma3-4B, short context; no Qwen4 data):

| `CACHE_TYPE` | KV per token | KV at 512K | Quality vs f16 (with rotation) | Metal (Qwen4) |
|---|---|---|---|---|
| f16 | ~28 KB | ~14.8 GB | reference | ✅ |
| **q8_0** | ~16 KB | **~8.5 GB** | indistinguishable (±0.01%) | ✅ |
| q5_1 | ~12 KB | ~6.4 GB | +0.1–0.2% | ✅ (not in UI) |
| q5_0 | ~11 KB | ~6.0 GB | +0.1–0.2% | ✅ (not in UI) |
| q4_0 | ~10 KB | ~5.1 GB | +0.2–2.5%; much worse on small models | ✅ |
| bf16, f8_e4m3, iq4_nl | — | — | — | ❌ CPU fallback for sparse attention |

**Recommendation: keep `CACHE_TYPE=q8_0`** (both K and V). It is the balance point: it takes 6.3 GB less than f16
at 512K, with no measurable quality loss, and it is what every other profile uses. q5_0/q5_1 would save another
~2.3 GB at a small but real cost, and long-context retrieval (finding the right code across a large prompt) is
likely more sensitive than the short-context perplexity above. Memory is not tight at 512K (~35 GB of 64 GB), so
the saving is not worth it. Reconsider q5_1 only if memory gets tight at 1M. Avoid q4_0 for coding: its loss is
the largest, and the indexer's token selection runs on the same quantized keys.

Optional, speed only: `EXTRA_ARGS="-ctkd q8_0 -ctvd q8_0"` halves the MTP draft cache (~0.7 GB saved at 512K).
Check that MTP acceptance does not drop before keeping it.

## 6. Decisions (2026-12-08)

1. **llama.cpp: move the pin** to a build that supports Qwen4: v1.1.1 `1579b025…` (section 4, item 1). This
   overrides the task's "no dependency upgrades" constraint for this one pin.
2. **Preflight: test first.** Start the Qwen4 profile with `--force` and watch wired memory before changing
   `preflight.py` or re-splitting the GGUF (section 5.3). Only then decide between relaxing the check and
   re-splitting.
3. **"Medium" effort: no UI change; document it, and treat it as "low" on this model** for every client, through
   the template override (section 4, item 3).
4. **Model name: the backend answers with whatever model is running**, whatever `model` the request names, as it
   does today. No guard. Document it.
5. **Live checks later**, from another computer on the Studio's network (checklist below).
6. **Context: 512K (`CTX=524288`), `GPU_BUDGET_GB=36`; 1M later if needed.** Clients (VS Code agents and others) send
   128k–256k. harness-ui's context list must include 512K and 1M (section 4, item 6). Prefill time and client timeouts at
   very long prompts are set aside for now. Measure memory and correct the budget after the first start.

## 7. Handoff: how to continue on another computer

```bash
git fetch origin && git switch feature/qwen4-upgrade
```

Everything needed is in this file, the branch's only change; nothing depends on this machine. Without git access,
copy it into `docs/` of a checkout of `main` at `c8ff2b9` or later. Order of work:

1. Build the new llama.cpp on the Studio without changing the pin file:
   `python3 -m harness --host ai@192.168.1.49 build --commit 1579b02545274244eb159d204218d8dfab37baf0`.
2. Before switching, note the Flash-Next baseline (`harness bench default`, wired memory from `harness status`).
   Then restart `default` on the new build and compare decode speed, MTP acceptance and wired memory. If it
   regresses, stop here: the pin move needs a closer look.
3. Write the profile (section 4, item 2) and the template override (item 3); download with
   `harness download qwen4-35b-a3b` (~35 GB: Q4_K_M shards + MTP Q8_0).
4. `harness preflight qwen4-35b-a3b`. Expect ❌ "n-gram table shard" (section 5.3). Start with `--force`, watch
   `harness status` (wired) and swap during a long prompt, then settle decision 6.2.
5. Live checks: `/v1/models` lists `qwen4-35b-a3b`; a request with no `model` and one with
   `"model":"qwen3.8-flash-next"` both answer; thinking on (`reasoning_content` filled, `content` clean) and off;
   efforts `xhigh`, `low`, `off`, and `medium` (→ 200, behaves as low); a tool call from harness-ui with web on;
   MTP acceptance in `harness status`; measured wired memory → set `GPU_BUDGET_GB`. For the context, run
   `harness bench qwen4-35b-a3b --fill 100000` and `--fill 230000` (prefill and decode at the 128k and 256k that
   clients use), and check wired memory with `CTX=524288` loaded. KV (section 5.8): the backend log's KV/indexer
   cache lines should show q8_0 and the attention rotation enabled, and decode at 128k should stay near the
   short-prompt speed (a big drop points to a CPU fallback).
6. Docs, tests (section 4, items 4–7), then switch the Studio back to the production profile (Strata, per the
   README) unless Qwen4 should stay on.

Notes for the other machine:
- On this Mac's network huggingface.co is blocked for scripts (Zscaler 403); a normal network or a browser works.
- The Studio (192.168.1.49) was unreachable from this network.

## 8. Live test results (2026-12-08, Studio, llama.cpp v1.1.1 `1579b02`)

- Baseline `default` on the new build: decode 33.7 tok/s mean, MTP 72-98%, wired 52.2 GB: no regression.
- Preflight fails only on "n-gram table shard" (as predicted). Started with `--force`: loaded in ~12 s, **wired 34.6 GB
  idle, 35.8 GB after a 322k-token prompt** (no growth, no extra swap). `GPU_BUDGET_GB` set to 40. The shard check is
  therefore a false alarm for this layout; relaxing it is still open (a code change, not made).
- `/v1/models` lists `qwen4-35b-a3b`; requests with no `model` and with `qwen3.8-flash-next` both answer from Qwen4.
- Efforts xhigh / low / medium (acts as low) / off all return 200; reasoning lengths order as expected; `<think>` never
  leaks into `content`; tool calls and streaming work.
- **Template fix found in testing:** the stock template raises on conflicting settings (500). That broke
  `enable_thinking:false` whenever a server-wide `REASONING_EFFORT=low` is set (the Mac app writes one) and a plain
  `reasoning_effort:"off"` (llama-server adds `enable_thinking:true`). The override template now lets "off" /
  `enable_thinking:false` win instead of raising. Unknown levels still return an error.
- Speed: decode 63.8 tok/s short prompt (MTP 72-90%); 45.5 tok/s with a 140k prompt (prefill 713 tok/s, 196 s);
  35.7 tok/s with a 322k prompt (prefill 639 tok/s, 504 s). No CPU-fallback cliff.
