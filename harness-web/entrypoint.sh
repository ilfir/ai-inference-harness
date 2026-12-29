#!/bin/sh
# harness-web container entrypoint: prepare /data and the SSH bits, then run the server (as CMD).
# Runs as the non-root "harness" user (see Dockerfile); tini is the entrypoint above this script.
set -eu

DATA="${HARNESS_DATA:-/data}"
export HOME="${HOME:-$DATA/home}"

if ! mkdir -p "$DATA" "$DATA/ssh" "$HOME/.ssh" 2>/dev/null; then
    echo "harness-web: cannot write to $DATA." >&2
    echo "Fix its ownership (README: 'Backup, upgrade and troubleshooting') or use a named volume." >&2
    exit 1
fi
chmod 700 "$DATA" "$DATA/ssh" "$HOME" "$HOME/.ssh" 2>/dev/null || true

# The SSH private key is mounted read-only; ssh refuses a key it does not own or that is group/world
# readable, and the mount cannot be chowned from here, so keep a private copy at mode 600.
if [ -f /run/secrets/id_key ]; then
    cp /run/secrets/id_key "$DATA/ssh/id_key"
    chmod 600 "$DATA/ssh/id_key"
fi

# One SSH config for every ssh invocation (the server's own, and the ones `remote.sync` runs for the
# "Install or update harness on host" button): known_hosts under /data, a new host key is accepted
# once and a changed one is refused, and nothing ever prompts.
{
    echo "Host *"
    echo "    UserKnownHostsFile $DATA/ssh/known_hosts"
    echo "    StrictHostKeyChecking accept-new"
    echo "    BatchMode yes"
    echo "    ConnectTimeout 8"
    [ -f "$DATA/ssh/id_key" ] && echo "    IdentityFile $DATA/ssh/id_key"
} > "$HOME/.ssh/config"
chmod 600 "$HOME/.ssh/config"
touch "$DATA/ssh/known_hosts"
chmod 600 "$DATA/ssh/known_hosts"

exec "$@"
