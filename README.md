# ccguard

Deterministic PreToolUse guards for Claude Code — the things that must *never* happen,
enforced in a hook instead of in prose.

## Why

Per Anthropic's "Steering Claude Code" guidance, policies that must hold **every time** belong in
a deterministic hook: prose in `CLAUDE.md` / rules is followed only probabilistically. ccguard ships
those guards as a plugin so they apply in every environment **without touching your (public)
dotfiles** — a better home than a machine-local `settings.local.json` entry.

## Guards

### `block-ai-attribution` (PreToolUse / Bash)

Denies a `git commit` whose message carries AI/assistant attribution or session metadata —
`Co-Authored-By: <assistant>`, `Generated with … <assistant>`, `<assistant>-Session:`,
`claude.ai/code/session…`, or the 🤖 marker. Exit 2 blocks the tool call and tells Claude to remove
the trailer and commit again.

- **Fail-open**: if `jq` is absent the guard does nothing (any policy you document still stands).
- **Self-safe**: the brand token is assembled at runtime, so the guard's own source never trips
  literal scanners — including a future run of the guard over ccguard's own commits.
- **Scope**: it inspects the *command string* of the Bash tool call, not file contents, so it only
  fires on actual `git commit` invocations.

### Push gate (git pre-push + PreToolUse / Bash)

Lets Claude push a feature branch without asking you, by deciding deterministically what
must never leave the machine. Human confirmation moves to where it matters: opening and
merging the pull request.

**Setup (once).** At session start ccguard writes its git hooks to
`~/.local/share/ccguard/git-hooks` (`$XDG_DATA_HOME`), a path that survives plugin updates.
Point git at it:

```
git config --global core.hooksPath ~/.local/share/ccguard/git-hooks
```

Every hook there first runs the repository's own hook (`.git/hooks/<name>`), so existing
hooks keep working. Until this is set, ccguard denies Claude's pushes and says so at session
start. A repository that sets its own `core.hooksPath` (husky, for example) does not get the
gate, so Claude's pushes there are denied too.

**What a push may update — the pre-push gate.** git calls `pre-push` with the refs it is about
to update, after every alias, wrapper (`bash -c`, `eval`), refspec, glob and push.default has
been resolved, so no shell parsing is involved. For pushes started by Claude Code
(`CLAUDECODE=1`; your own pushes are not touched) it denies:

| What | Why |
|---|---|
| a forced (non-fast-forward) update, however requested | rewrites published history |
| a deletion | removes remote refs |
| a tag | publishes a release |
| any ref outside `refs/heads/` | not a branch |
| `main`, `master`, the remote's default branch, `CCGUARD_PROTECTED_BRANCHES` (comma-separated) | changes go in through a reviewed merge |

**What a push may send.** The commits the remote does not have yet are scanned: messages,
authors, added lines, file names (including renames and empty files) and the conflict
resolutions of merge commits.

**Keeping the gate in force — PreToolUse.** ccguard denies `--no-verify` on a git command,
writing `core.hooksPath` (reading it is fine), clearing `CLAUDECODE` or the environment
around git, overriding `HOME`, `XDG_CONFIG_HOME` or `GIT_CONFIG_*` around a push, a push
through `sudo`, `git send-pack`, and writes to ccguard's config or plugin files or to the
records of its gh wrapper (from Bash, and from the Edit/Write tools via `protect-files.py`). `bash -c`, `sh -c` and `eval` strings,
and what `$(...)` and backticks run, are checked like the command itself, and so is a git that
another command starts (`timeout 60 git ...`, `xargs git ...`).

`git push --no-verify` and a change to `core.hooksPath` are also denied wherever their text
stands in a command, since ccguard does not read every form the shell runs (`bash -lc '...'`,
`ssh <host> '...'`, a `case` inside `$(...)`). Left out are heredoc bodies, and comments outside
parentheses and `$(...)`. So a command that only mentions them is denied too:
`git commit -m 'never git push --no-verify'`, `grep 'git push --no-verify' README.md`. Put such
text in a heredoc with a quoted delimiter (`<<'EOF'`) or in a file (`git commit -F <file>`), and
search with the Grep tool. In the same way, a command that names ccguard's config or plugin
files counts as a write when it has a `>` (also `2>&1`) or a program such as `python3` anywhere.
To read them, use the Read tool, or `ls`, `grep` or `jq` in a call of its own.

A `git push --no-verify` or a change to `core.hooksPath` is still not seen in these forms, all rare:

