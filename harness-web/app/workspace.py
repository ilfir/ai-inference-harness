"""The folders a chat may use, and the checks that keep them inside the configured workspace roots.

The Mac app picks a folder with the native macOS panel; a container has no such panel, so the UI gets an
in-page folder browser. It only ever offers folders under the configured workspace roots (HARNESS_WORKSPACE_ROOTS,
colon separated, default /workspace), and every choice is checked again on the server: the path is resolved
(symlinks included) and must stay inside a root. The container's own state directory, SSH keys and system paths
are never selectable, whatever the roots say.
"""

import os
from pathlib import Path

DEFAULT_ROOTS = ["/workspace"]

# Never selectable, even under a configured root: the app's state, keys and the operating system.
DENY_PREFIXES = ("/data", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/dev",
                 "/proc", "/sys", "/var", "/tmp", "/opt", "/root", "/run", "/media", "/mnt", "/srv")
DENY_NAMES = {".ssh"}


def data_dir():
    return Path(os.environ.get("HARNESS_DATA") or "/data").resolve()


def roots():
    """The configured workspace roots that exist and are readable; [] when none can be used."""
    configured = [p for p in os.environ.get("HARNESS_WORKSPACE_ROOTS", "").split(":") if p.strip()]
    out = []
    for raw in DEFAULT_ROOTS + configured:
        p = Path(raw.strip()).resolve()
        if p.is_dir() and os.access(p, os.R_OK | os.X_OK) and not denied(p):
            if p not in out:
                out.append(p)
    return out


def denied(p):
    """True when this resolved path must never be selectable."""
    text = str(p)
    if text == "/":
        return True
    if any(text == d or text.startswith(d.rstrip("/") + "/") for d in DENY_PREFIXES):
        return True
    if _under(text, str(data_dir())):
        return True
    return any(part in DENY_NAMES for part in p.parts)


def _under(text, parent):
    return text == parent or text.startswith(parent.rstrip("/") + "/")


def check(path, must_exist=True):
    """Normalise a folder the user picked or typed. Returns the resolved absolute path or raises ValueError.

    The path must be inside a workspace root, must not be under the deny list, and (by default) must be an
    existing readable directory. Symlinks are followed, so a link out of a root is caught.
    """
    if not path or not str(path).strip():
        raise ValueError("no folder given")
    raw = str(path).strip()
    if not raw.startswith("/"):
        raise ValueError("give an absolute path inside the workspace folders")
    p = Path(raw).resolve()
    if denied(p):
        raise ValueError("this folder cannot be used (it is outside the workspace roots or off limits)")
    # Inside a root means: p == root, or the root is an ancestor of p.
    if not any(p == r or r in p.parents for r in roots()):
        raise ValueError("this folder is not inside the workspace roots (ask the administrator to set "
                         "HARNESS_WORKSPACE_ROOTS)")
    if must_exist:
        if not p.is_dir():
            raise ValueError("not a folder: %s" % p)
        if not os.access(p, os.R_OK | os.X_OK):
            raise ValueError("cannot read %s" % p)
    return str(p)


def browse(path=""):
    """One level of the folder browser: the workspace roots when path is empty, else the subfolders of path."""
    if not path:
        rs = roots()
        if not rs:
            raise ValueError("no workspace folders are configured or readable (set HARNESS_WORKSPACE_ROOTS)")
        return {"path": "", "parent": None,
                "dirs": [{"name": str(r), "path": str(r)} for r in rs]}
    p = Path(check(path))
    parent = None
    for r in roots():
        if p == r:
            break
        if r in p.parents:
            parent = str(r)
            break
    dirs = []
    try:
        entries = sorted(p.iterdir(), key=lambda e: e.name.lower())
    except OSError:
        entries = []
    for e in entries:
        try:
            rp = e.resolve()   # symlinks are followed; the resolved path must stay inside a root
            if not rp.is_dir() or denied(rp):
                continue
        except OSError:
            continue
        if not any(rp == r or r in rp.parents for r in roots()):
            continue
        dirs.append({"name": e.name, "path": str(rp)})
    return {"path": str(p), "parent": parent, "dirs": dirs}
