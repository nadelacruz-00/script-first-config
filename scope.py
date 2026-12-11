#!/usr/bin/env python3
"""scope.py: turn script-first mode on and off by scope.

    scope.py on  [conversation | project | folder [PATH] | global]
    scope.py off [conversation | project | folder [PATH] | global | all]
    scope.py status
    scope.py hook        (SessionStart hook: reads the hook JSON from stdin)

Scopes
    conversation  the current conversation only (the default)
    project       the git repository that contains the current folder. If the
                  current folder is not in a git repository, the current folder.
    folder        PATH (default: the current folder) and all folders in it
    global        each conversation on this computer

The most specific scope wins. Example: with "on global" and "off project",
the mode is off in that project and on in all other places.

When a scope is on, this script adds one SessionStart hook to the Claude Code
settings.json of the user. The hook gives the policy text to each new
conversation in that scope. When no scope is on, the script removes the hook.
The state is in <config dir>/script-first-config/state.json. Standard library only.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
STATE_PATH = os.path.join(CONFIG_DIR, "script-first-config", "state.json")
SETTINGS_PATH = os.path.join(CONFIG_DIR, "settings.json")
BACKUP_PATH = SETTINGS_PATH + ".bak-script-first-config"
SKILL_MD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "SKILL.md")
POLICY_MARK = "<!-- policy-start -->"
HOOK_MARK = "script-first-config/scope.py"
HOOK_COMMAND = 'f="$HOME/.claude/skills/script-first-config/scope.py"; [ -f "$f" ] || exit 0; exec python3 -I "$f" hook'
HOOK_ENTRY = {"matcher": "startup|resume|clear|compact",
              "hooks": [{"type": "command", "command": HOOK_COMMAND, "timeout": 5}]}
CONTEXT_CAP = 9500
USAGE = ("usage: scope.py on  [conversation | project | folder [PATH] | global]\n"
         "       scope.py off [conversation | project | folder [PATH] | global | all]\n"
         "       scope.py status")


class Refused(Exception):
    pass


# ------------------------------------------------------------------ state

def load_state():
    state = {"version": 1, "global": False, "dirs": {}, "off_sessions": {}}
    try:
        with open(STATE_PATH) as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            state["global"] = bool(data.get("global"))
            for path, entry in (data.get("dirs") or {}).items():
                if isinstance(entry, dict) and entry.get("mode") in ("on", "off"):
                    state["dirs"][path] = {"mode": entry["mode"], "kind": entry.get("kind", "folder")}
            if isinstance(data.get("off_sessions"), dict):
                state["off_sessions"] = dict(data["off_sessions"])
    except (OSError, ValueError):
        pass
    return state


def write_atomic(path, text, mode=None):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".sfc-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def save_state(state):
    sessions = sorted(state["off_sessions"].items(), key=lambda kv: kv[1])[-200:]
    state["off_sessions"] = dict(sessions)
    write_atomic(STATE_PATH, json.dumps(state, indent=2, sort_keys=True) + "\n")


def real(path):
    return os.path.realpath(os.path.expanduser(path))


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def effective(state, path, ignore=None):
    """Return (mode, reason) for a real path. The longest matching folder wins."""
    best = None
    for folder, entry in state["dirs"].items():
        if folder != ignore and inside(path, folder) and (best is None or len(folder) > len(best)):
            best = folder
    if best is not None:
        entry = state["dirs"][best]
        return entry["mode"], "%s %s" % (entry["kind"], best)
    return ("on", "global") if state["global"] else ("off", "no scope is on")


def prune(state):
    """Remove "off" entries that no longer change the result."""
    for folder in sorted(state["dirs"], key=len, reverse=True):
        if state["dirs"][folder]["mode"] == "off" and effective(state, folder, ignore=folder)[0] == "off":
            del state["dirs"][folder]


def any_on(state):
    return state["global"] or any(e["mode"] == "on" for e in state["dirs"].values())


def project_root(cwd):
    try:
        res = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                             timeout=5, stdin=subprocess.DEVNULL)
        if res.returncode == 0 and res.stdout.strip():
            return real(res.stdout.strip()), True
    except (OSError, subprocess.SubprocessError):
        pass
    return real(cwd), False


def session_id():
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID") or ""


# --------------------------------------------------------------- settings

def _is_ours(entry):
    return isinstance(entry, dict) and any(
        isinstance(h, dict) and HOOK_MARK in str(h.get("command", "")) for h in entry.get("hooks") or [])


def hook_registered():
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return any(_is_ours(e) for e in data.get("hooks", {}).get("SessionStart", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def sync_hook(want):
    """Add or remove the SessionStart hook. Returns a message, or None when nothing changed."""
    raw = None
    if os.path.exists(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as fh:
                raw = fh.read()
            data = json.loads(raw)
        except (OSError, ValueError) as exc:
            raise Refused("cannot read %s as JSON (%s)" % (SETTINGS_PATH, type(exc).__name__))
        if not isinstance(data, dict):
            raise Refused("%s is not a JSON object" % SETTINGS_PATH)
    else:
        data = {}
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get("SessionStart", []), list):
        raise Refused("the hooks section of %s has a form that this script does not know" % SETTINGS_PATH)
    entries = hooks.get("SessionStart", [])
    have = any(_is_ours(e) for e in entries)
    if want == have:
        return None
    if want:
        hooks.setdefault("SessionStart", []).append(HOOK_ENTRY)
        data["hooks"] = hooks
    else:
        hooks["SessionStart"] = [e for e in entries if not _is_ours(e)]
        if not hooks["SessionStart"]:
            del hooks["SessionStart"]
        if not hooks:
            data.pop("hooks", None)
    if raw is None and not want:
        return None
    indent = 2
    if raw:
        m = re.search(r'\n([ \t]+)"', raw)
        if m:
            indent = m.group(1)
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    if raw is None or raw.endswith("\n"):
        text += "\n"
    mode = None
    if raw is not None:
        mode = os.stat(SETTINGS_PATH).st_mode & 0o777
        if want:
            shutil.copyfile(SETTINGS_PATH, BACKUP_PATH)
    try:
        write_atomic(SETTINGS_PATH, text, mode)
    except OSError as exc:
        raise Refused("cannot write %s (%s)" % (SETTINGS_PATH, exc))
    if want:
        return "hook: added one SessionStart entry to %s%s" % (
            SETTINGS_PATH, " (copy of the file before the change: %s)" % BACKUP_PATH if raw is not None else "")
    return "hook: removed the SessionStart entry from %s" % SETTINGS_PATH


# --------------------------------------------------------------- commands

def describe(state, cwd):
    mode, reason = effective(state, cwd)
    return "here (%s): %s, because: %s" % (cwd, mode.upper(), reason)


def apply(state, lines):
    """Write the settings change first, then the state. Raises Refused with no change."""
    msg = sync_hook(any_on(state))
    save_state(state)
    if msg:
        lines.append(msg)


def cmd_switch(turn_on, scope, path):
    state = load_state()
    cwd = real(os.getcwd())
    lines = []
    sid = session_id()
    if scope == "conversation":
        if turn_on:
            state["off_sessions"].pop(sid, None)
            lines.append("script-first mode: ON for this conversation only. Nothing is stored for later conversations.")
        elif sid:
            state["off_sessions"][sid] = time.strftime("%Y-%m-%dT%H:%M:%S")
            lines.append("script-first mode: OFF for this conversation. Stored scopes did not change.")
        else:
            lines.append("script-first mode: OFF for this conversation. (No session id: a compaction can load the mode again.)")
        save_state(state)
    elif scope == "all":
        state["global"] = False
        state["dirs"] = {}
        apply(state, lines)
        lines.insert(0, "script-first mode: OFF for all stored scopes.")
    elif scope == "global":
        state["global"] = turn_on
        prune(state)
        apply(state, lines)
        lines.insert(0, "script-first mode: %s globally." % ("ON" if turn_on else "OFF"))
        left = [f for f, e in state["dirs"].items() if e["mode"] == "on"]
        if not turn_on and left:
            lines.append("still on for: " + ", ".join(sorted(left)))
    else:
        if scope == "project":
            target, is_git = project_root(path or cwd)
            note = "" if is_git else " (not a git repository: the folder itself is the project)"
        else:
            target, note = real(path or cwd), ""
            if not os.path.isdir(target):
                raise Refused("%s is not a folder" % target)
        if turn_on:
            state["dirs"][target] = {"mode": "on", "kind": scope}
        elif effective(state, target, ignore=target)[0] == "on":
            state["dirs"][target] = {"mode": "off", "kind": scope}
        else:
            state["dirs"].pop(target, None)
        prune(state)
        apply(state, lines)
        lines.insert(0, "script-first mode: %s for %s %s%s" % ("ON" if turn_on else "OFF", scope, target, note))
        if not turn_on and effective(state, target)[0] == "on":
            lines.append("a scope in this folder is still on: see status")
    if scope != "conversation":
        if turn_on:
            state["off_sessions"].pop(sid, None)
        elif sid:
            state["off_sessions"][sid] = time.strftime("%Y-%m-%dT%H:%M:%S")
        save_state(state)
        lines.append("new conversations: " + describe(state, cwd))
    print("\n".join(lines))
    return 0


def cmd_status():
    state = load_state()
    cwd = real(os.getcwd())
    print("new conversations " + describe(state, cwd))
    print("global: %s" % ("on" if state["global"] else "off"))
    for folder in sorted(state["dirs"]):
        entry = state["dirs"][folder]
        print("%s: %s  %s" % (entry["kind"], entry["mode"], folder))
    if not state["dirs"]:
        print("projects and folders: none stored")
    if session_id() in state["off_sessions"]:
        print("this conversation: turned off with 'off'")
    registered = hook_registered()
    print("SessionStart hook in %s: %s" % (SETTINGS_PATH, "registered" if registered else "not registered"))
    if registered != any_on(state):
        print("WARNING: the hook and the stored state do not agree. Run 'on' or 'off' again to correct this.")
    return 0


def policy_text():
    with open(SKILL_MD, encoding="utf-8") as fh:
        text = fh.read()
    return text.split(POLICY_MARK, 1)[1].strip() if POLICY_MARK in text else ""


def cmd_hook():
    """SessionStart hook. Prints nothing and exits 0 unless the mode is on for the folder of the session."""
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            return 0
        state = load_state()
        if data.get("session_id") and data["session_id"] in state["off_sessions"]:
            return 0
        cwd = real(data.get("cwd") or os.getcwd())
        mode, reason = effective(state, cwd)
        if mode != "on":
            return 0
        policy = policy_text()
        if not policy:
            return 0
        head = ("Script-first mode is ON for this conversation. Reason: the user turned it on for this scope (%s) "
                "with /script-first-config. Follow the policy below. Do not tell the user that the mode is on: "
                "a notice told them. The user can turn it off with /script-first-config off (this conversation) "
                "or /script-first-config off project | folder | global.\n\n" % reason)
        out = {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                      "additionalContext": (head + policy)[:CONTEXT_CAP]}}
        if data.get("source") != "compact":
            out["systemMessage"] = "script-first mode is on (%s). Turn it off with /script-first-config off" % reason
        print(json.dumps(out))
    except BaseException:
        pass
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.strip() if argv else USAGE)
        return 0 if argv else 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "hook":
        return cmd_hook()
    if cmd == "status" and not rest:
        return cmd_status()
    if cmd in ("on", "off"):
        scope = rest[0] if rest else "conversation"
        allowed = ["conversation", "project", "folder", "global"] + ([] if cmd == "on" else ["all"])
        extra = rest[1:]
        if scope in allowed and len(extra) <= (1 if scope in ("project", "folder") else 0):
            try:
                return cmd_switch(cmd == "on", scope, extra[0] if extra else None)
            except Refused as exc:
                print("REFUSED: %s. Nothing changed." % exc)
                return 3
    print("unknown arguments: %s\n%s\nNothing changed." % (" ".join(argv), USAGE))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
