#!/usr/bin/env python3
"""Self-tests for hooks/gh-wrapper/gh and hooks/install_gh_wrapper.py.

Run: python3 tests/test_gh_wrapper.py   (exit 0 = all pass)

Commands run in real shells (bash, and zsh where installed) with the wrapper first on PATH
and a recording fake where the real gh would be, so nothing can be posted. A denied post
must not reach the fake; an allowed one must reach it unchanged.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from test_push_gate import PLAIN

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRAPPER_DIR = os.path.join(ROOT, "hooks", "gh-wrapper")
WRAPPER = os.path.join(WRAPPER_DIR, "gh")
INSTALL = os.path.join(ROOT, "hooks", "install_gh_wrapper.py")
TOKEN = "gh" + "p_" + "A" * 36
SHELLS = [[s, *flags] for s, *flags in (("bash", "--norc", "--noprofile", "-c"), ("zsh", "-f", "-c"))
          if shutil.which(s)]
FAILURES = []

FAKE = """#!{python}
import json, os, re, sys
args, given = sys.argv[1:], {{}}
names = [a.split("=@", 1)[-1].split("=", 1)[-1] if a.startswith("--") or "=@" in a else a for a in args]
if any(n in ("-", "/dev/stdin") for n in names) or args[1:2] == ["git-credential"] or args in (["variable", "set", "NAME"], ["gist", "create"]):
    given["stdin"] = sys.stdin.buffer.read().decode("latin-1")
for n in names:
    if re.match(r"/(dev|proc/self)/fd/[0-9]+$", n):
        given[n] = open(n, "rb").read().decode("latin-1")
with open({log!r}, "a") as f:
    f.write(json.dumps({{"args": args, "given": given, "cwd": os.getcwd()}}) + "\\n")
