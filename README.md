# script-first-config

A Claude Code skill. Type `/script-first-config` in a conversation to turn on **script-first mode** for that conversation. You can also turn the mode on and off for a project, a folder or all conversations.

In script-first mode, Claude does not do a task step by step with many tool calls. Claude writes one small program that does the full task and checks its own result. Claude runs the program, examines the output, and decides: correct, wrong, or needs a change.

The skill is **off by default**. It adds no text to a conversation until you type the command or turn on a scope.

## Why

- **Fewer tool calls.** One script run replaces many commands, so the work is faster and uses fewer tokens.
- **A clear result.** Each script ends with one line: `RESULT: OK` or `RESULT: FAIL`, with the step and the reason.
- **A record.** You can read the script, and you can run it again.

## How it works

1. Claude reads only what it must know to write the script.
2. Claude writes one task script. Each step does one thing and checks the effect.
3. Claude runs the script as one command.
4. Claude examines the output.
5. If a step fails, Claude corrects the script and runs it again from that step. After 3 failures of the same step, Claude stops and tells you.
6. If the result is OK, Claude tells you what the script did.

Example output of a task script:

```
TASK build and test | 3 steps | log /path/task.log
[1/3] Install dependencies
    ok 12.3s
[2/3] Run the tests
    FAIL 4.1s: the tests failed
    | <last lines of the command output>
    next: correct the script, then run it again with --from 2
RESULT: FAIL | step 2/3 "Run the tests" | the tests failed
```

**What goes into a script:** all execution work. That is commands, builds, tests, searches across many files, file operations, installs, downloads, data work, git sequences, API calls and checks.

**What stays direct:** `Read` and `Grep` to understand code, `Edit` and `Write` to write code, a task that is one command, and questions to you.

## Safety

One script run hides its commands from the permission prompts of Claude Code. The skill has these rules for that reason:

- The rules for direct tool calls also apply inside a script. Claude must not put an action in a script that you denied or that a hook blocks.
- For actions that delete, overwrite, push, send, deploy or install, Claude runs the script with `--dry-run` first. Claude shows you the `would run` lines and gets your approval before the real run.
- Claude does not write secrets into a script or a log file.

These rules are instructions for Claude. They are not enforced by a hook. Read the dry-run lines before you approve.

## Prerequisites

- **Claude Code** with skills. The skill was made with Claude Code 2.1.341. Older versions are not tested.
- **Linux.** The helper stops commands with POSIX process groups. macOS could work, but it is not tested. Windows is not supported.
- **`python3` on the `PATH`.** Python 3.11, 3.12 and 3.14 are tested. The helper uses only the standard library, so no Python packages are necessary.
- **`git`**, for the install.

## Install

```sh
git clone https://github.com/nadelacruz-00/script-first-config ~/.claude/skills/script-first-config
```