- On the line after a comment that ends in a backslash, when that comment itself follows a
  continued line (`ls \`, then `# note \`, then the command).
- On the lines after a `<<` that is no heredoc, if a line with just its delimiter follows:
  `<<X` inside a longer string (`echo 'see <<X there'`), or a shift with spaces or more terms
  (`$(( 1<<n ))`, `$((1<<n | 1))`).
- A change to `core.hooksPath` with a redirection between the key and the value, in the string of
  `bash -lc` or `ssh`: `bash -lc 'git config core.hooksPath 2>/dev/null /x'`.

The hooks directory is checked by its content instead of by command text: before every Bash
command, ccguard rewrites any hook that differs from what it writes, is missing or is not
executable, and denies that one command, naming the hooks. A `pre-push` that differs only
in its gate path (a session on another plugin version) and a missing directory are
rewritten without a report. While the hooks cannot be rewritten, commands that mention git
are denied. Reading the directory, redirect included (`ls <hooks dir> 2>&1`), is not
affected. A command that pushes and may also write to the hooks is denied by its text,
since the rewrite runs before it; push as a separate command.

**gh posts — PreToolUse.** gh has no hook, so the text it would post is checked before the
command runs: what is sent by the commands that write something (create, edit, comment, review,
close, merge, rename, set, ...) of
`gh pr|issue|discussion|release|gist|repo|label|variable|project|agent-task`, `gh api` fields,
and the files and heredocs they read. The arguments are read the way gh reads them (options
before the action, `-dF <file>`, `gh pr new`), and all of them are checked but those known to
stay here or to name something that exists: a path, a branch, a label to add, a `--jq` filter.
Text that cannot be read first — stdin from a pipe, `$(...)`, backticks, a file that is not
there yet, a path in a shell variable — is denied, as is a gh post wrapped in another command.
A post is not seen where ccguard reads the command differently from the shell: in a `case` inside
`"$(...)"`, after a heredoc sign in a comment, in `"$(...)"` after `(( 2 #1 ))`, in the first two
forms listed above, or after any other `<<` that is no heredoc (`echo '<<X'`, `$((1<<n))`) if a
line with its delimiter follows. The gh wrapper below sees those. What works: write the text to
a file in an earlier call, then pass its absolute path written out. Stdin is read from the post's own heredoc, a plain
`cat <<'EOF' |` before it, or `< file`. The destination is the gist site for a gist,
the repository that a `gh api` endpoint or `gh repo edit` names, or else the first of these: a
URL in the arguments, the last `-R`, `GH_REPO`, the remote gh would take. That is the one chosen
with `gh repo set-default`, else `upstream`, `github`, `origin`, then any other. Where this cannot
be told (remotes on several hosts, several with none of these names), every remote gh may take
has to be in `skip_remotes` for the post to be exempt. Two commands differ, as in gh:
`gh repo edit` without a repository does not look at `GH_REPO`, and `gh variable set` does not
look at the choice, so both that one and the first remote count. Naming the repository settles it:
`-R <owner>/<repo>`, or for `gh api` the endpoint and for `gh repo edit` its argument.
The destination is unknown, so nothing is exempt, for a project, a new
repository, a variable of an organization, a `gh api` endpoint outside `repos/`, and one
given in a shell variable. Command substitution is denied only
where the shell would expand it (not inside single quotes), and
`--body "$(cat <<'EOF' … EOF)"` is read from its heredoc. `gh release create` and `upload`,
`gh repo sync`, `gh alias set` and `gh api` writes to refs, contents, merges and releases
(REST, or GraphQL ref and merge mutations) are denied: they change a repository the way a
push would. `gh pr merge` is left to your permission rules — put it under `ask`.

**gh posts, checked after the shell — the gh wrapper (opt-in, new in 0.4.0).** The check above
reads the command text, so it cannot see what the shell makes of it: `-b "$X"`, an unquoted
heredoc, `--body "$(cat "$F")"` and `--body-file /dev/stdin` go through unchecked
([#7](https://github.com/LevNas/ccguard/issues/7)), while a harmless `echo "$(gh issue list)"` is
denied. With `"gh_wrapper": true` in the config below, ccguard puts its own `gh` first on
`PATH` in Claude's shell at session start. It reads the final arguments, files and stdin,
applies the same rules, and only then runs your real `gh`, unchanged. Pipes, variables and
substitutions then work, because there is nothing left to guess.

- **A running session does not pick it up.** The setting takes effect when a session starts,
  resumes or is compacted. A background job that you close and open again is still the same
  process: run `/compact` there, or start a new session. To see whether the wrapper is in
  place, look at the first line of `whence -a gh` (zsh) or `type -a gh` (bash) in Claude's
  shell: it ends in `hooks/gh-wrapper/gh`. Until then the command text is checked as above.
- **Nor does it pick up an update of ccguard.** Until the session resumes or is compacted, the
  wrapper of the version before goes on checking posts. That first line then ends in
  `hooks/gh-wrapper/gh` as well, so look at the version in the path. Afterwards the old one stays on `PATH`
  behind the new one, which passes over it (since 0.5.2).
- **It is used only when it is seen to work.** The wrapper records that it ran in this
  session. Without that record the command text is checked as above, so the first `gh` after
  a session starts, resumes or is compacted still follows those rules.
- **The text check goes on, and gives way only where the wrapper surely looks.** What it can
  read is denied as before: a private value or a repository change in plain sight. What it
  cannot read is left to the wrapper when `gh` is a plain command, or runs inside `xargs`,
  `timeout`, `nice`, `bash -c` or a substitution. Any other way to run it (`sudo`, `nix`,
  `ssh`, a login shell, a command ccguard does not know) is judged as without the wrapper, and
  so is every `gh` in a call that may set `PATH` or `HOME` (using `$HOME` is fine), or runs
  anything not known to leave the shell as it is: `source`, `alias`, `conda activate`, a function of your own. A post by the
  path of `gh` is denied.
- **A denial comes in the middle of a call.** Commands before the post have already run; the
  message says so.
- **Not seen**: a program that posts without `gh` (`curl`), and a script that calls `gh` by its
  path. Do not switch it on if your shell profile makes `gh` an alias or a function that runs
  another `gh`: that goes around the wrapper, and ccguard cannot tell. It adds about 20 ms to each `gh` call.
- **Tested on Linux with bash and zsh.** macOS has not been tried. While it is on, Claude's
  PowerShell tool may not get the variables that session hooks set, this one included.

**Content patterns.** Secret shapes (private keys; GitHub, Anthropic, AWS and Slack tokens;
raw 1Password item ids in `op://` references) block everywhere. Private identifiers block
except for destinations you mark as private:

```jsonc
// ~/.config/ccguard/push-gate.json  (outside every repository; never commit it)
{
  "private_patterns": ["<a work handle>", "<a private repository name>"],
  "skip_remotes": ["github\\.com[:/]<you>/<private-repo>"],
  "gh_wrapper": true  // optional; true or false, without this comment
}
```

`/home/<you>/` is always a private identifier. Patterns are case-insensitive regexes. A denial
names the commit or option, the part and the pattern number — never the matched text, so the
message cannot spread the value it caught.

- **Fails closed** for a push or a post: a git failure or timeout, more than 500 new commits
  (`CCGUARD_PUSH_GATE_MAX_COMMITS`), an invalid config or a crash of the gate is a denial.
  Other commands are never touched.
- **Threat model**: ccguard stops a cooperating agent's mistakes and shortcuts. It is not a
  sandbox: an agent with a shell that is set on defeating it can. Not seen, for example, is
  `git push --no-verify` in a script file, in a heredoc given to a shell (`bash <<'EOF'`), or
  with `git` in a variable; more forms are listed above. For a public repository, server-side
  branch protection on the default branch and GitHub push protection are the real guarantee; keep them on,
  and keep the permission deny rules as another layer.
- **Side effects of a global `core.hooksPath`**: every git hook call starts a small shell
  that looks for the repository's own hook, a few milliseconds each. The pre-commit
  framework's `pre-commit install` refuses to run while `core.hooksPath` is set; a global
  hooks directory you had before is replaced, not chained.

## Install

Via the marketplace:

```
/plugin marketplace add LevNas/claudecode-plugins
/plugin install ccguard
```

## Testing

```
bash tests/test_block_ai_attribution.sh
python3 tests/test_pre_push_gate.py
python3 tests/test_push_gate.py
python3 tests/test_gh_wrapper.py
python3 tests/test_protect_files.py
```

After an update of gh, `python3 tests/check_gh_flags.py` compares its options and commands with
the table in `hooks/lib/gh_posts.py`. It only reads the help of gh.

Dependency-light: `jq` for `block-ai-attribution`; `python3` and `git` for the push gate.

## License

[MIT](LICENSE).
