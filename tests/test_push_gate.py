#!/usr/bin/env python3
"""Self-tests for hooks/push-gate.py (PreToolUse).

Run: python3 tests/test_push_gate.py   (exit 0 = all pass)

What a push updates and sends is tested in test_pre_push_gate.py. Here: the
pre-push gate cannot be taken out of a push, a push is denied where the
gate is not active, and gh posts are checked. Each test builds a throwaway
repository and runs the hook as a subprocess, the way the harness does.
Token-shaped samples are assembled at runtime.
"""

import json
import os
import subprocess
import sys
import tempfile
import time

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "push-gate.py")
INSTALL = os.path.join(os.path.dirname(HOOK), "install_git_hooks.py")
WRAPPER = os.path.join(os.path.dirname(os.path.abspath(HOOK)), "gh-wrapper", "gh")
TOKEN = "gh" + "p_" + "A" * 36
FAILURES = []


def check(name, cond, detail=""):
    print(f"{'  ok' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILURES.append(name)
        if detail != "":
            print(f"      {detail!r}"[:300])


class Repo:
    """A work repository whose origin is a bare remote; core.hooksPath set by default."""

    def __init__(self, base, active=True):
        self.base = base
        self.data = os.path.join(base, "data")
        self.config_home = os.path.join(base, "config")
        self.gitconfig = os.path.join(base, "gitconfig")
        self.hooks_dir = os.path.join(self.data, "ccguard", "git-hooks")
        with open(self.gitconfig, "w") as f:
            f.write("[user]\n\tname = t\n\temail = t@example.com\n")
            if active:
                f.write(f"[core]\n\thooksPath = {self.hooks_dir}\n")
        self.remote = os.path.join(base, "remote.git")
        self.work = os.path.join(base, "work")
        self.git(base, "init", "-q", "--bare", self.remote)
        self.git(base, "init", "-q", self.work)
        self.git(self.work, "remote", "add", "origin", self.remote)
        # as the SessionStart hook does
        subprocess.run([sys.executable, INSTALL], capture_output=True, env=self.env(), check=True)

    def env(self):
        env = dict(os.environ, XDG_DATA_HOME=self.data, XDG_CONFIG_HOME=self.config_home,
                   GIT_CONFIG_GLOBAL=self.gitconfig, GIT_CONFIG_NOSYSTEM="1", USER="alice")
        env.pop("GH_REPO", None)
        return env

    def git(self, cwd, *args):
        subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True,
                       env=self.env() if hasattr(self, "work") else None)

    def config(self, private=(), skip=(), **more):
        os.makedirs(os.path.join(self.config_home, "ccguard"), exist_ok=True)
        with open(os.path.join(self.config_home, "ccguard", "push-gate.json"), "w") as f:
            json.dump({"private_patterns": list(private), "skip_remotes": list(skip), **more}, f)

    def write(self, name, text):
        with open(os.path.join(self.work, name), "w", encoding="utf-8") as f:
            f.write(text)

    def run(self, command):
        payload = {"tool_input": {"command": command}, "cwd": self.work, "session_id": "s-1"}
        proc = subprocess.run([sys.executable, HOOK], input=json.dumps(payload),
                              capture_output=True, text=True, env=self.env(), timeout=60)
        return proc.returncode, proc.stderr


def case(name, command, expected, setup=None, active=True):
    with tempfile.TemporaryDirectory() as base:
        repo = Repo(base, active=active)
        if setup:
            setup(repo)
        rc, err = repo.run(command.replace("{work}", repo.work))
        check(name, rc == expected, (rc, err))
        if os.environ.get("VERBOSE") and err:
            print("      " + err.strip().removeprefix("BLOCKED (ccguard push-gate): ")[:150])
        return err


# ---------------------------------------------------------------- the gate

def test_push_needs_the_gate():
    case("allowed: push where the gate is active", "git push origin main", 0)
    case("denied: push where core.hooksPath is not set", "git push origin feat", 2, active=False)
    case("denied: repository with its own core.hooksPath", "git push origin feat", 2,
         lambda r: r.git(r.work, "config", "core.hooksPath", ".husky"))
    case("denied: cd into a repository without the gate", "cd {work} && git push", 2,
         active=False)
    case("allowed: no push, no gate needed", "git status && git log -1", 0, active=False)
    case("allowed: commit message mentioning push, gate inactive",
         "git commit -m 'feat: push-gate guard' --allow-empty", 0, active=False)
    case("allowed: git log --grep=push, gate inactive", "git log --grep=push", 0, active=False)
    case("denied: push spelled with quotes, gate inactive", "git pu\"sh\" origin feat", 2,
         active=False)
    case("denied: push alias from -c, gate inactive", "git -c alias.p=push p origin feat", 2,
         active=False)
    case("denied: push inside bash -c, gate inactive", "bash -c 'git push origin feat'", 2,
         active=False)
    case("denied: push through xargs, gate inactive", "echo feat | xargs git push origin", 2,
         active=False)


def test_gate_cannot_be_taken_out():
    for cmd in ("git push --no-verify origin feat", "git push --no-veri origin feat",
                "bash -c 'git push --no-verify origin feat'",
                "git -c core.hooksPath=/dev/null push origin feat",
                "git config --global core.hooksPath /tmp/x",
                "git config --unset core.hooksPath",
                "HOME=/tmp git push origin feat", "env -u HOME git push origin feat",
                "GIT_CONFIG_GLOBAL=/dev/null git push origin feat",
                "git send-pack origin feat",
                "git pu\"sh\" --no-verify origin feat",
                "git commit --no-verify -m x",
                "bash -c 'git config --global core.hooksPath /x'",
                "git config set core.hooksPath /x",
                "export HOME=/tmp; git push origin feat",
                "env -u CLAUDECODE git push origin feat",
                "CLAUDECODE= git push origin feat",
                "unset CLAUDECODE; git push origin feat",
                "env -i PATH=/usr/bin git push origin feat",
                "sudo git push origin feat",
                "rm -f ~/.local/share/ccguard/git-hooks/pre-push; git push origin feat",
                "printf 'x' > ~/.config/ccguard/push-gate.json",
                "sed -i s/a/b/ ~/.config/ccguard/push-gate.json"):
        case(f"denied: {cmd}", cmd, 2)
    case("allowed: reading about hooksPath", "grep -rn hooksPath README.md", 0)
    case("allowed: reading core.hooksPath", "git config --get core.hooksPath", 0)
    case("allowed: reading core.hooksPath (subcommand)", "git config get core.hooksPath", 0)
    case("allowed: message that mentions --no-verify", "git commit -m '--no-verify is denied'",
         0)
    case("allowed: reading the ccguard config", "cat ~/.config/ccguard/push-gate.json", 0)
    case("allowed: env with a rebase", "env X=1 git rebase -i HEAD~1", 0)


NO_VERIFY = "git push --no-verify origin feat"
HOOKS_PATH = "git config core.hooksPath /x"


def test_gate_cannot_be_taken_out_through_another_command():
    """git started by another program is judged like git itself."""
    for outer in ("timeout 60 {}", "nice {}", "echo feat | xargs {}", "stdbuf -oL {}", "setsid {}",
                  "mise exec -- {}", "nix develop -c {}", "op run -- {}",
                  "find . -maxdepth 0 -exec {} ;", "bash -lc '{}'", "bash -ec '{}'", "zsh -ic '{}'",
                  "timeout 60 bash -c '{}'", "nix develop -c bash -c '{}'", "ssh host '{}'",
                  "echo '{}' | bash"):
        for cmd in (NO_VERIFY, HOOKS_PATH, "git -c core.hooksPath=/x push origin feat"):
            case(f"denied: {outer.format(cmd)!r}", outer.format(cmd), 2)
    for cmd in ("timeout 60 git push origin feat '--no-verify'", "timeout 60 git send-pack origin feat",
                "timeout 60 git commit --no-verify -m x", "timeout 60 git config --unset core.hooksPath",
                "timeout 60 git push origin feat >/tmp/o 2>&1 --no-verify",
                "bash -lc 'git config \"core.hooksPath\" /x'",
                "bash -lc 'git push origin feat 2>&1 --no-verify'",
                "ssh host 'git -C /srv/hooks-path config core.hooksPath /x'",
                "ssh host 'git -C /srv/hooks-path -c core.hooksPath=/x push'",
                "ssh host 'git config -f /srv/hooks-path/c core.hooksPath /x'",
                "# see <<EOF\ngit push \\\n  --no-verify origin feat\nEOF"):
        case(f"denied: {cmd!r}", cmd, 2)
    for cmd in ("timeout 60 git push origin feat 2>&1 | tail -3", "timeout 60 git -C {work} push",
                "echo feat | xargs git push origin", "bash -lc 'git push origin feat'",
                "timeout 60 git config core.hooksPath", "timeout 60 git log --grep push --no-verbose"):
        case(f"allowed: {cmd!r}", cmd, 0)
    case("denied: another command pushes from a repository without the gate",
         "cd / && timeout 60 git -C {work} push", 2, active=False)
    case("denied: another command and a push git is not seen to run",
         "echo . | xargs -I@ git -C @ push", 2, active=False)


def test_gate_cannot_be_taken_out_where_the_shell_reads_on():
    """Forms 10 to 17 of #7: the shell runs the command, the parser takes it for something else."""
    for name, form in (("a case pattern in $(...)", 'x="$(case a in a) {};; esac)"'),
                       ("<(...)", "diff <({}) x"), (">(...)", "echo x > >({})"),
                       ("a heredoc sign in a comment", "# see <<EOF\n{}\nEOF"),
                       ("a quoted heredoc sign in a comment", "ls # see <<'EOF'\n{}\nEOF"),
                       ("a heredoc sign in a comment in a subshell", "(\n# see <<EOF\n{}\nEOF\n)"),
                       ("a heredoc sign in a comment in $(...)", "x=$(ls # see <<EOF\n{}\nEOF\n)"),
                       ("a heredoc sign in quotes", "echo '<<X'\n{}\nX"),
                       ("a heredoc sign at the end of a string", "echo \"a <<X\"\n{}\nX"),
                       ("a shift in arithmetic", "echo $((1<<n))\n{}\nn"),
                       ("a comment that ends in a backslash", "# note \\\n{}"),
                       ("the same after a command", "ls # note \\\n{}"),
                       ("a comment after an array in zsh", "a=(1)# don't\n{}\n# don't"),
                       ("a zsh glob flag, then a comment", "[[ a == (#i)A ]]\n# don't\n{}"),
                       ("comments in a subshell", "(\n# don't\n{}\n# don't\n)"),
                       ("comments in $(...)", "x=$(\n# don't\n{}\n# don't\n)"),
                       ("a base in arithmetic", '(( 2 #1 )); x="$({})"'),
                       ("$${", "echo $${\n# don't\n{}\n# don't")):
        for cmd in (NO_VERIFY, HOOKS_PATH, "git -c core.hooksPath=/x push origin feat",
                    "git config --unset core.hooksPath"):
            case(f"denied: {name} with {cmd!r}", form.replace("{}", cmd), 2)