- The folder must be exactly `~/.claude/skills/script-first-config`. The task scripts import the helper from this path.
- Start a new conversation after the install.
- The install does not change `settings.json` or any `CLAUDE.md` file. Only the scope commands change `settings.json`. See [Scopes](#scopes).

Update:

```sh
git -C ~/.claude/skills/script-first-config pull
```

Uninstall: first turn off all scopes, so that the hook entry goes out of `settings.json`. Then delete the folder.

```sh
python3 ~/.claude/skills/script-first-config/scope.py off all
rm -rf ~/.claude/skills/script-first-config
```

## Use

| You type | Result |
|---|---|
| `/script-first-config` | On for this conversation only. Nothing is stored. |
| `/script-first-config off` | Off for this conversation. |
| `/script-first-config on project` | On for each new conversation in the current project. |
| `/script-first-config on folder [PATH]` | On for each new conversation in that folder and the folders in it. The default is the current folder. |
| `/script-first-config on global` | On for each new conversation on this computer. |
| `/script-first-config off project`, `off folder [PATH]`, `off global` | Off for that scope, and off for this conversation. |
| `/script-first-config off all` | Off for all stored scopes. |
| `/script-first-config status` | Shows the stored scopes and the result for the current folder. |

With no scope, the mode stays on until the conversation ends or until you use `/clear`.

Only you can start the skill. `disable-model-invocation: true` keeps the skill description out of the context, so Claude cannot start it.

## Scopes

- **Project** is the git repository that contains the current folder. If the current folder is not in a git repository, the current folder is the project.
- **The most specific scope wins.** With `on global` and `off project`, the mode is off in that project and on in all other places. A folder that is on inside a project that is off stays on.
- **How a scope loads the mode:** the first `on project`, `on folder` or `on global` adds one `SessionStart` hook to `~/.claude/settings.json`. At the start of a conversation, the hook examines the folder of the conversation. If a scope is on for that folder, the hook gives the policy text to Claude and shows you a one-line notice. If not, the hook prints nothing.
- **The settings file:** the script makes a copy first (`settings.json.bak-script-first-config`) and changes only its own entry. When no scope is on, the script deletes the entry. If the script cannot read the file as JSON, it refuses and changes nothing.
- **The stored state** is in `~/.claude/script-first-config/state.json`.
- You can run the same commands in a terminal: `python3 ~/.claude/skills/script-first-config/scope.py status`.

## Check that it works

The helper is tested from the command line. No test in a live conversation showed that Claude follows the policy. Do this check after the install:

1. Start a new conversation and type `/script-first-config`.
2. Give Claude a small task with three steps. Example: "Make a folder with 3 text files, count the lines in them, then delete the folder."
3. Claude must write one script, run it one time, and report from one `RESULT` line. Claude must show you a dry run before the step that deletes the folder.

To check a scope:

1. Type `/script-first-config on project`.
2. Start a new conversation in that project. A notice must say that script-first mode is on.
3. Type `/script-first-config off project`.
4. Start a new conversation. No notice must come, and the mode must be off.

## The helper: `taskkit.py`

A task script imports `taskkit` and defines steps:

```python
import os, sys
sys.path.insert(0, os.path.expanduser("~/.claude/skills/script-first-config"))
from taskkit import Task

task = Task("build and test")

@task.step("Install dependencies")
def _(s):
    s.run("npm ci", timeout=600)
    s.check(os.path.isdir("node_modules"), "node_modules is missing")

@task.step("Run the tests")
def _(s):
    r = s.run("npm test", timeout=900, check=False)
    s.check(r.code == 0, "the tests failed", detail=r.tail(20))

@task.step("Publish")
def _(s):
    s.run("npm publish", timeout=300, mutates=True)   # does not run with --dry-run

task.main()
```

| Call | What it does |
|---|---|
| `s.run(cmd, timeout=120, check=True, mutates=False)` | Runs a command. The output goes to the log file. stdin is closed. On timeout, the command and its child processes stop. |
| `s.check(condition, message, detail=None)` | Tests an effect of the step. A false condition fails the step. |
| `s.note(text)` | Prints one short line. |
| `s.skip(reason)` | Stops the step and marks it as skipped. |
| `s.dry` | True in a dry run. |
| `s.state` | A dict that later steps and later runs can read. |

Options of each task script: `--list`, `--from N`, `--only N,M`, `--dry-run`.

The output contract:

- One line for each step, then `ok` or `FAIL` with the reason and the last lines of the command output.
- The last line is `RESULT: OK`, `RESULT: DRY-RUN OK` or `RESULT: FAIL`.
- Exit code 0 for OK and 1 for FAIL. A run that a signal stops also prints a `RESULT: FAIL` line.
- A script with no `s.check()` call gets `WARNING: no effect checks` in its result line. Exit codes alone do not show that a task reached its goal.

The full reference is the docstring at the top of [`taskkit.py`](taskkit.py). You can also use `taskkit` in your own scripts without Claude.

## Limits

- **Instructions only.** No hook enforces the policy. Claude follows the policy as instructions, so Claude can still use a direct tool call when it judges that a script does not fit.
- **Off for one conversation** uses the session id. If Claude Code gives the hook a different id after a compaction, the mode can load again in a conversation where a scope is on.
- **Subagents** do not get the policy.
- **User-level install only.** See [Install](#install).

## History

Version 1 of this skill was a data-file mode with a `Read` guard and a data-file analyzer. Version 2 replaced it with the behaviour on this page. Version 1 is in the git history (commit `d967980`). Version 2.1 added the scopes.

## License

MIT. See [LICENSE](LICENSE).
