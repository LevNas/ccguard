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
  through sudo, and writes to the ccguard config, plugin or gh wrapper records.
  git started by another command (`timeout 60 git ...`) is judged the same.
  `git push --no-verify` and writing core.hooksPath are also denied by their
  text alone, since the parser here does not see every command the shell runs.
  Left out of that are heredoc bodies, and comments outside parentheses;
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

gh has no such hook, so its posts are checked here: what the commands in
ACTIONS of lib/gh_posts.py send (`gh pr|issue|discussion|release|gist|repo|
label|variable|project|agent-task|api`), and the files, redirected files and
heredocs they read, against the content patterns of lib/ccguard_content.py.
Text the shell would produce by command substitution (`$(...)` or backticks
outside single quotes) and stdin from a pipe cannot be read first and are denied;
`--body "$(cat <<'EOF' ... EOF)"` is read from the heredoc, and stdin from
the post's own heredoc or a plain `cat <<EOF |` before it. A gh post
wrapped in another command is denied. `gh release create` (a tag) and `upload`,
`gh repo sync`, `gh alias set`, and `gh api` writes to refs, contents,
merges and releases (REST, or GraphQL ref and merge mutations) are denied:
they change a repository the way a push would. `gh pr merge` is left to the
permission rules (ask).

With "gh_wrapper" on in the config, and proof that the wrapper is the `gh` in
use in this session (lib/gh_wrapper.py), text that cannot be read here is left
to the wrapper (gh-wrapper/gh), which sees what the shell expanded. That holds
only for a gh that surely is the wrapper: a plain command, or one inside
xargs, timeout, nice or `bash -c`, in a command that shows no sign of changing
PATH or the like and runs only commands known not to. Anything else is checked
as without the wrapper. A post by gh's path, or with env options, is denied,
since it would go around it.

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
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

import gh_wrapper  # noqa: E402
import git_hooks  # noqa: E402
from ccguard_content import Deny, gh_wrapper_enabled, git_out, set_budget  # noqa: E402
from gh_posts import (GROUPS, MAX_FILE, OTHER_NAMES, check_texts, gh_subcommand,  # noqa: E402
                      names_repository_in_variable, read_post, writes)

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
# with, so commands that mention them are checked as text. The hooks directory is compared
# with its content before every command (restore_hooks), so its text check is left only for
# a command that also pushes.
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
        if tok or words:  # an empty word is the value of an option, or skipped by gh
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


# For the text check below. `2>&1` and `&>` do not end a command.
COMMAND_END = re.compile(r"[\n;|]|(?<![<>])&(?!>)")
PUSH = re.compile(r"\bpush\b")
NO_VERIFY = re.compile(r"[\s'\"]--no-v(?!erbose)")
HOOKS_KEY = re.compile(r"hooks-?path", re.I)
KEY_OF_OPTION = re.compile(r"\s(-c|--config-env)[\s='\"]*(core\.)?$", re.I)
CONFIG_SETS = re.compile(r"\s(--unset(-all)?|--add|--replace-all|set|unset)\s")
CONFIG_READS = re.compile(r"\s(--get[\w-]*|--list|-l|get|list)\s")
# A value after the key; not a redirection, a comment, or the end of a substitution.
CONFIG_VALUE = re.compile(r"[ \t]+(?!\d*[<>]|&>)[^\s#)`]")
QUOTED_VALUE = re.compile(r"\\?['\"]" + CONFIG_VALUE.pattern)


# A heredoc sign that may be none: after a `#` on its line, or right before a closing quote or
# the end of an arithmetic expression.
NOT_A_HEREDOC = re.compile(r"(?m)(?:(?:^|(?<=[\s;&|(]))#.*?<<CCGUARD_HEREDOC|"
                           r"<<CCGUARD_HEREDOC(?=\d+(?:['\"]|\)\))))(\d+)")


def takes_gate_out(text):
    """Whether one command's text skips the hooks of a push or sets core.hooksPath. Each
    search goes on from the one before, so the time grows with the length only."""
    git = GIT.search(text)
    if not git:
        return False
    push = PUSH.search(text, git.end())
    if push and NO_VERIFY.search(text, push.end()):
        return True
    config = reads = None
    done = git.end()
    for key in HOOKS_KEY.finditer(text, done):
        part = text[done:key.start()]
        if KEY_OF_OPTION.search(part[-40:]):
            return True
        config = config or re.search(r"\bconfig\b", part)
        reads = reads or CONFIG_READS.search(part)
        value = QUOTED_VALUE if part.endswith(("'core.", '"core.')) else CONFIG_VALUE
        if config and (CONFIG_SETS.search(part) or (
                not reads and value.match(text, key.end()))):
            return True
        done = key.start()
    return False