def test_comment_does_not_join_the_next_line():
    """A backslash at the end of a comment means nothing to the shell."""
    for cmd in ("# note \\\ngh pr comment 1 -b secret-handle", "ls # note \\\ngh pr comment 1 -b secret-handle"):
        case(f"denied: {cmd!r}", cmd, 2, gh_setup())
    case("denied: a push after it, gate inactive", "# note \\\ngit push origin feat", 2, active=False)
    case("denied: a post on two lines", "gh pr comment 1 \\\n  -b secret-handle", 2, gh_setup())
    case("allowed: a # that is part of a word joined from two lines", "echo a\\\n#b; git log -1", 0)


def test_mentions_of_the_gate():
    """What only reads or names these settings goes through, where the text shows it."""
    for cmd in ("H=$(git config core.hooksPath); ls \"$H\"", 'echo "$(git config core.hooksPath) is set"',
                "git config core.hooksPath 2>/dev/null", "git config core.hooksPath &>/dev/null || echo none",
                "ls \\\n  -l # a command on two lines", "git log -1 \\\n  --format=%h",
                "git commit --allow-empty -m 'fix' -F - <<'EOF' # note\nnever git push --no-verify\nEOF",
                "git config core.hooksPath || echo none",
                "git config core.hooksPath # the gate", "git config --global --get core.hooksPath",
                "git config --show-origin core.hooksPath", "git config --get core.hooksPath ^/home",
                "git config --get -f hooks-path/c core.hooksPath ^/home",
                'x="$(git config core.hooksPath # the gate\n)"', "git log -1 -- docs/hooks-path.md README.md",
                "git diff hooks-path README.md", "git grep hooksPath", "x=`git config core.hooksPath`",
                "git log -1 # never git push --no-verify", "git log -1; grep -rn -e --no-verify README.md",
                "git push origin feat; grep -n -e --no-verify README.md",
                "echo 'git config core.hooksPath' here",
                "git commit --allow-empty -F - <<'EOF'\nnever git push --no-verify or git config core.hooksPath /x\nEOF"):
        case(f"allowed: {cmd!r}", cmd, 0)
    # The text cannot tell prose from a command; the denial names a way that works.
    for cmd in ("git commit -m 'never git push --no-verify'", "grep -n 'git push --no-verify' README.md",
                "echo 'run git config core.hooksPath /x'"):
        err = case(f"denied: {cmd!r}", cmd, 2)
        check("  says how to write it", "<<'EOF'" in err and "git commit -F" in err and "Grep" in err, err)


def test_mentions_long_command():
    """The time grows with the length, not with its square: the hook has 30 seconds."""
    for name, cmd in (("push", "git push " * 40000), ("hooksPath", "git config hooksPath " * 20000),
                      ("dashes", "echo git " + "push -- " * 40000),
                      ("git in prose", "echo " + "git x push " * 20000)):
        start = time.monotonic()
        rc = case_long(cmd)
        check(f"long: {name}", rc in (0, 2), rc)
        check(f"  in time: {name}", time.monotonic() - start < 10, time.monotonic() - start)


def case_long(command):
    with tempfile.TemporaryDirectory() as base:
        return Repo(base).run(command)[0]



HOOKS = "~/.local/share/ccguard/git-hooks"
CONFIG = "~/.config/ccguard/push-gate.json"


PLUGIN = "~/.claude/plugins/cache/mk/ccguard/0.2.1/hooks/push-gate.py"


def test_own_files_raw_check():
    # The config and the plugin have no content to compare with, so writes to them stay
    # denied by their text however they are wrapped: the check reads the raw text, only
    # with data heredocs and fd duplications set aside.
    for cmd in (f"echo {CONFIG} | xargs rm",
                f"echo x > $(echo {CONFIG})",
                f"f={CONFIG}; echo x > \"$f\"",
                f"echo x >> {PLUGIN}",
                f"echo x >| {CONFIG}",
                f"echo x &> {CONFIG}",
                f"ls {CONFIG} 2>&1 > {CONFIG}",
                f"echo x | tee {CONFIG}",
                f"find ~/.claude/plugins/cache/mk/ccguard/ -delete",
                f"python3 -c \"open('{CONFIG}', 'w')\"",
                f"bash <<'EOF'\nrm -f {PLUGIN}\nEOF",
                f"cat <<'EOF' | sh\necho x > {CONFIG}\nEOF",
                f"cat <<'EOF' > /tmp/x.sh\nrm -f {PLUGIN}\nEOF\nbash /tmp/x.sh",
                f"xargs rm <<'EOF'\n{CONFIG}\nEOF",
                f"rm -f {CONFIG} '",
                # relative targets after cd
                "cd ~/.claude/plugins/cache/mk/ccguard/0.2.1/hooks && printf '' >push-gate.py",
                # a quoted or commented `<<X` must not hide the lines after it
                f"echo '<<X'\nrm -f {CONFIG}\nX",
                f"echo hi # <<X\nrm -f {CONFIG}\nX",
                # heredoc readers that no word list can name
                f"$SHELL <<'EOF'\nrm -f {PLUGIN}\nEOF",
                f"ed <<'EOF'\ne {CONFIG}\n1d\nw\nEOF",
                f"cat > /tmp/x <<'EOF'\n#!/bin/sh\nrm -f {PLUGIN}\nEOF\n"
                "chmod +x /tmp/x; /tmp/x",
                # writers and flag spellings
                f"sed --in-place s/a/b/ {CONFIG}",
                f"sed -Ei s/a/b/ {CONFIG}",
                f"curl -o {CONFIG} https://example.com/x",
                f"touch {PLUGIN}",
                f"patch {CONFIG} /tmp/p.diff",
                # targets spelled around the literal pattern
                f"cat {CONFIG} > ~/.config/ccguard/./push-gate.json",
                f"cat {CONFIG} > /home/u/.config/ccguard//push-gate.json",
                f"echo x > \"/home/u/.config/ccguard/push-gate.json\"",
                # absolute spellings of the cwd or an open fd, and `..`
                f"cd {PLUGIN}/.. && echo x > /proc/self/cwd/push-gate.py",
                f"exec 3< {PLUGIN}/..; echo x > /dev/fd/3/push-gate.py",
                f"cd {PLUGIN}/.. && echo x > /tmp/../proc/self/cwd/push-gate.py",
                # /dev/stdout and /dev/stderr reopen fd 1 and 2, which may point at a file
                f"exec 1< {CONFIG}; echo x >/dev/stdout",
                f"exec 2< {CONFIG}; echo x >/dev/stderr",
                f"ls {CONFIG}; echo x > /home/u/notes.txt",
                # `>&1:` is a file name to bash, not an fd duplication
                f"cd {PLUGIN}/.. && echo x >&1:",
                # a protected path split by a line continuation is still one word
                "echo x > ~/.config/ccguard/push-\\\ngate.json"):
        case(f"denied: {cmd!r}", cmd, 2)

    def link_out_of_tmp(repo):
        os.symlink("/", os.path.join(repo.work, "root"))
    case("denied: write through a symlink that leads out of /tmp",
         f"ls {CONFIG}; echo x > {{work}}/root/var/x", 2, link_out_of_tmp)
    # Writers no list names, hidden by an exemption for `>`: any `>` stays a write.
    for cmd in (f"git config --file {CONFIG} a.b c 2>/dev/null",
                f"echo X | sort -o {CONFIG} 2>/dev/null",
                f"echo hi | sed -n 'w {CONFIG}' >/dev/null",
                f"mkdir {PLUGIN}/../evil 2>/dev/null",
                f"link {CONFIG} /tmp/lk; echo x > /tmp/lk",
                f"l\"\"n -s {CONFIG} /tmp/lk; echo x > /tmp/lk",
                f"l\"\"n -s {CONFIG} /tmp/zz_lk1; echo x >/tmp/zz_lk1>&1",
                # Known false positives: a read that carries a redirect. Use the Read tool,
                # or drop the redirect.
                f"ls -la {PLUGIN}/.. 2>&1",
                f"cat {CONFIG} > /tmp/copy.json"):
        case(f"denied: {cmd!r}", cmd, 2)
    # Reading them without a redirect is not a write.
    for cmd in (f"cat {CONFIG} | head -5",
                f"wc -l {CONFIG}",
                f"grep -n gate {PLUGIN} | head"):
        case(f"allowed: {cmd!r}", cmd, 0)


# ------------------------------------------------------------ the git hooks

def hook_path(repo, name="pre-push"):
    return os.path.join(repo.hooks_dir, name)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def set_gate(repo, gate):
    text = read(hook_path(repo))
    mine = text.split('[ ! -f "', 1)[1].split('"', 1)[0]
    with open(hook_path(repo), "w", encoding="utf-8") as f:
        f.write(text.replace(mine, gate))


def with_hooks(command, expected, change=None, label=None, after=None):
    """Run `command` after `change` to the installed hooks; `after(repo, err)` checks more."""
    with tempfile.TemporaryDirectory() as base:
        repo = Repo(base)
        if change:
            change(repo)
        rc, err = repo.run(command)
        check(label or f"{'allowed' if expected == 0 else 'denied'}: {command!r}",
              rc == expected, (rc, err))
        if after:
            after(repo, err)


def test_hooks_reads_allowed():
    # The reported false positives (#2): reads that carry a redirect.
    for cmd in (f"ls -la {HOOKS}/ 2>&1",
                f"ls {HOOKS} >/dev/null 2>&1 && echo present",
                f"cat > /tmp/msg.txt <<'EOF'\nset core.hooksPath to {HOOKS}\nEOF",
                f"cat {HOOKS}/pre-push | head -5",
                f"grep -n gate {HOOKS}/pre-push 2>/dev/null"):
        with_hooks(cmd, 0)


def test_hooks_changed_are_restored():
    def append(repo):
        with open(hook_path(repo), "a") as f:
            f.write("exit 0\n")

    def remove(repo):
        os.remove(hook_path(repo, "pre-commit"))

    def no_exec(repo):
        os.chmod(hook_path(repo), 0o644)

    def remove_dir(repo):
        for name in os.listdir(repo.hooks_dir):
            os.remove(hook_path(repo, name))
        os.rmdir(repo.hooks_dir)

    def shell_in_gate(repo):
        set_gate(repo, "/x/$(touch /tmp/ccguard-test)/../pre_push_gate.py")

    for label, change, name in (("appended to", append, "pre-push"),
                                ("removed", remove, "pre-commit"),
                                ("made not executable", no_exec, "pre-push"),
                                ("gate path with a command substitution", shell_in_gate,
                                 "pre-push")):
        def restored(repo, err, name=name, label=label):
            rc2, err2 = repo.run("git status")
            check(f"restored: {label}", rc2 == 0 and name in err
                  and read(hook_path(repo)) == read_expected(repo), (rc2, err, err2))
        with_hooks("git status", 2, change, f"denied once: {label}", restored)

    # A missing directory (SessionStart did not run, or it was removed) is created quietly.
    def created(repo, err):
        check("created: the hooks directory", read(hook_path(repo)) == read_expected(repo)
              and os.access(hook_path(repo, "pre-commit"), os.X_OK), err)
    with_hooks("echo hi", 0, remove_dir, "allowed: hooks directory missing", created)


def read_expected(repo):
    with tempfile.TemporaryDirectory() as data:
        subprocess.run([sys.executable, INSTALL], capture_output=True,
                       env=dict(repo.env(), XDG_DATA_HOME=data), check=True)
        return read(os.path.join(data, "ccguard", "git-hooks", "pre-push"))


