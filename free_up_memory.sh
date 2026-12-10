#!/usr/bin/env bash
#
# free_up_memory.sh (v2) - safe RAM cleanup for a headless macOS inference server.
#
# Stops GUI apps, local AI runtimes and stray Python processes, optionally the
# Homebrew/user binaries and restartable Apple background helpers (-a), then
# runs `sudo purge` to flush the file cache. No files are deleted.
#
# Compatible with the stock macOS bash 3.2 (no associative arrays, no mapfile).
#
# Changes from v1:
#   * Protects this script's whole process ancestry (SSH session, shells, tmux, sudo).
#   * Matches AI runtimes on the executable + first arguments only, so `tail -f mlx.log`
#     or `vim mlx_converter.py` are no longer killed.
#   * -a/--aggressive now means something: Homebrew/user binaries and restartable
#     Apple helpers are only stopped with it. Default mode stops apps, AI runtimes, python.
#   * Keep-list: built-in (Caffeine, VPN/remote-access tools, Codex, Claude) + --keep /
#     config file / FREE_MEM_KEEP.
#   * Uses plain kill for your own processes; sudo only for other users' processes + purge.
#   * Waits for SIGTERM to work, re-checks identity before SIGKILL (pid-reuse safe).
#   * Before/after memory table (free, cache, app, wired, compressed, swap), optional
#     top-consumer list, summary line appended to a log, lock against concurrent runs.
#
set -uo pipefail

die() { echo "error: $*" >&2; exit 2; }

usage() {
  cat <<'EOF'
Usage: free_up_memory_v2.sh [options]        (short flags combine: -ay)

  -y, --yes          actually stop processes and purge (without it: always a dry run)
  -d, --dry-run      show what would happen (this is the default without --yes)
  -a, --aggressive   also stop Homebrew/other user binaries and restartable Apple
                     background helpers (mediaanalysisd, photoanalysisd, ...) and
                     restart the SMB-Spotlight helper if it has leaked (--restart-leaky)
  -f, --free         just print a `free -h` style memory table and exit
  -p, --processes    show the top memory users before and after
      --keep TEXT    never stop a process whose path/command contains TEXT (repeatable)
      --config FILE  keep-list file: one substring per line, '#' comments
                     (default: ~/.config/free_up_memory/keep.conf if it exists)
      --restart-leaky  restart the SMB-Spotlight helper (rpcsvchost/mdssvc) when it holds
                     more than 1024 MB (FREE_MEM_LEAK_MB); implied by -a; needs sudo,
                     launchd respawns it on demand (a leak: it was seen at 11 GB)
      --spotlight-off  turn Spotlight indexing off on /System/Volumes/Data and restart
                     mds_stores to release its memory. PERSISTENT but reversible:
                     sudo mdutil -i on /System/Volumes/Data. Needs sudo.
      --wait N       seconds to wait after SIGTERM before SIGKILL (default 5)
      --no-purge     skip `sudo purge`
      --no-log       do not append a summary line to the log
  -h, --help         this help

Default mode stops: GUI apps, local AI runtimes (ollama, litellm, mlx*, vllm,
llama.cpp, unsloth, ...) and python processes.
Never stops: this session's process chain, shells/terminals, SSH/tmux, launchd,
loginwindow, WindowServer, Finder/Dock, system services, Caffeine, VPN/remote
access tools (Tailscale etc.), Codex, Claude, in-flight downloads/installs (hf download,
ollama pull, pip), and anything on your keep-list.

Environment: FREE_MEM_KEEP="Text1:Text2"  FREE_MEM_LOG=file  FREE_MEM_CONFIG=file
             FREE_MEM_TERM_WAIT=seconds
No files are deleted from disk.
EOF
}

