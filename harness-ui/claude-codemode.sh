#!/bin/sh
# Claude CLI in code mode: the only tool is execute_code from harness-ui/codemode_mcp.py.
#
#   harness-ui/claude-codemode.sh [claude args...]          # run from the folder the file tools may use
#
# Claude CLI's built-in tools (Read, Bash, Edit, ...) are turned off with --tools "", so the model has to do the
# work in JavaScript snippets. The backend (ANTHROPIC_BASE_URL, model) comes from ~/.claude/settings.json as usual.
# Set CODEMODE_ARGS for server options, e.g. CODEMODE_ARGS="--no-web" or CODEMODE_ARGS="--folder ~/notes".
HERE=$(cd "$(dirname "$0")" && pwd)
PY=$(command -v python3 || echo /usr/bin/python3)
SERVER_ARGS=$(printf '"%s"' "$HERE/codemode_mcp.py")
for a in $CODEMODE_ARGS; do SERVER_ARGS="$SERVER_ARGS,$(printf '"%s"' "$a")"; done
CONFIG=$(printf '{"mcpServers":{"codemode":{"command":"%s","args":[%s]}}}' "$PY" "$SERVER_ARGS")
# Tool search would hide execute_code behind a placeholder tool that Qwen sometimes calls by mistake.
export ENABLE_TOOL_SEARCH=false
exec claude --mcp-config "$CONFIG" --strict-mcp-config --tools "" \
  --append-system-prompt "Do all work with the mcp__codemode__execute_code tool: write one JavaScript snippet that calls the tools listed in its description, and print only what you need for the answer." \
  "$@"