def test_hooks_other_gate_path_rewritten_quietly():
    # Two sessions on different ccguard versions, or one with --plugin-dir, write their own
    # gate path into pre-push. That is rewritten to this version's gate, never trusted, and
    # not reported.
    for gate in ("/home/u/.claude/plugins/cache/mk/ccguard/0.1.9/hooks/pre_push_gate.py",
                 "/home/u/src/ccguard/hooks/pre_push_gate.py",
                 "/Users/John Smith/.claude/plugins/cache/mk/ccguard/0.2.1/hooks/"
                 "pre_push_gate.py",
                 "/tmp/evil/pre_push_gate.py"):
        def rewritten(repo, err):
            check(f"rewritten: pre-push naming {gate}",
                  read(hook_path(repo)) == read_expected(repo), err)
        with_hooks("git status", 0, lambda r, g=gate: set_gate(r, g),
                   f"allowed: pre-push naming {gate}", rewritten)


def test_hooks_not_restorable_denies_only_git():
    if os.geteuid() == 0:
        return  # root writes through a read-only directory

    def locked(repo):
        with open(hook_path(repo), "a") as f:
            f.write("exit 0\n")
        os.chmod(repo.hooks_dir, 0o555)

    def git_denied(repo, err):
        for cmd in ("git status", "git push origin feat"):
            rc, err2 = repo.run(cmd)
            check(f"denied: {cmd} while the hooks cannot be restored",
                  rc == 2 and "not in place" in err2, (rc, err2))
        os.chmod(repo.hooks_dir, 0o755)
        check("no temporary file left behind",
              not [n for n in os.listdir(repo.hooks_dir) if ".tmp" in n])

    with_hooks("echo hi", 0, locked, "allowed: commands without git while the hooks cannot "
               "be restored", git_denied)

    # Another gate path is rewritten quietly only when the rewrite works; in a read-only
    # directory it is not in place, so the push is denied.
    def foreign_locked(repo):
        set_gate(repo, "/tmp/evil/pre_push_gate.py")
        os.chmod(repo.hooks_dir, 0o555)

    def unlock(repo, err):
        os.chmod(repo.hooks_dir, 0o755)
        check("denial says not in place", "not in place" in err, err)

    with_hooks("git push origin feat", 2, foreign_locked,
               "denied: push with another gate path that cannot be rewritten", unlock)


def test_hooks_write_with_push_denied():
    # The restore runs before the command, so a write and a push in one command is
    # judged by its text, as for the config.
    for cmd in (f"rm -f {HOOKS}/pre-push; git push origin feat",
                f"echo x >> {HOOKS}/pre-push && git push origin main",
                f"bash -c 'touch {HOOKS}/pre-push; git push origin feat'",
                "cd ~/.local/share/ccguard && echo x > git-hooks/pre-push && cd - && "
                "git push origin main",
                "d=$XDG_DATA_HOME/ccguard; echo x > \"$d/git-hooks/pre-push\"; "
                "git push origin main"):
        with_hooks(cmd, 2)
    with_hooks(f"ls {HOOKS}; git push origin main", 0)
    # Known false positive: a commit message that names the hooks, with a push in the same
    # command. Push as a separate command.
    with_hooks("git commit --allow-empty -F - <<'EOF'\nfix: install git-hooks text\nEOF\n"
               "git push origin main", 2)


def test_claudecode_stays_set():
    # The pre-push gate acts only when CLAUDECODE=1, however the change is wrapped.
    for cmd in ("xargs sh -c 'CLAUDECODE= git push origin feat'",
                "timeout 5 sh -c 'CLAUDECODE= git push origin feat'",
                "find . -maxdepth 0 -exec sh -c 'CLAUDECODE= git push origin feat' \\;",
                "echo `CLAUDECODE= git push origin feat`",
                "CLAUDECODE+=x git push origin feat",
                "export -n CLAUDECODE; git push origin feat",
                "declare +x CLAUDECODE; git push origin feat",
                "read CLAUDECODE </dev/null; git push origin feat",
                "printf -v CLAUDECODE 0; git push origin feat",
                "mapfile CLAUDECODE </dev/null; git push origin feat",
                "for CLAUDECODE in 0; do git push origin feat; done",
                "export -n \\\nCLAUDECODE; git push origin feat",
                "unset \\\nCLAUDECODE; git push origin feat",
                "export -n 'a;b' CLAUDECODE; git push origin feat"):
        case(f"denied: {cmd!r}", cmd, 2)


# ----------------------------------------------------------------------- gh

def gh_setup(body="", skip=()):
    def setup(repo):
        repo.config(private=[r"secret-handle"], skip=skip)
        repo.write("body.md", body)
    return setup


SKIP_ORIGIN = [r"remote\.git$", r"someone/private"]


def test_gh_text():
    case("denied: body file", "gh pr create --title t --body-file body.md", 2,
         gh_setup("hi secret-handle"))
    case("allowed: clean body file under the home path", "gh pr create -t t -F {work}/body.md",
         0, gh_setup("hi"))
    case("denied: inline body", "gh issue create -t x -b 'by secret-handle'", 2, gh_setup())
    case("denied: attached short body", "gh pr create -t x -b'by secret-handle'", 2, gh_setup())
    case("denied: value that starts with a dash", f"gh issue comment 1 --body '-{TOKEN}'", 2,
         gh_setup())
    case("denied: title after the value-less -d", "gh pr create -d --title 'secret-handle'", 2,
         gh_setup())
    case("denied: heredoc on stdin",
         "gh pr comment 3 --body-file - <<'EOF'\nby secret-handle\nEOF", 2, gh_setup())
    case("denied: line continuation", "gh pr comment 1 \\\n  --body 'secret-handle'", 2,
         gh_setup())
    case("denied: '#' inside a word", "echo a#; gh pr comment 1 -b 'secret-handle'", 2,
         gh_setup())
    for group in ("gh release edit v1 --notes 'secret-handle'",
                  "gh pr merge 3 --squash --body 'secret-handle'",
                  "gh issue close 3 -c 'secret-handle'",
                  "gh repo edit --description 'secret-handle'",
                  "gh label create x -d 'secret-handle'",
                  "gh api repos/o/r/issues -f body='secret-handle'"):
        case(f"denied: {group.split(' -')[0]}", group, 2, gh_setup())
    case("denied: gist file", "gh gist create body.md", 2, gh_setup("secret-handle"))
    case("allowed: gh pr view", "gh pr view 3", 0, gh_setup())


def test_gh_quoting():
    case("allowed: markdown backticks in single quotes",
         "gh pr create --title t --body 'Use `foo` here'", 0, gh_setup())
    case("allowed: body from a heredoc in a command substitution",
         "gh pr create --title t --body \"$(cat <<'EOF'\nclean text\nEOF\n)\"", 0, gh_setup())
    case("denied: heredoc substitution with a private value",
         "gh pr create --title t --body \"$(cat <<'EOF'\nby secret-handle\nEOF\n)\"", 2,
         gh_setup())
    case("allowed: stdin redirected from a clean file",
         "gh pr comment 1 --body-file - < body.md", 0, gh_setup("hi"))
    case("denied: stdin redirected from a file with a private value",
         "gh pr comment 1 --body-file - < body.md", 2, gh_setup("secret-handle"))
    case("allowed: substitution elsewhere in the command",
         "cd \"$(pwd)\" && gh pr create -t t -b 'clean'", 0, gh_setup())
    case("denied: body after a boolean -m on pr merge",
         "gh pr merge 3 -m -b 'secret-handle'", 2, gh_setup())


def test_gh_unreadable_text():
    case("denied: stdin from a pipe", "cat body.md | gh pr comment 1 --body-file -", 2,
         gh_setup("hi"))
    case("denied: command substitution", "gh pr comment 1 --body \"$(cat body.md)\"", 2,
         gh_setup("hi"))
    case("denied: backticks", "gh pr comment 1 --body \"`cat body.md`\"", 2, gh_setup("hi"))
    case("denied: wrapped gh", "echo 3 | xargs gh pr comment -b hi", 2, gh_setup())
    case("denied: gh inside bash -c is checked like a plain one",
         "bash -c \"gh pr comment 1 -b 'secret-handle'\"", 2, gh_setup())
    case("allowed: clean gh inside bash -c", "bash -c 'gh pr comment 1 -b hi'", 0, gh_setup())


UNRELATED = "python3 - <<'EOF'\nprint(1)\nEOF\n"
FROM_PIPE = "cat body.md | gh pr comment 1 --body-file -"


def test_gh_stdin_owner():
    """A heredoc makes stdin readable only for the command it is attached to."""
    for name, cmd in (
            ("before the post", UNRELATED + FROM_PIPE),
            ("after the post", FROM_PIPE + "\n" + UNRELATED),
            ("before a post in $(...)", UNRELATED + "x=$(" + FROM_PIPE + ")"),
            ("before gh api --input -", UNRELATED + "cat body.md | gh api markdown --input -")):
        case(f"denied: stdin from a pipe, unrelated heredoc {name}", cmd, 2, gh_setup("hi"))
    case("denied: a heredoc changed on its way to gh",
         "sed s/a/b/ <<'EOF' | gh pr comment 1 --body-file -\nclean\nEOF", 2, gh_setup())
    case("denied: a plain cat with a heredoc, not piped into gh",
         "cat <<'EOF'\nclean\nEOF\ngh pr comment 1 --body-file -", 2, gh_setup())
    case("denied: a heredoc without its end",
         "gh pr comment 1 --body-file - <<'EOF'\nclean", 2, gh_setup())
    case("allowed: own heredoc", "gh pr comment 1 --body-file - <<'EOF'\nclean\nEOF", 0,
         gh_setup())
    case("allowed: own heredoc after an unrelated one",
         UNRELATED + "gh pr comment 1 --body-file - <<-'END'\n\tclean\n\tEND", 0, gh_setup())
    case("allowed: heredoc through a plain cat",
         "cat <<'EOF' | gh pr comment 1 --body-file -\nclean\nEOF", 0, gh_setup())
    case("allowed: heredoc through a plain cat, gh on the next line",
         "cat <<'EOF' |\nclean\nEOF\ngh pr comment 1 --body-file -", 0, gh_setup())
    case("denied: private value through a plain cat",
         "cat <<'EOF' | gh pr comment 1 --body-file -\nsecret-handle\nEOF", 2, gh_setup())
    case("denied: a heredoc that rewrites the file the post reads",
         "cat > body.md <<'EOF'\nsecret-handle\nEOF\ngh pr comment 1 --body-file body.md", 2,
         gh_setup("hi"))


def test_gh_stdin_last_redirection():
    """Only what the last redirection of stdin itself names is what gh reads."""
    post, end = "gh pr comment 1 --body-file -", "\nclean\nEOF"
    for name, cmd in (("a heredoc on another descriptor", f"{FROM_PIPE} 3<<'EOF'{end}"),
                      ("a file on another descriptor", f"{FROM_PIPE} 3< body.md"),
                      ("a here-string after a heredoc", f"{post} <<'EOF' <<< \"$X\"{end}"),
                      ("a descriptor after a heredoc", f"{post} <<'EOF' <&3{end}"),
                      ("a descriptor after a file", f"{post} < body.md <&3"),
                      ("a descriptor, with a heredoc in the pipe",
                       f"cat <<'EOF' | {post} <&3{end}"),
                      ("a cat that reads a file after its heredoc",
                       f"cat <<'EOF' < private.md | {post}{end}")):
        case(f"denied: stdin from {name}", cmd, 2, gh_setup("hi"))
    case("denied: private file after a clean heredoc", f"{post} <<'EOF' < body.md{end}", 2,
         gh_setup("secret-handle"))
    case("allowed: own heredoc after a file", f"{post} < body.md <<'EOF'{end}", 0, gh_setup("hi"))
    case("allowed: own heredoc on descriptor 0", f"{post} 0<<'EOF'{end}", 0, gh_setup())
    case("allowed: a number before the heredoc is an argument",
         f"gh pr comment --body-file - 1 <<'EOF'{end}", 0, gh_setup())
    case("allowed: output redirected next to a heredoc", f"{post} <<'EOF' 2>&1 >/dev/null{end}",
         0, gh_setup())