# ---------------------------------------------------------------- options
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YES=0; DRY_RUN=0; SHOW_PROCESSES=0; AGGRESSIVE=0; DO_PURGE=1; DO_LOG=1; RESTART_LEAKY=0; FREE_ONLY=0
LEAK_MB="${FREE_MEM_LEAK_MB:-1024}"
LEAK_NOTE=""
SPOTLIGHT_OFF=0
SPOTLIGHT_NOTE=""
SPOT_ON=0
SPOT_PID=""; SPOT_UID=""; SPOT_RSS=0; SPOT_COMM=""
TERM_WAIT_SECONDS="${FREE_MEM_TERM_WAIT:-5}"
CONFIG_FILE="${FREE_MEM_CONFIG:-$HOME/.config/free_up_memory/keep.conf}"
LOG_FILE="${FREE_MEM_LOG:-$SCRIPT_DIR/logs/free_up_memory.log}"
KEEP_PATTERNS=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -y|--yes) YES=1 ;;
    -a|--aggressive) AGGRESSIVE=1 ;;
    -d|--dry-run) DRY_RUN=1 ;;
    -p|--processes) SHOW_PROCESSES=1 ;;
    -f|--free) FREE_ONLY=1; DRY_RUN=1 ;;
    --no-purge) DO_PURGE=0 ;;
    --no-log) DO_LOG=0 ;;
    --restart-leaky) RESTART_LEAKY=1 ;;
    --spotlight-off) SPOTLIGHT_OFF=1 ;;
    --keep)   [[ $# -ge 2 ]] || die "--keep needs a value"; KEEP_PATTERNS+="$2"$'\n'; shift ;;
    --config) [[ $# -ge 2 ]] || die "--config needs a file"; CONFIG_FILE="$2"; shift ;;
    --wait)   [[ $# -ge 2 ]] || die "--wait needs a number"; TERM_WAIT_SECONDS="$2"; shift ;;
    -h|--help) usage; exit 0 ;;
    --*) usage >&2; die "unknown option: $1" ;;
    -[!-]*)
      flags="${1#-}"; i=0
      while [[ $i -lt ${#flags} ]]; do
        case "${flags:$i:1}" in
          y) YES=1 ;; a) AGGRESSIVE=1 ;; d) DRY_RUN=1 ;; p) SHOW_PROCESSES=1 ;;
          f) FREE_ONLY=1; DRY_RUN=1 ;;
          h) usage; exit 0 ;;
          *) usage >&2; die "unknown option: -${flags:$i:1}" ;;
        esac
        i=$((i + 1))
      done
      ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
  shift
done

[[ "$TERM_WAIT_SECONDS" =~ ^[0-9]+$ ]] || die "--wait must be a whole number of seconds"
[[ "$LEAK_MB" =~ ^[0-9]+$ ]] || die "FREE_MEM_LEAK_MB must be a whole number of MB"
[[ "$YES" != "1" ]] && DRY_RUN=1
[[ "$AGGRESSIVE" == "1" ]] && RESTART_LEAKY=1
[[ "$(id -u)" -eq 0 ]] && die "run as your normal user, not root (sudo is used only where needed)"

current_user="$(id -un)"
current_uid="$(id -u)"
self_pid="$$"

# ---------------------------------------------------------------- temp + lock
LOCK_HELD=0
LOCK_DIR="/tmp/free_up_memory.${current_uid}.lock"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/free_mem.XXXXXX")" || die "cannot create temp dir"
cleanup() {
  rm -rf "$TMP_DIR"
  [[ "$LOCK_HELD" == "1" ]] && rm -rf "$LOCK_DIR"
  return 0
}
trap cleanup EXIT

if [[ "$DRY_RUN" != "1" ]]; then
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    LOCK_HELD=1
  else
    other="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
    if [[ -n "$other" ]] && kill -0 "$other" 2>/dev/null; then
      die "another run is in progress (pid $other)"
    fi
    rm -rf "$LOCK_DIR"
    mkdir "$LOCK_DIR" 2>/dev/null && LOCK_HELD=1
  fi
  [[ "$LOCK_HELD" == "1" ]] && echo "$self_pid" >"$LOCK_DIR/pid"
fi

# ---------------------------------------------------------------- policy
# Exact executable base names that are never touched.
KEEP_NAMES=" Terminal iTerm2 ghostty Ghostty zsh -zsh bash -bash sh -sh fish login loginwindow WindowServer launchd Finder Dock SystemUIServer ControlCenter NotificationCenter cfprefsd distnoted usernoted lsd runningboardd ssh sshd sshd-session ssh-agent tmux screen sudo caffeinate screensharingd ARDAgent tailscaled cloudflared Codex codex claude "

