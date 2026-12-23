#!/usr/bin/env python3
"""claude-meter on Linux (and any computer without SwiftBar): this week's Claude Code and Hermes usage at API
prices (week from Friday 06:00 local time), as text in a terminal or in an Xfce panel item.

It counts nothing itself: usage_check.py (in the folder above this one) does the counting; this program starts it
and shows its JSON lines. The text comes from the macOS plugin plugin/claude-meter.py, loaded as a module (not
run), so the figures and the detail lines are the same as in the Mac's menu: the SwiftBar parameters are cut off,
the clickable lines are left out and "on this Mac" reads "on this computer". It makes no network request, opens no
database and reads no transcript. It writes nothing, except set-source (the settings file) and serve and count-once
(the status file, its .tmp and its .lock files).

  claude-meter-linux.py status            count once; the week figure, then the detail lines
  claude-meter-linux.py status --short    only the week figure (for a shell prompt or another script)
  claude-meter-linux.py status --json     the counter's JSON line, unchanged
  claude-meter-linux.py watch             stay running; one line per new figure (rewritten in place in a terminal)
  claude-meter-linux.py set-source hermes off     switch a source (claude_code or hermes) off or on
  claude-meter-linux.py serve             the background counter: stay running (also when its parent is gone) and
                                          write every figure to the status file; SIGTERM, SIGINT and a hangup of
                                          its terminal stop it (started with nohup, a hangup does not)
  claude-meter-linux.py genmon            the text for the Xfce Generic Monitor panel plugin (xfce4-genmon-plugin):
                                          reads the status file and returns at once; when the file is missing or
                                          old it starts count-once in the background (at most one count per 30 s)
  claude-meter-linux.py count-once        (started by genmon) count once and write the status file, then exit
  claude-meter-linux.py print-unit        print a systemd user unit that runs serve from this folder; save it as
                                          ~/.config/systemd/user/claude-meter.service, then run
                                          systemctl --user daemon-reload; systemctl --user enable --now claude-meter
                                          (and loginctl enable-linger, so it also runs with nobody logged in)

The status file (serve, genmon, count-once): --status-file, else CLAUDE_METER_STATUS, else status.json in the
project folder. It holds one JSON object {"written_at", "by" (serve or count), "pid", "line" (the counter's line)},
always written whole (PATH.tmp, then a rename). serve holds PATH.lock while it runs (a second serve on the same
file does not start; when it stops it removes the status file); a count holds PATH.count.lock. A file written by
a serve that no longer holds PATH.lock (killed with SIGKILL) is treated like a count's file: older than 30 s, it is
counted again.

Exit codes: 0 ok; 1 the counter reported a problem or did not run (the text is still printed), another serve
already runs, or print-unit cannot write a path safely; 2 wrong usage. genmon always exits 0: a problem is shown by
the warning sign and the tooltip.

Every command takes --db, --root, --hermes-db, --prices, --model-names, --settings (watch and serve also
--interval), passed on to usage_check.py. Without them the environment variables CLAUDE_METER_DB, CLAUDE_METER_ROOT,
CLAUDE_METER_HERMES_DB, CLAUDE_METER_PRICES, CLAUDE_METER_MODEL_NAMES, CLAUDE_METER_SETTINGS, CLAUDE_METER_INTERVAL
are used (an option wins over a variable); without those, the counter's own defaults (usage.duckdb, settings.json,
prices.csv, model_names.csv in the project folder, ~/.claude/projects, ~/.hermes/state.db).
"""
import argparse
import fcntl
import importlib.util
import json
import math
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime

sys.dont_write_bytecode = True        # loading the plugin must not leave plugin/__pycache__ (SwiftBar watches plugin/)
PARENT = os.getppid()                 # read first: watch stops when this changes (the parent is gone)

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))   # the project folder (of usage_check.py)
PLUGIN_FILE = os.path.join(HERE, "plugin", "claude-meter.py")
WEEK_WORDS = "this week at API prices"
# the plugin's line that points at its clickable lines (left out here), and what it says here instead
TICK_HINT = "tick Count Claude Code or Count Hermes below"
SET_HINT = "switch one on with: %s set-source claude_code on" % os.path.basename(__file__)
# option name -> the environment variable the plugin reads (it turns them into its lists opts / check_opts)
OVERRIDES = (("db", "CLAUDE_METER_DB"), ("root", "CLAUDE_METER_ROOT"), ("hermes_db", "CLAUDE_METER_HERMES_DB"),
             ("prices", "CLAUDE_METER_PRICES"), ("model_names", "CLAUDE_METER_MODEL_NAMES"),
             ("settings", "CLAUDE_METER_SETTINGS"), ("interval", "CLAUDE_METER_INTERVAL"))