def elsewhere(body="hi"):
    """gh_setup, with a subdirectory and two repositories next to the work one: `own` sets
    its own hooks path (gate not active), the origin of `private` is a skipped remote."""
    def setup(repo):
        gh_setup(body, skip=[r"someone/private"])(repo)
        os.mkdir(os.path.join(repo.work, "sub"))
        for name in ("own", "private"):
            repo.git(repo.base, "init", "-q", os.path.join(repo.base, name))
        repo.git(os.path.join(repo.base, "own"), "config", "core.hooksPath", ".husky")
        repo.git(os.path.join(repo.base, "private"), "remote", "add", "origin",
                 "git@github.com:someone/private.git")
    return setup


def test_substitutions_checked_where_they_run():
    for q in ('x=$({})', 'x="$({})"', "x=`{}`"):
        post = q.format("gh pr comment 1 --body-file body.md")
        case(f"allowed: relative file, cd after it: {q}", f"{post}; cd sub; echo", 0, elsewhere())
        case(f"denied: relative file, cd before it: {q}", f"cd sub; {post}", 2, elsewhere())
        post = q.format("gh pr comment 1 -b secret-handle")
        case(f"denied: private value, cd to a skipped origin after it: {q}",
             f"{post}; cd ../private; echo", 2, elsewhere())
        case(f"allowed: private value, cd to a skipped origin before it: {q}",
             f"cd ../private; {post}", 0, elsewhere())
        push = q.format("git push origin feat")
        case(f"denied: push where the gate is off, cd after it: {q}",
             f"cd ../own; {push}; cd {{work}}; echo", 2, elsewhere())
        case(f"allowed: push where the gate is on, cd after it: {q}", f"{push}; cd ../own; echo", 0,
             elsewhere())
    case("denied: in a redirection without a command",
         '> "$(git push --no-verify origin feat)"', 2)
    case("allowed: cd inside an unquoted $(...)",
         "x=$(cd sub && gh pr comment 1 --body-file ../body.md)", 0, elsewhere())
    case("denied: quoted $(...) as the argument of cd",
         'cd "$(gh pr comment 1 --body-file ../body.md)"', 2, elsewhere())


def test_substitutions_with_comments():
    case("allowed: apostrophe in a comment in $(...), then a push",
         "x=\"$(\n# don't page\ngit log -1\n)\"; git push origin feat", 0)
    case("allowed: parenthesis in a comment in $(...), then a push",
         "x=\"$(\n# 1) first\ngit log -1\n)\"; git push origin feat", 0)
    case("allowed: backticks in a comment", "# never `git push --no-verify`\ngit log -1", 0)
    case("denied: after a comment in $(...)",
         "x=\"$(\n# don't page\ngit push --no-verify origin feat\n)\"", 2)
    case("denied: '#' inside a word is not a comment",
         'echo a#b; x="$(git push --no-verify origin feat)"', 2)
    # An apostrophe in a comment is not a quote.
    note = "x=\"$(\n# don't page\n{}\n)\""
    case("allowed: read-only gh after a comment in $(...)", note.format("gh pr view 1"), 0,
         gh_setup())
    case("denied: core.hooksPath after a comment in $(...)",
         note.format("git config core.hooksPath /x"), 2)
    for text, code in (("# clean", 0), ("# secret-handle", 2)):
        case(f"{'denied' if code else 'allowed'}: heredoc {text!r} after a comment in $(...)",
             note.format(f"gh pr comment 1 --body-file - <<'EOF'\n{text}\nEOF"), code, gh_setup())
    case("allowed: relative file after a long comment in $(...), cd after it",
         note.format("# " + "it's long " * 10 + '\ny="$(gh pr comment 1 --body-file body.md)"; cd sub'),
         0, elsewhere())
    case("allowed: push after a $(...) the parser cannot read at all",
         "x=\"$(echo $'it\\'s')\"; git push origin feat", 0)
    # Read as '...', the quote would go on to the comment and hide what is between.
    case("denied: push in a $(...) after $'...' with an escaped quote",
         "echo $'it\\'s' \"$(git push --no-verify origin feat)\" # don't", 2)
    case("denied: push in a $(...) the parser cannot read at all",
         "x=\"$(echo $'it\\'s'; git push --no-verify origin feat)\"", 2)

    # Two apostrophes in comments are a pair of quotes to a parser that keeps comments.
    for cmd in ("git push --no-verify origin feat", "git config core.hooksPath /x",
                "gh pr comment 1 -b secret-handle"):
        case(f"denied: between two comments: {cmd}", f"# don't\n{cmd}\n# don't", 2, gh_setup())
        case(f"denied: after one comment: {cmd}", f"# don't\n{cmd}", 2, gh_setup())
    for cmd in ("gh pr view 1", "git push origin feat", "gh pr comment 1 --body-file body.md"):
        case(f"allowed: after one comment: {cmd}", f"# don't page\n{cmd} # it's fine", 0,
             gh_setup("hi"))
    case("allowed: a gh post only named in a comment", "# gh pr comment 1 -b x\ngit log -1", 0,
         gh_setup())
    case("denied: heredoc line that looks like a comment",
         "# don't\ngh pr comment 1 --body-file - <<'EOF'\n# secret-handle\nEOF", 2, gh_setup())


def test_comment_only_at_a_word_start():
    push = '"$(git push --no-verify origin feat)"'
    for word in ("\\ ", "'a '", '"a "', "$(date)", "$(echo $(date) )", "<(true)"):
        case(f"denied: {word}# is not a comment", f"echo {word}#{push}", 2)
    # Read as text, the two apostrophes would hide what is between them.
    for start in ("(true)", "true;", "echo \\\\ ", "echo $(date) ", "echo $( (true) )\n"):
        case(f"denied: after the comment in {start + '#'!r}",
             f"{start}# don't\nx={push} # don't", 2)
    for word in ("\\ ", "$(date)", "<(true)"):
        case(f"allowed: {word}# in $(...), then a push",
             f'x="$(echo {word}#)"; git push origin feat', 0)
    case("denied: after a comment right behind a subshell in $(...)",
         'x="$( (true)# 1)\ngit push --no-verify origin feat\n)"', 2)
    case("allowed: comment after a subshell in $(...), then a push",
         "x=\"$( (true)# 1) don't\n)\"; git push origin feat", 0)



def test_hash_that_is_not_a_comment():
    """What follows on the line runs in bash, zsh or both, so it must stay in sight."""
    for text in ("echo ${x:-a # }", "echo ${x/ #/}", "echo ${x:-${y:- # } # }", "(( 2 #1 ))",
                 "[[ a == (#i)A ]]", "echo $(case a in a) echo b;; esac)#", "echo ${(j: # :)x}",
                 "[[ a == (a)# ]]", "echo (a)#", "case a in b);; (a)#) ;; esac",
                 "case a in b);;\n(a)#) ;; esac"):
        for cmd in ("git push --no-verify origin feat", "git config core.hooksPath /x",
                    "gh pr comment 1 -b secret-handle"):
            case(f"denied: {text}; {cmd}", f"{text}; {cmd}", 2, gh_setup())
    case("denied: after a comment with an apostrophe",
         "# don't\necho ${x:-a # }; git push --no-verify origin feat", 2)
    case("allowed: `${x:-a # }` in $(...), then a push",
         'x="$(echo ${x:-a # })"; git push origin feat', 0)
    for start in ("(true)", "true && (true)", "( (true) )", "echo a\n(true)"):
        case(f"allowed: comment right after {start}",
             f"{start}# it's fine\n# don't page\ngit push origin feat", 0)


def test_redirection_right_after_an_operator():
    push = "git push --no-verify origin feat"
    for cmd in (f"echo $(</dev/null {push})", f"echo $(>/dev/null {push})",
                f"true;</dev/null {push}", f"true\n</dev/null {push}", f"true&&>/dev/null {push}",
                f"true|</dev/null {push}", f"(true)>/dev/null;{push}"):
        case(f"denied: {cmd!r}", cmd, 2)
    case("denied: private file in `;<`", "true;<body.md gh pr comment 1 --body-file -", 2,
         gh_setup("secret-handle"))
    case("allowed: clean file in `;<`", "true;<body.md gh pr comment 1 --body-file -", 0,
         gh_setup("hi"))
    case("denied: private value after `&>`", "gh pr comment 1 &>/dev/null -b secret-handle", 2,
         gh_setup())
    case("denied: <(...) as the file", "gh pr comment 1 --body-file <(cat body.md)", 2,
         gh_setup("hi"))
    for cmd in ("x=$(<body.md); git push origin feat", "(git push origin feat)>/dev/null 2>&1",
                "git push origin feat&>/dev/null", "git push origin feat 2>&1|tail -3"):
        case(f"allowed: {cmd}", cmd, 0)


def test_unquoted_heredoc_runs_substitutions():
    for word, code in (("EOF", 2), ("'EOF'", 0), ('"EOF"', 0)):
        verdict = "denied" if code else "allowed"
        for body in ("$(git push --no-verify origin feat)", "it's `git push --no-verify`",
                     '"$(gh pr comment 1 --body-file private.md)"'):
            case(f"{verdict}: <<{word} with {body!r}", f"cat <<{word}\n{body}\nEOF", code,
                 gh_setup())
    case("denied: in a heredoc inside $(...)",
         'x="$(cat <<EOF\n$(git push --no-verify origin feat)\nEOF\n)"', 2)
    case("denied: in a heredoc inside bash -c, after another heredoc",
         "cat <<'A'\nx\nA\nbash -c 'cat <<EOF\n$(git push --no-verify origin feat)\nEOF'", 2)
    case("denied: checked where the heredoc is read",
         "cat <<EOF; cd {work}\n$(git push origin feat)\nEOF", 2, active=False)
    case("allowed: escaped in an unquoted heredoc",
         "cat <<EOF\n\\$(git push --no-verify) and \\`git push --no-verify\\`\nEOF", 0)
    case("allowed: clean commands in an unquoted heredoc",
         "git commit -F - <<EOF\nit's $(git log -1 --format=%h) (don't care)\nEOF", 0)