print("real gh ran")
sys.exit(7 if "exit-7" in args else 0)
"""


def check(name, cond, detail=""):
    print(f"{'  ok' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILURES.append(name)
        if detail != "":
            print(f"      {detail!r}"[:400])


class Env:
    """A folder with a fake real gh, the wrapper before it on PATH, a config and a repository."""

    def __init__(self, base, enabled=True):
        self.base = base
        self.log = os.path.join(base, "log")
        self.bin = os.path.join(base, "bin")
        self.work = os.path.join(base, "work")
        self.data = os.path.join(base, "data")
        self.config = os.path.join(base, "config")
        for d in (self.bin, self.work, self.data, os.path.join(self.config, "ccguard")):
            os.makedirs(d)
        self.fake(self.bin)
        for tool in ("cat", "printf", "bash", "zsh", "git", "python3", "env", "xargs", "sleep", "sh", "timeout", "nice",
                     "nohup", "seq"):
            if shutil.which(tool):
                os.symlink(os.path.realpath(shutil.which(tool)), os.path.join(self.bin, tool))
        self.set_config(gh_wrapper=enabled)
        subprocess.run(["git", "init", "-q", self.work], check=True, env=self.env())
        subprocess.run(["git", "-C", self.work, "remote", "add", "origin",
                        "https://github.com/someone/public.git"], check=True, env=self.env())
        self.path = f"{WRAPPER_DIR}:{self.bin}"

    def fake(self, folder):
        path = os.path.join(folder, "gh")
        with open(path, "w") as f:
            f.write(FAKE.format(python=sys.executable, log=self.log))
        os.chmod(path, 0o755)

    def set_config(self, **more):
        with open(os.path.join(self.config, "ccguard", "push-gate.json"), "w") as f:
            json.dump({"private_patterns": ["secret-handle"],
                       "skip_remotes": ["someone/private"], **more}, f)

    def env(self, **more):
        env = {"PATH": getattr(self, "path", self.bin), "HOME": self.base, "USER": "alice",
               "XDG_DATA_HOME": self.data, "XDG_CONFIG_HOME": self.config, "CLAUDECODE": "1",
               "CLAUDE_CODE_SESSION_ID": "s-1", "GIT_CONFIG_NOSYSTEM": "1",
               "__NIXOS_SET_ENVIRONMENT_DONE": "1"}  # else NixOS's zshenv rebuilds PATH
        env.update(more)
        return env

    def write(self, name, text):
        mode = "wb" if isinstance(text, bytes) else "w"
        with open(os.path.join(self.work, name), mode) as f:
            f.write(text)

    def run(self, command, shell=None, **env):
        open(self.log, "w").close()
        proc = subprocess.run([*(shell or SHELLS[0]), command], cwd=self.work, text=True,
                              capture_output=True, env=self.env(**env), timeout=30,
                              stdin=subprocess.DEVNULL)
        with open(self.log) as f:
            return proc, [json.loads(line) for line in f]


def in_env(test):
    def run():
        with tempfile.TemporaryDirectory() as base:
            test(Env(base))
    run.__name__ = test.__name__
    return run


@in_env
def test_wrapper_is_the_gh_in_use(e):
    """Without this, every `denied` below could pass because no gh was found at all."""
    for shell in SHELLS:
        proc, _ = e.run("command -v gh", shell)
        check(f"{shell[0]}: the wrapper is first on PATH", proc.stdout.strip() == WRAPPER, proc.stdout)


# Cases of LevNas/ccguard#7. TEXT stands for the content of body.md.
POSTS = {
    "1 unquoted heredoc with a substitution": "gh pr comment 1 --body-file - <<EOF\n$(cat body.md)\nEOF",
    "2 the same through cat": 'gh pr comment 1 -b "$(cat <<EOF\n$(cat body.md)\nEOF\n)"',
    "3 unquoted heredoc with a variable":
        "X=$(cat body.md)\ngh pr comment 1 --body-file - <<EOF\n$X\nEOF",
    "4 a variable": 'X=$(cat body.md); gh pr comment 1 -b "$X"',
    "5 unquoted substitution": "gh pr comment 1 -b $(cat body.md)",
    "6 backticks": "gh pr comment 1 -b `cat body.md`",
    "7 /dev/stdin": "cat body.md | gh pr comment 1 --body-file /dev/stdin",
    "7 /dev/fd/0": "cat body.md | gh pr comment 1 --body-file=/dev/fd/0",
    "8 quotes inside a quoted substitution": 'F=body.md; gh pr comment 1 --body "$(cat "$F")"',
    "9 gist from a pipe": "cat body.md | gh gist create -",
    "a pipe": "cat body.md | gh pr comment 1 --body-file -",
    "a pipe into gh api": "cat body.md | gh api repos/o/r/issues --input -",
    "a field from stdin": "cat body.md | gh api repos/o/r/issues -F body=@-",
    "a file named by a variable": "F=body.md; gh pr comment 1 --body-file $F",
    "a file written in the same call": "cat body.md > new.md && gh pr comment 1 -F new.md",
    "process substitution": "gh pr comment 1 --body-file <(cat body.md)",
    "xargs": "echo 1 | xargs gh pr comment -b \"$(cat body.md)\"",
    "bash -c": "export X=\"$(cat body.md)\"; bash -c 'gh pr comment 1 -b \"$X\"'",
    "a post inside a quoted substitution": 'x="$(gh pr comment 1 --body-file body.md)"; printf "%s\\n" "$x"',
    "a gist file": "gh gist create body.md",
    "a gist edited from a file": "gh gist edit 0123abcd --filename a.md body.md",
    "a file added to a gist": "gh gist edit 0123abcd --add body.md",
    "a variable from stdin": "cat body.md | gh variable set NAME",
    "a variable from an env file": "gh variable set --env-file body.md",
}


def text_of(call):
    return " ".join(call["args"]) + "".join(call["given"].values())


@in_env
def test_posts_are_checked_as_the_shell_expanded_them(e):
    for shell in SHELLS:
        for name, cmd in POSTS.items():
            e.write("body.md", "hello-from-secret-handle")
            proc, calls = e.run(cmd, shell)
            check(f"{shell[0]}: denied: {name}", not calls and "BLOCKED (ccguard" in proc.stderr
                  and "secret-handle" not in proc.stderr, (proc.returncode, proc.stderr, calls))
            e.write("body.md", "clean-text")
            proc, calls = e.run(cmd, shell)
            seen = [c for c in calls if "clean-text" in text_of(c) or "body.md" in text_of(c)
                    or "new.md" in text_of(c)]
            check(f"{shell[0]}: allowed: {name}", len(calls) == 1 and len(seen) == 1,
                  (proc.returncode, proc.stderr, calls))


@in_env
def test_pr_review_comment_takes_no_value(e):
    e.write("body.md", "secret-handle")
    for args in ("--comment --body-file body.md", '-c -b "$(cat body.md)"'):
        proc, calls = e.run(f"gh pr review 1 {args}", SHELLS[0])
        check(f"denied: gh pr review {args}", not calls and "BLOCKED (ccguard" in proc.stderr,
              (proc.stderr, calls))


@in_env
def test_denial_does_not_show_what_was_given_as_a_path(e):
    """A text passed by mistake where a path belongs must not end up in the transcript."""
    e.write("body.md", "secret-handle")
    for args in ('issue create -t x -F "$(cat body.md)"', 'gist create "$(cat body.md)"'):
        proc, calls = e.run(f"gh {args}", SHELLS[0])
        check(f"denied without the text: gh {args}", not calls and "Cannot read" in proc.stderr
              and "secret-handle" not in proc.stderr, (proc.stderr, calls))


@in_env
def test_forms_push_gate_leaves_to_the_wrapper(e):
    """What push-gate.py calls surely run by the wrapper is, in a real shell."""
    e.write("body.md", "secret-handle")
    for shell in SHELLS:
        for form in PLAIN:
            if "zsh " in form and not shutil.which("zsh"):
                continue
            proc, calls = e.run(form.format("gh pr comment 1 --body-file body.md"), shell)
            check(f"{shell[0]}: denied by the wrapper: {form}",
                  not calls and "BLOCKED (ccguard gh wrapper)" in proc.stderr, (proc.stderr, calls))


@in_env
def test_reads_pass(e):
    for shell in SHELLS:
        for cmd in ('echo "keys: $(gh api users/octocat/keys --jq length)"',
                    '[ "$(gh api users/octocat/keys --jq length)" = 9 ] || true',
                    'echo "$(gh issue list)"', "gh pr view 1 --json title",
                    "gh pr list --search secret-handle"):
            proc, calls = e.run(cmd, shell)
            check(f"{shell[0]}: passes: {cmd}", len(calls) == 1 and "BLOCKED" not in proc.stderr,
                  (proc.stderr, calls))


@in_env
def test_nothing_is_changed_on_the_way(e):
    body = "".join(map(chr, range(1, 256))).encode("utf-8") + b"\xff\xfe\n\n  end \n\n"
    e.write("body.md", body)
    for shell in SHELLS:
        for name, cmd in (("stdin", "cat body.md | gh pr comment 1 --body-file -"),
                          ("a file on stdin", "gh pr comment 1 --body-file - < body.md"),
                          ("stdin twice", "cat body.md | gh api x -F a=@- -F b=@-")):
            _, calls = e.run(cmd, shell)
            check(f"{shell[0]}: {name} arrives byte for byte",
                  calls and calls[0]["given"].get("stdin", "").encode("latin-1") == body, calls)
        _, calls = e.run("gh pr comment 1 --body-file <(cat body.md)", shell)
        check(f"{shell[0]}: process substitution arrives byte for byte",
              calls and [v.encode("latin-1") for v in calls[0]["given"].values()] == [body], calls)
        _, calls = e.run("gh pr comment 1 -b $'a\\n b\\t\"q\" $x' --repo '' -- 'x y'", shell)
        check(f"{shell[0]}: arguments arrive as they were",
              calls and calls[0]["args"] == ["pr", "comment", "1", "-b", 'a\n b\t"q" $x', "--repo", "",
                                             "--", "x y"], calls)
    proc, calls = e.run("gh pr view exit-7")
    check("the exit status is that of gh", proc.returncode == 7 and len(calls) == 1, proc.returncode)
    proc, calls = e.run("printf 'host=github.com\\n' | gh auth git-credential get")
    check("a credential helper gets its stdin", calls and calls[0]["given"]["stdin"] == "host=github.com\n",
          calls)


@in_env
def test_reading_does_not_wait_for_stdin(e):
    start = time.monotonic()
    proc = subprocess.Popen([WRAPPER, "pr", "comment", "1", "-b", "clean"], cwd=e.work, env=e.env(),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    proc.communicate()
    check("a post that does not read stdin leaves it alone",
          proc.returncode == 0 and time.monotonic() - start < 9, proc.returncode)


@in_env
def test_repository_changes(e):
    for cmd in ("gh release create v1", "gh repo sync", "gh alias set x 'pr view'",
                "gh release upload v1 a.zip", "gh release -R o/r new v1",
                "gh api -X DELETE repos/o/r/git/refs/heads/x",
                "gh api graphql -f query='mutation { deleteRef(input: {}) { x } }'",
                "Q='mutation { mergePullRequest(input: {}) { x } }'; gh api graphql -f query=\"$Q\""):
        proc, calls = e.run(cmd)
        check(f"denied: {cmd[:60]}", not calls and proc.returncode == 1 and "BLOCKED" in proc.stderr,
              (proc.returncode, proc.stderr, calls))


@in_env
def test_destination(e):
    for name, cmd, env, ok in (
            ("a skipped repository by -R", "gh pr comment 1 -R someone/private -b secret-handle", {}, True),
            ("a skipped repository by GH_REPO", "GH_REPO=someone/private gh pr comment 1 -b secret-handle", {}, True),
            ("the public origin", "gh pr comment 1 -b secret-handle", {}, False),
            ("a token, even to a skipped repository", f"gh pr comment 1 -R someone/private -b {TOKEN}", {}, False)):
        proc, calls = e.run(cmd, **env)
        check(f"{'allowed' if ok else 'denied'}: {name}", bool(calls) == ok, (proc.stderr, calls))
        check(f"no matched text in the message: {name}",
              TOKEN not in proc.stderr and "secret-handle" not in proc.stderr, proc.stderr)


# More ways to write a post, as gh reads them. TEXT stands for the content of body.md.
ARGUMENTS = {
    "options before the action": 'gh pr -R o/r comment 1 -b "$(cat body.md)"',
    "options before the group": "gh -R o/r pr comment 1 --body-file body.md",
    "a value before the action": 'gh repo -h https://x.example create o/x --public -d "$(cat body.md)"',
    "an empty word before the action": 'E=; gh pr "$E" comment -b "$(cat body.md)"',
    "a file with another name in the gist": "gh gist edit 0123abcd -a new.md body.md",
    "the name of a file in the gist": 'gh gist edit 0123abcd -a "$(cat body.md)" a.png',
    "a variable from stdin, its file empty": "cat body.md | gh variable set NAME -f \"\"",
    "a variable from stdin, its text empty": "cat body.md | gh variable set NAME -b \"\"",
    "another name of the action": 'gh pr new -t x -b "$(cat body.md)"',
    "another name of gist create": "cat body.md | gh gist new -",
    "a gist from stdin, not named": "cat body.md | gh gist create",
    "a public gist": "gh gist create -p body.md",
    "joined short options": 'gh pr create -t x -dF body.md',
    "a text joined to short options": 'gh pr create -t x -db"$(cat body.md)"',
    "the text of a project field": 'gh project item-edit --id x --text "$(cat body.md)"',
    "an attached file": "gh pr comment 1 --attach body.md",
    "the text of an attached image": 'gh pr comment 1 -b x --attach "a.png#$(cat body.md)"',
    "the text of an attached image, with a # in it": 'gh pr comment 1 -b x --attach "a.png#see #$(cat body.md)"',
    "the name of a label": 'gh label create "$(cat body.md)"',
    "joined options of gh api": 'gh api repos/o/r/issues -if body="$(cat body.md)"',
    "a discussion": "cat body.md | gh discussion create -t x -c y -F -",
    "a revert": 'gh pr revert 1 -b "$(cat body.md)"',
    "an artifact": "gh issue artifact create 1 body.md",
    "an agent task": 'gh agent-task create "$(cat body.md)"',
    "an option the wrapper does not know": 'gh pr comment 1 --brand-new "$(cat body.md)"',
}


@in_env
def test_arguments_are_read_as_gh_reads_them(e):
    e.write("a.png", "png")
    for shell in SHELLS:
        for name, cmd in ARGUMENTS.items():
            e.write("body.md", "hello-from-secret-handle")
            proc, calls = e.run(cmd, shell)
            check(f"{shell[0]}: denied: {name}", not calls and "BLOCKED (ccguard" in proc.stderr
                  and "secret-handle" not in proc.stderr, (proc.returncode, proc.stderr, calls))
            e.write("body.md", "clean-text")
            proc, calls = e.run(cmd, shell)
            check(f"{shell[0]}: allowed: {name}", len(calls) == 1, (proc.returncode, proc.stderr, calls))


@in_env
def test_destination_in_the_arguments(e):
    """From a repository whose posts skip the private patterns to a public one."""
    subprocess.run(["git", "-C", e.work, "remote", "set-url", "origin",
                    "https://github.com/someone/private.git"], check=True, env=e.env())
    for name, cmd, ok in (
            ("origin", "gh pr comment 1 -b secret-handle", True),
            ("a URL", 'U=https://github.com/o/public/pull/1; gh pr comment "$U" -b secret-handle', False),
            ("a URL of a skipped one", "gh pr comment https://github.com/someone/private/pull/2 -b secret-handle", True),
            ("the last of -R and --repo", 'A=someone/private B=o/public; '
             'gh pr comment 1 -R "$A" --repo "$B" -b secret-handle', False),
            ("a skipped one in a variable", 'A=someone/private; gh pr comment 1 -R "$A" -b secret-handle', True),
            ("a number in a variable", 'N=1; gh pr comment "$N" -b secret-handle', True),
            ("a new repository", "gh repo create o/x --public -d secret-handle", False),
            ("a project", "gh project create --owner o --title secret-handle", False)):
        proc, calls = e.run(cmd)
        check(f"{'allowed' if ok else 'denied'}: to {name}", bool(calls) == ok, (proc.stderr, calls))


@in_env
def test_current_repository(e):
    """Nothing names a repository, so gh picks a remote: see
    test_gh_current_repository in test_push_gate.py."""
    def git(*args):
        subprocess.run(["git", "-C", e.work, *args], check=True, env=e.env())
    git("remote", "set-url", "origin", "https://github.com/someone/private.git")
    post = 'T=secret-handle; gh pr comment 1 -b "$T"'
    for name, step, cmd, ok in (
            ("origin", None, post, True),
            ("another remote", ("remote", "add", "fork", "https://github.com/o/public.git"), post, True),
            ("upstream added in the same call", None,
             f"git remote add upstream https://github.com/o/public.git; {post}", False),
            ("upstream", None, post, False),
            ("origin, chosen over upstream", ("config", "remote.origin.gh-resolved", "base"), post, True),
            ("upstream, for gh variable", None, 'T=secret-handle; gh variable set NAME -b "$T"', False),
            ("another remote chosen in the same call", None, "git config --unset remote.origin.gh-resolved; "
             f"git config remote.fork.gh-resolved base; {post}", False),
            ("a repository named with -R", None, f"{post} -R someone/private", True),
            ("gh repo edit next to GH_REPO", None,
             'export GH_REPO=someone/private; T=secret-handle; gh repo edit -d "$T"', False)):
        if step:
            git(*step)
        proc, calls = e.run(cmd)
        check(f"{'allowed' if ok else 'denied'}: to {name}", bool(calls) == ok and ok == (not proc.returncode),
              (proc.returncode, proc.stderr, calls))


@in_env
def test_what_cannot_be_checked(e):
    os.mkfifo(os.path.join(e.work, "pipe"))
    for name, cmd in (("a missing file", "gh pr comment 1 -F missing.md"),
                      ("a named pipe", "gh pr comment 1 -F pipe"),
                      ("a folder", "gh pr comment 1 -F .")):
        proc, calls = e.run(cmd)
        check(f"denied: {name}", not calls and "Cannot read" in proc.stderr, (proc.stderr, calls))
    e.set_config(gh_wrapper=True, private_patterns=["("])
    proc, calls = e.run("gh pr comment 1 -b clean")
    check("denied: a post while the config is invalid", not calls and "BLOCKED" in proc.stderr, proc.stderr)
    proc, calls = e.run("gh pr view 1")
    check("allowed: a read while the config is invalid", len(calls) == 1, proc.stderr)
    e.set_config(gh_wrapper=True)
    proc, _ = e.run("echo before; gh pr comment 1 -b secret-handle")
    check("the denial says that earlier commands have run",
          "before" in proc.stdout and "already run" in proc.stderr, proc.stderr)


@in_env
def test_off(e):
    e.set_config()
    proc, calls = e.run("gh pr comment 1 -b secret-handle")
    check("switched off: the wrapper passes everything on", len(calls) == 1, proc.stderr)


@in_env
def test_finding_the_real_gh(e):
    proc, calls = e.run("gh pr view 1", PATH=f"{WRAPPER_DIR}:{e.bin}:{WRAPPER_DIR}")
    check("the wrapper also last on PATH: still finds gh or says so",
          len(calls) == 1 or "no other gh" in proc.stderr, (proc.stderr, calls))
    other = os.path.join(e.base, "other", "hooks")
    shutil.copytree(os.path.join(ROOT, "hooks"), other)
    for order in ((WRAPPER_DIR, f"{other}/gh-wrapper"), (f"{other}/gh-wrapper", WRAPPER_DIR)):
        proc, calls = e.run("gh pr view 1", PATH=":".join([*order, e.bin]))
        check("two versions on PATH do not call each other forever", len(calls) == 1, proc.stderr)
    os.remove(os.path.join(e.bin, "gh"))
    proc, calls = e.run("gh pr view 1")
    check("no real gh: 127 and a message", proc.returncode == 127 and "no other gh" in proc.stderr,
          (proc.returncode, proc.stderr))


@in_env
def test_wrappers_of_other_versions(e):
    """A plugin update in a session that goes on leaves the wrapper of the version before on
    PATH, after the new one. What the new one lets through must not be judged by the old one."""
    with open(os.path.join(ROOT, ".claude-plugin", "plugin.json")) as f:
        mine = json.load(f)["version"]
    major, minor, patch = map(int, mine.split("."))

    def other(name, verdict, plugin=None):
        """A copy of this version that, as another version may, decides otherwise."""
        hooks = os.path.join(e.base, name, "hooks")
        shutil.copytree(os.path.join(ROOT, "hooks"), hooks)
        os.mkdir(os.path.join(e.base, name, ".claude-plugin"))
        with open(os.path.join(e.base, name, ".claude-plugin", "plugin.json"), "w") as f:
            f.write(json.dumps({"name": "ccguard", "version": name}) if plugin is None else plugin)
        with open(os.path.join(hooks, "lib", "gh_posts.py"), "a") as f:
            f.write(f"\n\ndef check_texts(*args):\n    {verdict}\n")
        return os.path.join(hooks, "gh-wrapper")
    deny = 'raise Deny("by the other version")'
    strict, loose = other("0.0.1", deny), other("0.0.2", "pass")
    newer = other(f"{major}.{minor}.{patch + 10}", deny)  # as text, 0.5.12 is before 0.5.2
    unclear = {"the same version": other("same", deny, json.dumps({"name": "ccguard", "version": mine})),
               "a version that is no number": other("beta", deny, '{"name": "ccguard", "version": "0.0.1-beta"}'),
               "no version": other("none", deny, '{"name": "ccguard"}'),
               "no JSON": other("broken", deny, "{"), "a list": other("list", deny, "[]"),
               "another plugin": other("foreign", deny, '{"name": "other", "version": "0.0.1"}')}
    link = os.path.join(e.base, "link")
    os.symlink(strict, link)
    clean, private = "gh pr comment 1 -b clean", 'T=secret-handle; gh pr comment 1 -b "$T"'
    for name, cmd, order, by in (
            ("the other version does deny, when it is first", clean, [strict, WRAPPER_DIR], "the other version"),
            ("a stricter one after it", clean, [WRAPPER_DIR, strict], None),
            ("two of them after it", clean, [WRAPPER_DIR, strict, loose, strict], None),
            ("one after it by a symbolic link", clean, [WRAPPER_DIR, link], None),
            ("a newer one after it", clean, [WRAPPER_DIR, newer], "the other version"),
            ("a newer one after an older one", clean, [WRAPPER_DIR, strict, newer], "the other version"),
            *((f"one after it with {k}", clean, [WRAPPER_DIR, v], "the other version") for k, v in unclear.items()),
            ("one after the real gh", clean, [WRAPPER_DIR, e.bin, strict], None),
            ("a looser one after it: still denied by this one", private, [WRAPPER_DIR, loose], "private pattern"),
            ("a looser one before it: still denied by this one", private, [loose, WRAPPER_DIR], "private pattern")):
        proc, calls = e.run(cmd, PATH=":".join([*order, e.bin]))
        check(f"other versions on PATH: {name}", (len(calls) == 1 and not proc.returncode) if by is None
              else (not calls and by in proc.stderr), (proc.returncode, proc.stderr, calls))
    os.remove(os.path.join(e.data, "ccguard", "gh-wrapper", "s-1"))
    e.run("gh pr view 1", PATH=f"{loose}:{WRAPPER_DIR}:{e.bin}")
    check("other versions on PATH: the first one is recorded, not this one",
          record(e) == os.path.join(loose, "gh"), record(e))
    for name in ("gh-wrapper", "hooks/gh-wrapper"):
        folder = os.path.join(e.base, "own", name)
        os.makedirs(folder)
        e.fake(folder)
        proc, calls = e.run(clean, PATH=f"{WRAPPER_DIR}:{folder}:/nowhere:{os.path.dirname(sys.executable)}")
        check(f"a real gh in a folder named {name} is used", len(calls) == 1, (proc.returncode, proc.stderr))
    beside = os.path.join(os.path.dirname(strict), "bin")
    os.mkdir(beside)
    e.fake(beside)
    os.remove(os.path.join(e.bin, "gh"))
    proc, calls = e.run(clean, PATH=f"{WRAPPER_DIR}:{beside}:{e.bin}")
    check("a real gh beside the wrapper of an older version is used", len(calls) == 1, (proc.returncode, proc.stderr))
    proc, calls = e.run("gh pr view 1", PATH=f"{WRAPPER_DIR}:{strict}:{e.bin}")
    check("no real gh, only another version: 127 and a message",
          proc.returncode == 127 and "no other gh" in proc.stderr, (proc.returncode, proc.stderr))


def record(e, session="s-1"):
    path = os.path.join(e.data, "ccguard", "gh-wrapper", session)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read()


@in_env
def test_record_of_use(e):
    e.run("gh pr view 1", CLAUDE_CODE_SESSION_ID="")
    check("no session id: no record", not os.path.isdir(os.path.join(e.data, "ccguard", "gh-wrapper")))
    e.run("gh pr view 1", CLAUDE_CODE_SESSION_ID="../../x")
    check("a session id that is a path: no record", not os.path.exists(os.path.join(e.base, "x"))
          and not os.path.exists(os.path.join(e.data, "x")))
    e.run(f"{WRAPPER} pr view 1", PATH=e.bin)
    check("run by its path, not first on PATH: no record", record(e) is None, record(e))
    other = os.path.join(e.base, "before")
    os.mkdir(other)
    e.fake(other)
    e.run(f"{WRAPPER} pr view 1", PATH=f"{other}:{e.path}")
    check("another gh comes before it: no record", record(e) is None, record(e))
    e.run("gh pr view 1")
    check("run as gh: the session's record names the wrapper", record(e) == WRAPPER, record(e))
    os.chmod(os.path.join(e.data, "ccguard", "gh-wrapper"), 0o555)
    _, calls = e.run("gh pr view 1", CLAUDE_CODE_SESSION_ID="s-2")
    os.chmod(os.path.join(e.data, "ccguard", "gh-wrapper"), 0o755)
    check("a record that cannot be written does not stop gh", len(calls) == 1 and record(e, "s-2") is None)


def start(e, session="s-1", **env):
    """Run the SessionStart hook; returns (its output, the lines it left for the shell)."""
    env_file = os.path.join(e.base, "envfile")
    proc = subprocess.run([sys.executable, INSTALL], text=True, capture_output=True,
                          input=json.dumps({"session_id": session, "source": "startup"}),
                          env=e.env(**{"CLAUDE_ENV_FILE": env_file, **env}))
    lines = open(env_file).read() if os.path.exists(env_file) else ""
    return proc, lines


@in_env
def test_session_start(e):
    e.set_config()
    proc, lines = start(e)
    check("off: nothing is written or said", not lines and not proc.stdout and proc.returncode == 0,
          (lines, proc.stdout, proc.stderr))
    e.set_config(gh_wrapper=True)
    e.run("gh pr view 1")
    old = os.path.join(e.data, "ccguard", "gh-wrapper", "old")
    open(old, "w").close()
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    open(os.path.join(e.data, "ccguard", "gh-wrapper", "other"), "w").close()
    proc, lines = start(e)
    check("on: one line for the shell, nothing said", lines.count("\n") == 1 and not proc.stdout,
          (lines, proc.stdout, proc.stderr))
    check("the record of this session is gone, an old one too, another session's stays",
          record(e) is None and record(e, "old") is None and record(e, "other") is not None)
    for shell in SHELLS:
        out, _ = e.run(lines + "command -v gh; command -v cat", shell, PATH=e.bin)
        check(f"{shell[0]}: the line puts the wrapper first and keeps PATH",
              out.stdout.split() == [WRAPPER, os.path.join(e.bin, "cat")], out.stdout)
    _, again = start(e)
    check("a second start does not repeat the line", again == lines, again)
    e.run("gh pr view 1")
    records = os.path.join(e.data, "ccguard", "gh-wrapper")
    os.chmod(records, 0o555)
    start(e)
    check("a record that cannot be removed no longer counts", not record(e), record(e))
    os.chmod(os.path.join(records, "s-1"), 0o644)
    e.run("gh pr view 1", CLAUDE_CODE_SESSION_ID="")
    with open(os.path.join(records, "s-1"), "w") as f:
        f.write(WRAPPER)
    os.chmod(os.path.join(records, "s-1"), 0o444)
    os.remove(os.path.join(e.base, "envfile"))
    proc, lines = start(e)
    check("a record that cannot be changed: said, and the wrapper is still put on PATH",
          "record" in proc.stdout and lines.count("\n") == 1, (proc.stdout, lines))
    os.chmod(records, 0o755)
    proc, _ = start(e, CLAUDE_ENV_FILE="")
    check("no env file: says that the wrapper is not in use", "not in use" in proc.stdout, proc.stdout)
    for value in ("yes", 1, None):
        e.set_config(gh_wrapper=value)
        proc, _ = start(e)
        check(f"gh_wrapper {value!r}: says that it must be true or false",
              "true or false" in proc.stdout and proc.returncode == 0, proc.stdout)


def main():
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for test in tests:
        test()
    print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'all passed'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