# Substrings of the executable path that are never touched.
BUILTIN_KEEP='
/Codex.app/
/.codex/
com.openai.codex
CUAService
Claude.app
/.claude/
/claude/versions/
Caffeine
VPN
WireGuard
Tailscale
tailscale
'

# In-flight downloads/installs are never interrupted (matched against path + arguments).
# Long conversions/quantizations are NOT protected by default; use --keep for those.
INFLIGHT_KEEP='
hf download
hf upload
huggingface-cli
snapshot_download
ollama pull
git-lfs
-m pip
pip install
uv pip
'

# Restartable Apple helpers, only stopped with --aggressive (user-owned only).
AGGR_HELPERS=" mediaanalysisd photoanalysisd photolibraryd suggestd knowledge-agent mdworker_shared quicklookd QuickLookUIService "

# AI runtimes: matched (lower-case) against the executable name + first 3 arguments.
AI_RE='(^|[^[:alnum:]])(ollama|litellm|vllm|omlx|mlx[-_.[:alnum:]]*|llama[-_.]?(server|cli|cpp)|unsloth|koboldcpp|lmstudio|lm-studio)'
# Tools that merely mention a runtime name in their arguments.
NOT_AI_TOOLS=" vim vi nvim nano emacs less more tail cat head grep egrep fgrep rg ag awk sed ssh scp sftp rsync git man open ls find fd watch xargs sudo tmux screen code cursor pgrep pkill kill ps top htop ssh-agent "