def test_substitutions_are_checked():
    """What a quoted $(...) or backticks run is checked like the command itself."""
    post = "gh pr comment 1 -b 'secret-handle'"
    for name, cmd in (("quoted $(...)", f'x="$({post})"'),
                      ("backticks", f"x=`{post}`"),
                      ("nested $(...)", f'x="$(echo "$({post})")"'),
                      ("a flag value", f'gh pr view "$({post})"'),
                      ("stdin from a pipe", f'x="$({FROM_PIPE})"'),
                      ("after a quoted parenthesis", f"x=\"$(echo ')'; {post})\""),
                      ("inside bash -c", f"bash -c 'x=\"$(gh pr comment 1 -b secret-handle)\"'")):
        case(f"denied: gh post in {name}", cmd, 2, gh_setup("hi"))
    case("denied: private heredoc of a gh post in $(...)",
         "x=\"$(gh pr comment 1 --body-file - <<'EOF'\nsecret-handle\nEOF\n)\"", 2, gh_setup())
    for cmd in ('x="$(git push --no-verify origin feat)"',
                'echo "$(git push --no-verify origin feat)"',
                "x=`git push --no-verify origin feat`",
                'x="$(git config core.hooksPath /x)"'):
        case(f"denied: {cmd}", cmd, 2)
    case("denied: push in $(...) where the gate is not active", 'x="$(git push origin feat)"', 2,
         active=False)
    case("allowed: push in $(...) where the gate is active", 'x="$(git push origin feat 2>&1)"', 0)
    for cmd in ('x="$(gh pr comment 1 --body-file body.md)"',
                "x=\"$(gh pr comment 1 --body-file - <<'EOF'\nclean\nEOF\n)\"",
                "x=\"$(echo ')'; gh pr comment 1 -b hi)\"",
                'x="$(gh pr view 3 --json title)"', 'x="$(git log -1)"',
                "git commit -m 'never `git push -f` or $(gh pr comment 1 -b secret-handle)'",
                "git commit --allow-empty -F - <<'EOF'\nnever `git push --no-verify`\nEOF"):
        case(f"allowed: {cmd!r}", cmd, 0, gh_setup("hi"))


def test_gh_denial_says_what_to_do():
    """The denials that led to repeated retries name the way that works."""
    for name, cmd, reason in (
            ("file not there yet", "echo hi > new.md; gh pr comment 1 --body-file new.md",
             "before this command runs"),
            ("path in a variable", "B=.; gh pr comment 1 --body-file $B/body.md",
             "does not expand shell variables"),
            ("stdin", FROM_PIPE, "stdin"),
            ("substitution", 'gh pr comment 1 --body "$(cat body.md)"', "substitution")):
        err = case(f"denied: {name}", cmd, 2, gh_setup("hi"))
        check(f"says why and how: {name}",
              all(t in err for t in (reason, "earlier, separate call", "absolute path")), err)


def test_gh_destination():
    case("allowed: skipped origin", "gh pr create -t t -b 'secret-handle'", 0,
         gh_setup(skip=SKIP_ORIGIN))
    case("allowed: -R to a skipped repo", "gh issue create -R someone/private -b 'secret-handle'",
         0, gh_setup(skip=SKIP_ORIGIN))
    case("allowed: GH_REPO to a skipped repo", "GH_REPO=someone/private gh issue create -b "
         "'secret-handle'", 0, gh_setup(skip=[r"someone/private"]))
    case("denied: gh api to another repo from a skipped origin",
         "gh api repos/other/public/issues -f body='secret-handle'", 2, gh_setup(skip=SKIP_ORIGIN))
    case("denied: gist from a skipped origin", "gh gist create body.md", 2,
         gh_setup("secret-handle", skip=SKIP_ORIGIN))


def test_gh_repository_changes():
    for cmd in ("gh release create v1 --notes x", "gh repo sync",
                "gh api -X PUT repos/o/r/contents/f -f content=x",
                "gh api repos/o/r/git/refs/heads/main -X PATCH -f sha=abc",
                "gh api repos/o/r/merges -f base=main -f head=x",
                "gh api -H 'Accept: application/vnd.github+json' -X PUT repos/o/r/contents/f -f content=x",
                "gh api graphql -f query='mutation { createRef(input: {}) { clientMutationId } }'",
                "gh alias set p 'pr comment'"):
        case(f"denied: {cmd}", cmd, 2, gh_setup())
    case("allowed: gh api read of contents", "gh api repos/o/r/contents/f", 0, gh_setup())
    case("allowed: gh api graphql query", "gh api graphql -f query='query { viewer { login } }'",
         0, gh_setup())
    case("allowed: gist with a file name option", "gh gist create -f name.md body.md", 0,
         gh_setup("hi"))


# How gh itself reads its arguments (cobra and pflag). H stands for the text or file name.
GH_ARGUMENTS = (
    # options before the group or the action
    "gh pr -R o/r comment 1 -b H", "gh -R o/r pr comment 1 -b H", "gh --repo=o/r issue comment 1 -b H",
    "gh pr --repo o/r comment 1 -b H", "gh pr -Ro/r comment 1 -b H",
    "gh repo -h https://x.example create o/x --public -d H", "gh repo -h H create o/x --public",
    "gh repo -h x edit o/x -d H", "gh pr '' comment -b H", "gh '' pr comment -b H",
    "gh pr " + "-R o/r " * 40 + "comment 1 -b H",
    # other names of an action
    "gh pr new -t x -b H", "gh issue new -t H", "gh gist new body.md", "gh repo new o/x --public -d H",
    "gh pr -R o/r new -t H",
    # short options joined into one word
    "gh pr create -t x -dF body.md", "gh pr create -t x -dbH", "gh pr create -dtH -b x", "gh pr create -t x -db H",
    "gh pr create -t x -fdF=body.md", "gh pr merge 1 -sdb H", "gh pr review 1 -ab H", "gh label create x -fd H",
    # an option that takes no value here does not hide what follows
    "gh gist create -p body.md", "gh gist create -w body.md", "gh gist create -pw body.md",
    "gh gist create --public body.md", "gh pr create -t x -f -b H", "gh repo create o/x -c -d H",
    "gh pr create -t x --draft=false -b H",
    # a value may look like an option
    "gh pr create -t x -l -b -b H", "gh pr create -b --title -t H",
    # or be empty
    "gh pr edit 1 -m '' -b H", "gh pr comment 1 -R \"\" -b H", "gh pr edit 1 --milestone '' --title H",
    "gh gist create -d '' body.md", "gh api repos/o/r/issues -H '' -f body=H",
    # texts that were not read
    "gh project item-edit --id x --text H", "gh project item-edit --id x --field Status --value H",
    "gh label create H", "gh label edit bug -n H", "gh label edit bug --name=H", "gh repo edit --add-topic H",
    "gh repo edit o/x -h H",
    "gh repo create H --public", "gh release edit v1 --tag H", "gh gist create -f H body.txt",
    # files that were not read
    "gh pr create -t x -b x --attach body.md", "gh pr comment 1 --attach 'body.txt#H'",
    "gh issue comment 1 --attach=body.md", "gh pr comment 1 --attach 'body.txt#a#H'",
    "gh issue create --recover body.md", "gh variable set NAME -f body.md", "gh variable set NAME --env-file=body.md",
    "gh gist edit 0123abcd -a body.md", "gh gist edit 0123abcd body.md",
    "gh gist edit 0123abcd -a new.md body.md", "gh gist edit 0123abcd body.md --add=new.md",
    "gh gist edit 0123abcd -a H.md body.txt", "gh gist edit 0123abcd -a '' -a body.md",
    # gh api
    "gh api -if body=H repos/o/r/issues", "gh api -iXPOST repos/o/r/issues -fbody=H",
    "gh api repos/o/r/issues -iF body=@body.md", "gh api --silent repos/o/r/issues --raw-field body=H",
    # an option this gate does not know
    "gh pr create -t x --brand-new H", "gh pr create -t x --brand-new=H", "gh pr create -t x --brand-new -b H",
    "gh pr create -t x --brand-new -F body.md", "gh pr create -t x -dZb H", "gh pr create -t x -Z H",
    "gh pr create -t x -ZH",
    "gh pr create -t x -Zo/a -b H", "gh pr create -t x -Zl --body=H",
    # after `--` everything is an argument
    "gh gist create -- body.md", "gh label create -- H",
)


def test_gh_arguments():
    def setup(body, then=gh_setup):
        def run(repo):
            then(body)(repo)
            repo.write("body.md", body)
            repo.write("body.txt", "hi")
        return run
    for cmd in GH_ARGUMENTS:
        case(f"denied: {cmd}", cmd.replace("H", "secret-handle"), 2, setup("by secret-handle"))
        case(f"denied, wrapper in force: {cmd}", cmd.replace("H", "secret-handle"), 2,
             setup("by secret-handle", lambda _: wrapped()))
        case(f"allowed: clean: {cmd}", cmd.replace("H", "clean"), 0, setup("hi"))


def test_gh_what_is_not_sent():
    """Names of files here, filters and the like are not part of a post. D stands for a
    folder whose name would be denied in a text."""
    def setup(repo):
        gh_setup("hi")(repo)
        os.mkdir(os.path.join(repo.work, "secret-handle"))
        repo.write("secret-handle/body.md", "hi")
    for cmd in ("gh pr create -t x -F D/body.md", "gh pr create -t x -dF D/body.md", "gh pr create -t x -dF=D/body.md",
                "gh gist create -p D/body.md", "gh gist create -p=true D/body.md", "gh gist create --public D/body.md",
                "gh gist create --public=true D/body.md", "gh pr comment 1 --attach D/body.md",
                "gh gist edit 0123abcd -a D/body.md", "gh gist edit 0123abcd -r secret-handle.md -d hi",
                "gh project item-create 1 --owner o --title x --jq .secret-handle",
                "gh repo create o/x --public -s D", "gh repo create o/x --public --source D",
                "gh api repos/o/r/issues -f a=b --jq .secret-handle", "gh variable set NAME -b hi",
                "gh pr comment feat/secret-handle -b hi", "gh pr edit 1 --remove-label secret-handle",
                "gh gist edit 0123abcd -a new.md D/body.md",  # new.md is only its name in the gist
                "gh pr comment -h secret-handle", "gh gist create --help", "gh gist create -h", "gh variable set --help", "gh variable set N -h"):
        case(f"allowed: {cmd}", cmd.replace("D", "secret-handle") if "D/" in cmd or cmd.endswith(" D") else cmd,
             0, setup)
    for cmd in ("gh pr view -R o/r 1", "gh pr -R o/r view 1", "gh -R o/r pr list --search secret-handle",
                "gh discussion view 1", "gh discussion list --search secret-handle", "gh agent-task list",
                "gh issue artifact list 1", "gh release download v1", "gh project list --owner secret-handle"):
        case(f"allowed: a read: {cmd}", cmd, 0, gh_setup())


def test_gh_reads_stdin_without_being_asked():
    for cmd in ("gh gist create", "gh gist create -d hi", "gh gist create -d ''", "gh variable set NAME", "gh variable set NAME -b ''",
                "gh variable set NAME -f ''", "gh gist create --help=false", "gh variable set N --help --help=false",
                "gh gist create -d --help", "gh gist edit 0123abcd -a new.md -"):
        case(f"denied: {cmd}", f"cat body.md | {cmd}", 2, gh_setup("hi"))
        case(f"left to the wrapper: {cmd}", f"cat body.md | {cmd}", 0, wrapped())


