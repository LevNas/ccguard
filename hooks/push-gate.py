#!/usr/bin/env python3
"""PreToolUse(Bash) guard — keep the pre-push gate in force, and gate gh posts.

What a git push updates and sends is checked by the git pre-push gate
(pre_push_gate.py, installed by install_git_hooks.py), which sees the refs
git resolved, however the command was written. This hook makes sure that
gate runs:

- denies skipping hooks (`--no-verify` on a git command), writing
  core.hooksPath (reading it is fine), clearing CLAUDECODE (the gate acts
  only when it is 1) or the environment around git, overriding HOME /
  XDG_CONFIG_HOME / GIT_CONFIG_* around a push, `git send-pack`, a push
  through sudo, and writes to the ccguard config or plugin;
- before every Bash command, rewrites the ccguard git hooks where they
  differ from this version's text (lib/git_hooks.py), and denies that one
  command unless the only difference was the gate path in pre-push or the
  directory was missing. While the hooks cannot be restored, commands that
  mention git are denied. A command that pushes and shows any sign of
  writing to the hooks is denied, since the restore runs before it. What
  remains open: a hooks write that does not name them (a glob, `cd` in
  parts) with a push in the same command, and a delayed or background
  writer started before the push;
- denies a git push from a repository where core.hooksPath does not point
  at the ccguard hooks directory (not set yet, or the repository sets its
  own).

gh has no such hook, so its posts are checked here: titles, bodies, notes,
comments, descriptions and fields of `gh pr|issue|release|gist|repo|label|
variable|project|api`, and the files, redirected files and heredocs they
read, against the content patterns of lib/ccguard_content.py. Text the
shell would produce by command substitution (`$(...)` or backticks outside
single quotes) and stdin from a pipe cannot be read first and are denied;
`--body "$(cat <<'EOF' ... EOF)"` is read from the heredoc, and stdin from
the post's own heredoc or a plain `cat <<EOF |` before it. A gh post
wrapped in another command is denied. `gh release create` (a tag),
`gh repo sync`, `gh alias set`, and `gh api` writes to refs, contents,
merges and releases (REST, or GraphQL ref and merge mutations) are denied:
they change a repository the way a push would. `gh pr merge` is left to the
permission rules (ask).

With "gh_wrapper" on in the config, and proof that the wrapper is the `gh` in
use in this session (lib/gh_wrapper.py), those checks are the wrapper's
(gh-wrapper/gh), which sees what the shell expanded. Here is then denied only
a gh post that would not go through it: gh by its path, PATH or HOME changed,
or a command that runs it elsewhere (sudo, nix, ssh, a login shell).

`bash -c`, `sh -c` and `eval` strings, and what a command substitution runs,
are checked like the command itself. The guard is for a cooperating
agent: it stops mistakes and shortcuts, not a determined attempt to defeat
it. Server-side branch protection and push protection remain the real
guarantee for a public repository.

Fails closed: for a command that pushes or posts, anything that cannot be
checked is denied. Other commands are never touched.

Exit 2 denies the tool call (stderr goes back to Claude); exit 0 allows it.
"""

import json
import os
import re
import shlex
import sys
from collections import namedtuple
from itertools import takewhile
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

import gh_wrapper  # noqa: E402
import git_hooks  # noqa: E402
from ccguard_content import Deny, gh_wrapper_enabled, git_out, set_budget  # noqa: E402
from gh_posts import MAX_FILE, check_texts, gh_subcommand, read_post, writes  # noqa: E402

GIT_HOOKS = git_hooks.TARGET
MAX_DEPTH = 3

