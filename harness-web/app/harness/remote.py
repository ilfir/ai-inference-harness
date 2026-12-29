"""Run harness commands on the inference host over SSH.

The repo's inference/, harness/ and client/ folders are rsynced to the host first, so the host
always runs the same code as this checkout. Nothing listens besides llama-server itself.
"""

import shlex
import subprocess
import sys

from . import config

SYNC_DIRS = ("inference", "harness", "client")


def http_host(host):
    return host.rsplit("@", 1)[-1]


def _local_commit():
    """The commit this code was built from: BUILD_COMMIT (written into the Mac app) or a clean git HEAD; else None."""
    marker = config.REPO / "BUILD_COMMIT"
    if marker.exists():
        return marker.read_text().strip() or None
    try:
        dirty = subprocess.run(["git", "-C", str(config.REPO), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, check=True).stdout.strip()
        if dirty:
            return None
        return subprocess.run(["git", "-C", str(config.REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip() or None
    except (subprocess.CalledProcessError, OSError):
        return None


def _host_has_commit(host, remote_home, commit):
    """True if the host's remote_home is a git checkout whose HEAD contains `commit` (pulling once if it is behind).
    Then the host runs the same or newer code and must not be overwritten by a possibly older copy."""
    home = remote_home.replace("~", "$HOME", 1) if remote_home.startswith("~") else remote_home
    c = shlex.quote(commit)
    script = ('cd "%s" && [ -d .git ] && { git merge-base --is-ancestor %s HEAD 2>/dev/null || '
              '{ GIT_TERMINAL_PROMPT=0 git pull --ff-only -q 2>/dev/null && git merge-base --is-ancestor %s HEAD; }; }'
              % (home, c, c))
    return subprocess.run(["ssh", "-o", "BatchMode=yes", host, script], capture_output=True).returncode == 0


def sync(host, remote_home):
    subprocess.run(["ssh", host, "mkdir -p %s" % remote_home], check=True)
    commit = _local_commit()
    if commit and _host_has_commit(host, remote_home, commit):
        print("host checkout already has %s; not copying files" % commit[:8])
        return
    # *.local.env holds per-machine settings saved by harness-ui on the host: never overwrite or delete it.
    cmd = ["rsync", "-az", "--delete", "--exclude", "__pycache__", "--exclude", ".DS_Store",
           "--exclude", "*.local.env"]
    cmd += [str(config.REPO / d) for d in SYNC_DIRS]
    cmd.append("%s:%s/" % (host, remote_home))
    subprocess.run(cmd, check=True)


def run(host, remote_home, argv, tty=False):
    """Run `python3 -m harness <argv>` on the host, streaming output. Returns the exit code."""
    home = remote_home.replace("~", "$HOME", 1) if remote_home.startswith("~") else remote_home
    inner = 'cd "%s" && AIH_HOME="%s" /usr/bin/python3 -m harness %s' % (
        home, home, " ".join(shlex.quote(a) for a in argv))
    ssh = ["ssh"] + (["-t"] if tty and sys.stdout.isatty() else []) + [host, inner]
    return subprocess.call(ssh)