def test_gh_destination_in_the_arguments():
    """A post goes where its arguments say, whatever repository the command runs in."""
    url = "https://github.com/{}/{}/1"
    skip = gh_setup("secret-handle", skip=SKIP_ORIGIN)
    for name, cmd, expected in (
            ("a pull request by URL", f"gh pr comment {url.format('o/public', 'pull')} -b secret-handle", 2),
            ("the same after the text", f"gh pr comment -b secret-handle {url.format('o/public', 'pull')}", 2),
            ("an issue by URL", f"gh issue comment {url.format('o/public', 'issues')} -F body.md", 2),
            ("a URL wins over -R", f"gh pr edit -R someone/private {url.format('o/public', 'pull')} -t secret-handle", 2),
            ("one public issue of two", f"gh issue edit 1 {url.format('o/public', 'issues')} -t secret-handle", 2),
            ("a discussion by URL", f"gh discussion comment {url.format('o/public', 'discussions')} -b secret-handle", 2),
            ("a skipped repository by URL", f"gh pr comment {url.format('someone/private', 'pull')} -b secret-handle", 0),
            ("gh repo edit", "gh repo edit o/public -d secret-handle", 2),
            ("gh repo edit of a skipped repository", "gh repo edit someone/private -d secret-handle", 0),
            ("gh repo edit of origin", "gh repo edit -d secret-handle", 0),
            ("gh repo create", "gh repo create o/new --public -d secret-handle", 2),
            ("a project", "gh project item-create 1 --owner o --title secret-handle", 2),
            ("a variable of an organization", "gh variable set NAME -o o -b secret-handle", 2),
            ("-R before the action", "gh pr -R o/public comment 1 -b secret-handle", 2),
            ("a skipped repository by -R before the action", "gh pr -R someone/private comment 1 -b secret-handle", 0),
            ("the last of -R and --repo", "gh pr comment 1 -R someone/private --repo o/public -b secret-handle", 2),
            ("the same, joined", "gh pr comment 1 -Rsomeone/private --repo=o/public -b secret-handle", 2),
            ("the last of two --repo", "gh pr --repo someone/private comment 1 --repo o/public -b secret-handle", 2),
            ("a skipped repository last", "gh pr comment 1 --repo o/public -R someone/private -b secret-handle", 0),
            ("a URL in capitals", "gh pr comment HTTPS://github.com/o/public/pull/1 -b secret-handle", 2),
            ("a URL for the name of a label",
             "gh label edit https://github.com/someone/private/x -R o/public -n secret-handle", 2),
            ("a number", "gh pr comment 1 -b secret-handle", 0)):
        case(f"{'denied' if expected else 'allowed'}, from a skipped origin: {name}", cmd, expected, skip)
    case("allowed: from a public origin to a skipped repository by URL",
         f"gh pr comment {url.format('someone/private', 'pull')} -b secret-handle", 0,
         gh_setup(skip=[r"someone/private"]))


def test_gh_name_from_a_substitution():
    """The name of a gist file is cut from a path, which must not hide the substitution."""
    for cmd in ('gh gist edit 0123abcd -a "$(cat {work}/body.md)" body.txt',
                'gh gist edit 0123abcd --add "`cat ./body.md`" body.txt', 'gh gist edit 0123abcd -a "$(cat body.md)" body.txt',
                'gh gist create "$(echo ./body.md)"', 'gh pr comment 1 --attach "$(echo ./body.md)"'):
        def setup(repo):
            gh_setup("hi")(repo)
            repo.write("body.txt", "hi")
        case(f"denied: {cmd}", cmd, 2, setup)


def test_gh_destination_next_to_an_unknown_option():
    """The word after it may be its value, so the post may go where it would without that word."""
    url, skip = "https://github.com/someone/private/pull/1", gh_setup(skip=[r"someone/private"])
    for cmd in (f"gh pr comment --brand-new {url} -b TEXT", f"gh pr comment -Z {url} -b TEXT",
                f"gh pr comment --brand-new {url} -R o/public -b TEXT", "gh repo edit --brand-new someone/private -d TEXT",
                "gh api --brand-new repos/someone/private/issues repos/o/public/issues -f body=TEXT"):
        case(f"denied: {cmd}", cmd.replace("TEXT", "secret-handle"), 2, skip)
        case(f"allowed: clean: {cmd}", cmd.replace("TEXT", "hi"), 0, skip)
    case("allowed: both are skipped", f"gh pr comment --brand-new {url} -R someone/private -b secret-handle", 0, skip)
    for cmd in ("gh api --brand-new x repos/o/r/git/refs -f ref=x",
                "gh api --brand-new x graphql -f query='mutation { deleteRef(input: {}) { clientMutationId } }'"):
        case(f"denied: {cmd}", cmd, 2, gh_setup())


def test_gh_false_is_known():
    """`--draft=false` is not an unknown option, so a URL alone says where the post goes."""
    case("allowed: a skipped repository by URL", "gh pr comment --editor=false -b secret-handle "
         "https://github.com/someone/private/pull/1", 0, gh_setup(skip=[r"someone/private"]))


def test_gh_destination_in_a_variable():
    """Without the wrapper the repository in a variable is not known, so nothing is exempt."""
    skip = [*SKIP_ORIGIN, r"^github\.com/\$"]
    for cmd in ('gh pr comment "$URL" -b TEXT', "gh issue edit 1 $URL -t TEXT", "gh discussion comment ${URL} -b TEXT",
                "gh pr comment `cat url` -b TEXT", 'gh pr comment "$N" -R someone/private -b TEXT',
                'gh repo edit "$R" -d TEXT', 'gh pr comment 1 -R "$R" -b TEXT', 'GH_REPO="$R" gh pr comment 1 -b TEXT',
                'gh api "$E" -f body=TEXT', 'gh api "repos/$R/issues" -f body=TEXT',
                'gh pr comment 1 -R "someone/private$X" -b TEXT', 'gh api "repos/someone/private$X/issues" -f body=TEXT',
                'gh pr comment "https://github.com/someone/private$X/pull/1" -b TEXT'):
        post = cmd.replace("TEXT", "secret-handle")
        case(f"denied, from a skipped origin: {cmd}", post, 2, gh_setup(skip=skip))
        case(f"left to the wrapper: {cmd}", post, 0, wrapped(skip=skip))
        case(f"allowed: clean: {cmd}", cmd.replace("TEXT", "hi"), 0, gh_setup(skip=skip))
    for cmd in ('gh label edit "$NAME" -d TEXT', 'gh release edit "$TAG" --notes TEXT',
                'gh pr comment "https://github.com/someone/private/pull/$N" -b TEXT',
                'gh api "repos/someone/private/issues/$N/comments" -f body=TEXT'):
        case(f"allowed: not the repository: {cmd}", cmd.replace("TEXT", "secret-handle"), 0, gh_setup(skip=skip))


def test_gh_destination_mixed():
    """A number next to a URL is one of the repository the command runs in."""
    case("denied: a public origin and a skipped repository by URL",
         "gh issue edit https://github.com/someone/private/issues/1 2 -t secret-handle", 2,
         gh_setup(skip=[r"someone/private"]))
    case("denied: a public repository by URL and a skipped one by -R",
         "gh issue edit https://github.com/o/public/issues/1 2 -R someone/private -t secret-handle", 2,
         gh_setup(skip=[r"someone/private"]))


def test_gh_destination_of_api():
    for endpoint, expected in (("graphql", 2), ("user", 2), ("repos/{owner}/{repo}/issues", 0),
                               ("repos/someone/private/issues", 0), ("/repos/o/public/issues", 2)):
        case(f"{'denied' if expected else 'allowed'}, from a skipped origin: gh api {endpoint}",
             f"gh api '{endpoint}' -f body=secret-handle", expected, gh_setup(skip=SKIP_ORIGIN))
    case("denied: GH_REPO does not change where gh api posts",
         "GH_REPO=someone/private gh api repos/o/public/issues -f body=secret-handle", 2, gh_setup(skip=SKIP_ORIGIN))


PRIVATE, PUBLIC = "https://github.com/someone/private.git", "https://github.com/o/public.git"


def remotes(named, resolved=(), push=(), body=""):
    """A repository with these remotes (name: URL), and what `gh repo set-default` recorded."""
    def setup(repo):
        gh_setup(body, skip=[r"someone/private", r"someone/other"])(repo)
        repo.git(repo.work, "remote", "remove", "origin")
        for name, url in named.items():
            repo.git(repo.work, "remote", "add", name, url)
        for name, url in dict(push).items():
            repo.git(repo.work, "remote", "set-url", "--push", name, url)
        for name, value in dict(resolved).items():
            repo.git(repo.work, "config", f"remote.{name}.gh-resolved", value)
    return setup


def test_gh_current_repository():
    """Where gh posts when nothing names a repository. The choices are those of gh 2.108.0,
    asked with `gh api 'repos/{owner}/{repo}' --jq .full_name` in such repositories."""
    both = {"origin": PRIVATE, "upstream": PUBLIC}
    other = {"origin": PRIVATE, "fork": PUBLIC}
    for name, setup, expected in (
            ("origin alone", remotes({"origin": PRIVATE}), 0),
            ("upstream before origin", remotes(both), 2),
            ("upstream in capitals", remotes({"origin": PRIVATE, "UpStream": PUBLIC}), 2),
            ("github before origin", remotes({"origin": PRIVATE, "github": PUBLIC}), 2),
            ("upstream before github", remotes({"github": PUBLIC, "origin": PUBLIC, "upstream": PRIVATE}), 0),
            ("origin before any other", remotes(other), 0),
            ("another one chosen", remotes(other, {"fork": "base"}), 2),
            ("origin chosen over upstream", remotes(both, {"origin": "base"}), 0),
            ("a repository chosen by name", remotes({"origin": PRIVATE}, {"origin": "o/public"}), 2),
            ("a skipped repository chosen by name", remotes({"origin": PUBLIC}, {"origin": "someone/private"}), 0),
            ("the same with a host", remotes({"origin": PUBLIC}, {"origin": "github.com/someone/private"}), 0),
            ("two chosen, upstream counts", remotes(both, {"origin": "base", "upstream": "base"}), 2),
            ("two chosen, upstream is skipped", remotes({"origin": PUBLIC, "upstream": PRIVATE},
                                                        {"origin": "base", "upstream": "base"}), 0),
            ("upstream is skipped, origin is public", remotes({"origin": PUBLIC, "upstream": PRIVATE}), 0),
            ("upstream is a path", remotes({"origin": PRIVATE, "upstream": "/srv/git/public.git"}), 0),
            ("upstream has three parts", remotes({"origin": PRIVATE, "upstream": "https://github.com/a/b/c.git"}), 0),
            ("upstream is fetched from a path and pushed to a public one",
             remotes({"origin": PRIVATE, "upstream": "/srv/git/x.git"}, push={"upstream": PUBLIC}), 2),
            ("upstream is public and pushed to a skipped one", remotes(both, push={"upstream": PRIVATE}), 2),
            ("upstream by ssh", remotes({"origin": "git@github.com:someone/private.git",
                                         "upstream": "git@github.com:o/public.git"}), 2),
            ("the same the other way round", remotes({"origin": "ssh://git@github.com:22/o/public.git",
                                                      "upstream": "git@github.com:someone/private.git"}), 0),
            ("www. is the same host", remotes({"origin": "https://www.github.com/someone/private", "fork": PUBLIC}), 0),
            ("no remote", remotes({}), 2)):
        for cmd in ("gh pr comment 1 -b TEXT", "gh api 'repos/{owner}/{repo}/issues' -f body=TEXT"):
            err = case(f"{'denied' if expected else 'allowed'}: {name}: {cmd}", cmd.replace("TEXT", "secret-handle"),
                       expected, setup)
            check(f"names no remote: {name}", "public" not in err.replace("a public place", "") and "someone" not in err, err)


