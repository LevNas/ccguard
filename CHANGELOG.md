# Changelog

All notable changes to this project will be documented in this file.

## [0.5.3] - 2027-01-02

`--no-verify` makes git skip the pre-push gate, so a push with it that ccguard does not notice
is not checked at all, tokens and keys included.

### Fixed
- **`git push --no-verify` went through when another command started git**, as in
  `timeout 60 git push --no-verify`, and so did a change to `core.hooksPath`. The same with
  `nice`, `xargs`, `nix develop -c`, `find -exec` and others, and in the string of
  `bash -lc '...'`, `timeout 60 bash -c '...'` or `ssh <host> '...'`. Without the option such a
  push was checked by the pre-push gate all along.
- The same two in forms 10 to 17 of #7, which the shell runs and ccguard's parser takes for
  something else: a `case` inside `"$(...)"`, `<(...)`, a heredoc sign in a comment, comments with
  an apostrophe inside parentheses, and some zsh forms.
- **A comment that ends in a backslash hid the next line**, which the shell runs: a
  `git push --no-verify`, and also a `gh` post with a token. Found in the review of this version.
- `git push --no-verify` and a change to `core.hooksPath` after a line with a `<<X` that is no
  heredoc: in quotes (`echo '<<X'`), or a shift (`$((1<<n))`).
- `timeout 60 git -C <repository> push` is checked for that repository's gate, not for the one
  of the current directory.

### Changed
- `git push --no-verify` and a change to `core.hooksPath` are denied by their text, wherever in
  the command they stand, except in heredoc bodies, and in comments outside parentheses and
  `$(...)`. **A command that only mentions them is denied as well**:
  `git commit -m 'never git push --no-verify'`, `grep 'git push --no-verify' README.md`. The
  denial says how to write these.
- The denial for ccguard's own files says what was matched and how to read them. It said the
  command "would change" them, also of one that only reads. What is denied is the same.

### Known
- Not seen: `git push --no-verify` with `git` in a variable, in a heredoc given to a shell
  (`bash <<'EOF'`), in a script file, or after a line with a `<<X` inside a longer string
  (`echo 'see <<X there'`), if a line `X` follows.
- `git commit --no-verify` is denied for a plain `git` and one after another command, but not in
  a string such as `bash -lc '...'`. What is committed is checked when it is pushed.
- In forms 10 and 12 to 17 of #7, a push with another `HOME` or git config, or `git send-pack`,
  may still not be seen. Without the gh wrapper, neither is a gh post in forms 10, 12 and 16.
- Not tried on macOS, with GitHub Enterprise, or with Claude's PowerShell tool.

## [0.5.2] - 2027-01-02

