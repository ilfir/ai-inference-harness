# Code mode vs function calling — Qwen 4 35B-A3B (2026-12-14)

Branch `proto/code-mode`. 8 tasks on the Studio (`qwen4-35b-a3b`, thinking on, temp 0.6), with modes interleaved per run. Modes: `baseline` = function calling; `codemode-v1` = execute_code only, round 1 (no readAll helper, 2 runs); `codemode` = execute_code only, with readAll (3 runs); `hybrid` = direct tools plus execute_code (3 runs). Baseline has 3 runs (2 from round 1, 1 from round 2; same fixture, seed 42).

Reproduce: `python3 docs/code-mode/bench.py http://192.168.1.49:8080 --runs 3 --modes baseline,codemode,hybrid --label x`, then `python3 docs/code-mode/report.py`.

| test | mode | correct | wall s | rounds | tool calls | prefill tok | gen tok | final ctx |
|---|---|---|---|---|---|---|---|---|
| lookup | baseline | 3/3 | 3.3 | 2.0 | 1.0 | 1259 | 101 | 1690 |
| lookup | codemode-v1 | 2/2 | 4.8 | 2.5 | 2.0 | 1202 | 181 | 1382 |
| lookup | codemode | 3/3 | 5.6 | 3.0 | 2.3 | 1285 | 208 | 1492 |
| lookup | hybrid | 3/3 | 4.0 | 2.0 | 1.0 | 1601 | 116 | 2474 |
| orders_total | baseline | 3/3 | 45.4 | 6.0 | 18.7 | 7021 | 2393 | 10074 |
| orders_total | codemode-v1 | 2/2 | 23.5 | 4.5 | 83.5 | 2378 | 1285 | 4214 |
| orders_total | codemode | 3/3 | 29.2 | 5.0 | 73.7 | 3392 | 1579 | 4969 |
| orders_total | hybrid | 3/3 | 16.0 | 4.7 | 56.0 | 3928 | 674 | 4599 |
| logs_5xx | baseline | 2/3 | 228.7 | 7.7 | 21.7 | 45245 | 10328 | 55912 |
| logs_5xx | codemode-v1 | 1/2 | 38.2 | 6.0 | 27.0 | 3890 | 2086 | 5974 |
| logs_5xx | codemode | 3/3 | 43.1 | 6.3 | 43.7 | 5074 | 2278 | 7350 |
| logs_5xx | hybrid | 3/3 | 27.4 | 5.3 | 25.3 | 3220 | 1477 | 4695 |
| csv_north_march | baseline | 3/3 | 211.0 | 9.3 | 37.0 | 48751 | 8380 | 57469 |
| csv_north_march | codemode-v1 | 2/2 | 76.0 | 9.5 | 50.0 | 5447 | 4051 | 9492 |
| csv_north_march | codemode | 3/3 | 29.9 | 5.3 | 20.3 | 4075 | 1504 | 5372 |
| csv_north_march | hybrid | 3/3 | 37.7 | 5.0 | 12.7 | 12617 | 1273 | 13888 |
| todo_scan | baseline | 2/3 | 12.5 | 2.0 | 1.7 | 2411 | 610 | 3702 |
| todo_scan | codemode-v1 | 2/2 | 17.1 | 3.5 | 27.0 | 2060 | 900 | 2958 |
| todo_scan | codemode | 3/3 | 17.2 | 3.7 | 35.7 | 2733 | 840 | 3570 |
| todo_scan | hybrid | 3/3 | 13.2 | 2.7 | 9.7 | 3563 | 548 | 4109 |
| write_report | baseline | 3/3 | 14.3 | 4.7 | 5.3 | 3771 | 597 | 5049 |
| write_report | codemode-v1 | 2/2 | 14.1 | 4.5 | 46.5 | 2658 | 654 | 3310 |
| write_report | codemode | 3/3 | 13.9 | 4.0 | 42.7 | 2568 | 658 | 3224 |
| write_report | hybrid | 3/3 | 14.7 | 4.3 | 42.7 | 3576 | 609 | 4184 |
| incident_rca | baseline | 3/3 | 3.0 | 2.0 | 1.0 | 705 | 123 | 1847 |
| incident_rca | codemode-v1 | 2/2 | 4.8 | 2.0 | 1.0 | 1262 | 190 | 1451 |
| incident_rca | codemode | 3/3 | 4.6 | 2.0 | 1.0 | 1326 | 171 | 1496 |
| incident_rca | hybrid | 3/3 | 5.4 | 2.0 | 1.0 | 2494 | 128 | 2621 |
| web_versions | baseline | 3/3 | 21.0 | 2.0 | 4.0 | 9622 | 468 | 10771 |
| web_versions | codemode-v1 | 2/2 | 18.2 | 3.0 | 8.0 | 1825 | 984 | 2808 |
| web_versions | codemode | 3/3 | 15.9 | 3.0 | 8.0 | 1706 | 840 | 2546 |
| web_versions | hybrid | 3/3 | 22.2 | 2.0 | 4.0 | 11073 | 447 | 11519 |