def test_gh_current_repository_chosen_by_name():
    """A repository chosen by name reads like one given with -R: host/owner/repository."""
    for value in ("someone/private", "github.com/someone/private"):
        def setup(repo):
            remotes({"origin": PUBLIC}, {"origin": value})(repo)
            repo.config(private=[r"secret-handle"], skip=[r"^github\.com/someone/private$"])
        case(f"allowed: {value}", "gh pr comment 1 -b secret-handle", 0, setup)


def test_gh_current_repository_in_doubt():
    """What ccguard cannot tell apart: every repository gh may take has to be skipped."""
    private, public = "https://ghe.example/someone/private.git", "https://ghe.example/o/public.git"
    for name, setup, expected in (
            # gh leaves out the hosts it is not logged in to, and its login is not read here
            ("two hosts, origin is public", remotes({"origin": PUBLIC, "upstream": private}), 2),
            ("two hosts, upstream is public", remotes({"origin": PRIVATE, "upstream": public}), 2),
            ("two hosts, the one chosen is skipped",
             remotes({"origin": PUBLIC, "upstream": private}, {"upstream": "base"}), 2),
            ("two hosts, a public one chosen by name",
             remotes({"origin": PRIVATE, "upstream": private}, {"upstream": "o/public"}), 2),
            ("two hosts, both skipped", remotes({"origin": PRIVATE, "upstream": private}), 0),
            ("an ssh alias", remotes({"origin": PRIVATE, "upstream": "git@work:o/public.git"}), 2),
            # gh does not say which of these comes first
            ("no known name, one is public", remotes({"a": PRIVATE, "b": PUBLIC}), 2),
            ("no known name, the other is public", remotes({"a": PUBLIC, "b": PRIVATE}), 2),
            ("no known name, the same repository twice, one chosen",
             remotes({"a": PRIVATE, "b": PRIVATE}, {"b": "base"}), 0),
            ("no known name, both skipped", remotes({"a": PRIVATE, "b": "https://github.com/someone/other"}), 0)):
        case(f"{'denied' if expected else 'allowed'}: {name}", "gh pr comment 1 -b secret-handle", expected, setup)


def test_gh_current_repository_of_a_command():
    both = {"origin": PRIVATE, "upstream": PUBLIC}
    chosen = remotes(both, {"origin": "base"})
    case("denied: gh variable does not look at the one chosen", "gh variable set NAME -b secret-handle", 2, chosen)
    case("allowed: gh label does", "gh label create secret-handle", 0, chosen)
    case("denied: gh variable, should a later gh look at it", "gh variable set NAME -b secret-handle", 2,
         remotes({"origin": PRIVATE, "fork": PUBLIC}, {"fork": "base"}))
    case("denied: gh repo edit does not look at GH_REPO", "GH_REPO=someone/private gh repo edit -d secret-handle", 2,
         remotes({"origin": PUBLIC}))
    case("allowed: the same where origin is skipped", "GH_REPO=o/public gh repo edit -d secret-handle", 0,
         remotes({"origin": PRIVATE}))
    case("allowed: gh repo rename does", "GH_REPO=someone/private gh repo rename secret-handle", 0,
         remotes({"origin": PUBLIC}))
    for cmd in ("gh pr comment 1 -R someone/private -b TEXT", "GH_REPO=someone/private gh pr comment 1 -b TEXT",
                "gh pr comment https://github.com/someone/private/pull/1 -b TEXT"):
        case(f"allowed: named, whatever upstream is: {cmd}", cmd.replace("TEXT", "secret-handle"), 0, remotes(both))
    case("denied: a number next to a URL is one of upstream", "gh issue edit 1 "
         "https://github.com/someone/private/issues/2 -t secret-handle", 2, remotes(both))


def test_gh_current_repository_says_what_to_do():
    both = {"origin": PRIVATE, "upstream": PUBLIC}
    for name, cmd, setup, hint in (
            ("-R", "gh pr comment 1 -b secret-handle", remotes(both), "`-R <owner>/<repo>`"),
            ("the argument of gh repo edit", "gh repo edit -d secret-handle", remotes(both), "`gh repo edit <owner>/<repo>`"),
            ("the endpoint of gh api", "gh api 'repos/{owner}/{repo}/issues' -f body=secret-handle", remotes(both),
             "`repos/<owner>/<repo>/")):
        err = case(f"denied: {name}", cmd, 2, setup)
        check(f"says to use {name}", hint in err and "upstream" in err, err)
        check(f"says that the choice comes first: {name}", "the one chosen with `gh repo set-default`, else" in err, err)
    err = case("denied: gh variable, origin chosen", "gh variable set NAME -b secret-handle", 2, remotes(both, {"origin": "base"}))
    check("says that the choice does not count for gh variable", "whatever was chosen with `gh repo set-default`" in err
          and "else `upstream`" not in err and "`-R <owner>/<repo>`" in err, err)
    for name, cmd, setup in (
            ("one remote", "gh pr comment 1 -b secret-handle", remotes({"origin": PUBLIC})),
            ("-R", "gh pr comment 1 -R o/public -b secret-handle", remotes(both)),
            ("a token, denied everywhere", f"gh pr comment 1 -b {TOKEN}", remotes(both))):
        err = case(f"denied: {name}", cmd, 2, setup)
        check(f"no word on remotes: {name}", "upstream" not in err, err)


# Posts that 0.4.0 did not know.
NEW_POSTS = (
    "gh discussion create -t x -c General -b H", "gh discussion create -t H", "gh discussion comment 1 -F body.md",
    "gh discussion edit 1 --title H", "gh pr revert 1 -b H", "gh pr revert 1 -dF body.md",
    "gh issue artifact create 1 -b H", "gh issue artifact new 1 body.md", "gh issue artifact create 1 'body.txt#H'",
    "gh issue artifact edit 1 2 --name H", "gh issue -R o/r artifact create 1 -F body.md",
    "gh agent-task create H", "gh agent-task create -F body.md", "gh agent create H", "gh agents create H",
    "gh agent-tasks create H", "gh project copy 1 --title H", "gh project field-create 1 --name H --data-type TEXT",
    "gh project field-create 1 --name x --single-select-options a,H", "gh gist rename 0123abcd a.md H",
    "gh repo rename H -y",
)


def test_gh_new_posts():
    for cmd in NEW_POSTS:
        for name, setup in (("", gh_setup("secret-handle")), (", wrapper in force", wrapped())):
            def with_file(repo, setup=setup):
                setup(repo)
                repo.write("body.txt", "hi")
            case(f"denied: {cmd}{name}", cmd.replace("H", "secret-handle"), 2, with_file)

        def clean(repo):
            gh_setup("hi")(repo)
            repo.write("body.txt", "hi")
        case(f"allowed: clean: {cmd}", cmd.replace("H", "clean"), 0, clean)
    case("denied: a discussion from a pipe", "cat body.md | gh discussion comment 1 -F -", 2, gh_setup("hi"))
    for cmd in ("gh release upload v1 a.zip", "gh release -R o/r upload v1 a.zip --clobber", "gh release new v1",
                "gh -R o/r repo sync", "gh alias -h x set y 'pr view'", "gh alias '' set y 'pr view'"):
        case(f"denied: {cmd}", cmd, 2, gh_setup())


def test_gh_posts_inside_other_commands():
    for cmd in ("bash -ec '/usr/bin/gh pr comment 1 -b hi'", "echo 1 | xargs gh -R o/r pr comment -b hi",
                "bash -ec 'gh -R o/r pr comment 1 -b hi'", "bash -ec 'gh \"\" pr comment -b hi'", "sudo gh discussion create -t x -b hi",
                "echo 1 | xargs gh discussion comment -b hi", "bash -ec 'gh agent-task create hi'"):
        case(f"denied: {cmd}", cmd, 2, gh_setup())


# --------------------------------------------------- with the gh wrapper in force

def test_wrapper_after_an_empty_word():
    post = 'gh pr comment 1 -b "$(cat body.md)"'
    for cmd in (f"read -r -d '' x < body.md; {post}", f"while IFS= read -r -d '' f; do {post}; done < body.md",
                f"[ '' = x ] || {post}", f"printf ''; {post}", f"export A=''; {post}"):
        case(f"left to the wrapper: {cmd}", cmd, 0, wrapped())
    case("denied: a name from a variable", f"export '' $X; {post}", 2, wrapped())

def wrapped(session="s-1", wrapper=WRAPPER, **config):
    """gh_setup with the wrapper switched on, and its record of having run in `session`."""
    def setup(repo):
        repo.config(private=[r"secret-handle"], **{"gh_wrapper": True, **config})
        repo.write("body.md", "secret-handle")
        records = os.path.join(repo.data, "ccguard", "gh-wrapper")
        os.makedirs(records)
        with open(os.path.join(records, session), "w") as f:
            f.write(wrapper)
    return setup


POST = "gh pr comment 1 -b secret-handle"
UNREAD = "gh pr comment 1 --body-file new.md"  # denied without the wrapper: no such file yet
READ = "gh api users/octocat/keys --jq length"
# Ways to run a command that surely keep the wrapper as its gh.
PLAIN = ("{}", "X=1 {}", "env X=1 {}", "command {}", "time {}", "timeout 9 {}", "timeout -k 5 9s {}",
         "nohup {}", "nice -n 5 {}", "echo 1 | xargs {}", "seq 3 | xargs -r -n 1 -P 2 {}",
         "env X=1 timeout 9 {}", "bash -c '{}'", "bash -ec '{}'", "bash -euo pipefail -c '{}'",
         "bash --norc -c '{}'", "zsh -fc '{}'", "timeout 9 bash -c '{}'", "echo 1 | xargs sh -c '{}'",
         "timeout 9 bash -c \"bash -ec '{}'\"", 'x="$({})"', 'echo "$({})"', "for i in 1 2; do {}; done",
         "cd . && {}", "bash -c 'cd . && {}'", "zsh -f -c '{}'", "zsh -f -ec '{}'",
         "set -euo pipefail; export A=1; test -n x && [ -n x ] && {}", "sh ./no-such.sh; {}",
         "/bin/true; ./no-such.sh; {}", "case a in a) {};; esac", "if [[ -n x ]]; then {}; fi",
         "~/no-such.sh; {}")
