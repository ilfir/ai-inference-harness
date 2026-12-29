# SSH keys for harness-web (SSH mode only)

Put the private key you use to reach the inference host in this folder, e.g.
`secrets/id_ed25519`, and point `HARNESS_SSH_KEY` at it in `.env` (or uncomment the
volume line in `docker-compose.yml`). The key is mounted read-only and copied to
`/data/ssh/id_key` at mode 600 when the container starts.

This folder is git-ignored except for this file. Never commit a private key, and never
paste one into the web UI — the server has no route that accepts key material.
