# Skills for harness-web

Drop skill folders here (each with a `SKILL.md` carrying `name:` and `description:`
front matter) and they are mounted read-only at `/skills` in the container. Extra
folders can be listed in `HARNESS_SKILLS_DIRS` (colon-separated) on the server.

Skills are code that runs as the server's user with a minimal environment (no password,
API keys or SSH details), but they can still read everything that user can read — the
mounts and /data. Only install skills you trust.

Skills that need macOS (AppleScript, `say`, LaunchAgents) or a visible browser
(Playwright sign-in flows) will not work in the container; the headless Chromium here
has no saved profile and no keychain.