def check_gate_bypass(plain, found, first):
    """The same settings as check_git(), by text alone: the parser takes some commands that
    the shell runs for something else (a string for `bash -lc` or `ssh`, a case pattern in
    `$(...)`, an apostrophe in a comment). Of `--no-verify` only that of a push: what a
    commit skips is checked when it is pushed. `plain`: the command without heredoc bodies,
    and comments blanked where substitutions() does. `found`, `first`: as from
    split_heredocs(). A body is left out only if its operator surely is one: not blanked
    with a comment, and not as in NOT_A_HEREDOC."""
    read = {int(n) for n in HEREDOC_READ.findall(plain)} - {
        int(m.group(1)) for m in NOT_A_HEREDOC.finditer(plain)}
    texts = [plain, *(body.replace("\\\n", "")
                      for n, (body, _) in enumerate(found, first) if n not in read)]
    if any(takes_gate_out(part) for text in texts for part in COMMAND_END.split(text)):
        raise Deny("`git push --no-verify` and a change to core.hooksPath take the pre-push gate "
                   "out. Push without the option; the setting is the user's. If the command only "
                   "mentions them, put that text in a heredoc with a quoted delimiter (<<'EOF') "
                   "or a file (git commit -F <file>), and search with the Grep tool.")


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
GH_WRAPPED = re.compile(r"(^|[\s;&|(`$'\"/])gh\s+((-\S+\s+([^\s-]\S*\s+)?)|(\"\"|'')\s+){0,8}(%s)\b"
                        % "|".join(sorted({*GROUPS, *OTHER_NAMES}, key=len, reverse=True)))


# in_force: the gh wrapper runs as `gh` in this session. sees: it surely does for the gh
# being checked, so what the text does not show is left to it. A form nobody thought of is
# then judged as without the wrapper, not let through.
# left: why the last gh left to it would have been denied.
WRAPPER = SimpleNamespace(in_force=False, sees=False, left=None)
# Any sign that the command may change which gh runs, or the config the wrapper finds. A
# mere mention counts, except the use of a value (`$HOME`, `.path`).
MAY_CHANGE_GH = re.compile(
    r"(?<![\w$.{/-])(PATH|path|HOME|XDG_CONFIG_HOME|BASH_ENV|ENV|ZDOTDIR|PYTHONPATH|PYTHONHOME)\b|"
    r"\$\{(PATH|path|HOME|XDG_CONFIG_HOME):?=|(?<![\w./-])gh\s*\(\s*\)")
# Commands that leave the shell they run in as it is. Any other name may be a function that
# changes PATH (`conda activate`), or `.`. A command named by a path is a program: it cannot.
LEAVES_SHELL = set("""
    [ [[ : ;; ;& ;;& case esac fi done for select in break continue exit return shift wait true
    false test echo printf cd pushd popd pwd set jobs kill sleep type which whence
    cat tee head tail grep egrep fgrep rg sed awk gawk cut sort uniq tr wc nl diff cmp comm paste
    column fold fmt tac rev xxd od base64 sha256sum md5sum seq date basename dirname realpath
    readlink stat file ls find fd tree du df cp mv rm mkdir rmdir ln touch mktemp chmod tar gzip
    gunzip zip unzip curl wget jq yq python python3 node npm npx pnpm yarn uv uvx pip cargo go make
    ruby perl git gh env xargs timeout nice bash sh dash ksh zsh sudo id whoami uname hostname
    ps shellcheck shfmt ruff pytest""".split())
DECLARES = {"export", "declare", "typeset", "local", "readonly", "read"}
# Commands that run another one in the same environment: their options, and the options
# whose value is the next word.
RUNNERS = {
    "xargs": (r"-[0rt]+|-[nPLId]\S+|--(null|no-run-if-empty)|--(max-args|max-procs|delimiter)=\S*",
              r"-[nPLId]"),
    "timeout": (r"-v|-[ks]\S+|--(foreground|preserve-status)|--(signal|kill-after)=\S+", r"-[ks]"),
    "nice": (r"-n?\d+", r"-n"),
}
SHELL_FLAGS = re.compile(r"-[aefuvx]+|--norc|--noprofile|--posix")
NO_ZSHENV = re.compile(r"-[aeuvx]*f[aefuvx]*c?")  # zsh reads its startup file even for -c
SHELL_OPTIONS = {"pipefail", "errexit", "nounset", "xtrace", "noglob", "verbose"}
AROUND = ("This `gh` post would not go through ccguard's gh wrapper, which checks what it sends: "
          "gh is named by its path, or env clears what it needs. Run it as plain `gh`.")


