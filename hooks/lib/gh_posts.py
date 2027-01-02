"""What a `gh` command would post, read from its arguments the way gh reads them.

Shared by push-gate.py, which has the arguments as written in the command text, and the
gh wrapper (gh-wrapper/gh), which has them as the shell expanded them. What only one of
the two can know (substitutions, heredocs, stdin) stays with it.

The table below says what is NOT sent; everything else is checked. An option or argument
left out of it is therefore checked too, if only without need. tests/check_gh_flags.py
compares the table with the gh that is installed.
"""

import os
import re
from collections import namedtuple
from urllib.parse import unquote, urlsplit

from ccguard_content import SECRET_PATTERNS, Deny, content_patterns, first_hit, git_out

MAX_FILE = 20 << 20

# How the options of an action are read. files: the value names a file whose content is
# sent. attach: the same as `<file>#<text>`. unsent: the value stays here, or only names
# something that exists. bools: no value. fields: `key=value`, and `key=@file` if in files
# too. texts: sent as written; an option in none of these is checked like one (see _parse).
# args: what the arguments without an option are, in order, the last one repeating:
# "target" (a number, URL, branch, ...), "text", "file", "attach", "endpoint" or "unsent".
Action = namedtuple("Action", "texts files attach unsent bools fields args")


def _action(texts="", files="", attach="", unsent="", bools="", fields="", args="target"):
    texts, files, attach, unsent, bools, fields = (
        frozenset(v.split()) for v in (texts, files, attach, unsent, bools, fields))
    return Action(texts, files, attach, unsent, bools | {"--help", "-h"} - texts, fields, args.split())


_BODY = "-b --body"
_TITLE = "-t --title"
_BODY_FILE = "-F --body-file"
_REPO = "-R --repo"
_WEB = "-e --editor -w --web"
_LAST = "--create-if-none --delete-last --edit-last --yes"
_JSON = "--format -q --jq -t --template"  # how `gh project` prints its result

