#!/usr/bin/env python3
"""Compare the table of hooks/lib/gh_posts.py with the gh that is installed.

Run: python3 tests/check_gh_flags.py   (exit 0 = they agree; needs gh, sends nothing)

Not part of the self-tests, since the answer depends on the version of gh. Run it when gh
has a new version: it names options the table lacks or reads the wrong way, other names of
a post, and commands that look like a post and are in neither list.
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "lib"))

from gh_posts import ACTIONS, OTHER_NAMES, REFUSED, gh_subcommand  # noqa: E402

COMMAND = re.compile(r"^#{2,4} gh ([a-z-]+(?: [a-z-]+)*)")
OPTION = re.compile(r"^ +(?:(-\w), )?(--[\w-]+)(\[=true\|false\])?(?: (\S+))?(?:\s{2,}|$)")
SENDS = re.compile(r"^--(title|body|notes|desc|comment|subject|text|readme|message|name|value|(raw-)?field$|attach)")
# Looked at and left out: they read, name a local thing, send a secret that is meant to be
# sent, a key, or inputs of a workflow.
LEFT_OUT = {"codespace", "extension", "gpg-key add", "ssh-key add", "repo deploy-key add", "secret set",
            "workflow run", "repo fork", "release verify", "issue develop", "run download",
            "search", "project item-list"}


def reference():
    """{command: (its options as (short, long, takes a value), its other names)}"""
    out = subprocess.run(["gh", "reference"], capture_output=True, text=True, check=True, timeout=60).stdout
    commands, options, names, aliases = {}, [], [], False
    for line in out.splitlines():
        m = COMMAND.match(line)
        if m:
            options, names, aliases = [], [], False
            commands[m[1]] = (options, names)
        elif line.strip() in ("Aliases", "ALIASES"):
            aliases = True
        elif aliases and line.strip().startswith("gh "):
            names += [n.strip()[3:] for n in line.split(",")]
        elif OPTION.match(line):
            m = OPTION.match(line)
            options.append((m[1], m[2], not m[3]))
    return commands


def main():
    commands, problems = reference(), []
    for (group, action), read in ACTIONS.items():
        name = f"{group} {action}".strip()
        if name not in commands:
            problems.append(f"gh has no `{name}`")
            continue
        options, _ = commands[name]
        with_value = read.texts | read.files | read.attach | read.unsent | read.fields
        known = {n for short, long, _ in options for n in (short, long) if n}
        for short, long, takes in options:
            for n in filter(None, (short, long)):
                if n not in (with_value if takes else read.bools):
                    problems.append(f"{name}: {n} {'takes a value' if takes else 'takes no value'} in gh")
        problems += [f"{name}: gh has no {n}" for n in sorted((with_value | read.bools) - known)
                     if n not in ("--help", "-h", "-R", "--repo")]
    for name, (options, names) in commands.items():
        known = gh_subcommand(name.split())
        for other in names:
            if gh_subcommand(other.split()) != known:
                problems.append(f"`gh {other}` is read as {gh_subcommand(other.split())}, `gh {name}` as {known}")
        sends = sorted(long for _, long, takes in options if takes and SENDS.match(long))
        if sends and not known and not any(name.startswith(n) for n in LEFT_OUT):
            problems.append(f"`gh {name}` is not checked and has {' '.join(sends)}")
    print("\n".join(problems) or "no difference")
    print(f"{len(ACTIONS)} posts, {len(REFUSED)} refused, {len(OTHER_NAMES)} other names of a group, "
          f"{len(commands)} commands and {sum(len(o) for o, _ in commands.values())} options of gh looked at")
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())