def runs_next(before):
    """What the words `before` surely do with the next one, in this shell's environment:
    "command" (run it), "string" (a shell runs it as its text), or None: not known."""
    i, n = 0, len(before)
    while i < n:
        w = before[i]
        i += 1
        if ASSIGN.fullmatch(w) or w in PREFIXES or w == "env":
            continue
        if w in RUNNERS:
            flags, valued = RUNNERS[w]
            while i < n and re.fullmatch(f"{flags}|{valued}", before[i]):
                i += 2 if re.fullmatch(valued, before[i]) else 1
            if w == "timeout":
                if i >= n or not re.fullmatch(r"[\d.]+[smhd]?", before[i]):
                    return None
                i += 1
        elif w in SHELLS:
            while i < n:
                if SHELL_FLAGS.fullmatch(before[i]):
                    i += 1
                elif re.fullmatch(r"-[aefuvx]*o", before[i]) and before[i + 1:i + 2] \
                        and before[i + 1] in SHELL_OPTIONS:
                    i += 2
                else:
                    break
            if w == "zsh" and not any(NO_ZSHENV.fullmatch(f) for f in before):
                return None
            last = i == n - 1 and re.fullmatch(r"-[aefuvx]*c", before[i])
            return "string" if last else None
        else:
            return None
    return "command" if i == n else None


def leaves_shell(cmd):
    """Whether the command surely changes nothing in the shell that runs it."""
    if cmd[0] in DECLARES:  # what `export $(cat .env)` sets is not known
        return all(re.fullmatch(r"-\w+|(\w+(=.*)?)?", w, re.S) for w in cmd[1:])
    if cmd[0] in ("[", "[[", "for", "select"):  # a command may follow without a `;`
        return cmd[-1] in ("]", "]]") if cmd[0][0] == "[" else not {"do", "{"} & set(cmd)
    return cmd[0] in LEAVES_SHELL or bool(re.fullmatch(r"[\w.~+@%-]*/[\w./+@%-]*", cmd[0]))


def leave(reason):
    """Leave a gh to the wrapper, or deny it for `reason` if that is not surely the gh run."""
    if not WRAPPER.sees:
        raise Deny(reason) from None
    WRAPPER.left = reason


def stop_leaving():
    """From here on the shell may run another gh; in a loop, so may what came before."""
    WRAPPER.sees = False
    if WRAPPER.left:
        raise Deny(WRAPPER.left)