ACTIONS = {
    ("pr", "create"): _action(
        f"{_TITLE} {_BODY} -T --template", f"{_BODY_FILE} --recover", "--attach",
        f"{_REPO} -a --assignee -B --base -H --head -l --label -m --milestone -p --project -r --reviewer",
        f"{_WEB} -d --draft --dry-run -f --fill --fill-first --fill-verbose --no-maintainer-edit"),
    ("pr", "edit"): _action(
        f"{_TITLE} {_BODY}", _BODY_FILE, "--attach",
        f"{_REPO} -B --base -m --milestone --add-assignee --add-label --add-project --add-reviewer "
        "--remove-assignee --remove-label --remove-project --remove-reviewer", "--remove-milestone"),
    ("pr", "comment"): _action(_BODY, _BODY_FILE, "--attach", _REPO, f"{_WEB} {_LAST}"),
    ("pr", "review"): _action(_BODY, _BODY_FILE, "--attach", _REPO,
                              "-a --approve -c --comment -r --request-changes"),
    ("pr", "close"): _action("-c --comment", unsent=_REPO, bools="-d --delete-branch"),
    ("pr", "reopen"): _action("-c --comment", unsent=_REPO),
    ("pr", "merge"): _action(
        f"{_BODY} -t --subject -A --author-email", _BODY_FILE, unsent=f"{_REPO} --match-head-commit",
        bools="--admin --auto -d --delete-branch --disable-auto -m --merge -r --rebase -s --squash"),
    ("pr", "revert"): _action(f"{_TITLE} {_BODY}", _BODY_FILE, unsent=_REPO, bools="-d --draft"),
    ("issue", "create"): _action(
        f"{_TITLE} {_BODY} -T --template", f"{_BODY_FILE} --recover", "--attach",
        f"{_REPO} -a --assignee --blocked-by --blocking -l --label -m --milestone --parent -p --project --type",
        _WEB),
    ("issue", "edit"): _action(
        f"{_TITLE} {_BODY}", _BODY_FILE, "--attach",
        f"{_REPO} --add-assignee --add-blocked-by --add-blocking --add-label --add-project --add-sub-issue "
        "-m --milestone --parent --remove-assignee --remove-blocked-by --remove-blocking --remove-label "
        "--remove-project --remove-sub-issue --type", "--remove-milestone --remove-parent --remove-type"),
    ("issue", "comment"): _action(_BODY, _BODY_FILE, "--attach", _REPO, f"{_WEB} {_LAST}"),
    ("issue", "close"): _action("-c --comment", unsent=f"{_REPO} --duplicate-of -r --reason"),
    ("issue", "reopen"): _action("-c --comment", unsent=_REPO),
    ("issue", "artifact create"): _action(f"{_BODY} --name", _BODY_FILE, "--attach", f"{_REPO} --type",
                                          args="target attach"),
    ("issue", "artifact edit"): _action(f"{_BODY} --name", _BODY_FILE, "--attach",
                                        f"{_REPO} --restore-version"),
    ("discussion", "create"): _action(f"{_TITLE} {_BODY}", _BODY_FILE,
                                      unsent=f"{_REPO} -c --category -l --label"),
    ("discussion", "edit"): _action(f"{_TITLE} {_BODY}", _BODY_FILE,
                                    unsent=f"{_REPO} -c --category --add-label --remove-label"),
    ("discussion", "comment"): _action(_BODY, _BODY_FILE, unsent=_REPO, bools="--delete --edit --yes"),
    ("agent-task", "create"): _action(files="-F --from-file", unsent=f"{_REPO} -b --base -a --custom-agent",
                                      bools="--follow", args="text"),
    ("release", "edit"): _action(
        f"{_TITLE} -n --notes --tag", "-F --notes-file", unsent=f"{_REPO} --target --discussion-category",
        bools="--draft --latest --prerelease --verify-tag"),
    ("gist", "create"): _action("-d --desc -f --filename", bools="-p --public -w --web", args="file"),
    # -a: a file here, or its name in the gist when another file is given; see read_post.
    ("gist", "edit"): _action("-d --desc", unsent="-a --add -f --filename -r --remove", args="target file"),
    ("gist", "rename"): _action(args="target unsent text"),
    ("repo", "create"): _action(
        "-d --description -h --homepage",
        unsent="-g --gitignore --hash-algorithm -l --license -r --remote -s --source -t --team -p --template",
        bools="--add-readme -c --clone --disable-issues --disable-wiki --include-all-branches --internal "
              "--private --public --push", args="text"),
    ("repo", "edit"): _action(
        "-d --description -h --homepage --add-topic",
        unsent="--default-branch --remove-topic --squash-merge-commit-message --visibility",
        bools="--accept-visibility-change-consequences --allow-forking --allow-update-branch "
              "--delete-branch-on-merge --enable-advanced-security --enable-auto-merge --enable-discussions "
              "--enable-issues --enable-merge-commit --enable-projects --enable-rebase-merge "
              "--enable-secret-scanning --enable-secret-scanning-push-protection --enable-squash-merge "
              "--enable-wiki --template"),
    ("repo", "rename"): _action(unsent=_REPO, bools="-y --yes", args="text"),
    ("label", "create"): _action("-d --description", unsent=f"{_REPO} -c --color", bools="-f --force", args="text"),
    ("label", "edit"): _action("-d --description -n --name", unsent=f"{_REPO} -c --color"),
    ("variable", "set"): _action(
        _BODY, "-f --env-file", unsent=f"{_REPO} -e --env -o --org -r --repos -v --visibility", args="text"),
    ("project", "create"): _action("--title", unsent=f"{_JSON} --owner"),
    ("project", "copy"): _action("--title", unsent=f"{_JSON} --source-owner --target-owner", bools="--drafts"),
    ("project", "edit"): _action("--title -d --description --readme", unsent=f"{_JSON} --owner --visibility"),
    ("project", "field-create"): _action("--name --single-select-options", unsent=f"{_JSON} --owner --data-type"),
    ("project", "item-create"): _action("--title --body", unsent=f"{_JSON} --owner"),
    ("project", "item-edit"): _action(
        "--title --body --text --value",
        unsent=f"{_JSON} --owner --date --field --field-id --id --iteration-id --number --project-id "
               "--single-select-option-id --url", bools="--clear"),
    ("api", ""): _action(
        files="--input -F --field", fields="-f --raw-field -F --field",
        unsent="--cache -H --header --hostname -q --jq -X --method -p --preview -t --template",
        bools="--allow-escape-sequences -i --include --paginate --silent --slurp --verbose",
        args="endpoint"),
}
# These change a repository or what is distributed from it, whatever their text says.
REFUSED = {
    ("release", "create"): "`gh release create` creates a tag and publishes a release. Leave releases to the user.",
    ("release", "upload"): "`gh release upload` changes the files of a release. Leave releases to the user.",
    ("repo", "sync"): "`gh repo sync` updates a branch on the remote. Leave it to the user.",
    **{("alias", a): "`gh alias` defines commands this gate cannot see. Leave aliases to the user."
       for a in ("set", "import")},
}
GROUPS = {group for group, _ in {**ACTIONS, **REFUSED}}
OTHER_NAMES = {"agent": "agent-task", "agents": "agent-task", "agent-tasks": "agent-task"}  # of a group
NO_REPOSITORY = {("repo", "create"), *(a for a in ACTIONS if a[0] == "project")}
SAME = {"-R": "--repo", "-o": "--org", "-a": "--add"}  # two names of one option, so that the last one counts
LOCATED = {"pr", "issue", "discussion"}  # groups whose target may be a URL
UNEXPANDED = re.compile(r"[$`]")  # in what the shell has not expanded yet
API_WRITES = re.compile(r"(^|/)repos/[^/]+/[^/]+/(git/|contents/|merges|branches/|releases|"
                        r"tags|pulls/\d+/merge|merge-upstream)")