PUNCT = ";&|<>()\n"
OPERATOR = re.compile(r"&>>?|<<<|<<|<&|<>|<\(|<|>>|>&|>\||>\(|>|[;&|()\n]")
ANSI_QUOTE = re.compile(r"\$'(?:[^'\\]|\\.)*'", re.S)  # in $'...', \' does not end it
BLANK = " \t\n;&|()<>"  # after one of these, unquoted, a new word starts
ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.S)
PREFIXES = {"!", "{", "}", "if", "then", "else", "elif", "do", "while", "until",
            "time", "command", "builtin", "nohup", "exec"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
SWITCH_USER = {"sudo", "doas", "su", "runuser", "pkexec"}
HEREDOC = re.compile(r"(?<!<)<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
HEREDOC_READ = re.compile(r"CCGUARD_HEREDOC(\d+)")  # stands for a heredoc whose body was read
HEREDOC_CAT = re.compile(r"\$\(\s*cat\s+<<-?\s*['\"]?\w+['\"]?\s*\)\s*", re.S)

GIT = re.compile(r"\bgit\b")
CLEARS_CLAUDECODE = re.compile(r"\bCLAUDECODE\s*\+?=|-u\s*['\"]?CLAUDECODE\b|"
                               r"\b(unset|export|declare|typeset|readonly|local|read|mapfile|"
                               r"readarray|for|printf)\b[^\n]*\bCLAUDECODE\b|"
                               r"\benv\s+((-\S+|\w+=\S*)\s+)*(-i|--ignore-environment|-)(\s|$)")
CONFIG_ENV = re.compile(r"\b(HOME|XDG_CONFIG_HOME|GIT_CONFIG_GLOBAL|GIT_CONFIG_SYSTEM|"
                        r"GIT_CONFIG_NOSYSTEM|GIT_CONFIG_PARAMETERS|GIT_CONFIG_COUNT|"
                        r"GIT_CONFIG_KEY_\d+|GIT_CONFIG_VALUE_\d+)=|"
                        r"(-u\s+|unset\s+)(HOME|XDG_CONFIG_HOME)\b")
# The config, the records of the gh wrapper and the plugin have no content to compare
# with, so commands that mention them are checked as text. The hooks directory is compared with its content before
# every command (restore_hooks), so its text check is left only for a command that also
# pushes.
TEXT_PROTECTED = re.compile(r"ccguard/push-gate\.json|plugins/cache/[^/\s]+/ccguard/|"
                            r"ccguard/gh-wrapper|share/ccguard\b[\s\S]*\bgh-wrapper")
PROTECTED_PATHS = re.compile(TEXT_PROTECTED.pattern + r"|ccguard/git-hooks")
# Any sign of the hooks directory, also when reached by `cd` or a variable.
HOOKS_HINT = re.compile(r"git-hooks|share/ccguard|XDG_DATA_HOME")
# Any `>` counts as a write next to a protected path. That rule also covers writers no
# list names (`git config --file`, `sort -o`, `sed w`, ...); every exemption tried for it
# (`2>&1`, `/dev/null`, `/tmp` targets) let such writers through in review. The words
# below catch writes that need no `>`.
WRITES = re.compile(r">|\b(tee|rm|rmdir|mkdir|chmod|chown|mv|cp|ln|link|truncate|install|dd|"
                    r"unlink|shred|touch|patch|ed|ex|vi|vim|nvim|curl|wget|rsync|scp|tar|unzip|"
                    r"cpio|sponge|awk|gawk|python3?|perl|ruby|node|php|lua|tclsh)\b|"
                    r"\bsed\b[^\n]*\s(-[a-zA-Z]*i|--in-place)|\bsort\b[^\n]*\s-o|"
                    r"\bfind\b[^\n]*\s-(delete|exec|execdir|ok|okdir|fprint\w*|fls)\b|"
                    r"\bgit\b[^\n]*\s(apply|am|config)\b")


# ------------------------------------------------------------------ parsing

def split_heredocs(command, first=0):
    """The command without heredoc bodies, and a (body, expands) for each; `expands`: the
    delimiter is not quoted, so the shell runs the substitutions in the body. The operator
    of heredoc n becomes `<<CCGUARD_HEREDOCn`, counted from `first`."""
    lines = command.split("\n")
    kept, found = [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        i += 1
        for m in HEREDOC.finditer(line):
            dash, quote, delim = m.groups()
            j, body = i, []
            while j < len(lines) and (lines[j].lstrip("\t") if dash else lines[j]) != delim:
                body.append(lines[j])
                j += 1
            if j >= len(lines):  # no terminator: keep the rest as commands
                break
            mark = f"<<CCGUARD_HEREDOC{first + len(found)}"
            kept[-1] = kept[-1].replace(m.group(0), mark, 1)
            found.append(("\n".join(body), not quote))
            i = j + 1
    return "\n".join(kept), found


def comment_end(text, i):
    """End of the comment that starts at i."""
    end = text.find("\n", i)
    return len(text) if end < 0 else end


def paren_in_word(text, i):
    """Whether the parenthesis at i is part of a word that goes on after its `)`:
    `$(...)`, `<(...)`, `>(...)` or `a=(...)`, not a subshell."""
    return i > 0 and text[i - 1] in "$<>="


def paren_at_command(text, i):
    """Whether the parenthesis at i is where a command starts: a subshell, not a pattern."""
    before = text[max(0, i - 200):i]
    last = before.rstrip()
    if last.endswith((";;", ";&", ";|")):  # the next pattern of a case
        return False
    return not last or last[-1] in ";&|(" or "\n" in before[len(last):]


def closing_paren(text, i):
    """Index of the `)` that closes a parenthesis opened just before i; the end of the
    text when there is none. Parentheses in quotes and comments do not count."""
    quote, word, n = None, False, len(text)  # word: a `#` here would be part of a word
    braces = 0  # how many `${` are open; a `#` in one starts no comment
    while i < n:
        c, start = text[i], i
        if quote == "'":
            quote = None if c == "'" else quote
        elif c == "\\":
            i += 1
        elif not quote and ANSI_QUOTE.match(text, i):
            i = ANSI_QUOTE.match(text, i).end() - 1
        elif c == "$" and text.startswith("(", i + 1):
            i = closing_paren(text, i + 2)
        elif quote == '"':
            quote = None if c == '"' else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            i = closing_paren(text, i + 1)
        elif c == ")":
            return i
        elif c == "$" and text.startswith("{", i + 1):
            braces += 1
        elif c == "}" and braces:
            braces -= 1
        elif c == "#" and not word and not braces:
            i = comment_end(text, i) - 1
        word = c not in BLANK or (c == "(" and paren_in_word(text, start))
        i += 1
    return n


def substitutions(text, heredoc=False):
    """(position, body) of each command substitution that segments() leaves inside a
    word: `$(...)` in double quotes, and backticks. An unquoted `$(...)` is split at its
    parentheses there, so only what is nested in it is returned. Also the text with its
    comments blanked, except where the `#` may not start one: a blanked command is not
    checked. `heredoc`: the text is a heredoc body, where quotes mean nothing."""
    out, i, quote, n = [], 0, '"' if heredoc else None, len(text)
    word, braces, parens, plain = False, 0, [], text  # word, braces: as in closing_paren
    subshell_end = -1
    while i < n:
        c = text[i]
        if quote == "'":
            if c == "'":
                quote = None
        elif c == "\\":
            i += 1
        elif not quote and ANSI_QUOTE.match(text, i):
            i = ANSI_QUOTE.match(text, i).end() - 1
        elif c == "`":
            j = text.find("`", i + 1)
            j = n if j < 0 else j
            out.append((i, text[i + 1:j]))
            i = j
        elif quote == '"':
            if c == "$" and text.startswith("(", i + 1):
                j = closing_paren(text, i + 2)
                out.append((i, text[i + 2:j]))
                i = j
            elif c == '"' and not heredoc:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "(":
            parens.append(i)
        elif c == "$" and text.startswith("{", i + 1):
            braces += 1
        elif c == "}" and braces:
            braces -= 1
        elif c == "#" and not word and not braces:
            end = comment_end(text, i)
            if not parens and (i == 0 or text[i - 1] in " \t\n;&|" or subshell_end == i - 1):
                plain = plain[:i] + " " * (end - i) + plain[end:]
            i = end - 1
        word = c not in BLANK
        if c == ")" and parens:
            opened = parens.pop()
            word = paren_in_word(text, opened)
            subshell_end = i if paren_at_command(text, opened) else -1
        i += 1
    return out, plain


# words: the command, redirections removed. inputs: files it reads by `<`. stdin: what the
# last redirection of its stdin names: "file", "heredoc" (one whose body was read), "other"
# or None. piped: it follows a `|`. end: the position in the text where it ends.
Segment = namedtuple("Segment", "words inputs stdin piped end")


def segments(command):
    """Yield a Segment per simple command. No line continuations or comments in `command`:
    an apostrophe in a comment would be read as a quote."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=PUNCT)
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""  # shlex would start one at any `#`; substitutions() blanks them
    words, inputs, stdin, piped, target, fd0 = [], [], None, False, None, False
    while True:
        # Where the token before ended: one past its last character when an operator
        # follows at once, else past the blank after it.
        pos = lexer.instream.tell()
        tok = lexer.get_token()
        if tok is None:
            break
        if target is not None:
            if target in ("<", "<>"):
                inputs.append(tok)
            if fd0:
                stdin = ("file" if target in ("<", "<>") else
                         "heredoc" if target == "<<" and HEREDOC_READ.fullmatch(tok) else "other")
            target = None
            continue
        if tok and all(c in PUNCT for c in tok):
            fd = None
            if words and words[-1].isdigit() and command[pos - 1] in "<>":
                fd = words.pop()  # the fd of 2>&1
            for op in OPERATOR.findall(tok):  # a run such as `;<` is one token
                if op in ("<(", ">("):
                    target = None
                elif "<" in op or ">" in op:
                    target, fd0 = op, op[0] == "<" and fd in (None, "0")
                else:
                    if words:
                        yield Segment(words, inputs, stdin, piped, pos)
                        piped = tok.strip() in ("|", "|&")
                    words, inputs, stdin, target = [], [], None, None
            continue
        if tok:
            words.append(tok)
    if words:
        yield Segment(words, inputs, stdin, piped, len(command) + 1)


def name_of(word):
    """The command a word names: `git` for /usr/bin/git or `git (backtick)."""
    return os.path.basename(word.strip("`"))


def command_words(words):
    """(assignments, words) with assignments, keywords and option-less wrappers dropped."""
    assigns, i = {}, 0
    while i < len(words):
        w = words[i]
        m = ASSIGN.fullmatch(w)
        if m:
            assigns[m.group(1)] = m.group(2)
            i += 1
        elif w in PREFIXES:
            i += 1
        elif w == "env":
            i += 1
            while i < len(words) and (words[i].startswith("-") or ASSIGN.fullmatch(words[i])):
                m = ASSIGN.fullmatch(words[i])
                if m:
                    assigns[m.group(1)] = m.group(2)
                i += 1
        else:
            break
    return assigns, words[i:]


def split_git(words, cwd):
    """(working dir, global options, subcommand, args) of a git invocation."""
    opts, i = [], 1
    while i < len(words):
        w = words[i]
        if w == "-C" and i + 1 < len(words):
            cwd = os.path.join(cwd, os.path.expanduser(words[i + 1]))
            i += 2
        elif w in ("-c", "--git-dir", "--work-tree", "--namespace", "--config-env") and i + 1 < len(words):
            opts += words[i:i + 2]
            i += 2
        elif w.startswith("-"):
            opts.append(w)
            i += 1
        else:
            return cwd, opts, w, words[i + 1:]
    return cwd, opts, None, []


# ---------------------------------------------------------------------- git

MESSAGE_VALUES = {"-m", "--message", "-F", "--file", "-C", "-c", "--reuse-message",
                  "--reedit-message", "-t", "--template", "--fixup", "--squash"}
CONFIG_WRITE_FLAGS = {"--unset", "--unset-all", "--add", "--replace-all", "--edit", "-e",
                      "--rename-section", "--remove-section"}
CONFIG_READ_FLAGS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"}
CONFIG_VALUE_OPTS = {"--file", "-f", "--blob", "--type", "--default", "--comment"}
CONFIG_SUBCOMMANDS = {"get": False, "list": False, "set": True, "unset": True, "edit": True,
                      "rename-section": True, "remove-section": True}


def check_git(where, gopts, sub, args, pushes):
    if any(re.search(r"hooks-?path", o, re.I) for o in gopts):
        raise Deny("This sets git's hooks path for one command, which takes the pre-push gate "
                   "out. That setting is the user's.")
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a == "--":
            break
        if a in MESSAGE_VALUES:
            skip = True
            continue
        if a.startswith("--no-v") and not a.startswith("--no-verbose"):
            raise Deny("`--no-verify` skips git hooks, including the ccguard pre-push gate. "
                       "Run the command without it.")
    if sub == "config":
        check_git_config(args)
    elif sub == "send-pack":
        raise Deny("`git send-pack` pushes without running hooks. Use git push.")
    elif sub == "push" or is_push_alias(where, gopts, sub):
        pushes.append(where)


def is_push_alias(where, gopts, sub):
    if not sub or not re.fullmatch(r"[A-Za-z0-9_.-]+", sub):
        return False
    for k in range(len(gopts) - 1):
        if gopts[k] == "-c" and gopts[k + 1].lower().startswith(f"alias.{sub.lower()}="):
            return "push" in gopts[k + 1]
    alias = git_out(where, "config", "--get", f"alias.{sub}") if os.path.isdir(where) else None
    return bool(alias and re.search(r"\bpush\b", alias))


def check_git_config(args):
    positional, flags, skip = [], set(), False
    for a in args:
        if skip:
            skip = False
            continue
        name = a.split("=", 1)[0]
        if name in CONFIG_VALUE_OPTS and "=" not in a:
            skip = True
        elif a.startswith("-"):
            flags.add(name)
        else:
            positional.append(a)
    keys = [k for k, p in enumerate(positional) if re.search(r"hooks-?path", p, re.I)]
    if not keys:
        return
    if positional and positional[0] in CONFIG_SUBCOMMANDS:
        write = CONFIG_SUBCOMMANDS[positional[0]]
    else:
        write = bool(flags & CONFIG_WRITE_FLAGS) or (
            not flags & CONFIG_READ_FLAGS and len(positional) > keys[0] + 1)
    if write:
        raise Deny("This changes core.hooksPath, which keeps the pre-push gate in force. "
                   "That setting is the user's.")


def check_gate_active(dirs):
    target = os.path.realpath(GIT_HOOKS)
    for d in dict.fromkeys(dirs):
        if not os.path.isdir(d) or git_out(d, "rev-parse", "--is-inside-work-tree") is None:
            continue
        value = git_out(d, "config", "--get", "core.hooksPath")
        if value and os.path.realpath(os.path.join(d, os.path.expanduser(value))) == target:
            continue
        if git_out(d, "config", "--local", "--get", "core.hooksPath"):
            raise Deny("This repository sets its own core.hooksPath, so the ccguard pre-push "
                       "gate does not run here. Ask the user to push by hand.")
        raise Deny("The ccguard pre-push gate is not active (core.hooksPath is not set to "
                   f"{GIT_HOOKS}). Ask the user to run, once: "
                   f"git config --global core.hooksPath {GIT_HOOKS}")


# ----------------------------------------------------------------------- gh

HOW_TO_POST = ("Write the text to a file in an earlier, separate call, then pass its absolute "
               "path written out, without a variable.")
GH_WRAPPED = re.compile(r"(^|[\s;&|(`$'\"])gh\s+(pr|issue|release|gist|api|repo|label|"
                        r"variable|project|alias)\b")


def check_gh(cwd, args, inputs, bodies, stdin_read, assigns, substituted):
    """`bodies`: every heredoc of the command, all checked, since one may rewrite a file
    this post reads. `stdin_read`: stdin is one of them, or one of the files `inputs`."""
    post = read_post(args)
    if not post:
        return
    group, texts, files = post.group, post.texts, [*inputs, *post.files]
    for where, value in texts + [("file", f) for f in files]:
        if ("$(" in value or "`" in value) and not HEREDOC_CAT.fullmatch(value):
            if any(s.strip() and s.strip() in value for s in substituted):
                raise Deny(f"The {where} value of `gh {group}` comes from a command "
                           "substitution, which cannot be checked before it is posted. "
                           + HOW_TO_POST)
    texts = [(w, v) for w, v in texts if not HEREDOC_CAT.fullmatch(v)]
    texts += [("heredoc", b) for b in bodies]
    for path in files:
        if path == "-":
            if not stdin_read:
                raise Deny(f"`gh {group}` would read its text from stdin, which cannot be "
                           "checked before it is posted. " + HOW_TO_POST)
            continue
        full = os.path.join(cwd, os.path.expanduser(path))
        try:
            if os.path.getsize(full) > MAX_FILE:
                raise Deny(f"`{path}` is too large to check before `gh {group}` posts it.")
            with open(full, encoding="utf-8", errors="replace") as f:
                texts.append((f"file {path}", f.read()))
        except OSError:
            why = ("The gate does not expand shell variables." if "$" in path else
                   "The gate reads the file before this command runs.")
            raise Deny(f"Cannot read `{path}`, which `gh {group}` would post. {why} "
                       + HOW_TO_POST) from None
    check_texts(post, texts, cwd, assigns.get("GH_REPO"))


# ------------------------------------------------------- gh, with the wrapper in force

# in_force: the gh wrapper checks posts in this session, so here only a post that would go
# around it is denied. left: the command has changed what `gh` means from here on.
WRAPPER = SimpleNamespace(in_force=False, left=False)
# Commands that build PATH anew, or run what follows outside this shell's environment.
ELSEWHERE = SWITCH_USER | {"nix", "nix-shell", "mise", "asdf", "direnv", "devbox", "flox", "ssh",
                           "docker", "podman", "kubectl", "distrobox", "toolbox", "chroot",
                           "systemd-run", "tmux", "screen", "at", "batch"}
DECLARES = {"export", "typeset", "declare", "local", "readonly", "unset"}
# PATH finds the wrapper (zsh ties the array `path` to it); the others find its config.
NEEDED = r"(PATH|path|HOME|XDG_CONFIG_HOME)"
SETS_ENV = re.compile(NEEDED + r"\+?=")
EMPTIES_ENV = re.compile(r"-|-[A-Za-z0]*i[A-Za-z0]*|--ignore-environment|-P.*|(-u|--unset=)" + NEEDED)
READS_PROFILE = re.compile(r"-[A-Za-z]*[li][A-Za-z]*|--login")
# Options whose value is the next word, so that the options after it are read as well.
ENV_VALUES = re.compile(r"-[A-Za-z0]*[uCSaP]|--(unset|chdir|split-string|argv0)")
SHELL_VALUES = re.compile(r"[-+][A-Za-z]*[oO]|--(rcfile|init-file)")
DEFINES_GH = re.compile(r"(?<![\w./-])gh\s*\(\s*\)")
PRINTS = {"echo", "printf", "grep", "egrep", "fgrep", "rg"}
AROUND = ("This `gh` post would not go through ccguard's gh wrapper, which checks what it sends: "
          "gh is named by its path, PATH or HOME is changed, or another command runs it "
          "elsewhere. Run it as plain `gh`, in a call that leaves PATH and HOME alone.")


def options(words, takes_value):
    """(option, its value or "") for the options at the start of `words`."""
    words = iter(words)
    for word in words:
        if word[:1] not in ("-", "+"):
            return
        yield word, next(words, "") if takes_value.fullmatch(word) else ""


def left_at(words):
    """The index of the first word after which a `gh` may not be the wrapper, or None. The
    words of a string that a shell may run are read the same way, in one row."""
    declares = names_gh = False
    for k, word in enumerate(words):
        name = name_of(word)
        declares = declares or word in DECLARES
        if (name in ELSEWHERE or SETS_ENV.match(word)
                or declares and re.fullmatch(NEEDED, word)
                or names_gh and re.match(r"gh(=|$)", word)):
            return k
        names_gh = word in ("alias", "function") or names_gh and word.startswith("-")
        if name == "env":
            around = any(EMPTIES_ENV.fullmatch(o) or o in ("-u", "--unset") and re.fullmatch(NEEDED, v)
                         for o, v in options(words[k + 1:], ENV_VALUES))
        elif word in ("command", "hash"):  # command -p: the default PATH; hash -p: a path for gh
            around = any("p" in o for o, _ in options(words[k + 1:], re.compile("(?!)")))
        elif name in SHELLS:
            around = any(READS_PROFILE.fullmatch(o) or v in ("login", "interactive")
                         for o, v in options(words[k + 1:], SHELL_VALUES))
        else:
            continue
        if around:
            return k
    return None


def goes_around(before):
    """Whether a `gh` that follows these words in a command may not be the wrapper."""
    return left_at(before) is not None


def changes_gh(words, cmd, following):
    """Whether this command changes which gh the commands after it run. `following`: the
    text from its end on."""
    if not cmd:
        return any(SETS_ENV.match(w) for w in words)
    name, args = cmd[0], cmd[1:]
    return bool(SETS_ENV.match(name)
                or name in DECLARES and any(re.match(NEEDED + r"(\+?=|$)", a) for a in args)
                or name in {"alias", "hash", "function"} and any(re.match(r"gh(=|$)", a) for a in args)
                or cmd == ["gh"] and re.match(r"\s*\(", following)  # gh() { ...; }
                or name_of(name) == "mise" and "activate" in args
                or name_of(name) == "direnv" and {"hook", "export"} & set(args))


def string_goes_around(text, before=(), path_counts=True):
    """Whether a shell given `text` after the words `before` would run a gh post that does
    not go through the wrapper. `path_counts`: also for gh named by its path."""
    inner = [w for w in re.split(r"[\s;&|(){}`'\"]+", text) if w]
    posts = [j for j, w in enumerate(inner) if w.endswith("gh") and name_of(w) == "gh"
             and gh_subcommand(inner[j + 1:j + 3]) and writes(inner[j + 1:])]
    if not posts:
        return False
    if WRAPPER.left or DEFINES_GH.search(text) or path_counts and any(inner[j] != "gh" for j in posts):
        return True
    at = left_at([*before, *inner])
    return at is not None and at < len(before) + posts[-1]


def check_around(words, cmd):
    """With the wrapper in force: deny a gh post that would not go through it."""
    start = len(words) - len(cmd)
    path_counts = name_of(cmd[0]) not in PRINTS
    for k in range(start, len(words)):
        word = words[k].strip("`")
        if name_of(word) == "gh":
            if writes(words[k + 1:]) and (WRAPPER.left or word != "gh" or goes_around(words[:k])):
                raise Deny(AROUND)
            if k == start:
                return  # what follows is gh's own text
        elif "gh" in word and string_goes_around(word, words[:k], path_counts):
            raise Deny(AROUND)


def check_inside(text, before, cwd, depth, bodies, same_shell=False):
    """check() for a string that a shell started by the words `before`, or eval, runs."""
    left = WRAPPER.left
    WRAPPER.left = left or goes_around(before)
    pushes = check(text, cwd, depth + 1, bodies)
    if not same_shell:
        WRAPPER.left = left
    return pushes


# --------------------------------------------------------------------- main

def check_raw(command):
    """Checks on the raw text (heredoc bodies included), so that no wrapper hides them."""
    joined = command.replace("\\\n", "")
    if GIT.search(joined) and CLEARS_CLAUDECODE.search(joined):
        raise Deny("This clears CLAUDECODE or the environment around git, which turns the "
                   "pre-push gate off. Run git with the environment as it is.")
    if TEXT_PROTECTED.search(joined) and WRITES.search(joined):
        raise Deny("This would change ccguard's gate or config. Those are the user's "
                   "to change.")


def check_hooks_write(command, pushes):
    """A push in the same command as a possible write to the hooks: the restore before
    the command cannot see that write, so the text decides, as for the config."""
    joined = command.replace("\\\n", "")
    if pushes and HOOKS_HINT.search(joined) and WRITES.search(joined):
        raise Deny("This pushes in the same command as it may change ccguard's git hooks. "
                   "Run the push as a separate command, without touching the hooks.")


def restore_hooks():
    """Rewrite ccguard's git hooks where they differ from this version's text.

    Runs before every Bash command, so a change made by one command is undone
    before the next one, which might push, can run. Nothing else is trusted:
    a pre-push that differs only in its gate path (another plugin version, a
    --plugin-dir session) is rewritten too, without a report, and so is a
    missing directory (SessionStart did not run, or it was removed). Any other
    difference is reported by denying this one command.

    Returns the hooks still not in place after the rewrite, a pre-push of
    another gate path aside (a session on another version may have rewritten
    it meanwhile); empty when all is well.
    """
    names = git_hooks.changed()
    if not names:
        return []
    created = not os.path.isdir(GIT_HOOKS)
    reported = [] if created else [n for n in names if not git_hooks.only_gate_path(n)]
    try:
        git_hooks.install(names=names)
    except OSError:
        # Not rewritten: nothing in place counts, a pre-push of another gate included.
        return git_hooks.changed()
    left = [n for n in git_hooks.changed() if not git_hooks.only_gate_path(n)]
    if left:
        return left
    if reported:
        raise Deny(f"ccguard's git hooks were changed ({', '.join(reported)}) and have been "
                   "restored; they are the user's to change. Run the command again if it "
                   "was not meant to change them.")
    return []


def pushes_or_posts(command):
    """What is denied when it cannot be parsed. A post the wrapper checks is not."""
    return ((GIT.search(command) and re.search(r"\bpush\b", command))
            or (string_goes_around(command) if WRAPPER.in_force
                else GH_WRAPPED.search(" " + command)))


def check_substitution(body, cwd, depth, bodies):
    try:
        return check(body, cwd, depth + 1, bodies)
    except ValueError:  # as in main(): what cannot be parsed is denied only for these
        if pushes_or_posts(body):
            raise
        return []


def check(command, cwd, depth=0, outer=()):
    """Return the directories a push in `command` runs from; raise Deny. `outer`: the
    heredoc bodies of the command this one is a part of."""
    check_raw(command)
    stripped, found = split_heredocs(command, len(outer))
    stripped = stripped.replace("\\\n", "")
    bodies = [*outer, *(body for body, _ in found)]
    quoted, plain = substitutions(stripped)
    # A substitution runs where the command it is part of runs; one in a heredoc body,
    # where the command that reads the heredoc does.
    waiting = list(quoted)
    for m in HEREDOC_READ.finditer(stripped):
        n = int(m.group(1)) - len(outer)
        if 0 <= n < len(found) and found[n][1]:
            waiting += [(m.start(), b) for _, b in substitutions(found[n][0], heredoc=True)[0]]
    waiting.sort(key=lambda w: w[0])
    substituted = [body for _, body in quoted]
    pushes, here, cat_heredoc = [], cwd, False
    for words, inputs, stdin, piped, end in segments(plain):
        while waiting and waiting[0][0] < end:
            pushes += check_substitution(waiting.pop(0)[1], here, depth, bodies)
        stdin_read = stdin in ("file", "heredoc") or (stdin is None and piped and cat_heredoc)
        cat_heredoc = stdin == "heredoc" and words == ["cat"]  # passes its heredoc on unchanged
        assigns, cmd = command_words(words)
        if WRAPPER.in_force and changes_gh(words, cmd, plain[end - 1:]):
            WRAPPER.left = True
        if not cmd:
            continue
        name = name_of(cmd[0])
        if name == "cd":
            target = os.path.join(here, os.path.expanduser(cmd[1] if len(cmd) > 1 else "~"))
            if os.path.isdir(target):  # `cd "$(...)"` and the like cannot be followed
                here = target
        elif name == "git":
            where, gopts, sub, args = split_git(cmd, here)
            before = len(pushes)
            check_git(where, gopts, sub, args, pushes)
            if len(pushes) > before and (CONFIG_ENV.search(" ".join(words)) or
                                         any(k in assigns for k in ("HOME", "XDG_CONFIG_HOME"))):
                raise Deny("This push overrides HOME or git's config environment, which can "
                           "take the pre-push gate out. Push without the override.")
        elif name == "gh":
            if WRAPPER.in_force:
                check_around(words, cmd)
            else:
                check_gh(here, cmd[1:], inputs, bodies, stdin_read, assigns, substituted)
        elif name in SHELLS and "-c" in cmd[1:] and depth < MAX_DEPTH:
            k = cmd.index("-c", 1)
            if k + 1 < len(cmd):
                before = words[:len(words) - len(cmd) + k + 1]
                pushes += check_inside(cmd[k + 1], before, here, depth, bodies)
        elif name == "eval" and depth < MAX_DEPTH:
            pushes += check_inside(" ".join(cmd[1:]), [], here, depth, bodies, same_shell=True)
        else:
            if WRAPPER.in_force:
                check_around(words, cmd)
            names = [name_of(w) for w in cmd]
            for k, n in enumerate(names):
                if n == "git" and "push" in cmd[k + 1:]:
                    if name in SWITCH_USER:
                        raise Deny(f"A push through `{name}` runs without your git config, so "
                                   "the pre-push gate does not run. Push as yourself.")
                    pushes.append(here)
                if not WRAPPER.in_force and (
                        (n == "gh" and gh_subcommand(cmd[k + 1:])) or GH_WRAPPED.search(cmd[k])):
                    raise Deny(f"A `gh` post runs inside `{cmd[0]}`, where the gate cannot check "
                               "it. Run it as a plain command of its own.")
    for _, body in waiting:  # after the last command, such as `> "$(...)"` alone
        pushes += check_substitution(body, here, depth, bodies)
    if pushes and CONFIG_ENV.search(command):  # e.g. `export HOME=/tmp; git push`
        raise Deny("This push overrides HOME or git's config environment, which can take the "
                   "pre-push gate out. Push without the override.")
    return pushes


def relevant(command):
    joined = command.replace("\\\n", "")  # `push-\<newline>gate.json` is one word to bash
    return (GIT.search(joined) or re.search(r"\bgh\b", joined)
            or PROTECTED_PATHS.search(joined))


def main():
    try:
        data = json.load(sys.stdin)
        command = (data.get("tool_input") or {}).get("command") or ""
        cwd = data.get("cwd") or os.getcwd()
    except (ValueError, AttributeError):
        return 0
    try:
        left = restore_hooks()
    except Deny as denial:
        print(f"BLOCKED (ccguard push-gate): {denial}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001
        left = [f"could not be checked: {e.__class__.__name__}"]
    if left and GIT.search(command.replace("\\\n", "")):
        # Hooks run only through git; other commands go on, so a broken hooks
        # directory does not block the Bash tool.
        print(f"BLOCKED (ccguard push-gate): ccguard's git hooks in {GIT_HOOKS} are not in "
              f"place and could not be restored ({', '.join(left)}), so the pre-push gate "
              "may not run. Ask the user to check that directory.", file=sys.stderr)
        return 2
    if not relevant(command):
        return 0
    set_budget(25)
    try:
        WRAPPER.in_force = gh_wrapper_enabled() and gh_wrapper.in_force(data.get("session_id"))
    except Deny:  # an invalid config: the text check goes on, and denies a post for it
        pass
    try:
        pushes = check(command, cwd)
        check_hooks_write(command, pushes)
        check_gate_active(pushes)
    except Deny as denial:
        print(f"BLOCKED (ccguard push-gate): {denial}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001
        if pushes_or_posts(command):
            reason = ("cannot be parsed (unbalanced quotes?)" if isinstance(e, ValueError)
                      else f"made the gate fail ({e.__class__.__name__})")
            print(f"BLOCKED (ccguard push-gate): this command {reason}. Run the push or post "
                  "as a separate, plain command.", file=sys.stderr)
            return 2
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