def check_gh(cwd, args, inputs, bodies, stdin_read, assigns, substituted):
    """`bodies`: every heredoc of the command, all checked, since one may rewrite a file
    this post reads. `stdin_read`: stdin is one of them, or one of the files `inputs`."""
    post = read_post(args, cwd)
    if not post:
        return
    group, texts, files = post.group, post.texts, [*inputs, *post.files]
    for where, value in texts + [("file", f) for f in files]:
        if ("$(" in value or "`" in value) and not HEREDOC_CAT.fullmatch(value):
            if any(s.strip() and s.strip() in value for s in substituted):
                leave(f"The {where} value of `gh {group}` comes from a command "
                      "substitution, which cannot be checked before it is posted. "
                      + HOW_TO_POST)
    texts = [(w, v) for w, v in texts if not HEREDOC_CAT.fullmatch(v)]
    texts += [("heredoc", b) for b in bodies]
    for path in files:
        if path == "-":
            if not stdin_read:
                leave(f"`gh {group}` would read its text from stdin, which cannot be "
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
            leave(f"Cannot read `{path}`, which `gh {group}` would post. {why} "
                  + HOW_TO_POST)
    gh_repo = assigns.get("GH_REPO")
    try:
        check_texts(post, texts, cwd, gh_repo)
    except Deny as e:
        if not names_repository_in_variable(post, cwd, gh_repo):
            raise
        leave(f"{e} The gate does not expand the variable that names where it goes, so it "
              "takes that for a public place. Write the number, URL or repository out.")


# --------------------------------------------------------------------- main

def check_raw(command):
    """Checks on the raw text (heredoc bodies included), so that no wrapper hides them."""
    joined = command.replace("\\\n", "")
    if GIT.search(joined) and CLEARS_CLAUDECODE.search(joined):
        raise Deny("This clears CLAUDECODE or the environment around git, which turns the "
                   "pre-push gate off. Run git with the environment as it is.")
    write = TEXT_PROTECTED.search(joined) and WRITES.search(joined)
    if write:
        words = write.group(0).split()  # what is between them may be private
        matched = words[0] if len(words) == 1 else f"{words[0]} ... {words[-1]}"
        raise Deny("This names ccguard's gate or config, and a command with "
                   f"`{matched}` anywhere in it counts as a change to them. Those are the user's "
                   "to change. To read them, use the Read tool, or run ls, grep or jq in a call "
                   "of its own, without `>` (also not `2>&1`).")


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
    return ((GIT.search(command) and re.search(r"\bpush\b", command))
            or GH_WRAPPED.search(" " + command))


def without(word, substituted, command):
    """The word less the substitutions this shell runs in it, which are checked by
    themselves. Not one whose text the command also has elsewhere, as in single quotes."""
    for body in set(substituted):
        if body in word and command.count(body) == substituted.count(body):
            word = word.replace(f"$({body})", "").replace(f"`{body}`", "")
    return word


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
    # Comments first: a backslash at the end of one does not join the next line to it.
    stripped = substitutions(stripped)[1].replace("\\\n", "")
    bodies = [*outer, *(body for body, _ in found)]
    quoted, plain = substitutions(stripped)
    check_gate_bypass(plain, found, len(outer))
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
        if not cmd:
            continue
        if WRAPPER.sees and not leaves_shell(cmd):
            stop_leaving()
        name, start = name_of(cmd[0]), len(words) - len(cmd)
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
            if WRAPPER.in_force and writes(cmd[1:]) and (
                    cmd[0] != "gh" or runs_next(words[:start]) != "command"):
                raise Deny(AROUND)
            check_gh(here, cmd[1:], inputs, bodies, stdin_read, assigns, substituted)
        elif name in SHELLS and "-c" in cmd[1:] and depth < MAX_DEPTH:
            k = cmd.index("-c", 1)
            if k + 1 < len(cmd):
                sees = WRAPPER.sees
                WRAPPER.sees = sees and runs_next(words[:start + k + 1]) == "string"
                pushes += check(cmd[k + 1], here, depth + 1, bodies)
                WRAPPER.sees = sees
        elif name == "eval" and depth < MAX_DEPTH:
            pushes += check(" ".join(cmd[1:]), here, depth + 1, bodies)
        else:
            names, gits = [name_of(w) for w in cmd], 0
            for k, n in enumerate(names):
                if n == "git":
                    before = len(pushes)
                    gits += 1
                    if gits <= 5:  # prose may have thousands
                        check_git(*split_git(cmd[k:], here), pushes)
                    if "push" in cmd[k + 1:] and not any(map(os.path.isdir, pushes[before:])):
                        pushes.append(here)  # also for the `{}` of `git -C {} push`
                    if len(pushes) > before and name in SWITCH_USER:
                        raise Deny(f"A push through `{name}` runs without your git config, so "
                                   "the pre-push gate does not run. Push as yourself.")
                if (n == "gh" and gh_subcommand(cmd[k + 1:])) or GH_WRAPPED.search(cmd[k]):
                    why = (f"A `gh` post runs inside `{cmd[0]}`, where the gate cannot check "
                           "it. Run it as a plain command of its own.")
                    how = runs_next(words[:start + k]) if WRAPPER.sees else None
                    if how == "command" and cmd[k] == "gh":
                        leave(why)
                        check_gh(here, cmd[k + 1:], inputs, bodies, stdin_read, assigns, substituted)
                        break  # what follows is gh's own text
                    if how == "string" and depth < MAX_DEPTH:
                        leave(why)
                        pushes += check(cmd[k], here, depth + 1, bodies)
                    elif not WRAPPER.sees or n == "gh" or GH_WRAPPED.search(
                            without(cmd[k], substituted, stripped)):
                        raise Deny(why)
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
    WRAPPER.sees = WRAPPER.in_force and not MAY_CHANGE_GH.search(command.replace("\\\n", ""))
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
