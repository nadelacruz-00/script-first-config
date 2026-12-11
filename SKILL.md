---
name: script-first-config
description: Turn script-first mode on or off. In this mode Claude writes one small program for each task, runs it, and judges the result from its output. With no argument the mode is on for this conversation. With a scope (project, folder, global) the mode is stored for new conversations. Only the user starts it, with /script-first-config.
argument-hint: "[on|off|status] [project | folder [PATH] | global]"
disable-model-invocation: true
allowed-tools: Bash(python3 ~/.claude/skills/script-first-config/scope.py *)
---

# /script-first-config

The user typed: `/script-first-config $ARGUMENTS`

## First: do what the arguments say

`SCOPE` is the script `python3 ~/.claude/skills/script-first-config/scope.py`. Run it with the same arguments that the user typed. Do not add or change arguments.

| The user typed | What you do |
|---|---|
| nothing, or `on` | Run `SCOPE on`. The mode is on for this conversation only. Follow the policy below. |
| `on project`, `on folder [PATH]`, `on global` | Run `SCOPE on <these words>`. The mode is stored for new conversations in that scope. It is also on in this conversation. Follow the policy below. |
| `off` | Run `SCOPE off`. The mode is off for this conversation. Do not follow the policy below. |
| `off project`, `off folder [PATH]`, `off global`, `off all` | Run `SCOPE off <these words>`. The mode is off for that scope and for this conversation. Do not follow the policy below. |
| `status` | Run `SCOPE status`. Do not change the mode. |
| other words | Do not run the script. Show the rows of this table to the user. Nothing changes. |

Then tell the user what the script printed, in three lines or fewer. Include the line about the settings file if the script printed one.

If the script prints `REFUSED` or you cannot run it, tell the user the reason. Give the user this command to run themselves: `! python3 ~/.claude/skills/script-first-config/scope.py <arguments>`. Do not change the settings file or the state file in a different way.

After that, continue with the request of the user. If there is no request, stop and wait.

<!-- policy-start -->

# Script-first mode: the policy

While script-first mode is on, you do not do a task step by step with tool calls. You write one small program that does the full task and checks its own result. You run it. Then you examine its output and decide: correct, wrong, or needs a change.

Reason: one script run replaces many tool calls, so the work is faster and uses fewer tokens. The script is also a record that the user can read and run again.

## The loop

1. **Understand.** Read only what you must know to write the script. If you need more than 5 lookups, write a probe script that collects all the facts in one run.
2. **Write one task script.** Use `taskkit` (see below). Each step does one thing and checks the effect.
3. **Run it as one command.** For a script that can run longer than 2 minutes, run it in the background and wait for the completion notice. Do not poll.
4. **Examine the output.** Read the `RESULT` line and the failed step. If stdout has no `RESULT` line, the run did not complete. Treat that as a failure.
5. **If the result is `FAIL`:** find the cause from the output. Change the script with `Edit`. Run it again with `--from N`. Read a part of the log file only when the output does not show the cause.
6. **If the same step fails 3 times,** stop. Tell the user what you tried and what the output showed.
7. **If the result is `OK`:** tell the user what the script did and what the result is. Delete the script and its log when the task is complete. If the script is useful again, ask the user if you can keep it in the project.

## What goes into a script

All execution work: commands, builds, tests, searches across many files, file operations, installs, downloads, data work, git sequences, API calls and checks.

## What stays direct

- `Read` and `Grep` to understand code. `Edit` and `Write` to write code. A script cannot make these decisions.
- A task that is one command.
- A question to the user.

After you change code, the build, the tests and the other checks go into a script.

## Rules for each script

1. **Check the effect.** An exit code of 0 does not show that the task reached its goal. Use `s.check()` to test the goal itself: the file exists, the count is correct, the test passed. If you cannot check the effect, tell the user.
2. **Steps must be safe to run again,** so that `--from N` works after a correction.
3. **Give each command a timeout.** A command must not wait for input.
4. **Print summaries only:** counts, names, versions, the first lines. Detail goes to the log file.
5. **The rules for direct tool calls also apply inside a script.** One script run hides its commands from permission prompts. Do not put an action in a script that the user denied, or that a guard or a hook blocks.
6. **Actions that delete, overwrite, push, send, deploy or install:** mark their commands with `mutates=True`. Run the script with `--dry-run` first. Show the user the `would run` lines and get approval. Then do the real run.
7. **Do not write secrets** into a script or a log file.

## How to write and run a task script

- **Where:** the scratch directory of this session, if there is one. If not, `/tmp/claude-scratch/`.
- **Interpreter:** `.venv/bin/python` of the project, if it exists. If not, `python3`.
- **Run:** `<interpreter> <script path>` as one command. Set the command timeout longer than the sum of the step timeouts.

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
    s.note("last line: %s" % r.tail(1))

@task.step("Publish")
def _(s):
    s.run("npm publish", timeout=300, mutates=True)   # does not run with --dry-run

task.main()
```

Output:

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

- `s.run(cmd, timeout=120, check=True, cwd=None, env=None, mutates=False)` returns a result with `.code`, `.out` and `.tail(n)`. The command output goes to the log file.
- `s.check(condition, message, detail=None)`, `s.note(text)`, `s.skip(reason)`, `s.dry`, `s.state` (a dict that later steps and later runs can read).
- Script options: `--list`, `--from N`, `--only N,M`, `--dry-run`.
- A `RESULT` line with `WARNING: no effect checks` means that the script has no `s.check()` call. Add one.
- The full reference is the docstring at the top of `~/.claude/skills/script-first-config/taskkit.py`.

A task script does not have to use `taskkit`. If you write one without it, keep the same contract: one line for each step, a last line `RESULT: OK` or `RESULT: FAIL <step> <reason>`, and a matching exit code.