| all tests | mode | correct | wall s | rounds | tool calls | prefill tok | gen tok | final ctx |
|---|---|---|---|---|---|---|---|---|
|  | baseline | 22/24 | 67.4 | 4.5 | 11.3 | 14848 | 2875 | 18314 |
|  | codemode-v1 | 15/16 | 24.6 | 4.4 | 30.6 | 2590 | 1291 | 3948 |
|  | codemode | 24/24 | 19.9 | 4.0 | 28.4 | 2770 | 1010 | 3752 |
|  | hybrid | 24/24 | 17.6 | 3.5 | 19.0 | 5259 | 659 | 6011 |

- baseline: 24 runs, 539 s per pass over the tests, 0 snippet errors
- codemode-v1: 16 runs, 197 s per pass over the tests, 1 snippet errors
- codemode: 24 runs, 159 s per pass over the tests, 1 snippet errors
- hybrid: 24 runs, 141 s per pass over the tests, 11 snippet errors

## Findings
- **Quality:** codemode 24/24 and hybrid 24/24, against baseline 22/24. Baseline misses: logs_5xx run 3 grew to a 107k-token context over 9 rounds and gave an empty answer after 371 s; todo_scan run 3 counted 36 TODOs instead of 37. The readAll helper fixed round 1's code-mode miss, where a snippet read only the first 12,000-character piece of each log.
- **Speed (one pass over the 8 tests):** baseline 539 s, codemode 159 s (3.4× faster), hybrid 141 s (3.8× faster). Per-task context: baseline 18.3k tokens, codemode 3.8k, hybrid 6.0k.
- **Hybrid** matches baseline on single-call tasks (lookup 4.0 s vs 3.3 s; codemode-only 5.6 s) and is fastest on orders, logs and todo. It sometimes reads a long CSV or fetches pages directly when code would be cheaper (csv: 12.6k prefill vs 4.1k; web: same as baseline). Its system prompt is longer (both tool sets), which adds about 1–2 s of prefill on the first turn.
- **Snippet errors:** all 12 in round 2 were `tools.readAll is not a function`, from the model calling the helper as a method; each cost one extra round. Fixed after the run (`tools.readAll` now works as well) but not re-benchmarked.

## Generation task: car animation HTML (thinking off), 2026-12-14
Run with `docs/code-mode/html_bench.py` through harness-ui `/api/chat` using the UI defaults (web and skills on, no folder, so tools could write only to `/tmp`). Max tokens 32768, the no-thinking sampling preset, 2 runs per mode, interleaved. Pages are saved in `~/Downloads/car-animation-test/`.

| mode | run | total | first text | rounds | tools | gen tok | tok/s | HTML chars | checks | render |
|---|---|---|---|---|---|---|---|---|---|---|
| off | 1 | 8 m 48 s | 2 m 02 s | 5 | write_file ×3, read_file | 33,371 | 65.9 | 21,471 | 9/9 | full scene; a tree is drawn over the car |
| off | 2 | 5 m 49 s | 3 m 59 s | 3 | write_file ×2 | 22,428 | 67.0 | 19,267 | 9/9 | hills, trees, sign; no clouds seen |
| code | 1 | 2 m 45 s | 1 m 26 s | 2 | execute_code | 10,845 | 67.3 | 13,995 | 9/9 | sparse: no clouds, birds or trees within 10 s |
| code | 2 | 4 m 22 s | 2 m 20 s | 2 | execute_code | 16,551 | 66.7 | 23,548 | 9/9 | richest: clouds, birds, mountains, trees, sign |
| hybrid | 1 | 6 m 42 s | 4 m 48 s | 3 | write_file ×2 | 25,620 | 66.6 | 22,776 | 9/9 | clouds, birds, two-lane road; few trees |
| hybrid | 2 | 4 m 29 s | 3 m 02 s | 3 | write_file ×2 | 17,139 | 66.8 | 16,129 | 9/9 | birds; one tree drawn floating in the sky |

**Means:** off 7 m 18 s / 27.9k tokens; code 3 m 33 s / 13.7k tokens; hybrid 5 m 36 s / 21.4k tokens.