### Fixed
- After an update in a session that goes on, the gh wrapper of the version before stays on `PATH`
  after the new one, which took it for the real gh. So a post had to pass every version, and one
  that the new version allows could still be denied (#7). The wrapper now passes over those of
  older versions. Nothing went through because of this: each version only denied more. A newer
  one is still asked, and so is one whose version cannot be read.

### Known
- A version before 0.5.2 that comes first on `PATH` still asks the ones after it.

## [0.5.1] - 2027-01-02

A `gh` post that names no repository is now checked for the remote gh takes, not for `origin`
(#7). If `origin` was in `skip_remotes` and gh took a public repository, private identifiers
went through. Tokens and keys were not affected: they are denied everywhere.

### Fixed
- The remote chosen with `gh repo set-default`, else `upstream`, `github`, `origin`, then any
  other, as gh does when it cannot ask. The remote `github` was not in the report of #7.
- `gh variable set` does not look at the choice made with `gh repo set-default`, so both that one
  and the first remote count.
- `gh repo edit` without a repository does not look at `GH_REPO`, and neither does ccguard now.
- The other way round: a post was denied for a public `origin` although gh took a remote in
  `skip_remotes`.

### Changed
- Where ccguard cannot tell which remote gh takes, all it may take have to be in `skip_remotes`:
  remotes on several hosts (gh leaves out those it is not logged in to, and ccguard does not read
  its login), or several with none of the names above. A post with a private identifier that went
  through before may be denied there, for example with a mirror on another host next to a skipped
  `origin`. Name the repository with `-R`, or add the mirror to `skip_remotes`.
- Such a denial says how gh picks the remote and how to name another repository.

### Verified
- gh 2.108.0, asked with reads only, took one of the repositories ccguard checks in 80 random
  sets of remotes, and the expected one in each of the 22 of the tests.
- 30,000 random sets against a port of gh's code, for every login: none missed, and more than
  needed only in the cases under Changed and for `gh variable`.
- With `origin` alone: no verdict or message differs from 0.5.0 in 766 past commands and 4,000
  joined at random.

### Known
- Without the wrapper, a remote added or chosen in the same call, before the post, is not seen:
  `git remote add upstream <url>; gh pr comment ...`. The wrapper sees it.
- `-R <owner>/<repo>` is taken for github.com, also when `GH_HOST` names another host.

## [0.5.0] - 2027-01-02

What a `gh` command would post is now read the way gh itself reads its arguments, for both the
text check and the gh wrapper (#7). Everything in them is checked but what is known not to be
sent; before, only what was known to be sent was, so anything left out of the list went
through.

### Fixed
- **A URL names the destination.** `gh pr comment https://github.com/<owner>/<repo>/pull/1`, run
  in a repository listed in `skip_remotes`, was taken for a post to that repository, so private
  identifiers were let through to another one. The same for `gh repo edit <repo>`,
  `gh repo create`, `gh project`, `gh variable set --org`, and `GH_REPO` next to a `gh api`
  endpoint that names a repository.
- **A destination in a shell variable is unknown** to the text check, so nothing is exempt there.
  `gh pr comment "$URL"` was taken for a post to `origin`.
- Options before the action or the group: `gh pr -R <repo> comment`, `gh -R <repo> pr comment`,
  `gh repo -h <url> create`. Empty words there, which gh skips: `gh pr "" comment`.
- An empty value was dropped by the text check, and the option after it read as the value:
  `gh pr edit 1 -m '' -b "<text>"`.
- Other names of an action: `gh pr new`, `gh issue new`, `gh gist new`, `gh repo new`.
- Short options joined into one word: `gh pr create -dF <file>`, `gh pr review 1 -ab "<text>"`,
  `gh api -if body="<text>"`. The last was also taken for a read.
- An option that takes a value in one command and none in another no longer hides what follows:
  `gh gist create -p <file>` was not checked without the wrapper.
- Texts that were not read: `gh project item-edit --text` and `--value`, the name of a label,
  repository or gist file (also that of `gh gist edit --add`), `--add-topic`,
  `gh release edit --tag`.
- Files that were not read: `--attach` (and its `#<text>`) and `--recover`. Without the wrapper
  also `gh variable set --env-file`, and the stdin that `gh gist create` and `gh variable set`
  read when they name no file or text, or an empty one.
- `gh` by its path inside another command: `bash -ec '/usr/bin/gh pr comment ...'`.
- `gh gist edit <id> ...` was denied without the wrapper, its id taken for a file.

### Added
- These are now checked as posts: `gh discussion create|edit|comment`, `gh pr revert`,
  `gh issue artifact create|edit`, `gh agent-task create`, `gh project copy|field-create`,
  `gh gist rename`, `gh repo rename`.
- `gh release upload` is denied, like `gh release create`.
- An option ccguard does not know, such as one of a later gh, is read both ways: the word after
  it is checked as a text, and as the next option. If that word names a destination, the one
  the post would have without it counts too.
- `tests/check_gh_flags.py` compares the table of options with the gh that is installed.
- README: how to tell whether the wrapper is in place, and that a running session does not pick
  up the setting.

### Changed
- Without the wrapper, the posts above are denied when their text cannot be read first (a pipe,
  `$(...)`, a path in a variable), like the others.

### Verified
- The table agrees with gh 2.108.0 (243 commands, 1,077 options).
- 766 git and gh commands from past sessions and 4,000 joined at random, as text: no verdict or
  message differs from 0.4.0; with the wrapper in force, no verdict of 3,766 does. The texts and
  files read from the 317 gh calls among the past commands are the same.
- 40,000 random argument lists made from the table of the 36 posts: no text or file is missed.
  0.4.0 did not take about 26,000 of them for a post, and missed a text or file in over 4,000
  more. In 40,000 others the destination is the one gh would take.

### Known
- Not checked: the inputs of `gh workflow run`, `gh secret set`, keys, `gh pr update-branch`,
  aliases and extensions you have added to gh.
- `--template` of `gh pr create` and `gh issue create` is the name of a template, not a file, so
  only the name is checked. 0.4.0 listed it as a file.
- Without `-R` and the like, gh posts to the remote `upstream` if there is one, or to the one
  chosen with `gh repo set-default`; ccguard looks at `origin`. Fixed in 0.5.1.
- `--attach` of a file over 20 MB is denied, like any file too large to check.
- `gh release create --help` and the like are denied too.
- Forms 10 to 17 of #7 are as before. Not tried on macOS, or with Claude's PowerShell tool.

## [0.4.0] - 2026-12-26

### Added
- **gh wrapper (opt-in): gh posts are checked after the shell has expanded them.** With
  `"gh_wrapper": true` in the config, a `gh` of ccguard's own comes first on `PATH` in Claude's
  shell. It checks the final arguments, files and stdin of a post, then runs the real `gh`
  with the same arguments and input. This closes forms 1 to 9 of #7 (an unquoted heredoc, a
  shell variable, `$(cat "$F")`, `/dev/stdin`, ...) and ends the denials of reads such as
  `echo "$(gh issue list)"`. Without the setting posts are checked as in
  0.3.2, with the fix below.
- In a session where the wrapper has run as `gh`, push-gate leaves to it what the text does not
  show, for a `gh` that surely is the wrapper: a plain command, or one inside `xargs`,
  `timeout`, `nice`, `bash -c` or a substitution, in a call that runs only commands known to
  leave the shell as it is. Everything else is judged as before.

### Changed
- What a gh post would send is now read by `hooks/lib/gh_posts.py`, shared by both checks.
- Commands that write to the records of the wrapper are denied, with or without the setting.

### Fixed
- **`gh pr review --comment` hid the text after it.** `--comment` (`-c`) takes no value there,
  but the `--body` or `--body-file` that followed was read as its value and not checked.

### Verified
- With the setting off, 766 git and gh commands from past sessions and 6,000 joined at random,
  as text: no verdict or message differs from 0.3.2.
- With the wrapper in force, the 766 commands as text: 37 are no longer denied, each because
  the text could not be read; none is newly denied. Of 1,500 random commands with a bad piece,
  no private value in plain sight and no `git push --no-verify` is let through.
- The 33 forms push-gate leaves to the wrapper, run in bash and zsh: the wrapper checks each.
- 24 ways to hand a text to a post, run in bash and zsh with a recording fake in place of the
  real gh: a private value never reaches it, a clean text does.

### Known
- Forms 10 to 17 of #7 are as before.
- Not checked, by either check: options before the action (`gh -R <repo> pr comment`),
  aliases such as `gh gist new`, short options joined into one word (`gh pr create -dF
  <file>`), the files of `--template`, `--recover` and `--attach`, `gh project item-edit
  --text`, and `gh` by its path inside a string that is not a plain `bash -c '...'`.
- A call that may change `PATH` (`source`, an unknown command, ...) is judged as without the
  wrapper, so forms 1 to 9 of #7 stay open there.
- Not tried on macOS, or with Claude's PowerShell tool.

## [0.3.2] - 2026-12-26

### Fixed
- **push-gate: a heredoc anywhere in the command made stdin count as checked.**
  `python3 - <<'EOF' ... EOF` followed by `... | gh api ... --input -` went through, though
  the piped text had not been read. Stdin now counts as read only when the last redirection
  of the post's own stdin is a heredoc or a file, or when a plain `cat <<EOF |` feeds it.
  A heredoc or file on another descriptor (`3<<EOF`), or one followed by `<<<` or `<&3`,
  does not count. The bodies of all heredocs are still checked for every post, since one
  may rewrite a file the post reads.
- **push-gate: commands inside `"$(...)"` and backticks were not checked.** An assignment
  such as `x="$(gh pr comment ...)"` is one word, so the post in it was not seen; neither
  was a push with `--no-verify` in the same place, which skips the pre-push gate. What a
  substitution runs is now checked like the command itself, in the directory it runs in.
  That includes the substitutions in the body of an unquoted heredoc (`<<EOF`).
- **push-gate: a command right after an operator and a redirection was not checked**, as in
  `true;</dev/null git push --no-verify`: `;<` was read as one redirection.
- **push-gate: comments were read as part of the command.** The apostrophes of two comments
  made a pair of quotes that hid the commands between them, such as a push with
  `--no-verify`. The other way round, `gh pr view` after `# don't` was denied. Comments are
  now left out before the command is parsed, except inside parentheses and where the `#`
  may not start one, as in `${x:-a # }`.

### Changed
- **push-gate: a denial for text that cannot be read says what to do**: write the file in an
  earlier, separate call and pass its absolute path without a variable. "Cannot read" also
  says why: the file is read before the command runs, or the path holds a variable.

### Verified
- 661 git and gh commands from past sessions run through 0.3.1 and this version, as text:
  one verdict differs, the command that showed the first bug (now denied).
- 6,000 commands joined at random from 48 clean and 24 bad pieces. Of the 3,000 with a bad
  piece, none is newly allowed; 4 still are, as before (#7). Of the 3,000 with clean pieces
  only, 230 are newly allowed, each denied before because of a comment, and 29 are newly
  denied, each a post in quotes or backticks after a `cd`, of a relative file that is not in
  the directory it names.
- 62 forms with a `#`, each followed by a command on the same line, run in bash and zsh:
  the gate leaves out that command only where neither shell runs it.

### Known
- The text a post takes from an unquoted heredoc (`<<EOF`) or a shell variable (`-b "$X"`)
  is checked as written, not as the shell expands it. #7 lists this and other forms that
  are not checked yet.
- Comments inside `( ... )` and an unquoted `$( ... )` are still read as part of the
  command, so two with an apostrophe can hide what is between them. After a `#` that may
  not start a comment, as in `(( 2 #1 ))`, a quoted substitution on the same line is not
  checked. Both are as before (#7).
- A `cd` in a subshell (`(cd x && ...)`) is taken to last for the rest of the command, as
  before.

## [0.3.1] - 2026-10-20

### Changed
- **pre-push: the message for a branch deletion says where the user can do it.** It
  used to say only "Leave deletion to the user.", and Claude then told the user, three
  times, to retry the command with `!` in Claude Code. A `!` command runs in the same
  shell, inherits `CLAUDECODE=1` and is blocked too. The message now says to run it in
  a terminal outside Claude Code or to delete the branch on the hosting site, and that
  `!` is blocked as well. What the gate blocks is unchanged; the other messages are
  unchanged.

## [0.3.0] - 2026-10-03

The git hooks are protected by their content instead of by command text (#2).

### Changed
- **push-gate: the hooks are rewritten to this version's text before every Bash
  command.** The hooks are fixed text, so ccguard compares the 23 hooks with what it
  writes and rewrites any that differ, are missing or are not executable, the directory
  included. A change made by one command is undone before the next one, which might
  push, runs, however the change was written: through `cd` and a relative name, a path
  split across words, or a writer no list names. The command is denied once, naming the
  hooks, unless the only difference was the gate path in `pre-push` (sessions on two
  plugin versions, or one run with `--plugin-dir`, each write their own) or the whole
  directory was missing (SessionStart did not run); those are rewritten without a
  report. No gate path is trusted.
- **push-gate: while the hooks cannot be rewritten** (a read-only directory, a full
  disk), commands that mention git are denied, saying so. Other commands go on, so a
  broken hooks directory does not block the Bash tool.
- **push-gate: the text check no longer covers the hooks directory**, except for a
  command that pushes and shows any sign of the hooks directory (`git-hooks`,
  `share/ccguard`, `XDG_DATA_HOME`) next to a write: the rewrite runs before the
  command, so that one is still judged by its text. Reads with a redirect
  (`ls <hooks dir> 2>&1`, a commit message in a heredoc that names the hooks path) are
  allowed. The config and the plugin keep the text check: they have no content to
  compare with, and a checksum would have to live where Claude can also write it.
- `install_git_hooks.py` and `push-gate.py` share the hook templates in
  `hooks/lib/git_hooks.py`. The templates are unchanged; hooks written by 0.2.x differ
  only in the gate path, so the first command after the upgrade rewrites them quietly.

### Verified
- The command corpus of 0.2.1 (720 commands) run through 0.2.1 and this version: 149 are
  newly allowed, all of them touching only the hooks directory without a push (the
  writes among them are restored before the next command); nothing else is newly
  allowed, and nothing is newly denied.

### Known
The guard stops mistakes of a cooperating agent; it is not a sandbox. Two review rounds
found these, which need a deliberate attempt:
- A hooks write that does not name the directory (a glob such as `cc*/git-*`, `cd` in
  parts, a path built at run time) and a push in the same command go through, as does a
  hooks write with a push the parser does not recognise.
- A delayed or background writer started by one command (`(sleep 20; cp ...) &`) and a
  push in a later one: the rewrite runs before each command, not during it. 0.2.1
  denied the first command by its text.
- While the hooks cannot be rewritten, only commands that mention git are denied, so a
  push from a script or `make` target goes through. Other commands are left alone so
  that a broken hooks directory does not block the Bash tool.
- The config and the plugin cache are protected by their text only, so `cd` into them
  and a relative name goes through, as in 0.2.1. No gate path is trusted, so the cache
  does not reach the hooks. A `--plugin-dir` checkout is not protected at all.

False positives that remain:
- A command that pushes and also shows a sign of the hooks directory next to a write is
  denied, including a commit message that names `git-hooks` in a heredoc
  (`git commit -F - <<'EOF' ... EOF; git push`). Push as a separate command.
- Reading the config or the plugin with a redirect is still denied, as in 0.2.1.

## [0.2.1] - 2026-10-03

This release only tightens checks. Every command 0.2.0 denied is still denied (checked
against about 720 commands run through both versions).

### Fixed
- **push-gate: more ways to turn the pre-push gate off are denied next to git**:
  `CLAUDECODE+=x` (the gate needs exactly `1`), `export -n`, `declare +x`, `read`,
  `mapfile`, `printf -v` and `for CLAUDECODE in ...`, and `unset` or `export` split by a
  line continuation or a quoted `;`. The list is not complete: a name built at run time
  (`N=CLAUDECODE; unset $N`, `"CLAUDE""CODE"`) still goes through, as in 0.2.0.
- **push-gate: more writers count as writes next to ccguard's paths** when the command
  has no `>`: `mkdir`, `link`, `touch`, `patch`, `ed`/`ex`/`vi`, `curl`, `wget`,
  `rsync`, `scp`, `tar`, `unzip`, `cpio`, `sponge`, `awk`, `php`, `lua`, `tclsh`,
  `sort -o`, `git apply`/`am`/`config`, and `sed` with `--in-place` or combined flags
  (`-Ei`).
- **push-gate: a protected path split by a line continuation was not checked**; the
  joined text is now used both to decide whether to check and in the checks.

### Known
- **Reading ccguard's files with any redirect is denied** (#2): `ls <hooks dir> 2>&1`,
  `cat <config> > /tmp/copy`, a commit message written with `cat > "$F" <<'EOF'` that
  names the hooks path. Use the Read and Write tools, or drop the redirect. Exempting
  some `>` targets (fd duplications, `/dev/null`, `/tmp`, heredoc bodies as data) was
  tried in this release and dropped after three reviews: "any `>` is a write" also
  covers writers no list names (`git config --file`, `sort -o`, `sed w`, a link made
  first), and each exemption let one of them through.
- A quoted label such as `echo "CLAUDECODE=$CLAUDECODE"`, `export CLAUDECODE`, or a commit
  message that mentions `CLAUDECODE` after a word such as `read` or `export`, next to git,
  is denied. The check stays on the raw text so that wrappers the parser does not follow
  (`xargs sh -c`, `timeout sh -c`, `find -exec sh -c`) cannot hide a change.
- Writers that need neither `>` nor a listed word, and a protected path split across
  words (`cd ~/.local/share/ccguard; rm git-hooks/pre-push`), go through, as in 0.2.0.
  The guard stops mistakes of a cooperating agent; it is not a sandbox.

## [0.2.0] - 2026-10-03

### Added
- **Push gate**: lets a push to a feature branch run without human confirmation by
  deciding deterministically what must never leave the machine.
  - `hooks/pre_push_gate.py` (git `pre-push`, only when `CLAUDECODE=1`): denies forced
    (non-fast-forward) updates, deletions, tags, refs outside `refs/heads/`, and `main`,
    `master`, the remote's default branch (`refs/remotes/<remote>/HEAD`, else
    `ls-remote --symref`) or `CCGUARD_PROTECTED_BRANCHES`. Scans the commits the remote
    lacks: messages, authors, added lines, file names (renames and empty files included)
    and merge conflict resolutions (`--diff-merges=remerge`). git resolves aliases,
    wrappers, refspecs and push.default before calling the hook, so no shell parsing is
    involved.
  - `hooks/install_git_hooks.py` (SessionStart): writes the hooks to
    `~/.local/share/ccguard/git-hooks`, a path that survives plugin updates; every hook
    first runs the repository's own. Tells the session when `core.hooksPath` is not set
    (setting it is left to the user).
  - `hooks/push-gate.py` (PreToolUse / Bash): keeps the gate in force (denies
    `--no-verify` on a git command, writing `core.hooksPath`, clearing `CLAUDECODE` or the
    environment around git, `HOME`/`XDG_CONFIG_HOME`/`GIT_CONFIG_*` overrides around a
    push, pushes through sudo, `git send-pack`, writes to ccguard's own files, and pushes
    where the gate is not active) and checks the text gh would post (`pr|issue|release|
    gist|repo|label|variable|project`, `gh api` fields, files, redirected files and
    heredocs). Push detection works on parsed words (quoting such as `pu"sh"` and `-c`
    aliases included); `bash -c`, `sh -c` and `eval` strings are checked recursively.
    Command substitution is denied only where the shell would expand it; wrapped gh
    posts are denied; `gh release create`, `gh repo sync`, `gh alias set` and `gh api`
    writes to refs, contents, merges and releases (REST or GraphQL) are denied.
  - `hooks/protect-files.py` (PreToolUse / Edit|Write|MultiEdit|NotebookEdit): denies
    edits to ccguard's hooks directory, config and installed plugin.
  - `hooks/lib/ccguard_content.py`: content patterns shared by both gates. Secret shapes
    block everywhere; private identifiers (`/home/<you>/` plus the regexes in
    `~/.config/ccguard/push-gate.json`) block except for its `skip_remotes`. Denials report
    the location and pattern number, never the matched text.
  - Fails closed for pushes and posts: git failures, timeouts, more than 500 new commits
    (`CCGUARD_PUSH_GATE_MAX_COMMITS`), an invalid config or a crash deny.
- Tests: `tests/test_pre_push_gate.py` (48 checks) runs real `git push` commands against a
  bare remote (wrapped, continued, aliased, globbed and forced pushes; content cases
  including a NUL byte in a diff; hook chaining; the installer); `tests/test_push_gate.py`
  (86) covers the PreToolUse checks; `tests/test_protect_files.py` (5) the file guard.
  Token-shaped samples are assembled at runtime.

## [0.1.0] - 2026-06-23

### Added
- Initial scaffold of ccguard — deterministic PreToolUse guards shipped as a Claude Code plugin.
- **`block-ai-attribution`** (PreToolUse / Bash): deny a `git commit` whose message carries
  AI/assistant attribution or session metadata (Co-Authored-By, Generated with, …-Session,
  claude.ai/code/session, 🤖). Fail-open when `jq` is absent; the brand token is assembled at
  runtime so the guard's own source never trips literal scanners.
- `tests/test_block_ai_attribution.sh` — dependency-light self-tests (allowed vs blocked cases).