# The status file. Fresh: written by a serve that still runs within FRESH_SERVE_SECONDS (its counter prints at least
# every 60 s), by a count (or a serve that is gone) within FRESH_COUNT_SECONDS (genmon starts at most one count in
# that time, also after a failed one). A written_at more than FUTURE_SECONDS ahead of the clock is not trusted:
# the file is read as no status.
FRESH_SERVE_SECONDS = 150
FRESH_COUNT_SECONDS = 30
FUTURE_SECONDS = 5
STATUS_ENV = "CLAUDE_METER_STATUS"
COUNT_TIMEOUT = 600                   # seconds: a count that takes longer is stopped (a first count of years of data)
PROGRAM = os.path.abspath(__file__)   # this file, as count-once, the click command and the unit start it
TERMINAL = "xfce4-terminal"           # only ever printed (the panel item's click command), never started here
WARN_SIGN = "\u26a0"


# ------------------------------------------------------------------ shared helpers

def load_plugin(args):
    """Put the options into the environment (an option wins over a variable), then load plugin/claude-meter.py as
    a module. The plugin reads the variables once, when it is loaded: its SETTINGS, opts and check_opts then hold
    exactly what it would pass to the counter. Loading runs only definitions (main() runs only under __main__)."""
    for attr, env in OVERRIDES:
        value = getattr(args, attr, None)
        if value is not None:
            os.environ[env] = os.path.abspath(value) if attr not in ("interval",) else repr(value)
    if not os.path.isfile(PLUGIN_FILE):
        sys.stderr.write("Meter problem: %s is missing; this program needs the whole project folder\n" % PLUGIN_FILE)
        sys.exit(1)
    spec = importlib.util.spec_from_file_location("claude_meter_plugin", PLUGIN_FILE)
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


def read_settings(plugin):
    """Set the plugin's globals that dropdown() reads (look, interval, settings_problem, sources) from the
    settings file. A missing file is NOT created here (the plugin's read_settings would write the defaults):
    the defaults are used, as usage_check.py does."""
    if os.path.exists(plugin.SETTINGS):
        plugin.look, plugin.interval, plugin.settings_problem = plugin.read_settings(plugin.SETTINGS)
    plugin.sources = plugin.sources_on(plugin.SETTINGS)


def child_env():
    """The counter's environment: this one without AI_AGENT (as usage_check.py does for duckdb)."""
    return {k: v for k, v in os.environ.items() if k != "AI_AGENT"}


def counter_command(plugin, mode):
    """[python, usage_check.py, mode, the overrides]. --status: the plugin's check_opts (no --interval);
    --watch: as the plugin's start(): opts, and the settings file's interval unless CLAUDE_METER_INTERVAL is set."""
    if mode == "--watch":
        extra = list(plugin.opts)
        if not os.environ.get("CLAUDE_METER_INTERVAL"):
            extra += ["--interval", repr(plugin.interval)]
    else:
        extra = list(plugin.check_opts)
    return [sys.executable, plugin.SCRIPT, mode] + extra + ["--settings", plugin.SETTINGS]