**Reading:** every run produced a complete page with valid JS that passed all 9 static checks (doctype, complete, JS syntax, requestAnimationFrame, reduced motion, accessible pause button, inline SVG, no external assets, overflow hidden) and rendered with no runtime errors. The time differences come from how often the model wrote the page, not from faster generation (decode was about 66–67 tok/s in every run). Even though the prompt asked only for the code, the scratch-folder hint led every run to save `/tmp/index.html` and then print the page again, so the page was generated at least twice. Off and hybrid wrote it 2–3 times with `write_file`; code-only wrote it once inside an execute_code snippet. With 2 runs this is suggestive only. A single-file generation task has nothing for code mode to batch, so expect the modes to be similar once that duplicate save is gone.

## Fixing the duplicate saves (2026-12-15)
Each round below changes one thing, then reruns the car prompt (2 runs per mode). Pages are in `~/Downloads/car-animation-test-<round>/`, with each run's tool calls in `.tools.json`.

| round | change | off | code | hybrid |
|---|---|---|---|---|
| nosave | scratch hint: put requested code in the reply, never in /tmp | 3 m 27 s; write_file in 2/2 | 4 m 56 s; execute_code in 2/2 | **2 m 11 s; no tools in 2/2** |
| fixed | write_file description: only when asked to save | 4 m 13 s; write_file in 2/2 | 10 m 16 s; 4 and 8 snippets | 3 m 07 s; write_file in 1/2 |
| final | write_file and make_directory not offered when no folder is picked | 2 m 08 s; stray web searches | 5 m 13 s; page drafted in a snippet | 5 m 14 s; page drafted in a snippet |
| r5 | execute_code description: only for calling tools; a note when a snippet calls no tools | 1 m 54 s; stray tool calls | 6 m 04 s; draft + syntax-error retry | 3 m 04 s; no tools in 1/2 |
| r6 | code-only hint: answer directly when no tools are needed; note on failed snippets too | **1 m 18 s** | **3 m 57 s**; one draft each | **2 m 29 s; no tools in 2/2** |

Round r6, the final state:

| mode | run | total | first text | rounds | tools | gen tok | tok/s | HTML chars | checks |
|---|---|---|---|---|---|---|---|---|---|
| off | 1 | 1 m 12 s | 12 s | 3 | run_skill_script, load_skill (unrelated) | 4,109 | 66.3 | 11,951 | 8/9 (no inline SVG) |
| off | 2 | 1 m 24 s | 9 s | 5 | fetch_url ×2, web_search ×3 (all failed) | 4,389 | 55.8 | 15,322 | 8/9 (pause button unlabeled) |
| code | 1 | 4 m 15 s | 2 m 12 s | 2 | execute_code (page drafted, no tool calls) | 16,815 | 66.8 | 23,161 | 9/9 |
| code | 2 | 3 m 40 s | 1 m 53 s | 2 | execute_code (page drafted, no tool calls) | 14,603 | 67.5 | 19,762 | 9/9 |
| hybrid | 1 | 2 m 15 s | 5 s | 1 | none | 8,712 | 66.8 | 24,967 | 9/9 |
| hybrid | 2 | 2 m 43 s | 0.4 s | 1 | none | 8,757 | 53.9 | 22,537 | 9/9 |

**Reading:**
- **Hybrid (the default) is fixed:** it answers in one pass with no tools, about 2½ minutes. Before the fixes it averaged 5 m 36 s.
- **Off is fastest but plainest:** about 4k tokens and visibly simpler pages, a sun, hills and the car, against richer Code and Hybrid scenes. It also makes stray tool calls with thinking off (a web search, even a skill script), which code-mode hints don't touch.
- **Code only still drafts once:** with execute_code as its only tool, it still puts the whole page in a snippet once before replying. The no-tools note stops a second draft. Hybrid is the better default for mixed chat.
- **Removing write tools without a folder** is what stopped the `/tmp/index.html` saves. Hint wording alone did not.

## 8-task benchmark after the fixes (round 3, 2026-12-15)
`python3 docs/code-mode/bench.py http://192.168.1.49:8080 --runs 2 --modes baseline,codemode,hybrid --label r3`, then `python3 docs/code-mode/report.py 'results-r3.json'`.

| mode | correct | per pass | context per task | gen tok per task | snippet errors |
|---|---|---|---|---|---|
| baseline | 16/16 | 364 s | 12.1k | 2,083 | — |
| codemode | 15/16 | 166 s (2.2×) | 3.7k | 1,028 | 2 |
| hybrid | 16/16 | **104 s (3.5×)** | 4.8k | 465 | **0** |

- **Hybrid:** the `tools.readAll` fix removed all 11 snippet errors from round 2. Hybrid is now the fastest mode on every multi-step task: logs 17 s against baseline's 137 s, csv 15 s against 136 s, orders 15 s against 40 s. It is within 1–2 s of baseline on single-call tasks.
- **Code only:** its one miss was web_versions run 1. It made 27 inner calls, never parsed the versions, and answered "unknown".