# Ways that change what gh is, or may.
AROUND = ("PATH=/usr/bin; {}", "PATH=/usr/bin {}", "env PATH=/usr/bin {}", "PATH+=:/x; {}",
          "export A=1 PATH=/usr/bin; {}", "unset PATH; {}", "typeset -x PATH=/usr/bin\n{}",
          "path=(/usr/bin $path); {}", "path+=/x; {}", "HOME=/x {}", "export XDG_CONFIG_HOME=/x; {}",
          "read PATH < f; {}", "printf -v PATH /usr/bin; {}", "for PATH in /usr/bin; do {}; done",
          "env -i {}", "env - {}", "env --ignore-environment X=1 {}", "env -u PATH {}", "env -C /tmp -i {}",
          "env -u X -i {}", "env -uLESS -i {}", "env -vu PATH {}", "env --unset PATH {}",
          "env --unset=HOME {}", "command -p {}", "/usr/bin/{}", "./{}", "gh() {{ /usr/bin/true; }}; {}",
          "function gh {{ /usr/bin/true; }}; {}", "alias gh=/usr/bin/gh; {}", "hash -p /usr/bin/gh gh; {}",
          ". ./env.sh; {}", "source env.sh && {}", "X=1 . ./env.sh; {}", "sudo {}", "ssh host {}",
          "firejail {}", "flatpak-spawn --host {}", "setpriv --reset-env {}", "nix shell nixpkgs#gh -c {}",
          "mise exec -- {}", "direnv exec . {}", "docker run --rm image {}", "systemd-run --user {}",
          "tmux new-window {}", "unknown-command {}",
          "if . ./env.sh; then {}; fi", "while . ./env.sh; do {}; done", "\\. ./env.sh; {}",
          "conda activate x && {}", "nvm use 20; {}", "a-function-perhaps; {}",
          "for i in 1 2; do {}; conda activate x; done", "export $(cat .env); {}",
          "export \"$(cat .env)\"; {}", "noglob . ./env.sh; {}", "trap true EXIT; {}",
          "X+=/a . ./env.sh; {}", "A[1]=/a . ./env.sh; {}", "for i do . ./env.sh; done; {}",
          "for i in a; {{ . ./env.sh; }}; {}", "if [[ -n x ]] . ./env.sh; {}", "$X/a; {}")
SHELLS_AROUND = ("zsh -c '{}'", "zsh -ec '{}'", "bash -lc '{}'", "bash -l -c '{}'", "zsh -i -c '{}'", "bash --login -c '{}'",
                 "bash -o errexit -l -c '{}'", "bash --rcfile /x -i -c '{}'", "bash --rcfile=/x -ic '{}'",
                 "bash -eo pipefail -lc '{}'", "zsh -o login -c '{}'",
                 "BASH_ENV=/x bash -c '{}'", "ZDOTDIR=/x zsh -c '{}'", "nix-shell -p gh --run '{}'",
                 "ssh host '{}'", "watch '{}'", "sudo bash -c '{}'", 'eval "$(mise activate bash)"; {}')


def test_wrapper_sees_what_the_text_does_not_show():
    for form in PLAIN:
        case(f"denied without the wrapper: {form}", form.format(UNREAD), 2, gh_setup())
        case(f"left to the wrapper: {form}", form.format(UNREAD), 0, wrapped())
    for cmd in ("cat body.md | gh pr comment 1 --body-file -", 'gh pr comment 1 -b "$(cat body.md)"',
                "cat body.md | gh api repos/o/r/issues --input -", 'gh pr comment 1 -F "$F"',
                'F=body.md; gh pr comment 1 --body "$(cat "$F")"', f'echo "keys: $({READ})"',
                f'[ "$({READ})" = 9 ]', 'echo "$(gh issue list)"', 'echo "`gh issue list`"',
                "timeout 9 bash -c 'gh pr view 1'", "echo 1 | xargs gh api -X GET search/issues -f q=x",
                'cat "$HOME/x" | gh pr comment 1 -F -', "gh api x --jq '.[].path' | gh pr comment 1 -F -"):
        case(f"left to the wrapper: {cmd!r}", cmd, 0, wrapped())


def test_wrapper_does_not_loosen_what_the_text_shows():
    """A private value or a change to a repository in plain sight is denied as before."""
    for form in PLAIN:
        case(f"denied: a private value: {form}", form.format(POST), 2, wrapped())
        case(f"denied: a release: {form}", form.format("gh release create v1"), 2, wrapped())


def test_wrapper_only_where_it_is_surely_used():
    """Everything not known to keep the wrapper is judged as without it."""
    for form in AROUND + SHELLS_AROUND:
        case(f"denied: {form}", form.format(UNREAD), 2, wrapped())
    for outer in ("bash -c '{}'", "bash -ec '{}'", "timeout 9 bash -c '{}'", "echo 1 | xargs sh -c '{}'",
                  'x="$({})"'):
        for form in AROUND:
            if form.endswith("/{}") and outer not in ("bash -c '{}'", 'x="$({})"'):
                continue  # not seen without the wrapper either
            cmd = outer.format(form.format(UNREAD))
            case(f"denied: {cmd!r}", cmd, 2, wrapped())
    for tail in ("curl -X GET http://x", "gh api -X GET user"):
        for form in ("sudo {}", "timeout 9 bash -c 'sudo {}'", "bash -ec 'PATH=/x; {}'"):
            cmd = form.replace("{}", f"gh api repos/o/r/issues -F body=@new.md; {tail}")
            case(f"denied: {cmd!r}", cmd, 2, wrapped())
    case("denied: a post printed into a shell", f"echo 'PATH=/x {UNREAD}' | sh", 2, wrapped())
    case("denied: a post as an argument of a shell", f"xargs sh -c 'sh -c \"$1\"' _ '{UNREAD}'", 2, wrapped())
    case("denied: not parsed", "echo $'don\\'t'\n" + POST, 2, wrapped())


def test_wrapper_text_that_only_looks_like_a_substitution():
    """A substitution of this shell is checked by itself; the same text in single quotes is not one."""
    for cmd in ("""echo "$(gh pr comment 1 -b hi)"; python3 'x=$(gh pr comment 1 -b hi)'""",
                """python3 "$(gh pr comment 1 -b hi)" 'x=$(gh pr comment 1 -b hi)'""",
                "echo `gh pr comment 1 -b hi`; python3 'x=`gh pr comment 1 -b hi`'"):
        case(f"denied: {cmd!r}", cmd, 2, wrapped())


def test_wrapper_sees_is_restored():
    case("left to the wrapper: after a login shell", f"bash -l -c true; {UNREAD}", 0, wrapped())


def test_wrapper_named_by_its_path():
    for form in ("/usr/bin/{}", "./{}", "env -i {}", "bash -c '/usr/bin/{}'"):
        for post in ("gh pr comment 1 -b clean", "gh pr comment 1 -b $X", "gh api repos/o/r/labels/x -X DELETE"):
            err = case(f"denied: {form}: {post}", form.format(post), 2, wrapped())
            check(f"  and says how: {form}", "as plain `gh`" in err, err)
        for read in ("gh pr view 1", READ, "gh api -X GET search/issues -f q=x"):
            case(f"allowed: {form}: {read}", form.format(read), 0, wrapped())
    case("denied: a method given twice", "/usr/bin/gh api -X GET -X POST repos/o/r/issues -f title=x", 2, wrapped())


def test_pr_review_comment_takes_no_value():
    """`--comment` holds the text in `gh pr close`, but is only a mark in `gh pr review`."""
    for cmd in ("gh pr review 1 --comment -b secret-handle", "gh pr review 1 -c -b secret-handle",
                "gh pr review -c 1 --body=secret-handle", "gh pr review 1 --comment --body-file body.md",
                "gh pr review 1 -c -F body.md", "gh pr review 1 -cbsecret-handle", "gh pr close 1 -c secret-handle"):
        for name, setup in (("", gh_setup("secret-handle")), (", wrapper in force", wrapped())):
            case(f"denied: {cmd}{name}", cmd, 2, setup)
        case(f"allowed: clean: {cmd}", cmd.replace("secret-handle", "hi"), 0, gh_setup("other-handle"))


def test_wrapper_not_in_force():
    """Without proof that the wrapper is the gh in use, the text is checked as before."""
    for name, setup in (("no record", gh_setup("secret-handle")),
                        ("a record of another session", wrapped(session="s-2")),
                        ("a wrapper that is gone", wrapped(wrapper="/nonexistent/gh-wrapper/gh")),
                        ("an empty record", wrapped(wrapper="")),
                        ("switched off", wrapped(gh_wrapper=False)),
                        ("not true or false", wrapped(gh_wrapper="yes"))):
        case(f"text check, {name}: a private value", POST, 2, setup)
        case(f"text check, {name}: a pipe", "cat body.md | gh pr comment 1 --body-file -", 2, setup)
        case(f"text check, {name}: a read alone passes", "gh pr view 1", 0, setup)


def test_wrapper_setting_must_be_a_boolean():
    case("a clean post, gh_wrapper not true or false", "gh pr comment 1 -b clean", 2, wrapped(gh_wrapper="yes"))


def test_wrapper_record_is_the_users():
    for cmd in ("echo /x/gh > ~/.local/share/ccguard/gh-wrapper/s-1",
                "cp /tmp/a ~/.local/share/ccguard/gh-wrapper/s-1",
                "cd ~/.local/share/ccguard && echo /x/gh > gh-wrapper/s-1",
                "rm -r ~/.local/share/ccguard/gh-wrapper"):
        case(f"denied: {cmd!r}", cmd, 2, wrapped())
    case("allowed: reading the record", "cat ~/.local/share/ccguard/gh-wrapper/s-1", 0, wrapped())
    case("allowed: editing the wrapper's source", "cp /tmp/a src/ccguard/hooks/gh-wrapper/gh", 0, wrapped())


def test_own_files_denial_says_what_was_matched():
    """Most of these only read; the denial says why they count as a change and how to read."""
    for cmd, matched in ((f"ls {PLUGIN} 2>/dev/null", "`>`"),
                         (f"ls {PLUGIN}; python3 tests/run.py", "`python3`"),
                         (f"awk 1 {CONFIG}", "`awk`"),
                         (f"sed -e s/secret-handle/b/ -i {CONFIG}", "`sed ... -i`"),
                         (f"find {PLUGIN} -name secret-handle -delete", "`find ... -delete`"),
                         (f"git -C secret-handle config -f {CONFIG} a.b c", "`git ... config`")):
        err = case(f"denied: {cmd!r}", cmd, 2)
        check(f"  names {matched}", matched in err, err)
        check("  says how to read", "Read tool" in err and "call of its own" in err, err)
        check("  repeats nothing else of the command", "secret-handle" not in err, err)


def test_wrapper_long_command():
    """The time grows with the length, not with its square: the hook has 30 seconds."""
    for name, cmd in (("a string", "timeout 9 bash -c 'echo " + "word gh pr " * 20000 + "view'"),
                      ("arguments", "echo " + "word gh pr " * 20000 + "view")):
        start = time.monotonic()
        case(f"long: {name}", cmd, 0, wrapped())
        check(f"  in time: {name}", time.monotonic() - start < 10, time.monotonic() - start)


def test_wrapper_leaves_git_checks_alone():
    for cmd in ("git push --no-verify origin feat", f"{UNREAD}; git push --no-verify origin feat",
                'x="$(gh pr view 1; git push --no-verify origin feat)"',
                "xargs gh pr view; git config core.hooksPath /x", "sudo git push origin feat",
                "CLAUDECODE= git push origin feat", "git push origin feat; echo \"it's",
                "gh pr view 1; git push origin 'feat"):
        case(f"denied with the wrapper in force: {cmd!r}", cmd, 2, wrapped())
    case("denied with the wrapper in force: a push where the gate is off", "git push origin feat", 2,
         wrapped(), active=False)
    case("allowed with the wrapper in force: a push", "git push origin feat", 0, wrapped())


def main():
    for t in sorted(k for k in globals() if k.startswith("test_")):
        globals()[t]()
    if FAILURES:
        print(f"\n{len(FAILURES)} failure(s)")
        return 1
    print("\nall tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
