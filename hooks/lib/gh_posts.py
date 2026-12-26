"""What a `gh` command would post, read from its arguments.

Shared by push-gate.py, which has the arguments as written in the command text, and the
gh wrapper (gh-wrapper/gh), which has them as the shell expanded them. What only one of
the two can know (substitutions, heredocs, stdin) stays with it.
"""

import os
import re
from collections import namedtuple

from ccguard_content import Deny, content_patterns, first_hit, git_out

MAX_FILE = 20 << 20

GH_TEXT = {"pr": {"create", "edit", "comment", "review", "close", "merge", "reopen"},
           "issue": {"create", "edit", "comment", "close", "reopen"},
           "release": {"create", "edit"},
           "gist": {"create", "edit"},
           "repo": {"create", "edit", "sync"},
           "label": {"create", "edit"},
           "variable": {"set"},
           "project": {"create", "edit", "item-create", "item-edit"},
           "alias": {"set", "import"},
           "api": None}
TEXT_FLAGS = {"pr": {"-t", "--title", "-b", "--body", "-c", "--comment", "--subject"},
              "issue": {"-t", "--title", "-b", "--body", "-c", "--comment"},
              "release": {"-t", "--title", "-n", "--notes"},
              "gist": {"-d", "--desc"},
              "repo": {"-d", "--description", "-h", "--homepage"},
              "label": {"-d", "--description"},
              "variable": {"-b", "--body"},
              "project": {"--title", "--body", "-d", "--description", "--readme"},
              "alias": set(),
              "api": set()}
FILE_FLAGS = {"--body-file", "--notes-file", "--input"}
VALUE_FLAGS = {"-R", "--repo", "-B", "--base", "-H", "--head", "--header", "-l", "--label",
               "-a", "--assignee", "-r", "--reviewer", "-m", "--milestone", "-p", "--project",
               "-T", "--template", "-X", "--method", "-q", "--jq", "-t", "--hostname", "--cache",
               "--preview", "-f", "--filename", "-c", "--color", "--target", "--owner",
               "--format", "-A", "--author-email", "--match-head-commit", "--source", "--env"}
API_TEXT = {"-f", "--raw-field"}
API_FIELD = {"-F", "--field"}
API_WRITES = re.compile(r"(^|/)repos/[^/]+/[^/]+/(git/|contents/|merges|branches/|releases|"
                        r"tags|pulls/\d+/merge|merge-upstream)")
GRAPHQL_WRITES = re.compile(r"\b(createRef|updateRefs?|deleteRef|mergePullRequest|mergeBranch|"
                            r"createCommitOnBranch|enablePullRequestAutoMerge|"
                            r"updatePullRequestBranch)\b")


# texts: (option, value) pairs. files: the paths it reads, "-" for stdin.
Post = namedtuple("Post", "group texts files repo endpoint")


def gh_subcommand(args):
    """(group, action) when args post text or change a repository, else None."""
    if not args or args[0] not in GH_TEXT:
        return None
    actions = GH_TEXT[args[0]]
    if actions is None:
        return args[0], ""
    if len(args) > 1 and args[1] in actions:
        return args[0], args[1]
    return None


def writes(args):
    """Whether args post or change something: gh_subcommand(), less a `gh api` that reads."""
    sub = gh_subcommand(args)
    if not sub or sub[0] != "api":
        return bool(sub)
    method, fields = None, False
    for i, a in enumerate(args):
        name, _, value = a.partition("=")
        if a[:2] in ("-f", "-F") or name in ("--raw-field", "--field", "--input"):
            fields = True
        elif a[:2] == "-X" or name == "--method":
            value = a[2:] if a[:2] == "-X" else value
            method = (value or "".join(args[i + 1:i + 2])).lstrip("=").upper()
    return method != "GET" if method else fields


def read_post(args):
    """The Post that args make, or None. Denies what changes a repository like a push."""
    sub = gh_subcommand(args)
    if not sub:
        return None
    group, action = sub
    if (group, action) == ("release", "create"):
        raise Deny("`gh release create` creates a tag and publishes a release. Leave releases "
                   "to the user.")
    if (group, action) == ("repo", "sync"):
        raise Deny("`gh repo sync` updates a branch on the remote. Leave it to the user.")
    if group == "alias":
        raise Deny("`gh alias` defines commands this gate cannot see. Leave aliases to the user.")
    text_flags = TEXT_FLAGS[group]
    if action == "review":  # there `--comment` takes no value: the text is in `--body`
        text_flags = text_flags - {"-c", "--comment"}
    texts, files, repo, endpoint, method, fields = [], [], None, None, None, False
    i = 1 if group == "api" else 2
    while i < len(args):
        a = args[i]
        if a.startswith("--") and "=" in a:
            name, value, step = *a.split("=", 1), 1
        elif len(a) > 2 and a[0] == "-" and a[1] != "-":
            name, value, step = a[:2], a[2:], 1  # -bTEXT
        else:
            name, value, step = a, (args[i + 1] if i + 1 < len(args) else ""), 2
        if group == "api" and name in API_TEXT | API_FIELD:
            fields = True
            field = value.partition("=")[2]
            if name in API_FIELD and field.startswith("@"):
                files.append(field[1:])
            else:
                texts.append((name, field))
        elif name in text_flags:
            texts.append((name, value))
        elif name in FILE_FLAGS or (name == "-F" and group != "api"):
            files.append(value)
        elif name in VALUE_FLAGS:
            if name in ("-R", "--repo"):
                repo = value
            elif name in ("-X", "--method"):
                method = value.upper()
            if step == 2 and value.startswith("-"):
                step = 1  # a boolean spelled like a value flag (`gh pr merge -m -b ...`)
        elif a.startswith("-"):
            step = 1
        else:
            if group == "api" and endpoint is None and " " not in a:
                endpoint = a
            elif group == "gist":
                files.append(a)
            step = 1
        i += step

    if group == "api":
        if API_WRITES.search(endpoint or "") and (fields or (method or "GET") != "GET"):
            raise Deny("This `gh api` call changes refs, contents, merges or releases of a "
                       "repository, the way a push would. Leave it to the user.")
    return Post(group, texts, files, repo, endpoint)


def check_texts(post, texts, cwd, gh_repo=None):
    """Deny when a (where, text) pair of `texts` may not go to the post's destination.
    `gh_repo`: a GH_REPO set for this command."""
    group, endpoint = post.group, post.endpoint
    if group == "api" and (endpoint or "").strip("/") == "graphql":
        if any(re.search(r"\bmutation\b", t) and GRAPHQL_WRITES.search(t) for _, t in texts):
            raise Deny("This GraphQL mutation changes refs or merges pull requests, the way a "
                       "push would. Leave it to the user.")

    repo = post.repo or gh_repo or os.environ.get("GH_REPO")
    m = re.match(r"/?repos/([^/{}]+)/([^/{}]+)", endpoint or "")
    if repo:
        destination = repo if repo.count("/") >= 2 else f"github.com/{repo}"
    elif m:
        destination = f"github.com/{m.group(1)}/{m.group(2)}"
    elif group == "gist":
        destination = "gist.github.com"
    elif group == "api" and not re.match(r"/?repos/\{owner\}/\{repo\}", endpoint or ""):
        destination = ""  # graphql, user, orgs, ...: unknown, so nothing is exempt
    else:
        destination = git_out(cwd, "remote", "get-url", "origin") or ""
    patterns = content_patterns(destination)
    for where, text in texts:
        label = first_hit(text, patterns)
        if label:
            raise Deny(f"The {where} text that `gh {group}` would post matches {label}. "
                       "Rewrite it before posting.")
