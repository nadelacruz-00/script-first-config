"""taskkit: a small helper for task scripts (script-first mode).

A task script does one full task in numbered steps and reports a result that
a reader can judge from stdout alone. Standard library only.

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
        s.note("tests passed: %s" % r.tail(1))

    task.main()

Output contract
    TASK <name> | <n> steps | log <path>
    [1/2] Install dependencies
        ok 12.3s
    [2/2] Run the tests
        FAIL 4.1s: the tests failed
        | <last lines of the command output>
    RESULT: FAIL | step 2/2 "Run the tests" | the tests failed
The last line is always RESULT: OK, RESULT: DRY-RUN OK or RESULT: FAIL.
Exit code: 0 for OK, 1 for FAIL, 130/143 after SIGINT/SIGTERM.
If stdout has no RESULT line, the run did not complete: treat it as a failure.

Step API (the `s` argument)
    s.run(cmd, timeout=120, check=True, cwd=None, env=None, mutates=False)
        Run a command. A string runs in the shell, a list runs directly.
        The command output goes to the log file, not to stdout. stdin is
        closed, so a command cannot wait for input. On timeout, the command
        and its child processes stop and the step fails. With check=True, an
        exit code that is not 0 fails the step. Returns a Result with .code,
        .seconds, .out (text, last 1 MB at most) and .tail(n).
        mutates=True marks a command that changes, deletes, sends or installs
        something: with --dry-run the command does not run and prints as
        "would run".
    s.check(condition, message, detail=None)
        Assert an effect of the step. A false condition fails the step.
    s.note(text)       Print one short line (a count, a name, a version).
    s.skip(reason)     Stop this step and mark it as skipped.
    s.dry              True in a --dry-run.
    s.state            A dict that later steps and later runs can read
                       (JSON values only). Saved in <script>.state.json.

Command line of each task script
    --list         print the steps and stop
    --from N       start at step N (steps must be safe to run again)
    --only N,M     run only these steps
    --dry-run      commands with mutates=True do not run

A run with no s.check() call reports "no effect checks" in its RESULT line,
because exit codes alone do not show that the task reached its goal.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import traceback

__all__ = ["Task", "StepFailed"]

LINE_CAP = 200
TAIL_LINES = 15
MAX_NOTES = 20
OUT_CAP = 1024 * 1024


class StepFailed(Exception):
    def __init__(self, reason, detail=None):
        Exception.__init__(self, reason)
        self.reason = reason
        self.detail = detail


class _Skip(Exception):
    pass


class _Interrupted(BaseException):
    def __init__(self, signum):
        BaseException.__init__(self, signum)
        self.signum = signum


def _cut(text, cap=LINE_CAP):
    text = str(text).replace("\r", "").replace("\n", "\\n")
    return text if len(text) <= cap else text[:cap - 3] + "..."


class Result(object):
    def __init__(self, code, seconds, log_path, start, end):
        self.code = code
        self.seconds = seconds
        self._log = log_path
        self._start = start
        self._end = end

    @property
    def out(self):
        if self._log is None or self._end <= self._start:
            return ""
        start = max(self._start, self._end - OUT_CAP)
        with open(self._log, "rb") as fh:
            fh.seek(start)
            return fh.read(self._end - start).decode("utf-8", "replace")

    def tail(self, n=TAIL_LINES):
        return "\n".join(self.out.rstrip("\n").splitlines()[-n:])


class _Step(object):
    def __init__(self, task, index, title):
        self._task = task
        self.index = index
        self.title = title
        self.dry = task.dry
        self.state = task.state
        self._notes = 0

    def note(self, text):
        self._task._log("note: %s" % text)
        self._notes += 1
        if self._notes <= MAX_NOTES:
            print("    - " + _cut(text))
        elif self._notes == MAX_NOTES + 1:
            print("    - ... more notes are in the log")
        sys.stdout.flush()

    def check(self, condition, message, detail=None):
        self._task.checks += 1
        if not condition:
            raise StepFailed(message, detail)
        self._task._log("check ok: %s" % message)

    def skip(self, reason):
        raise _Skip(reason)

    def run(self, cmd, timeout=120, check=True, cwd=None, env=None, mutates=False):
        task = self._task
        shown = cmd if isinstance(cmd, str) else " ".join(str(c) for c in cmd)
        if mutates and self.dry:
            task._log("would run: %s" % shown)
            print("    would run: " + _cut(shown))
            sys.stdout.flush()
            return Result(0, 0.0, None, 0, 0)
        task._log("$ %s   (timeout %ss)" % (shown, timeout))
        task._logfh.flush()
        start = os.path.getsize(task.log_path)
        full_env = dict(os.environ, **{k: str(v) for k, v in env.items()}) if env else None
        t0 = time.time()
        timed_out = False
        try:
            proc = subprocess.Popen(cmd, shell=isinstance(cmd, str), cwd=cwd, env=full_env,
                                    stdin=subprocess.DEVNULL, stdout=task._logfh, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        except OSError as exc:
            raise StepFailed("command did not start: %s (%s)" % (_cut(shown, 80), exc))
        task._child = proc
        try:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                task._kill_child()
        finally:
            if proc.poll() is None:
                task._kill_child()
            task._child = None
        seconds = time.time() - t0
        task._logfh.flush()
        end = os.path.getsize(task.log_path)
        task._logfh.seek(0, os.SEEK_END)
        if end > start:
            with open(task.log_path, "rb") as fh:
                fh.seek(end - 1)
                if fh.read(1) != b"\n":
                    task._logfh.write("\n")
        task._log("-> exit %s in %.1fs%s" % (proc.returncode, seconds, " (timeout)" if timed_out else ""))
        result = Result(proc.returncode, seconds, task.log_path, start, end)
        if timed_out:
            raise StepFailed("timeout after %ss: %s" % (timeout, _cut(shown, 80)), result.tail())
        if check and proc.returncode != 0:
            raise StepFailed("command failed (exit %s): %s" % (proc.returncode, _cut(shown, 80)), result.tail())
        return result


class Task(object):
    def __init__(self, name, log=None):
        self.name = name
        self.steps = []
        self.state = {}
        self.checks = 0
        self.dry = False
        self._child = None
        script = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else os.path.abspath("task")
        base = os.path.splitext(script)[0]
        self.log_path = log or base + ".log"
        self._state_path = base + ".state.json"
        self._logfh = None

    def step(self, title):
        def register(func):
            self.steps.append((title, func))
            return func
        return register

    # ------------------------------------------------------------ internals

    def _log(self, text):
        if self._logfh:
            self._logfh.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), text))
            self._logfh.flush()

    def _kill_child(self):
        proc = self._child
        if proc is None or proc.poll() is not None:
            return
        for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 5)):
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                pass
            try:
                proc.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue

    def _on_signal(self, signum, _frame):
        raise _Interrupted(signum)

    def _save_state(self):
        try:
            with open(self._state_path, "w") as fh:
                json.dump(self.state, fh)
        except (TypeError, ValueError, OSError) as exc:
            self._log("state not saved: %s" % exc)

    def _finish(self, line, code):
        self._log(line)
        print(line)
        sys.stdout.flush()
        if self._logfh:
            self._logfh.close()
        sys.exit(code)

    # ----------------------------------------------------------------- main

    def main(self, argv=None):
        ap = argparse.ArgumentParser(description="Task script: %s" % self.name)
        ap.add_argument("--list", action="store_true", help="print the steps and stop")
        ap.add_argument("--from", dest="start", type=int, default=1, metavar="N", help="start at step N")
        ap.add_argument("--only", metavar="N,M", help="run only these steps")
        ap.add_argument("--dry-run", action="store_true", help="commands with mutates=True do not run")
        args = ap.parse_args(argv)
        total = len(self.steps)
        if args.list:
            for i, (title, _f) in enumerate(self.steps, 1):
                print("[%d/%d] %s" % (i, total, title))
            sys.exit(0)
        try:
            only = sorted({int(x) for x in args.only.split(",")}) if args.only else None
        except ValueError:
            ap.error("--only needs step numbers, for example --only 2,3")
        selected = [i for i in range(1, total + 1) if (i in only if only else i >= args.start)]
        if not selected:
            ap.error("no step selected: the task has %d steps" % total)
        self.dry = args.dry_run
        partial = len(selected) != total
        if partial and os.path.exists(self._state_path):
            try:
                with open(self._state_path) as fh:
                    self.state.update(json.load(fh))
            except (ValueError, OSError):
                pass
        self._logfh = open(self.log_path, "w", encoding="utf-8", errors="replace")
        self._log("TASK %s | argv %s | cwd %s" % (self.name, sys.argv[1:], os.getcwd()))
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            try:
                signal.signal(sig, self._on_signal)
            except (ValueError, OSError):
                pass
        flags = (" | DRY RUN" if self.dry else "") + (" | steps %s only" % ",".join(map(str, selected)) if partial else "")
        print("TASK %s | %d steps | log %s%s" % (self.name, total, self.log_path, flags))
        sys.stdout.flush()
        t_all = time.time()
        done = skipped = 0
        for i, (title, func) in enumerate(self.steps, 1):
            if i not in selected:
                continue
            where = 'step %d/%d "%s"' % (i, total, _cut(title, 60))
            print("[%d/%d] %s" % (i, total, _cut(title)))
            sys.stdout.flush()
            self._log("=== %s" % where)
            step = _Step(self, i, title)
            t0 = time.time()
            reason = detail = None
            code = 1
            try:
                func(step)
            except _Skip as exc:
                skipped += 1
                print("    skipped: %s" % _cut(exc))
                self._log("skipped: %s" % exc)
                continue
            except StepFailed as exc:
                reason, detail = exc.reason, exc.detail
            except _Interrupted as exc:
                self._kill_child()
                name = getattr(signal.Signals(exc.signum), "name", str(exc.signum))
                reason, code = "interrupted by %s" % name, 128 + exc.signum
            except Exception as exc:
                tb = traceback.extract_tb(sys.exc_info()[2])
                frame = tb[-1] if tb else None
                self._log(traceback.format_exc())
                reason = "%s: %s" % (type(exc).__name__, exc)
                if frame:
                    detail = "at %s:%s in %s" % (os.path.basename(frame.filename), frame.lineno, frame.name)
            if reason is not None:
                print("    FAIL %.1fs: %s" % (time.time() - t0, _cut(reason)))
                if detail:
                    for line in str(detail).splitlines()[-TAIL_LINES:]:
                        print("    | " + _cut(line))
                if code == 1:
                    print("    next: correct the script, then run it again with --from %d" % i)
                self._finish("RESULT: FAIL | %s | %s" % (where, _cut(reason)), code)
            done += 1
            self._save_state()
            print("    ok %.1fs" % (time.time() - t0))
            sys.stdout.flush()
        parts = ["%d step%s" % (done, "" if done == 1 else "s")]
        if skipped:
            parts.append("%d skipped" % skipped)
        if partial:
            parts.append("partial run")
        parts.append("%.1fs" % (time.time() - t_all))
        if self.checks == 0:
            parts.append("WARNING: no effect checks (exit codes only)")
        self._finish("RESULT: %s | %s" % ("DRY-RUN OK" if self.dry else "OK", " | ".join(parts)), 0)
