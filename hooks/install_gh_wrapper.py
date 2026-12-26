#!/usr/bin/env python3
"""SessionStart: put the gh wrapper first on PATH in Claude's shell, when the user asked for it.

Does nothing unless "gh_wrapper" is true in the ccguard config: the wrapper stands in for a
command the user has installed. A plugin's bin/ folder would come after the user's own PATH,
so the line goes to CLAUDE_ENV_FILE, which Claude Code runs before every Bash command.

Writing the line does not prove that the wrapper is in use (lib/gh_wrapper.py does), so when
it cannot be written, push-gate.py's text check stays in force. Any problem is said once.
"""

import json
import os
import shlex
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

from ccguard_content import Deny, gh_wrapper_enabled  # noqa: E402
from gh_wrapper import RECORDS, WRAPPER, forget  # noqa: E402


def put_first_on_path(env_file):
    line = f'export PATH={shlex.quote(os.path.dirname(WRAPPER))}:"$PATH"\n'
    with open(env_file, "a+", encoding="utf-8") as f:
        f.seek(0)
        text = f.read()
        if line not in text:
            f.write(line if not text or text.endswith("\n") else "\n" + line)


def say(text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                             "additionalContext": f"ccguard: {text}"}}))


def main():
    try:
        session = json.load(sys.stdin).get("session_id")
    except (ValueError, AttributeError):
        session = None
    stale = ""
    try:
        forget(session)
    except OSError as e:
        stale = (f"the record of an earlier start of this session could not be removed "
                 f"({e.__class__.__name__}), so gh posts may go unchecked. Ask the user to "
                 f"check {RECORDS}.")
    try:
        if not gh_wrapper_enabled():
            return 0
        env_file = os.environ.get("CLAUDE_ENV_FILE")
        if not env_file:
            raise Deny("CLAUDE_ENV_FILE is not set.")
        put_first_on_path(env_file)
    except (Deny, OSError) as e:
        reason = str(e) if isinstance(e, Deny) else e.__class__.__name__
        say(stale or f"the gh wrapper is not in use ({reason}). gh posts are checked from the "
                     "command text instead.")
        return 0
    if stale:
        say(stale)
    return 0


if __name__ == "__main__":
    sys.exit(main())
