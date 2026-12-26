"""Whether the gh wrapper (gh-wrapper/gh) is in force in a session.

The SessionStart hook can ask for the wrapper to be first on PATH, but not see whether it
is: another hook or a shell profile may put something before it. So the wrapper itself
leaves a record when it runs as the `gh` that PATH finds, one file per session id holding
its own path, and push-gate.py leaves gh to it only when there is one. The records are in
${XDG_DATA_HOME:-~/.local/share}/ccguard, which protect-files.py keeps from being edited.
"""

import os
import re
import time

WRAPPER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "gh-wrapper", "gh")
RECORDS = os.path.join(
    os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share"),
    "ccguard", "gh-wrapper",
)
KEEP_DAYS = 30


def _record(session):
    ok = isinstance(session, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session)
    return os.path.join(RECORDS, session) if ok else None


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def remember(session, wrapper):
    """Record that `wrapper` ran in this session. Without a record the text check of
    push-gate.py stays in force, so a failure to write one is not an error."""
    path = _record(session)
    if not path or _read(path) == wrapper:
        return
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        os.makedirs(RECORDS, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(wrapper)
        os.replace(tmp, path)
    except OSError:
        pass


def in_force(session):
    """Whether a wrapper that still exists has run as `gh` in this session."""
    path = _record(session)
    wrapper = _read(path) if path else None
    return bool(wrapper) and os.access(wrapper, os.X_OK)


def forget(session):
    """Drop the record of a session that starts (again), and those of long ago. Raises
    OSError when the session's own record stays."""
    path = _record(session)
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            with open(path, "w", encoding="utf-8"):  # an empty record does not count
                pass
    old = time.time() - KEEP_DAYS * 86400
    try:
        for entry in list(os.scandir(RECORDS)):
            if entry.stat(follow_symlinks=False).st_mtime < old:
                os.remove(entry.path)
    except OSError:
        pass  # only leftovers