GRAPHQL_WRITES = re.compile(r"\b(createRef|updateRefs?|deleteRef|mergePullRequest|mergeBranch|"
                            r"createCommitOnBranch|enablePullRequestAutoMerge|"
                            r"updatePullRequestBranch)\b")
IN_URL = re.compile(r"https?://([^/\s]+)/([^/\s]+)/([^/\s?#]+)", re.I)
REMOTE = re.compile(r"(.+)\s+(.+)\s+\((push|fetch)\)")  # a line of `git remote -v`
RANK = {"upstream": 0, "github": 1, "origin": 2}  # the order in which gh takes remotes, then any other


# texts: (option, value) pairs. files: the paths it reads, "-" for stdin. targets: what it
# is about, as given. values: those of the other options by long name, the last of each.
# unsure: there is an option the table lacks, so one of the targets may be its value.
Post = namedtuple("Post", "group action texts files targets values unsure")


def _command(args):
    """((group, action), index of each word of it in args), or (None, []). Options may come
    before these words; gh takes the word after one it does not know here for its value."""
    names, at, i = [], [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if not a:
            i += 1
            continue
        if a.startswith("-"):
            alone = a in ("--help", "--version") or "=" in a or (a[1:2] != "-" and len(a) != 2)
            i += 1 if alone else 2
            continue
        names.append(OTHER_NAMES.get(a, a) if not names else a)
        at.append(i)
        if names[0] not in GROUPS:
            break
        action = " ".join("create" if n == "new" else n for n in names[1:])
        if (names[0], action) in ACTIONS or (names[0], action) in REFUSED:
            return (names[0], action), at
        if len(names) > 1 and names[1:] != ["artifact"]:
            break
        i += 1
    return None, []


def gh_subcommand(args):
    """(group, action) when args post text or change a repository, else None."""
    return _command(args)[0]


def split_attached(value, cwd):
    """(file, text) of `<file>#<text>`, as gh splits it: the longest file that exists."""
    ends = [len(value), *(m.start() for m in reversed(list(re.finditer("#", value))) if m.start())]
    for end in ends:
        if os.path.exists(os.path.join(cwd, value[:end])):
            break
    else:
        end = ends[1] if len(ends) > 1 else ends[0]
    return value[:end], value[end + 1:]


def _parse(action, args):
    """[(option, value)] in order; an argument without an option has None for the option,
    and an option without a value has None for the value (`--draft=false` is then the option)."""
    takes = action.texts | action.files | action.attach | action.unsent | action.fields
    found, i = [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            return found + [(None, b) for b in args[i:]]
        if a == "-" or not a.startswith("-"):
            found.append((None, a))
            continue
        after = args[i] if i < len(args) else None
        if a.startswith("--"):
            name, given, value = a.partition("=")
            if name in action.bools:
                found.append((a, None))
            elif given:
                found.append((name, value))
            else:
                # The word after an option this table lacks may be its text or the next
                # option, so it is read as both.
                found.append((name, after or ""))
                i += name in takes
            continue
        letters, sure = a[1:], True
        while letters:  # -dF file, -dbTEXT, -d=false
            name, letters = "-" + letters[0], letters[1:]
            if name in action.bools:
                found.append((name, None))
                if letters.startswith("="):
                    break
            elif name in takes:
                found.append((name, letters.removeprefix("=") if letters else after or ""))
                i += sure and not letters
                break
            else:
                found.append((name, letters or after or ""))
                sure = False  # what follows may be its value, so it takes no word with it
    return found


def _options(args):
    """(group, action), its Action and its options, or None when args are not a post."""
    sub, at = _command(args)
    if sub not in ACTIONS:
        return None
    action = ACTIONS[sub]
    return sub, action, _parse(action, [a for i, a in enumerate(args) if i not in at])


def _method(action, options):
    """The method of a `gh api` call."""
    given = [v.upper() for k, v in options if k in ("-X", "--method")]
    return given[-1] if given else "POST" if any(
        k in action.fields or k == "--input" for k, _ in options) else "GET"


def writes(args):
    """Whether args post or change something: gh_subcommand(), less a `gh api` that reads."""
    sub = gh_subcommand(args)
    if not sub or sub[0] != "api":
        return bool(sub)
    _, action, options = _options(args)
    return _method(action, options) != "GET"


def read_post(args, cwd="."):
    """The Post that args make, or None. Denies what changes a repository like a push."""
    sub = gh_subcommand(args)
    if not sub:
        return None
    if sub in REFUSED:
        raise Deny(REFUSED[sub])
    _, action, options = _options(args)
    texts, files, targets, values, count = [], [], [], {}, 0

    def attach(where, value):
        path, text = split_attached(value, cwd)
        files.append(path)
        texts.append((where, text or os.path.basename(path)))

    for name, value in options:
        if name is None:
            kind = action.args[min(count, len(action.args) - 1)]
            count += 1
            if kind == "text":
                texts.append(("argument", value))
            elif kind == "file":
                files.append(value)
                if value != "-":
                    texts.append(("file name", os.path.basename(value)))
            elif kind == "attach" and not re.match(r"https?://", value):
                attach("argument", value)
            elif kind == "attach":
                texts.append(("argument", value))
            elif kind != "unsent":
                targets.append(value)
        elif value is None:
            continue
        elif name in action.fields:
            field = value.partition("=")[2]
            if name in action.files and field.startswith("@"):
                files.append(field[1:])
            else:
                texts.append((name, field))
        elif name in action.files:
            files.append(value)
        elif name in action.attach:
            attach(name, value)
        elif name in action.unsent:
            values[SAME.get(name, name)] = value
        else:
            texts.append((name, value))

    if sub == ("gist", "edit") and values.get("--add"):
        name = values["--add"]  # cut only when that hides no substitution from the gate
        texts.append(("file name", name if UNEXPANDED.search(name) else os.path.basename(name)))
        files = files if any(files) else [name]
    named = {k for k, _ in options}
    help_only = named & {"-h", "--help"} and not any(k and k.startswith("--help=") for k in named)
    if not help_only and not any(files) and (sub == ("gist", "create") or (
            sub == ("variable", "set") and not any(v for k, v in options if k in ("-b", "--body")))):
        files = ["-"]  # read without being asked to
    if sub[0] == "api" and any(map(API_WRITES.search, targets)) and _method(action, options) != "GET":
        raise Deny("This `gh api` call changes refs, contents, merges or releases of a "
                   "repository, the way a push would. Leave it to the user.")
    known = frozenset().union(*action[:-1])
    unsure = any(k.partition("=")[0] not in known for k in named if k)
    return Post(*sub, texts, files, targets, values, unsure)


def _full(repo):
    return repo if repo.count("/") >= 2 else f"github.com/{repo}"


def _of_endpoint(endpoint):
    """The destination of a `gh api` endpoint, None for the current repository."""
    m = re.match(r"/?repos/([^/{}]+)/([^/{}]+)", endpoint)
    if m:
        return f"github.com/{m.group(1)}/{m.group(2)}"
    if re.match(r"/?repos/\{owner\}/\{repo\}", endpoint):
        return None
    return endpoint if UNEXPANDED.search(endpoint) else ""  # graphql, user, orgs, ...


def _host(url):
    """The host of a remote's URL, None when gh takes it for no repository (a path, ...)."""
    if ":" in url and "\\" not in url and not re.match(r"(ssh|git|https?|ftps?|file|git\+(ssh|https)):", url):
        url = "ssh://" + url.replace(":", "/", 1)
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    return host.removeprefix("www.") if host and unquote(parts.path).strip("/").count("/") == 1 else None


def _current(post, cwd):
    """Where a post goes that names no repository: the remote gh takes when it cannot ask, or
    all it may take when that cannot be told from here."""
    urls, chosen, found = {}, {}, []
    for m in map(REMOTE.match, (git_out(cwd, "remote", "-v") or "").splitlines()):
        if m:
            urls.setdefault(m.group(1), {})[m.group(3)] = m.group(2)
    # what `gh repo set-default` wrote: "base" for the remote itself, or a repository
    for line in (git_out(cwd, "config", "--get-regexp", r"^remote\..*\.gh-resolved$") or "").splitlines():
        key, _, value = line.partition(" ")
        chosen[key.split(".")[1]] = value
    for name, by_use in urls.items():
        url = next((u for u in (by_use.get("fetch"), by_use.get("push")) if u and _host(u)), None)
        if url:
            value = chosen.get(name)
            repo = url if value == "base" else value and "/".join([_host(url), *value.split("/")[-2:]])
            found.append((RANK.get(name.lower(), len(RANK)), url, repo))
    if not found:  # gh will fail
        return [u for by_use in urls.values() for u in by_use.values()] or [""]
    picked = [(rank, repo) for rank, _, repo in found if repo]
    if len({_host(url) for _, url, _ in found}) > 1:  # gh leaves out hosts it is not logged in to
        return [url for _, url, _ in found] + [repo for _, repo in picked]
    first = [url for rank, url, _ in found if rank == min(r for r, _, _ in found)]
    picked = [repo for rank, repo in picked if rank == min(r for r, _ in picked)]
    if post.group == "variable":  # the one group that does not look at the choice
        return picked + first
    return picked or first


def _named(post, gh_repo):
    """The destinations the command names, and whether it may also go to the current repository."""
    if post.group == "gist":
        return ["gist.github.com"], False
    if (post.group, post.action) in NO_REPOSITORY or post.values.get("--org"):
        return [""], False
    repo = post.values.get("--repo") or gh_repo or os.environ.get("GH_REPO")
    if post.group == "api":
        places = [_of_endpoint(t) for t in post.targets or [""]]
    elif (post.group, post.action) == ("repo", "edit"):
        places, repo = [_full(t) for t in post.targets], None  # it does not look at GH_REPO
    elif post.group in LOCATED:
        urls = [(t, IN_URL.match(t)) for t in post.targets]  # a variable may be a URL
        places = ["/".join(m.groups()) if m else t if UNEXPANDED.search(t) else None for t, m in urls]
    else:
        places = []
    found = [p for p in places if p is not None]
    if found and None not in places and not post.unsure:
        return found, False
    return [*found, *([_full(repo)] if repo else [])], not repo


def destinations(post, cwd, gh_repo=None):
    """Where a post may go, each as host/owner/repository or a remote's URL. "" = unknown, and
    so is one with a variable in it. `gh_repo`: a GH_REPO set for this command."""
    named, current = _named(post, gh_repo)
    return named + (_current(post, cwd) if current else [])


def _how_to_name(post, cwd, destination, gh_repo):
    """What to add to a denial when gh picked the destination from several remotes."""
    if destination in _named(post, gh_repo)[0] or len((git_out(cwd, "remote") or "").split()) < 2:
        return ""
    how = {"api": "`repos/<owner>/<repo>/...` as the endpoint", "repo edit": "`gh repo edit <owner>/<repo>`"}
    order = ("`upstream`, `github` or `origin`, in that order, whatever was chosen with `gh repo "
             "set-default` (ccguard checks that one too)" if post.group == "variable" else
             "the one chosen with `gh repo set-default`, else `upstream`, `github` or `origin`, in that order")
    return (f" The command names no repository, so gh takes one of the remotes: {order}. If another "
            "one is meant, name it: " + (how.get(post.group) or how.get(f"{post.group} {post.action}")
                                         or "`-R <owner>/<repo>`") + ".")


def names_repository_in_variable(post, cwd, gh_repo=None):
    return any(UNEXPANDED.search(d) for d in destinations(post, cwd, gh_repo))


def check_texts(post, texts, cwd, gh_repo=None):
    """Deny when a (where, text) pair of `texts` may not go to one of the destinations."""
    group = post.group
    if group == "api" and any(t.strip("/") == "graphql" for t in post.targets):
        if any(re.search(r"\bmutation\b", t) and GRAPHQL_WRITES.search(t) for _, t in texts):
            raise Deny("This GraphQL mutation changes refs or merges pull requests, the way a "
                       "push would. Leave it to the user.")
    for destination in dict.fromkeys(destinations(post, cwd, gh_repo)):
        patterns = content_patterns("" if UNEXPANDED.search(destination) else destination)
        for where, text in texts:
            label = first_hit(text, patterns)
            if label:
                everywhere = label in dict(SECRET_PATTERNS)
                raise Deny(f"The {where} text that `gh {group}` would post matches {label}. "
                           "Rewrite it before posting."
                           + ("" if everywhere else _how_to_name(post, cwd, destination, gh_repo)))