def stop_child(child):
    """Stop the one counter: terminate, wait 3 s, then kill. Nothing is left."""
    if child is not None and child.poll() is None:
        child.terminate()
        try:
            child.wait(3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def settle(tm):
    """The plugin's TextMeter counts up over a second in the menu bar; a terminal line shows the newest figure."""
    if tm.count:
        tm.shown, tm.count = tm.target, []
        tm.d = tm.good or tm.data


def plain(lines):
    """SwiftBar lines -> plain lines: cut at the first ' | ' (the plugin's clean() keeps '|' out of the text), leave
    out the clickable lines (bash=), a submenu line loses its '--' (listed flat under its parent line), '---' becomes
    an empty line (never two in a row, none at the start or end), 'on this Mac' reads 'on this computer'."""
    out = []
    for line in lines:
        text, _, params = line.partition(" | ")
        if "bash=" in params:
            continue
        if text.startswith("--") and text != "---":
            text = text[2:]
        text = "" if text == "---" else text.replace("on this Mac", "on this computer").replace(TICK_HINT, SET_HINT)
        if text == "" and (not out or out[-1] == ""):
            continue
        out.append(text)
    while out and out[-1] == "":
        out.pop()
    return out


def screen(plugin, tm):
    """-> [title, '', detail lines...]: the plugin's text look (text_menu) as plain lines."""
    return plain(plugin.text_menu(tm.shown, tm.d, tm.problem, tm.notice).split("\n"))


def today(plugin, tm):
    d = tm.d or {}
    return plugin.usd(d["usd_today"]) if d.get("usd_today") is not None else "$-.--"


def json_lines(data):
    """bytes -> the JSON objects among its lines (others are left out, as the plugin does)."""
    out = []
    for l in data.split(b"\n"):
        if l.strip():
            try:
                d = json.loads(l)
            except (ValueError, UnicodeError):
                continue
            if isinstance(d, dict):
                out.append((l.decode("utf-8", "replace").strip(), d))
    return out


def safe_output():
    """A terminal whose encoding cannot show the warning sign gets a replacement character, not a crash."""
    for f in (sys.stdout, sys.stderr):
        if hasattr(f, "reconfigure") and (getattr(f, "encoding", "") or "").lower().replace("-", "") != "utf8":
            f.reconfigure(errors="replace")


# ------------------------------------------------------------------ status

def cmd_status(args):
    plugin = load_plugin(args)
    read_settings(plugin)
    r = subprocess.run(counter_command(plugin, "--status"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       stdin=subprocess.DEVNULL, env=child_env())
    found = json_lines(r.stdout)
    raw, d = found[-1] if found else (None, None)
    tm = plugin.TextMeter()
    if d is not None:
        tm.update([d])
        settle(tm)
    else:                                   # the counter did not run: say why in its own words
        err = [l for l in r.stderr.decode("utf-8", "replace").splitlines() if l.strip()]
        tm.problem = "the counter did not run (exit code %d)%s" % (r.returncode, ": " + err[-1].strip() if err else "")
        tm.notice = None
        sys.stderr.write(r.stderr.decode("utf-8", "replace"))
    good = d is not None and d.get("ok") is True and r.returncode == 0
    if args.json:
        if raw is not None:
            print(raw)
        else:
            sys.stderr.write("Meter problem: %s\n" % tm.problem)
        return 0 if good else 1
    lines = screen(plugin, tm)
    if args.short:
        print(lines[0])
    else:
        print("\n".join([lines[0] + "  " + WEEK_WORDS] + lines[1:]))
    return 0 if good else 1


# ------------------------------------------------------------------ watch

class Line:
    """One line on standard output: rewritten in place on a terminal, a new line on a pipe or file."""
    def __init__(self):
        self.tty = sys.stdout.isatty()
        self.written = False

    def show(self, text):
        try:
            if self.tty:
                columns = shutil.get_terminal_size((0, 0)).columns     # 0: the width is not known
                if columns > 20:
                    text = text[:columns - 1]       # a longer line would wrap, and \r would rewrite only its end
                sys.stdout.write("\r" + text + "\x1b[K")
            else:
                sys.stdout.write(text + "\n")
            sys.stdout.flush()
            self.written = True
        except (BrokenPipeError, ValueError):
            stop()

    def end(self):
        if self.tty and self.written:
            try:
                sys.stdout.write("\n")
                sys.stdout.flush()
            except (BrokenPipeError, ValueError, OSError):
                pass


CHILD, LINE, STOPPING = None, None, False


def stop(*a):
    """SIGTERM, SIGINT (Ctrl-C), SIGHUP, the parent gone or the reader gone: stop the counter, then exit 0."""
    global STOPPING
    if STOPPING:
        return
    STOPPING = True
    stop_child(CHILD)
    if LINE:
        LINE.end()
    os._exit(0)


def watch_text(plugin, tm):
    title = screen(plugin, tm)[0]
    text = "%s  %s  today %s" % (time.strftime("%H:%M:%S"), title, today(plugin, tm))
    if tm.problem:
        text += "  " + plugin.clean("Meter problem: " + tm.problem)
    elif tm.notice:
        text += "  " + plugin.clean(tm.notice)
    return text


def cmd_watch(args):
    """The plugin's loop (main()), read and redone for a terminal: one --watch child, its JSON lines, a restart
    RESTART_SECONDS after it exits by itself, stop when the parent is gone."""
    global CHILD, LINE
    plugin = load_plugin(args)
    read_settings(plugin)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    LINE = Line()
    tm = plugin.TextMeter()
    if LINE.tty:
        LINE.show(watch_text(plugin, tm))          # "Starting the counter"

    def start():
        return subprocess.Popen(counter_command(plugin, "--watch"), stdout=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env=child_env())

    CHILD = start()
    buf, restart_at = b"", None
    while True:
        wait = plugin.POLL if restart_at is None else max(0.0, min(plugin.POLL, restart_at - time.monotonic()))
        ready = []
        if CHILD is not None:
            ready, _, _ = select.select([CHILD.stdout], [], [], wait)
        else:
            time.sleep(wait)
        if os.getppid() != PARENT:
            stop()                                  # the terminal or the program that started this one is gone
        if ready:
            chunk = os.read(CHILD.stdout.fileno(), 65536)
            if chunk:
                buf += chunk
                done, _, buf = buf.rpartition(b"\n")
                for _, d in json_lines(done):
                    tm.update([d])
                    settle(tm)
                    LINE.show(watch_text(plugin, tm))
            else:                                   # the counter exited by itself
                CHILD.wait()
                CHILD.stdout.close()
                CHILD, buf = None, b""
                restart_at = time.monotonic() + plugin.RESTART_SECONDS
                tm.stopped("the counter stopped; restarting in %d seconds" % plugin.RESTART_SECONDS)
                LINE.show(watch_text(plugin, tm))
        if restart_at is not None and time.monotonic() >= restart_at:
            CHILD, restart_at = start(), None
            tm.restarted("the counter restarted; waiting for its first line")
            LINE.show(watch_text(plugin, tm))


# ------------------------------------------------------------------ set-source

def cmd_set_source(args):
    plugin = load_plugin(args)
    code = plugin.set_source(["--set-source", args.source, args.state, "--settings", plugin.SETTINGS])
    if code == 0:
        print("%s: %s (in %s)" % (dict(plugin.SOURCE_NAMES)[args.source], args.state, plugin.SETTINGS))
    return code


# ------------------------------------------------------------------ the status file (serve, genmon, count-once)

def status_path(args):
    """--status-file, else CLAUDE_METER_STATUS, else status.json in the project folder; absolute."""
    return os.path.abspath(getattr(args, "status_file", None) or os.environ.get(STATUS_ENV)
                           or os.path.join(HERE, "status.json"))


def path_options(args):
    """The path options given on the command line, absolute: [--db, /abs, ...] (not --interval)."""
    out = []
    for attr, _ in OVERRIDES:
        value = getattr(args, attr, None)
        if value is not None and attr != "interval":
            out += ["--" + attr.replace("_", "-"), os.path.abspath(value)]
    return out


def write_status(path, by, line):
    """The whole file at once: PATH.tmp in the same folder, then a rename (a reader never sees half a file)."""
    text = json.dumps({"written_at": time.time(), "by": by, "pid": os.getpid(), "line": line}) + "\n"
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def read_status(path, now):
    """-> the status object, or None for no file, half a file, a wrong shape or a written_at in the future."""
    try:
        with open(path, "rb") as f:
            s = json.loads(f.read(16 * 1024 * 1024).decode("utf-8"))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(s, dict) or s.get("by") not in ("serve", "count") or not isinstance(s.get("line"), dict):
        return None
    w, pid = s.get("written_at"), s.get("pid")
    if isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(w) or w > now + FUTURE_SECONDS:
        return None
    if isinstance(pid, bool) or not isinstance(pid, int):
        return None
    return s


def is_fresh(s, now, path):
    """A serve's file is fresh for FRESH_SERVE_SECONDS only while a serve still holds PATH.lock; a file a serve left
    behind (killed with SIGKILL or crashed, so it could not remove it) is read like a count's file."""
    if s is None:
        return False
    serving = s["by"] == "serve" and lock_held(path + ".lock")
    return now - s["written_at"] <= (FRESH_SERVE_SECONDS if serving else FRESH_COUNT_SECONDS)


def take_lock(path, seconds):
    """-> an open file descriptor holding an exclusive flock on path (made when missing), or None when another
    process still holds it after `seconds`. The lock goes with the process: a file left by a dead one does not
    block. The descriptor is not inherited by the counter (Python's default), so the lock dies with this process."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    end = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:     # held by another process (or a genmon looking at it for a moment)
            if time.monotonic() >= end:
                os.close(fd)
                return None
            time.sleep(0.05)


def lock_held(path):
    """True when another process holds path's lock. Opens it read-only and never makes it (genmon writes nothing)."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)                # closing gives a shared lock back at once


def problem_line(good, text):
    """A line with ok false and the error text, in the shape the plugin's TextMeter reads: the last good line's
    figures (marked with the warning sign, as the plugin's tm.stopped does), or no figure at all."""
    d = dict(good) if good else {"usd": None}
    d.update(ok=False, error=text)
    return d


def say(text):
    """One plain line on standard output (serve: the service log)."""
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except (OSError, ValueError):
        pass


# ------------------------------------------------------------------ serve

STATUS = None


def serve_stop(signum, frame):
    """SIGTERM, SIGINT, SIGHUP: stop the counter, remove the status file and its .tmp (a panel item falls back at
    once), exit 0. The .lock file stays: removing a lock file another process may just have opened breaks the lock;
    a lock file without a living holder blocks nothing."""
    global STOPPING
    if STOPPING:
        return
    STOPPING = True
    stop_child(CHILD)
    for p in (STATUS, STATUS + ".tmp"):
        try:
            os.remove(p)
        except OSError:
            pass
    say("claude-meter serve: stopped (signal %d), status file removed" % signum)
    os._exit(0)


def cmd_serve(args):
    """The background counter: one usage_check.py --watch child, every JSON line written to the status file, a
    restart RESTART_SECONDS after the child exits by itself. It does not stop when its parent is gone."""
    global CHILD, STATUS
    STATUS = path = status_path(args)
    if not os.path.isdir(os.path.dirname(path)):
        sys.stderr.write("claude-meter serve: the folder of the status file %s does not exist\n" % path)
        return 1
    try:
        lock = take_lock(path + ".lock", 2.0)
    except OSError as e:
        sys.stderr.write("claude-meter serve: cannot make the lock file %s.lock: %s\n" % (path, e.strerror or e))
        return 1
    if lock is None:
        sys.stderr.write("claude-meter serve: another serve is already writing the status file %s (it holds "
                         "%s.lock); this one does not start\n" % (path, path))
        return 1
    plugin = load_plugin(args)
    read_settings(plugin)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        # started with nohup (SIGHUP ignored) or as a background job of sh (SIGINT ignored): keep ignoring them
        if sig == signal.SIGTERM or signal.getsignal(sig) != signal.SIG_IGN:
            signal.signal(sig, serve_stop)
    say("claude-meter serve: started (pid %d), status file %s" % (os.getpid(), path))
    restart = plugin.RESTART_SECONDS
    good, last_error = None, None

    def put(d):
        nonlocal last_error
        try:
            write_status(path, "serve", d)
            last_error = None
        except OSError as e:                     # said once, not on every figure
            text = "claude-meter serve: cannot write %s: %s" % (path, e.strerror or e)
            if text != last_error:
                sys.stderr.write(text + "\n")
                sys.stderr.flush()
            last_error = text

    def start():
        return subprocess.Popen(counter_command(plugin, "--watch"), stdout=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env=child_env())

    CHILD = start()
    buf, restart_at = b"", None
    while True:
        wait = plugin.POLL if restart_at is None else max(0.0, min(plugin.POLL, restart_at - time.monotonic()))
        ready = []
        if CHILD is not None:
            ready, _, _ = select.select([CHILD.stdout], [], [], wait)
        else:
            time.sleep(wait)
        if ready:
            chunk = os.read(CHILD.stdout.fileno(), 65536)
            if chunk:
                buf += chunk
                done, _, buf = buf.rpartition(b"\n")
                for _, d in json_lines(done):
                    if d.get("ok") is True:
                        good = d
                    put(d)
            else:                                   # the counter exited by itself
                CHILD.wait()
                CHILD.stdout.close()
                CHILD, buf = None, b""
                restart_at = time.monotonic() + restart
                put(problem_line(good, "the counter stopped; restarting in %d seconds" % restart))
        if restart_at is not None and time.monotonic() >= restart_at:
            CHILD, restart_at = start(), None
            put(problem_line(good, "the counter restarted; waiting for its first line"))


# ------------------------------------------------------------------ count-once (started by genmon)

def count_line(args):
    """One count: usage_check.py --status. -> its JSON line, or a line with ok false saying why there is none."""
    if not os.path.isfile(PLUGIN_FILE):
        return problem_line(None, "%s is missing; this program needs the whole project folder" % PLUGIN_FILE)
    plugin = load_plugin(args)
    read_settings(plugin)
    try:
        r = subprocess.run(counter_command(plugin, "--status"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, env=child_env(), timeout=COUNT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return problem_line(None, "the counter took longer than %d seconds and was stopped" % COUNT_TIMEOUT)
    found = json_lines(r.stdout)
    if found:
        return found[-1][1]
    err = [l for l in r.stderr.decode("utf-8", "replace").splitlines() if l.strip()]
    return problem_line(None, "the counter did not run (exit code %d)%s" % (r.returncode,
                                                                          ": " + err[-1].strip() if err else ""))


def cmd_count_once(args):
    """Holds PATH.count.lock for the whole count (taken: another count runs, exit at once). Counts only when the
    status file is still not fresh and no serve runs, and writes the file also when the counter failed (so genmon
    shows the warning and waits FRESH_COUNT_SECONDS before it tries again)."""
    path = status_path(args)
    try:
        lock = take_lock(path + ".count.lock", 0.3)
    except OSError:
        return 0                            # the folder cannot be written: genmon says so
    if lock is None:
        return 0                            # another count is running
    if is_fresh(read_status(path, time.time()), time.time(), path) or lock_held(path + ".lock"):
        return 0                            # counted a moment ago, or a serve runs
    try:
        d = count_line(args)
    except Exception as e:                  # never leave the panel without an answer
        d = problem_line(None, "the count failed: %s: %s" % (type(e).__name__, e))
    except SystemExit as e:
        d = problem_line(None, "the count stopped (exit code %s)" % e.code)
    serve_lock = take_lock(path + ".lock", 0.3)    # written under serve's lock: never next to a serve's write
    if serve_lock is None:
        return 0                            # a serve started meanwhile: its file wins
    try:
        write_status(path, "count", d)
    finally:
        os.close(serve_lock)
    return 0


def count_once_command(args, path):
    return [sys.executable, PROGRAM, "count-once"] + path_options(args) + ["--status-file", path]


# ------------------------------------------------------------------ genmon (the Xfce Generic Monitor panel plugin)

def esc(text):
    """&, <, > as entities: model names and error texts come from files and must not break the panel's markup.
    The plugin's page says the <txt> text is Pango markup; that the tooltip is read as markup is NOT confirmed (if
    it is read as plain text, these entities would show as written)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def clock(t, now):
    at = datetime.fromtimestamp(t)
    return at.strftime("%H:%M") if at.date() == datetime.fromtimestamp(now).date() else at.strftime("%a %d %b %H:%M")


def click_command(args):
    """The panel item's click command: a terminal that shows `status` and stays open. Only when xfce4-terminal is
    on PATH and --no-click was not given; every word through shlex.quote. How the plugin splits the command into
    words is NOT confirmed (assumed: no shell, shell-like quoting). A word with <, > or & is left out altogether: how
    the plugin reads markup characters there is not known."""
    if getattr(args, "no_click", False) or not shutil.which(TERMINAL) or not os.path.isabs(sys.executable or ""):
        return None
    words = [TERMINAL, "--hold", "--title=claude-meter", "-x", sys.executable, PROGRAM, "status"] + path_options(args)
    if any(c in w for w in words for c in "<>&\n\r"):
        return None
    return " ".join(shlex.quote(w) for w in words)


def stale_notes(args, path, s, figure, now):
    """The status file is missing or old: start one count when allowed, -> the tooltip's first lines."""
    serve_on = lock_held(path + ".lock")
    counting, cannot = False, None
    if serve_on:
        pass                                # never next to a running serve
    elif lock_held(path + ".count.lock"):
        counting = True                     # a count is running
    elif not os.access(os.path.dirname(path), os.W_OK):
        cannot = "Cannot count: the folder of the status file cannot be written (%s)" % os.path.dirname(path)
    else:
        try:
            subprocess.Popen(count_once_command(args, path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, env=child_env())
            counting = True
        except OSError as e:
            cannot = "Cannot start a count: %s" % (e.strerror or e)
    if figure:
        notes = ["Figure from %s%s" % (clock(s["written_at"], now), "; counting again" if counting else "")]
    elif counting:
        notes = ["Counting\u2026"]
    elif serve_on:
        notes = ["Waiting for the background counter's first figure"]
    else:
        notes = ["No figure yet"]
    if cannot:
        notes.append(cannot)
    if s is not None and s["by"] == "serve":
        notes.append("The background counter runs but has not written since %s" % clock(s["written_at"], now)
                     if serve_on else "The background counter is not running")
    return notes


def genmon_text(args):
    path = status_path(args)
    now = time.time()
    s = read_status(path, now)
    if not os.path.isfile(PLUGIN_FILE):
        raise RuntimeError("%s is missing; this program needs the whole project folder" % PLUGIN_FILE)
    plugin = load_plugin(args)
    read_settings(plugin)
    tm = plugin.TextMeter()
    tm.notice = None
    if s is not None:
        tm.update([s["line"]])
        settle(tm)
    notes = [] if is_fresh(s, now, path) else stale_notes(args, path, s, tm.shown is not None, now)
    lines = screen(plugin, tm)
    details = lines[1:]
    while details and details[0] == "":
        details.pop(0)
    out = ["<txt>%s</txt>" % esc(lines[0]), "<tool>%s</tool>" % esc("\n".join(notes + details))]
    click = click_command(args)
    if click:
        out.append("<txtclick>%s</txtclick>" % click)
    return "\n".join(out) + "\n"


def cmd_genmon(args):
    """Prints the tags and returns at once (it never waits for a count). It writes nothing; exit code always 0."""
    try:
        text = genmon_text(args)
    except (Exception, SystemExit) as e:    # no traceback may reach the panel
        text = "<txt>%s claude-meter</txt>\n<tool>%s</tool>\n" % (WARN_SIGN, esc("Meter problem: %s: %s" % (
            type(e).__name__, e)))
    try:
        sys.stdout.buffer.write(text.encode("utf-8"))   # UTF-8 whatever the locale (the warning sign)
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    return 0


# ------------------------------------------------------------------ print-unit

def unit_word(w):
    """One word of ExecStart: % written %%, a word with a space in double quotes. -> None when the word holds a
    character this program does not write safely for systemd (a double or single quote, a backslash, a dollar
    sign, a line break or another control character)."""
    if any(c in w for c in "\"'\\$") or any(ord(c) < 32 or ord(c) == 127 for c in w):
        return None
    w = w.replace("%", "%%")
    return '"%s"' % w if " " in w else w


def cmd_print_unit(args):
    """Prints the unit text; writes no file and starts nothing."""
    words = [sys.executable or "", PROGRAM, "serve"] + path_options(args)
    if getattr(args, "status_file", None):
        words += ["--status-file", os.path.abspath(args.status_file)]
    if args.interval is not None:
        words += ["--interval", repr(args.interval)]
    if not os.path.isabs(words[0]):
        sys.stderr.write("print-unit: this Python's path is not known as an absolute path (%r); run this program "
                         "with the full path of python3\n" % words[0])
        return 1
    quoted = [unit_word(w) for w in words]
    bad = [w for w, q in zip(words, quoted) if q is None]
    if bad:
        sys.stderr.write("print-unit: cannot write this path safely in a systemd unit (it holds a quote, a "
                         "backslash, a dollar sign or a line break): %s\nMove the folder or the file to a path "
                         "without these characters.\n" % bad[0])
        return 1
    print("\n".join([
        "# claude-meter background counter, made by claude-meter-linux.py print-unit;",
        "# save as ~/.config/systemd/user/claude-meter.service",
        "[Unit]",
        "Description=claude-meter: counts Claude Code and Hermes usage",
        "",
        "[Service]",
        "ExecStart=" + " ".join(quoted),
        "Restart=on-failure",
        "RestartSec=10",
        "",
        "[Install]",
        "WantedBy=default.target"]))
    return 0


# ------------------------------------------------------------------ the commands

def add_paths(p, interval=False):
    p.add_argument("--db", help="the database (default: CLAUDE_METER_DB, else usage.duckdb in the project folder)")
    p.add_argument("--root", help="Claude Code transcript folder (default: CLAUDE_METER_ROOT, else settings.json)")
    p.add_argument("--hermes-db", help="Hermes state.db (default: CLAUDE_METER_HERMES_DB, else settings.json)")
    p.add_argument("--prices", help="prices file (default: CLAUDE_METER_PRICES, else prices.csv)")
    p.add_argument("--model-names", help="Hermes model names file (default: CLAUDE_METER_MODEL_NAMES, else "
                                         "model_names.csv)")
    p.add_argument("--settings", help="settings file (default: CLAUDE_METER_SETTINGS, else settings.json)")
    if interval:
        p.add_argument("--interval", type=float, help="seconds between two looks of the counter (default: "
                                                      "CLAUDE_METER_INTERVAL, else the settings file's interval)")


def args_status(p):
    add_paths(p)
    how = p.add_mutually_exclusive_group()
    how.add_argument("--short", action="store_true", help="only the week figure, one line")
    how.add_argument("--json", action="store_true", help="the counter's JSON line, unchanged")


def args_watch(p):
    add_paths(p, interval=True)


def args_set_source(p):
    p.add_argument("source", choices=("claude_code", "hermes"))
    p.add_argument("state", choices=("on", "off"))
    add_paths(p)


def add_status_file(p):
    p.add_argument("--status-file", help="the status file (default: %s, else status.json in the project folder)"
                                         % STATUS_ENV)


def args_serve(p):
    add_paths(p, interval=True)
    add_status_file(p)


def args_genmon(p):
    add_paths(p)
    add_status_file(p)
    p.add_argument("--no-click", action="store_true", help="no click command (<txtclick>) in the output")


def args_count_once(p):
    add_paths(p)
    add_status_file(p)


def args_print_unit(p):
    add_paths(p, interval=True)
    add_status_file(p)


# name, help, options, function. More commands are added here.
COMMANDS = (
    ("status", "count once and show the week figure and the details", args_status, cmd_status),
    ("watch", "stay running and show the week figure whenever it changes", args_watch, cmd_watch),
    ("set-source", "switch a source (claude_code or hermes) on or off", args_set_source, cmd_set_source),
    ("serve", "the background counter: stay running and write every figure to the status file", args_serve,
     cmd_serve),
    ("genmon", "the text for the Xfce Generic Monitor panel plugin (reads the status file, returns at once)",
     args_genmon, cmd_genmon),
    ("count-once", "(started by genmon) count once in the background and write the status file", args_count_once,
     cmd_count_once),
    ("print-unit", "print a systemd user unit that runs serve from this folder (writes nothing)", args_print_unit,
     cmd_print_unit),
)


def parser():
    ap = argparse.ArgumentParser(prog=os.path.basename(__file__), description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", metavar="command")
    for name, text, add, func in COMMANDS:
        p = sub.add_parser(name, help=text, description=text)
        add(p)
        p.set_defaults(func=func)
    return ap


def main(argv):
    safe_output()
    ap = parser()
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    try:
        return args.func(args)
    except KeyboardInterrupt:                   # Ctrl-C during status: the counter is stopped by subprocess.run
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