# user keep-list sources: config file, then FREE_MEM_KEEP
if [[ -f "$CONFIG_FILE" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%%#*}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -n "$line" ]] && KEEP_PATTERNS+="$line"$'\n'
  done <"$CONFIG_FILE"
fi
if [[ -n "${FREE_MEM_KEEP:-}" ]]; then
  KEEP_PATTERNS+="$(printf '%s' "$FREE_MEM_KEEP" | tr ':' '\n')"$'\n'
fi

matches_list() { # $1 = haystack, $2 = newline-separated substrings
  local hay="$1" pat
  while IFS= read -r pat; do
    [[ -z "$pat" ]] && continue
    case "$hay" in *"$pat"*) return 0 ;; esac
  done <<<"$2"
  return 1
}

is_system_path() {
  case "$1" in
    /System/Library/*|/System/iOSSupport/System/Library/*|/System/Cryptexes/*|\
    /System/Volumes/Preboot/Cryptexes/App/System/Library/*|\
    /usr/libexec/*|/usr/sbin/*|/usr/bin/*|/usr/lib/*|/bin/*|/sbin/*|/Library/Apple/*) return 0 ;;
  esac
  return 1
}

is_app_path() {
  case "$1" in
    /Applications/*|/System/Applications/*|/System/iOSSupport/System/Applications/*|\
    /System/Volumes/Preboot/Cryptexes/App/System/Applications/*|\
    /Users/*/Applications/*|*.app/Contents/*) return 0 ;;
  esac
  return 1
}

# ---------------------------------------------------------------- process snapshot
# Produces one record per process, fields separated by ASCII 0x1f:
#   pid ppid uid rss_kb comm base base0 aihay args
snapshot_processes() {
  ps -axo pid=,ppid=,uid=,rss=,comm= >"$TMP_DIR/ps_comm" 2>/dev/null
  ps -axo pid=,args= >"$TMP_DIR/ps_args" 2>/dev/null
  awk -v OFS=$'\037' '
    NR == FNR {
      pid = $1; ppid[pid] = $2; uid[pid] = $3; rss[pid] = $4
      c = $0
      for (i = 0; i < 4; i++) sub(/^ *[^ ]+ +/, "", c)
      comm[pid] = c
      next
    }
    {
      a = $0
      sub(/^ *[^ ]+ +/, "", a)
      args[$1] = a
    }
    END {
      for (p in comm) {
        b = comm[p]; sub(/.*\//, "", b)
        n = split(args[p], t, " ")
        b0 = t[1]; sub(/.*\//, "", b0); b0 = tolower(b0)
        head = t[1] " " t[2] " " t[3]
        print p, ppid[p], uid[p], rss[p], comm[p], b, b0, tolower(b " " head), args[p]
      }
    }' "$TMP_DIR/ps_comm" "$TMP_DIR/ps_args" >"$TMP_DIR/procs"
}

compute_ancestors() {
  local pid="$self_pid" anc=" " ppid guard=0
  while [[ -n "$pid" && "$pid" -gt 1 && $guard -lt 64 ]]; do
    anc+="$pid "
    ppid="$(awk -F $'\037' -v p="$pid" '$1 == p { print $2; exit }' "$TMP_DIR/procs")"
    [[ -z "$ppid" || "$ppid" == "$pid" ]] && break
    pid="$ppid"
    guard=$((guard + 1))
  done
  echo "$anc"
}

REASON=""
classify() { # sets REASON and returns 0 when the process should be stopped
  local pid="$1" uid="$2" comm="$3" base="$4" base0="$5" aihay="$6" args="$7"
  REASON=""
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  [[ "$pid" -le 1 ]] && return 1
  case "$ANCESTORS" in *" $pid "*) return 1 ;; esac
  case "$KEEP_NAMES" in *" $base "*) return 1 ;; esac
  matches_list "$comm" "$BUILTIN_KEEP" && return 1
  matches_list "$comm $args" "$INFLIGHT_KEEP" && return 1
  matches_list "$comm $args" "$KEEP_PATTERNS" && return 1

  # Local AI runtimes, any owner.
  case "$NOT_AI_TOOLS" in
    *" $base0 "*) ;;
    *) if [[ "$aihay" =~ $AI_RE ]]; then REASON="ai-runtime"; return 0; fi ;;
  esac

  [[ "$uid" != "$current_uid" ]] && return 1

  if [[ "$AGGRESSIVE" == "1" ]]; then
    case "$AGGR_HELPERS" in *" $base "*) REASON="bg-helper"; return 0 ;; esac
  fi
  case "$base" in [Pp]ython*) REASON="python"; return 0 ;; esac
  is_system_path "$comm" && return 1
  if is_app_path "$comm"; then REASON="app"; return 0; fi
  if [[ "$AGGRESSIVE" == "1" ]]; then
    case "$comm" in /opt/homebrew/*|/usr/local/*|/Users/*) REASON="user-binary"; return 0 ;; esac
  fi
  return 1
}

build_targets() {
  : >"$TMP_DIR/targets"
  local pid ppid uid rss comm base base0 aihay args
  while IFS=$'\037' read -r pid ppid uid rss comm base base0 aihay args; do
    [[ -z "$pid" ]] && continue
    if classify "$pid" "$uid" "$comm" "$base" "$base0" "$aihay" "$args"; then
      printf '%s\t%s\t%s\t%s\t%s\n' "$pid" "$uid" "$rss" "$REASON" "$comm" >>"$TMP_DIR/targets"
    fi
  done <"$TMP_DIR/procs"
}

# The SMB Spotlight helper (rpcsvchost -sandbox mdssvc.bundle) is a known slow leak
# on file-sharing Macs. Opt-in restart with --restart-leaky; otherwise just a note.
leaky_daemons() {
  local pid ppid uid rss comm base base0 aihay args
  while IFS=$'\037' read -r pid ppid uid rss comm base base0 aihay args; do
    [[ "$comm" == "/usr/libexec/rpcsvchost" ]] || continue
    case "$args" in *mdssvc*) ;; *) continue ;; esac
    [[ "$rss" =~ ^[0-9]+$ ]] || continue
    [[ "$rss" -lt $((LEAK_MB * 1024)) ]] && continue
    if [[ "$RESTART_LEAKY" == "1" ]]; then
      printf '%s\t%s\t%s\t%s\t%s\n' "$pid" "$uid" "$rss" "leak-restart" "$comm" >>"$TMP_DIR/targets"
    else
      LEAK_NOTE="NOTE: rpcsvchost (SMB Spotlight service, pid $pid) holds $((rss / 1024)) MB, typically a slow leak. launchd restarts it on demand; free it with -a or --restart-leaky (needs sudo)."
    fi
  done <"$TMP_DIR/procs"
}

# Spotlight indexing of the Data volume keeps mds_stores (hundreds of MB) resident.
# mdutil reports "/" (sealed system volume) as disabled, which is not the same thing.
spotlight_check() {
  local pid ppid uid rss comm base base0 aihay args out
  while IFS=$'\037' read -r pid ppid uid rss comm base base0 aihay args; do
    if [[ "$base" == "mds_stores" ]]; then
      SPOT_PID="$pid"; SPOT_UID="$uid"; SPOT_RSS="$rss"; SPOT_COMM="$comm"
      break
    fi
  done <"$TMP_DIR/procs"
  out="$(mdutil -s /System/Volumes/Data 2>/dev/null)"
  case "$out" in *"Indexing enabled"*) SPOT_ON=1 ;; esac
  [[ "$SPOT_ON" == "1" ]] || return 0
  if [[ "$SPOTLIGHT_OFF" == "1" ]]; then
    [[ -n "$SPOT_PID" ]] && printf '%s\t%s\t%s\t%s\t%s\n' "$SPOT_PID" "$SPOT_UID" "$SPOT_RSS" "spotlight" "$SPOT_COMM" >>"$TMP_DIR/targets"
  elif [[ "$SPOT_RSS" -ge 262144 ]]; then
    SPOTLIGHT_NOTE="NOTE: Spotlight indexes the Data volume; mds_stores holds $((SPOT_RSS / 1024)) MB. Turn it off (persistent, reversible) with --spotlight-off."
  fi
  return 0
}

disable_spotlight() {
  [[ "$SPOTLIGHT_OFF" == "1" && "$SPOT_ON" == "1" ]] || return 0
  if [[ "$SUDO_OK" != "1" ]]; then echo "Spotlight: skipped (needs sudo)."; return 0; fi
  echo "Disabling Spotlight indexing on the Data volume (undo: sudo mdutil -i on /System/Volumes/Data)..."
  sudo -n mdutil -i off /System/Volumes/Data || echo "  mdutil failed; indexing left unchanged."
}

shorten() {
  local s="$1"
  if [[ ${#s} -gt 80 ]]; then echo "...${s: -77}"; else echo "$s"; fi
}

show_targets() {
  if [[ ! -s "$TMP_DIR/targets" ]]; then echo "  (none)"; return; fi
  local pid uid rss reason comm
  sort -t$'\t' -k3,3nr "$TMP_DIR/targets" | while IFS=$'\t' read -r pid uid rss reason comm; do
    printf '  %7s  uid %-5s %7s MB  %-11s %s\n' "$pid" "$uid" "$((rss / 1024))" "$reason" "$(shorten "$comm")"
  done
  local total_kb
  total_kb="$(awk -F'\t' '{ s += $3 } END { print s + 0 }' "$TMP_DIR/targets")"
  echo "  -> $(wc -l <"$TMP_DIR/targets" | tr -d ' ') processes, about $((total_kb / 1024)) MB resident"
  if grep -qiE 'docker|VirtualBox|/UTM|qemu|Virtualization' "$TMP_DIR/targets"; then
    echo "  NOTE: VM/container hosts are in this list; running VMs/containers will be stopped."
  fi
}

top_consumers() { # $1 = how many
  ps -axo rss=,pid=,comm= 2>/dev/null | sort -rn | head -n "$1" | while read -r rss pid comm; do
    printf '  %7s MB  %7s  %s\n' "$((rss / 1024))" "$pid" "$(shorten "$comm")"
  done
}

# ---------------------------------------------------------------- memory report
# prints: total free cached app wired compressed used available  (all MB)
mem_snapshot() {
  local total_bytes
  total_bytes="$(sysctl -n hw.memsize 2>/dev/null || echo 0)"
  vm_stat | awk -v total="$total_bytes" '
    /page size of/ { if (match($0, /[0-9]+ bytes/)) ps = substr($0, RSTART, RLENGTH - 6) + 0; next }
    {
      n = index($0, ":"); if (n == 0) next
      key = substr($0, 1, n - 1); val = substr($0, n + 1); gsub(/[^0-9]/, "", val)
      v[key] = val + 0
    }
    END {
      if (ps == 0) ps = 16384
      mb = ps / 1048576; tot = total / 1048576
      free = (v["Pages free"] + v["Pages speculative"]) * mb
      cached = v["File-backed pages"] * mb
      app = (v["Anonymous pages"] - v["Pages purgeable"]) * mb
      wired = v["Pages wired down"] * mb
      comp = v["Pages occupied by compressor"] * mb
      used = app + wired + comp
      printf "%d %d %d %d %d %d %d %d\n", tot, free, cached, app, wired, comp, used, tot - used
    }'
}

swap_used() {
  sysctl -n vm.swapusage 2>/dev/null | awk '{ for (i = 1; i <= NF; i++) if ($i == "used") { print $(i + 2); exit } }'
}

pressure_free() {
  memory_pressure -Q 2>/dev/null | awk -F': ' '/free percentage/ { print $2 }'
}

row() { printf '  %-24s %9d %9d %+9d\n' "$1" "$2" "$3" "$(($3 - $2))"; }

print_report() {
  echo
  echo "==== Memory (MB) ===="
  printf '  %-24s %9s %9s %9s\n' "" before after change
  row "Free pages" "$B_free" "$A_free"
  row "File cache" "$B_cached" "$A_cached"
  row "App memory" "$B_app" "$A_app"
  row "Wired" "$B_wired" "$A_wired"
  row "Compressed" "$B_comp" "$A_comp"
  row "In use (app+wired+comp)" "$B_used" "$A_used"
  row "Available (not in use)" "$B_avail" "$A_avail"
  echo "  Swap used: $B_swap -> $A_swap    Total RAM: ${A_total} MB"
  echo "  memory_pressure free: ${B_pf:-n/a} -> ${A_pf:-n/a}"
  local wl
  wl="$(sysctl -n iogpu.wired_limit_mb 2>/dev/null || true)"
  if [[ -n "$wl" && "$wl" =~ ^[0-9]+$ && "$wl" -gt 0 ]]; then
    local usable="$A_avail"
    [[ "$wl" -lt "$usable" ]] && usable="$wl"
    echo "  GPU wired limit (iogpu.wired_limit_mb): ${wl} MB (leaves $((A_total - wl)) MB for macOS and CPU-side use)"
    echo "  Model headroom (approx, min of available RAM and GPU wired limit): ${usable} MB"
  fi
}

# `free -h` look-alike (macOS has no `free`). Columns map as: used = app + wired +
# compressed, free = free pages, buff/cache = file-backed cache, available = total - used.
human_mb() { # MB -> 1.5Gi / 345Mi
  awk -v m="$1" 'BEGIN { if (m >= 1024) printf "%.1fGi", m / 1024; else printf "%dMi", m }'
}

swap_mb() { # prints: total used free (MB)
  sysctl -n vm.swapusage 2>/dev/null | awk '
    function conv(s,   u, v) { u = substr(s, length(s)); v = substr(s, 1, length(s) - 1) + 0
      if (u == "G") v *= 1024; else if (u == "K") v /= 1024; return v }
    { for (i = 1; i <= NF; i++) {
        if ($i == "total") t = conv($(i + 2))
        if ($i == "used")  u = conv($(i + 2))
        if ($i == "free")  f = conv($(i + 2)) } }
    END { printf "%d %d %d\n", t, u, f }'
}

print_free_h() {
  local total free cached app wired comp used avail st su sf
  read -r total free cached app wired comp used avail <<<"$(mem_snapshot)"
  read -r st su sf <<<"$(swap_mb)"
  printf '%-6s %11s %11s %11s %11s %11s %11s\n' "" total used free shared buff/cache available
  printf '%-6s %11s %11s %11s %11s %11s %11s\n' "Mem:" "$(human_mb "$total")" "$(human_mb "$used")" \
    "$(human_mb "$free")" "0B" "$(human_mb "$cached")" "$(human_mb "$avail")"
  printf '%-6s %11s %11s %11s\n' "Swap:" "$(human_mb "${st:-0}")" "$(human_mb "${su:-0}")" "$(human_mb "${sf:-0}")"
}

# ---------------------------------------------------------------- acting
SUDO_OK=0
ensure_sudo() {
  if sudo -n true 2>/dev/null; then
    SUDO_OK=1
  elif [[ -t 0 && -t 1 ]]; then
    echo "sudo password needed (for purge / other users' processes):"
    sudo -v && SUDO_OK=1
  fi
}

still_same() { # $1 = pid, $2 = expected comm
  local cur
  cur="$(ps -o comm= -p "$1" 2>/dev/null)" || return 1
  cur="${cur#"${cur%%[![:space:]]*}"}"
  [[ -n "$cur" && "$cur" == "$2" ]]
}

signal_file() { # $1 = signal name, $2 = tab file (pid uid rss reason comm)
  local pid uid rss reason comm
  while IFS=$'\t' read -r pid uid rss reason comm; do
    [[ -z "$pid" ]] && continue
    still_same "$pid" "$comm" || continue
    if [[ "$uid" == "$current_uid" ]]; then
      kill "-$1" "$pid" 2>/dev/null
    elif [[ "$SUDO_OK" == "1" ]]; then
      sudo -n kill "-$1" "$pid" 2>/dev/null
    else
      echo "  skipped pid $pid (uid $uid): needs sudo"
    fi
  done <"$2"
}

count_alive() { # $1 = tab file
  local pid uid rss reason comm n=0
  while IFS=$'\t' read -r pid uid rss reason comm; do
    [[ -n "$pid" ]] && still_same "$pid" "$comm" && n=$((n + 1))
  done <"$1"
  echo "$n"
}

stop_targets() {
  echo
  echo "Sending SIGTERM (waiting up to ${TERM_WAIT_SECONDS}s)..."
  signal_file TERM "$TMP_DIR/targets"
  local waited=0 alive
  while [[ $waited -lt $TERM_WAIT_SECONDS ]]; do
    alive="$(count_alive "$TMP_DIR/targets")"
    [[ "$alive" -eq 0 ]] && break
    sleep 1
    waited=$((waited + 1))
  done
  # Anything still running (same pid, same executable) gets SIGKILL.
  local pid uid rss reason comm
  : >"$TMP_DIR/survivors"
  while IFS=$'\t' read -r pid uid rss reason comm; do
    [[ -z "$pid" ]] && continue
    still_same "$pid" "$comm" && printf '%s\t%s\t%s\t%s\t%s\n' "$pid" "$uid" "$rss" "$reason" "$comm" >>"$TMP_DIR/survivors"
  done <"$TMP_DIR/targets"
  if [[ -s "$TMP_DIR/survivors" ]]; then
    echo "Force-stopping $(wc -l <"$TMP_DIR/survivors" | tr -d ' ') process(es) that ignored SIGTERM..."
    signal_file KILL "$TMP_DIR/survivors"
    sleep 1
  fi
  STILL_ALIVE="$(count_alive "$TMP_DIR/targets")"
  [[ "$STILL_ALIVE" -gt 0 ]] && echo "WARNING: $STILL_ALIVE target process(es) are still running."
  return 0
}

PURGE_STATUS="skipped"
run_purge() {
  if [[ "$DO_PURGE" != "1" ]]; then PURGE_STATUS="disabled"; echo "Purge skipped (--no-purge)."; return 0; fi
  if [[ "$SUDO_OK" != "1" ]]; then
    PURGE_STATUS="no-sudo"
    echo "Purge skipped: sudo needs a password and there is no terminal."
    echo "  Run from an interactive shell (ssh -t), or allow just this command, e.g. a sudoers.d line:"
    echo "  $current_user ALL=(root) NOPASSWD: /usr/sbin/purge"
    return 0
  fi
  echo "Flushing file cache (sudo purge)..."
  sync
  if sudo -n purge; then PURGE_STATUS="ok"; else PURGE_STATUS="failed"; echo "purge failed."; fi
}

# ---------------------------------------------------------------- main
if [[ "$FREE_ONLY" == "1" ]]; then
  print_free_h
  exit 0
fi

echo "free_up_memory v2 on $(hostname -s) as $current_user"
echo "Mode: $([[ "$DRY_RUN" == "1" ]] && echo "dry-run (nothing will be stopped)" || echo "EXECUTE")   Aggressive: $([[ "$AGGRESSIVE" == "1" ]] && echo yes || echo no)"
echo "Stops: apps, AI runtimes, python$([[ "$AGGRESSIVE" == "1" ]] && echo ", user/Homebrew binaries, restartable Apple helpers")."
echo "Keeps: this session, shells/terminals, SSH/tmux, macOS services, VPN/remote tools, Codex, Claude, downloads in progress (hf, ollama pull, pip), keep-list."

read -r B_total B_free B_cached B_app B_wired B_comp B_used B_avail <<<"$(mem_snapshot)"
B_swap="$(swap_used)"; B_pf="$(pressure_free)"
echo
echo "Before: ${B_avail} MB available of ${B_total} MB (free ${B_free}, cache ${B_cached}, app ${B_app}, wired ${B_wired}); swap used ${B_swap}"

if [[ "$SHOW_PROCESSES" == "1" ]]; then
  echo; echo "==== Top memory users (before) ===="; top_consumers 12
fi

snapshot_processes
ANCESTORS="$(compute_ancestors)"
build_targets
leaky_daemons
spotlight_check

echo
echo "==== Processes that $([[ "$DRY_RUN" == "1" ]] && echo "would be" || echo "will be") stopped ===="
show_targets
[[ -n "$LEAK_NOTE" ]] && echo "  $LEAK_NOTE"
[[ -n "$SPOTLIGHT_NOTE" ]] && echo "  $SPOTLIGHT_NOTE"
[[ "$SPOTLIGHT_OFF" == "1" && "$SPOT_ON" == "1" ]] && echo "  Spotlight: will turn indexing off on /System/Volumes/Data (persistent; undo: sudo mdutil -i on /System/Volumes/Data)"
echo "  protected session pids:${ANCESTORS}"

if [[ "$DRY_RUN" == "1" ]]; then
  echo
  echo "Dry run only. Re-run with --yes (-y) to stop these processes$([[ "$DO_PURGE" == "1" ]] && echo " and run sudo purge")."
  echo
  echo "==== free -h (current) ===="
  print_free_h
  exit 0
fi

ensure_sudo
disable_spotlight
STILL_ALIVE=0
TARGET_COUNT="$(wc -l <"$TMP_DIR/targets" | tr -d ' ')"
if [[ "$TARGET_COUNT" -gt 0 ]]; then stop_targets; else echo; echo "Nothing to stop."; fi
run_purge
sleep 2

read -r A_total A_free A_cached A_app A_wired A_comp A_used A_avail <<<"$(mem_snapshot)"
A_swap="$(swap_used)"; A_pf="$(pressure_free)"
print_report
if [[ "$SHOW_PROCESSES" == "1" ]]; then
  echo; echo "==== Top memory users (after) ===="; top_consumers 12
fi

echo
echo "==== free -h (current) ===="
print_free_h

if [[ "$DO_LOG" == "1" && -d "$(dirname "$LOG_FILE")" && -w "$(dirname "$LOG_FILE")" ]]; then
  printf '%s stopped=%s alive=%s purge=%s avail_mb=%s->%s free_mb=%s->%s swap=%s->%s aggressive=%s\n' \
    "$(date '+%Y-%m-%d %H:%M:%S')" "$TARGET_COUNT" "$STILL_ALIVE" "$PURGE_STATUS" \
    "$B_avail" "$A_avail" "$B_free" "$A_free" "$B_swap" "$A_swap" "$AGGRESSIVE" >>"$LOG_FILE"
fi

[[ "$PURGE_STATUS" == "failed" || "$STILL_ALIVE" -gt 0 ]] && exit 1
exit 0
